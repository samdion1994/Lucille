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

import bisect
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
    NAMES_DATASET,
    PARSED,
    READS_FILE,
    SPECULATIVE,
    SYSTEM,
    WRITES_FILE,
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
    WORDINDEX WORDLENGTH WORDPOS WORDS X2B X2C X2D XRANGE
    DBADJUST DBBRACKET DBCENTER DBLEFT DBRIGHT DBRLEFT DBRRIGHT DBTODBCS
    DBTOSBCS DBUNBRACKET DBVALIDATE DBWIDTH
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
    r"^\s*SUB(?:MIT)?\s+'?[A-Za-z0-9@#$.?]+\(([A-Za-z@#$][A-Za-z0-9@#$]{0,7})\)'?",
    re.I,
)
_SUBMIT_DYNAMIC = re.compile(r"^\s*SUB(?:MIT)?\s+'?[A-Za-z0-9@#$.]+\(\?\)'?\s*$", re.I)
_ALLOCATE = re.compile(r"^\s*ALLOC(?:ATE)?\b", re.I)
_ALLOC_FILE = re.compile(
    r"\b(?:F|FI|FILE|DD|DDN|DDNAME)\s*\(\s*([A-Za-z@#$][A-Za-z0-9@#$]*)\s*\)", re.I
)
#: A member-like string literal: what a variable naming a member may hold.
_MEMBER_LITERAL = re.compile(r"^[A-Z@#$][A-Z0-9@#$]{0,7}$")
_SQL_START = re.compile(r"^\s*(SELECT|INSERT|UPDATE|DELETE|MERGE|WITH)\b", re.I)
#: The shape an SQL statement held in a variable has past its first word
#: (``UPDATE t SET``, ``DELETE FROM t``, ``INSERT INTO t``, ``SELECT ...
#: FROM``, ``MERGE INTO``, ``WITH x AS (``): a prompt that starts with the
#: same word (``'Update the record and press Enter'``) has none.
_SQL_SHAPE = re.compile(
    r"^\s*(?:UPDATE\s+[\w.$#@?\"]+(?:\s+\w+)?\s+SET\b"
    r"|DELETE\s+FROM\s+[\w.$#@?\"]+(?:\s+\w+)?\s*(?:WHERE\b|$)"
    r"|INSERT\s+INTO\s+[\w.$#@?\"]+\s*(?:\(|VALUES\b|SELECT\b|$)"
    r"|SELECT\b.*\bFROM\s+[\w.$#@?\"]+(?:\s+(?:AS\s+)?\w+)?\s*"
    r"(?:WHERE\b|ORDER\b|GROUP\b|FETCH\b|FOR\b|WITH\b|UNION\b|,|JOIN\b|INNER\b|LEFT\b|$)"
    r"|MERGE\s+INTO\b|WITH\s+\w+\s*(?:\([^)]*\)\s*)?AS\s*\()",
    re.I | re.S,
)
#: A host variable a DSNREXX command names (``PREPARE S FROM :SQLTEXT``).
_HOST_VARIABLE = re.compile(r":([A-Za-z@#$!?_][\w@#$!?.]*)")
#: ``EXECIO n DISKR|DISKRU|DISKW ddname``: a TSO/E record read or write.
_EXECIO = re.compile(
    r"^\s*EXECIO\s+\S+\s+(DISKW|DISKRU|DISKR)\s+([A-Za-z@#$][A-Za-z0-9@#$]{0,7})\b",
    re.I,
)
#: ``DA(``/``DSN(`` ... of an ALLOCATE: a dataset list may follow.
_ALLOC_DA = re.compile(r"\b(?:DA|DS|DSN|DSNAME|DATASET)\s*\(", re.I)
_QUOTED_DSN = re.compile(r"'([A-Za-z0-9@#$.\-]+)(?:\([^)']*\))?'")
#: TSO ``DELETE 'X'`` and ``RENAME 'X' 'Y'``.
_TSO_DELETE = re.compile(r"^\s*DEL(?:ETE)?\s+(.*)$", re.I)
_TSO_RENAME = re.compile(
    r"^\s*REN(?:AME)?\s+'([A-Za-z0-9@#$.\-]+)'\s+'([A-Za-z0-9@#$.\-]+)'", re.I
)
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
    #: ``(text, line, variable)`` of each string assignment that reads as SQL.
    assigned: list[tuple[str, int, str]] = field(default_factory=list)
    #: The host variables (``:SQL``) DSNREXX commands name.
    sql_vars: set[str] = field(default_factory=set)
    #: The environment a bare ``ADDRESS`` swaps back to.
    previous: str | None = "TSO"
    #: ``(DISKR|DISKRU|DISKW, ddname, line, order)`` of each EXECIO.
    execio: list[tuple[str, str, int, int]] = field(default_factory=list)
    #: Each TSO ALLOCATE row with its command's place in source order:
    #: clauses on one line (``;``) share the line, not the order.
    allocated: list[tuple[Connection, int]] = field(default_factory=list)
    #: The TSO commands seen so far (the order of the next one).
    commands: int = 0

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
            self.assignment(clause[2:], first.text)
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
            # a bare ADDRESS swaps back to the environment before the last
            self.environment, self.previous = self.previous, self.environment
            return
        env = clause[1]
        if env.kind == "op" or env.text.upper() == "VALUE":
            self.environment, self.previous = None, self.environment
            return
        name = env.text.upper()
        if name == "DSNREXX":
            self.uses_dsnrexx = True
        if len(clause) == 2:
            self.environment, self.previous = name, self.environment
            return
        self.functions(clause[2:])
        text = _expression_text(clause[2:], False, self.values)
        self.command(name, text, clause[2].line)

    def assignment(self, tokens: list[_Token], variable: str) -> None:
        if any(t.kind == "str" for t in tokens):
            text = _expression_text(tokens, False)
            if _SQL_START.match(text):
                # the shape test waits: a variable DSNREXX names is SQL
                # whatever its shape (UPDATE APP.T AS X SET ...)
                self.assigned.append((text, tokens[0].line, variable.upper()))

    def sql_statements(self) -> list[tuple[str, int]]:
        """The assigned strings read as SQL: those whose variable a DSNREXX
        command names (``PREPARE S FROM :SQL``), whatever their case; with
        no such command, those that do not read as a sentence (a message
        ``'Update the record and press Enter'``, see :func:`_is_sql`)."""
        if self.sql_vars:
            return [(t, n) for t, n, var in self.assigned if var in self.sql_vars]
        return [(t, n) for t, n, _ in self.assigned if _is_sql(t)]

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
        self.commands += 1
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
        if io := _EXECIO.match(text):
            mode, ddname = io.group(1).upper(), io.group(2).upper()
            self.execio.append((mode, ddname, line, self.commands))
            return
        if self.dataset_command(text, line):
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

    def dataset_command(self, text: str, line: int) -> bool:
        """TSO ``DELETE 'X'`` (``names_dataset``, use ``delete``) and
        ``RENAME 'X' 'Y'`` (X deleted, Y written), as IDCAMS's rows."""
        uses: list[tuple[str, str, str]] = []
        if renamed := _TSO_RENAME.match(text):
            uses = [
                ("delete", renamed.group(1), "TSO RENAME"),
                ("write", renamed.group(2), "TSO RENAME"),
            ]
        elif deleted := _TSO_DELETE.match(text):
            names = _QUOTED_DSN.findall(deleted.group(1))
            uses = [("delete", name, "TSO DELETE") for name in names]
        for use, name, command in uses:
            detail = {"via": command, "command": command, "use": use}
            self.row(NAMES_DATASET, name, "dataset", 0.8, line, detail, EXTERNAL)
        return bool(uses)

    def allocate(self, text: str, line: int) -> None:
        """TSO ALLOCATE of quoted datasets (a list is a concatenation): NEW
        or MOD creates them, the rest depend on them (as a JCL DD's
        DISP)."""
        datasets = _alloc_datasets(text)
        if not datasets:
            return
        no_quotes = re.sub(r"'[^']*'", " ", text)
        no_parens = re.sub(r"\([^)]*\)", " ", no_quotes)
        words = {w.upper() for w in no_parens.split()}
        disp = next((d for d in ("NEW", "MOD", "OLD", "SHR") if d in words), None)
        kind = CREATES_DATASET if disp in ("NEW", "MOD") else DEPENDS_ON_DATASET
        detail: dict[str, Any] = {"via": "TSO ALLOCATE", "disp": disp}
        if ddname := _ALLOC_FILE.search(text):
            detail["ddname"] = ddname.group(1).upper()
        for dataset in datasets:
            self.row(kind, dataset, "dataset", 0.8, line, dict(detail), EXTERNAL)
            self.allocated.append((self.rows[-1], self.commands))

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
        self.sql_vars.update(v.upper() for v in _HOST_VARIABLE.findall(text))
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


def _is_sql(text: str) -> bool:
    """*text* reads as an SQL statement, not a message that starts with the
    same word: the statement's shape follows, and its first word is not
    written as the start of a sentence (``Update``)."""
    first = text.split(None, 1)[0] if text.split() else ""
    if first[:1].isupper() and first[1:].islower():
        return False
    return bool(_SQL_SHAPE.match(text))


def _alloc_datasets(text: str) -> list[str]:
    """The quoted dataset names of an ALLOCATE's ``DA(...)`` operand, one or
    a concatenation (``DA('A.B' 'C.D')``)."""
    found = _ALLOC_DA.search(text)
    if not found:
        return []
    depth, end = 1, len(text)
    for index in range(found.end(), len(text)):
        char = text[index]
        if char == "'":
            continue
        depth += {"(": 1, ")": -1}.get(char, 0)
        if depth == 0:
            end = index
            break
    return _QUOTED_DSN.findall(text[found.end() : end])


def _file_rows(reader: _Reader) -> list[Connection]:
    """``reads_file`` / ``writes_file`` for each DD the exec reads or writes
    with EXECIO, and for each dataset it ALLOCATEs: the file is the DD, and
    one the exec ALLOCATEs names its dataset (``assign_target``), so the
    whole-scan pass (``lucille.scan.datasets``) ties each to the dataset of
    the JCL step running the exec, or to the one ALLOCATEd, as a COBOL
    program's SELECT. A DISKW (or DISKRU) writes; NEW or MOD writes."""
    # an EXECIO uses the allocation of its DD in force at that point: the
    # last ALLOCATE of that DD before it in source order (two on one line,
    # `;` apart, stay apart), else the JCL step's DD
    starts: dict[str, list[int]] = {}
    for row, order in reader.allocated:
        starts.setdefault(str(row.detail.get("ddname") or ""), []).append(order)
    io: dict[tuple[str, int | None], set[str]] = {}
    lines: dict[tuple[str, int | None], int] = {}
    for mode, ddname, line, order in reader.execio:
        # the DD's allocations are in source order: the last one before
        held = starts.get(ddname, [])
        at = bisect.bisect_left(held, order)
        key = (ddname, held[at - 1] if at else None)
        io.setdefault(key, set()).add("write" if mode != "DISKR" else "read")
        if mode == "DISKRU":
            io[key].add("read")
        lines.setdefault(key, line)
    rows: list[Connection] = []
    for row, order in reader.allocated:
        ddname = str(row.detail.get("ddname") or "")
        modes = set(io.get((ddname, order), ()))
        if row.type == CREATES_DATASET:
            modes.add("write")
        if "write" in modes and row.type == DEPENDS_ON_DATASET:
            row.detail["written_by"] = "EXECIO DISKW"
        for mode in sorted(modes or {"read"}):
            rows.append(_file_row(reader.name, mode, ddname, row.line, row.target_name))
    for (ddname, start), modes in io.items():
        if start is None:
            for mode in sorted(modes):
                rows.append(
                    _file_row(reader.name, mode, ddname, lines[ddname, start], "")
                )
    return rows


def _file_row(
    name: str, mode: str, ddname: str, line: int | None, dataset: str
) -> Connection:
    detail: dict[str, Any] = {"ddname": ddname, "via": "EXECIO"}
    if dataset:
        detail.update(assign_target=dataset, via="TSO ALLOCATE")
    kind = WRITES_FILE if mode == "write" else READS_FILE
    return Connection(name, "exec", kind, ddname or dataset, "file", 0.8, line, detail)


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
    reader.rows.extend(_file_rows(reader))
    if reader.uses_dsnrexx and reader.assigned:
        reader.rows.extend(
            text_sql_connections(reader.sql_statements(), stem, source_kind="exec")
        )
    return RexxExtract(stem, [stem], connections=reader.rows)
