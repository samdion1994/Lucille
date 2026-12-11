"""Connections out of REXX execs.

REXX has no parser in lucille, so this module reads the exec with a small
tokenizer (strings, nested comments, continuation commas, clauses) and
looks at each clause:

* ``CALL name`` and ``name(...)`` naming no label of the exec and no REXX
  built-in function are ``calls`` rows to an ``exec`` (0.9 a CALL, 0.8 a
  function call): another exec, or a compiled external routine, which
  resolution finds among the scanned execs, then the scanned programs. The
  TSO/E external functions (``OUTTRAP``, ``LISTDSI``, ...) resolve to the
  system.
* Host commands, a clause that is an expression starting with a string, or
  ``ADDRESS env expr``, are read by the environment they go to (the last
  ``ADDRESS env`` on its own, else TSO), from their literal text only: TSO
  ``CALL`` (program), ``EXEC`` / ``%name`` (exec), ``SUBMIT 'lib(member)'``
  (``executes`` a job); ``LINKMVS`` / ``LINKPGM`` / ``ATTCHMVS`` /
  ``ATTCHPGM`` / ``LINK`` / ``ATTACH`` (program); ISPEXEC ``SELECT PGM()``
  (program) and ``SELECT CMD()`` (exec); DSNREXX ``EXECSQL`` statements
  (the SQL rows of the COBOL SQL parser) and ``CONNECT ssid``. A name built
  from a variable gives no row.
* In an exec that talks to DSNREXX, a string assigned to a variable that
  starts with SELECT, INSERT, UPDATE, DELETE or MERGE is read as SQL too
  (the usual ``PREPARE s FROM :var`` shape); variable parts read as ``?``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from lucille.jcl import api as jcl_api
from lucille.scan.cobol_sql import text_sql_connections
from lucille.scan.model import (
    ACCESSES_DATABASE,
    CALLS,
    CREATES_DATASET,
    DEPENDS_ON_DATASET,
    EXECUTES,
    EXTERNAL,
    PARSED,
    SPECULATIVE,
    SYSTEM,
    Connection,
)

#: REXX built-in functions (the language's, not TSO/E's): never a row.
BUILTINS = frozenset(
    """
    ABBREV ABS ADDRESS ARG B2X BITAND BITOR BITXOR C2D C2X CENTER CENTRE
    CHARIN CHAROUT CHARS COMPARE CONDITION COPIES D2C D2X DATATYPE DATE DELSTR
    DELWORD DIGITS ERRORTEXT EXTERNALS FIND FORM FORMAT FUZZ INDEX INSERT
    JUSTIFY LASTPOS LEFT LENGTH LINEIN LINEOUT LINES LINESIZE MAX MIN OVERLAY
    POS QUEUED RANDOM REVERSE RIGHT SIGN SOURCELINE SPACE STREAM STRIP SUBSTR
    SUBWORD SYMBOL TIME TRACE TRANSLATE TRUNC USERID VALUE VERIFY WORD
    WORDINDEX WORDLENGTH WORDPOS WORDS X2B X2C X2D
    """.split()
)

_KEYWORDS = frozenset(
    """
    ADDRESS ARG CALL DO DROP ELSE END EXIT IF INTERPRET ITERATE LEAVE NOP
    NUMERIC OPTIONS OTHERWISE PARSE PROCEDURE PULL PUSH QUEUE RETURN SAY
    SELECT SIGNAL THEN TRACE UPPER WHEN
    """.split()
)
_SPLITTERS = frozenset({"THEN", "ELSE", "OTHERWISE"})
_LINK_ENVS = frozenset({"LINKMVS", "LINKPGM", "ATTCHMVS", "ATTCHPGM", "LINK", "ATTACH"})
_TSO_ENVS = frozenset({"TSO", "MVS"})
_SYMBOL_CHARS = re.compile(r"[A-Za-z0-9_.!?@#$\xa2]+")
_OPERATOR_CHARS = "=<>\\\xac|&*/%+-"
_NAME = re.compile(r"^[A-Za-z@#$][A-Za-z0-9@#$_]{0,7}$")
_SELECT_PGM = re.compile(r"\bPGM\s*\(\s*([A-Za-z@#$][A-Za-z0-9@#$]{0,7})\s*\)", re.I)
_SELECT_CMD = re.compile(r"\bCMD\s*\(\s*%?([A-Za-z@#$][A-Za-z0-9@#$]{0,7})\b", re.I)
_SUBMIT = re.compile(
    r"^\s*SUB(?:MIT)?\s+'?[A-Za-z0-9@#$.]+\(([A-Za-z@#$][A-Za-z0-9@#$]{0,7})\)'?",
    re.I,
)
_SUBMIT_DYNAMIC = re.compile(r"^\s*SUB(?:MIT)?\s+'?[A-Za-z0-9@#$.]+\(\?\)'?\s*$", re.I)
_ALLOCATE = re.compile(r"^\s*ALLOC(?:ATE)?\b", re.I)
_ALLOC_DATASET = re.compile(
    r"\b(?:DA|DS|DSN|DSNAME|DATASET)\s*\(\s*'([A-Za-z0-9@#$.\-]+)(?:\([^)']*\))?'\s*\)",
    re.I,
)
_ALLOC_FILE = re.compile(
    r"\b(?:F|FI|FILE|DD|DDN|DDNAME)\s*\(\s*([A-Za-z@#$][A-Za-z0-9@#$]*)\s*\)", re.I
)
#: A member-like string literal: what a variable naming a member may hold.
_MEMBER_LITERAL = re.compile(r"^[A-Z@#$][A-Z0-9@#$]{0,7}$")
_SQL_START = re.compile(r"^\s*(SELECT|INSERT|UPDATE|DELETE|MERGE|WITH)\b", re.I)
#: A part of a command or string built from a variable: no name contains it,
#: and in SQL it reads as a parameter marker.
_HOLE = "?"


@dataclass
class RexxExtract:
    """What a REXX exec connects to."""

    name: str
    names: list[str]
    status: str = PARSED
    error: str | None = None
    connections: list[Connection] = field(default_factory=list)


@dataclass
class _Token:
    kind: str  # "sym", "str", "op"
    text: str
    line: int
    spaced: bool  # blank (or a comment) before it


def _string_end(text: str, i: int) -> tuple[str, int]:
    """The value of the string starting at *i* and the index after it."""
    quote, j = text[i], i + 1
    parts: list[str] = []
    while j < len(text):
        k = text.find(quote, j)
        newline = text.find("\n", j)
        if k < 0 or 0 <= newline < k:  # unterminated: it ends with the line
            end = len(text) if newline < 0 else newline
            return "".join(parts) + text[j:end], end
        parts.append(text[j:k])
        if text.startswith(quote, k + 1):
            parts.append(quote)
            j = k + 2
            continue
        return "".join(parts), k + 1
    return "".join(parts), j


def _comment_end(text: str, i: int) -> int:
    depth, j = 0, i
    while j < len(text):
        if text.startswith("/*", j):
            depth, j = depth + 1, j + 2
        elif text.startswith("*/", j):
            depth, j = depth - 1, j + 2
            if depth == 0:
                return j
        else:
            j += 1
    return len(text)


def _tokens(text: str) -> list[_Token | None]:
    """The tokens of *text*; ``None`` ends a clause (a ``;`` or a line end
    not continued by a trailing comma)."""
    out: list[_Token | None] = []
    i, line, spaced = 0, 1, True
    while i < len(text):
        char = text[i]
        if char == "\n":
            if (
                out
                and out[-1] is not None
                and out[-1].text == ","
                and out[-1].kind == "op"
            ):
                out.pop()
            else:
                out.append(None)
            line, spaced, i = line + 1, True, i + 1
        elif char in " \t\r\f\v":
            spaced, i = True, i + 1
        elif text.startswith("/*", i):
            end = _comment_end(text, i)
            line += text.count("\n", i, end)
            spaced, i = True, end
        elif char in "'\"":
            value, end = _string_end(text, i)
            if (
                end < len(text)
                and text[end] in "xXbB"
                and not _SYMBOL_CHARS.match(text, end + 1)
            ):
                end += 1  # a hex or binary string: its value is not text
                value = _HOLE
            out.append(_Token("str", value, line, spaced))
            spaced, i = False, end
        elif char == ";":
            out.append(None)
            spaced, i = True, i + 1
        elif match := _SYMBOL_CHARS.match(text, i):
            out.append(_Token("sym", match.group(), line, spaced))
            spaced, i = False, match.end()
        elif char in _OPERATOR_CHARS:
            j = i
            while (
                j < len(text)
                and text[j] in _OPERATOR_CHARS
                and not text.startswith("/*", j)
            ):
                j += 1
            out.append(_Token("op", text[i:j], line, spaced))
            spaced, i = False, j
        else:
            out.append(_Token("op", char, line, spaced))
            spaced, i = False, i + 1
    return out


def _clauses(tokens: list[_Token | None]) -> list[list[_Token]]:
    """The clauses, with labels (``name:``) split off as their own clause and
    ``THEN`` / ``ELSE`` / ``OTHERWISE`` starting a new one."""
    clauses: list[list[_Token]] = []
    current: list[_Token] = []
    depth = 0
    for token in [*tokens, None]:
        if token is None:
            if current:
                clauses.append(current)
            current, depth = [], 0
            continue
        if token.kind == "op" and token.text == "(":
            depth += 1
        elif token.kind == "op" and token.text == ")":
            depth = max(0, depth - 1)
        if token.kind == "sym" and depth == 0 and token.text.upper() in _SPLITTERS:
            if current:
                clauses.append(current)
            current = []
            continue
        current.append(token)
        if (
            len(current) == 2
            and current[0].kind == "sym"
            and token.kind == "op"
            and token.text == ":"
        ):
            clauses.append(current)
            current = []
    return clauses


def _is_label(clause: list[_Token]) -> bool:
    return len(clause) == 2 and clause[0].kind == "sym" and clause[1].text == ":"


def _expression_text(
    tokens: list[_Token],
    symbols_as_names: bool,
    values: dict[str, str | None] | None = None,
) -> str:
    """The literal text of an expression: strings as written, blanks where
    the terms are blank-separated, ``||`` dropped, a variable as the one
    string expression the exec assigns it (*values*), else as a hole (as its
    own name when *symbols_as_names*: an unquoted command word)."""
    parts: list[str] = []
    for index, token in enumerate(tokens):
        joined = token.text == "||" or (index and tokens[index - 1].text == "||")
        if index and token.spaced and not joined:
            parts.append(" ")
        if token.kind == "str":
            parts.append(token.text)
        elif token.kind == "sym":
            known = (values or {}).get(token.text.upper())
            if known is not None:
                parts.append(known)
            elif symbols_as_names or token.text[0].isdigit():
                parts.append(token.text.upper())
            else:
                parts.append(_HOLE)
        elif token.text != "||":
            parts.append(token.text)
    return "".join(parts)


def _assigned_values(clauses: list[list[_Token]]) -> dict[str, str | None]:
    """``{variable: text}`` for each simple variable the exec assigns a
    string expression, wherever it does (None when it assigns it several
    different ones)."""
    values: dict[str, str | None] = {}
    for clause in clauses:
        if (
            len(clause) > 2
            and clause[0].kind == "sym"
            and "." not in clause[0].text
            and clause[1].text == "="
            and any(t.kind == "str" for t in clause[2:])
        ):
            name = clause[0].text.upper()
            text = _expression_text(clause[2:], False)
            values[name] = text if values.get(name, text) == text else None
    return values


@dataclass
class _Reader:
    name: str
    labels: frozenset[str]
    values: dict[str, str | None] = field(default_factory=dict)
    members: list[str] = field(default_factory=list)
    rows: list[Connection] = field(default_factory=list)
    environment: str | None = "TSO"
    uses_dsnrexx: bool = False
    assigned: list[tuple[str, int]] = field(default_factory=list)

    def row(
        self,
        kind: str,
        target: str,
        target_kind: str,
        confidence: float,
        line: int,
        detail: dict[str, Any],
        resolution: str | None = None,
    ) -> None:
        self.rows.append(
            Connection(
                self.name,
                "exec",
                kind,
                target.upper(),
                target_kind,
                confidence,
                line,
                detail,
                resolution=resolution,
            )
        )

    def routine(self, token: _Token, call_type: str, confidence: float) -> None:
        """A CALL or function call of *token* unless it is internal."""
        if token.kind not in ("sym", "str"):
            return
        name = token.text.upper()
        if token.kind == "sym":
            if name in self.labels or name in BUILTINS or "." in name:
                return
        elif not name or _HOLE in name:
            return
        detail = {"call_type": call_type, "dep_type": "rexx_call"}
        self.row(CALLS, name, "exec", confidence, token.line, detail)

    def functions(self, tokens: list[_Token], skip: int = -1) -> None:
        for index, token in enumerate(tokens[:-1]):
            follower = tokens[index + 1]
            if (
                index != skip
                and token.kind in ("sym", "str")
                and follower.text == "("
                and not follower.spaced
                and not (token.kind == "sym" and token.text[0].isdigit())
            ):
                self.routine(token, "function", 0.8)

    def clause(self, clause: list[_Token]) -> None:
        first = clause[0]
        word = first.text.upper() if first.kind == "sym" else ""
        if word == "CALL" and len(clause) > 1:
            target = clause[1]
            if target.text.upper() not in ("ON", "OFF"):
                self.routine(target, "CALL", 0.9)
            self.functions(clause, skip=1)
        elif word == "ADDRESS":
            self.address(clause)
        elif len(clause) > 1 and first.kind == "sym" and clause[1].text == "=":
            self.functions(clause)
            self.assignment(clause[2:])
        elif word in _KEYWORDS:
            self.functions(clause)
        elif first.kind == "str" or first.kind == "sym":
            self.functions(clause)
            text = _expression_text(clause, first.kind == "sym", self.values)
            self.command(self.environment, text, first.line)
        else:
            self.functions(clause)

    def address(self, clause: list[_Token]) -> None:
        if len(clause) == 1:
            return
        env = clause[1]
        if env.kind == "op" or env.text.upper() == "VALUE":
            self.environment = None
            return
        name = env.text.upper()
        if name == "DSNREXX":
            self.uses_dsnrexx = True
        if len(clause) == 2:
            self.environment = name
            return
        self.functions(clause[2:])
        text = _expression_text(clause[2:], False, self.values)
        self.command(name, text, clause[2].line)

    def assignment(self, tokens: list[_Token]) -> None:
        if any(t.kind == "str" for t in tokens):
            text = _expression_text(tokens, False)
            if _SQL_START.match(text):
                self.assigned.append((text, tokens[0].line))

    def command(self, env: str | None, text: str, line: int) -> None:
        if env is None or not text.strip():
            return
        if env == "DSNREXX":
            self.uses_dsnrexx = True
            self.dsnrexx(text, line)
        elif env in _LINK_ENVS:
            words = text.split()
            program = words[0].strip("'\"") if words else ""
            if _NAME.match(program):
                detail = {"call_type": f"ADDRESS {env}", "dep_type": "program_call"}
                self.row(CALLS, program, "program", 0.85, line, detail)
        elif env == "ISPEXEC":
            self.ispexec(text, line)
        elif env in _TSO_ENVS:
            self.tso(text, line)

    def tso(self, text: str, line: int) -> None:
        words = text.split(None, 1)
        if words and words[0].upper() == "ISPEXEC" and len(words) > 1:
            self.ispexec(words[1], line)
            return
        if submitted := _SUBMIT.match(text):
            detail = {"command": "SUBMIT", "via": "TSO SUBMIT"}
            self.row(EXECUTES, submitted.group(1), "job", 0.7, line, detail)
            return
        if _SUBMIT_DYNAMIC.match(text):
            self.dynamic_submit(text, line)
            return
        if _ALLOCATE.match(text):
            self.allocate(text, line)
            return
        for invoked in jcl_api.extract_invoked_programs(text):
            exec_ = invoked.via == "EXEC"
            detail = {"call_type": f"TSO {invoked.via}", "dep_type": "rexx_command"}
            target_kind = "exec" if exec_ else "program"
            self.row(CALLS, invoked.name, target_kind, 0.85, line, detail)

    def dynamic_submit(self, text: str, line: int) -> None:
        """A SUBMIT of a member a variable names: each member-like string
        literal of the exec is a possible value; the rows naming no scanned
        job are dropped at resolution."""
        for member in self.members:
            detail = {
                "command": "SUBMIT",
                "via": "TSO SUBMIT",
                "is_dynamic": True,
                "submitted": text.split(None, 1)[1].strip(),
                SPECULATIVE: True,
            }
            self.row(EXECUTES, member, "job", 0.5, line, detail)

    def allocate(self, text: str, line: int) -> None:
        """TSO ALLOCATE of a quoted dataset: NEW or MOD creates it, the
        rest depend on it (as a JCL DD's DISP)."""
        dataset = _ALLOC_DATASET.search(text)
        if not dataset:
            return
        no_quotes = re.sub(r"'[^']*'", " ", text)
        no_parens = re.sub(r"\([^)]*\)", " ", no_quotes)
        words = {w.upper() for w in no_parens.split()}
        disp = next((d for d in ("NEW", "MOD", "OLD", "SHR") if d in words), None)
        kind = CREATES_DATASET if disp in ("NEW", "MOD") else DEPENDS_ON_DATASET
        detail: dict[str, Any] = {"via": "TSO ALLOCATE", "disp": disp}
        if ddname := _ALLOC_FILE.search(text):
            detail["ddname"] = ddname.group(1).upper()
        self.row(kind, dataset.group(1), "dataset", 0.8, line, detail, EXTERNAL)

    def ispexec(self, text: str, line: int) -> None:
        if not re.match(r"\s*SELECT\b", text, re.I):
            return
        if program := _SELECT_PGM.search(text):
            detail = {"call_type": "ISPEXEC SELECT PGM", "dep_type": "program_call"}
            self.row(CALLS, program.group(1), "program", 0.85, line, detail)
        elif command := _SELECT_CMD.search(text):
            detail = {"call_type": "ISPEXEC SELECT CMD", "dep_type": "rexx_command"}
            self.row(CALLS, command.group(1), "exec", 0.85, line, detail)

    def dsnrexx(self, text: str, line: int) -> None:
        words = text.split(None, 1)
        verb = words[0].upper() if words else ""
        rest = words[1] if len(words) > 1 else ""
        if verb == "EXECSQL" and rest:
            self.rows.extend(
                text_sql_connections([(rest, line)], self.name, source_kind="exec")
            )
        elif verb == "CONNECT" and _NAME.match(rest.strip().strip("'\"")):
            ssid = rest.strip().strip("'\"").upper()
            detail = {"subsystem": ssid, "via": "DSNREXX CONNECT"}
            self.row(ACCESSES_DATABASE, ssid, "database", 0.8, line, detail, SYSTEM)


def extract_exec(text: str, rel: str, stem: str) -> RexxExtract:
    """Read the REXX exec in *text* (named *stem*, the member name) and list
    its connections."""
    del rel  # the member name is the exec's only name
    tokens = _tokens(text)
    clauses = _clauses(tokens)
    labels = frozenset(c[0].text.upper() for c in clauses if _is_label(c))
    members = dict.fromkeys(
        t.text
        for t in tokens
        if t is not None and t.kind == "str" and _MEMBER_LITERAL.match(t.text)
    )
    reader = _Reader(stem, labels, _assigned_values(clauses), list(members))
    for clause in clauses:
        if not _is_label(clause):
            reader.clause(clause)
    if reader.uses_dsnrexx and reader.assigned:
        reader.rows.extend(
            text_sql_connections(reader.assigned, stem, source_kind="exec")
        )
    return RexxExtract(stem, [stem], connections=reader.rows)
