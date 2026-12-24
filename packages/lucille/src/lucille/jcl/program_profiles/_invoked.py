"""Shared extraction of *invoked program names* from TSO/DSN control text.

TSO batch wrappers (``IKJEFT01`` and friends) and the DB2 ``DSN`` command
processor read their control statements from ``SYSTSIN`` / ``SYSIN`` in-stream
data.  Those statements frequently name the application program that is
*actually* run — most commonly via the DSN ``RUN PROGRAM(...)`` subcommand or
the TSO ``CALL`` command.  When dependency analysis looks only at
``EXEC PGM=`` it sees the wrapper (e.g. IKJEFT01) and misses the real program.

This module provides the small, self-contained regex layer that recovers those
program names so profiles can surface them as structured output.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..sql_detector import detect_sql_in_step
from ..utils import control_card_text
from .base import _concatenated_inline_data

if TYPE_CHECKING:
    from ..model import Step

# DSN subcommand: RUN PROGRAM(PROGA) PLAN(PLANA) ...  TSO accepts the keyword
# abbreviated (``PROG``), the name quoted (``PROGRAM('PROGA')``), and the
# operands in any order (``RUN PLAN(P) PROGRAM(PROGA)``).
#
# It runs over the masked text (see ``_mask_literals``), so a quoted name
# reads as blanks: the name group takes either a literal or a bare word, and
# its text comes from the original at the same offsets.
_RE_RUN_PROGRAM = re.compile(
    r"\bRUN\b[^\n]*?\bPROG(?:R|RA|RAM)?\s*\(\s*('[^'\n]*'|[A-Za-z0-9@#$]+)\s*\)",
    re.IGNORECASE,
)
_RE_RUN_PROGRAM_NAME = re.compile(r"^'?([A-Za-z0-9@#$]+)'?$")

# A TSO quoted string: ``'...'`` on one line, a doubled ``''`` inside it
# standing for one quote.
_RE_TSO_LITERAL = re.compile(r"'(?:[^'\n]|'')*'")

# TSO comment: ``/* ... */``, or ``/*`` to the end of the line.
_RE_TSO_COMMENT = r"/\*.*?(?:\*/|$)"
# Comments and quoted strings, read in one left-to-right pass: a ``'`` inside
# a comment opens no string, and a ``/*`` inside a string opens no comment.
# A string may continue over a ``-``/``+`` line end; an unclosed ``'`` is a
# stray character, not a string.
_RE_TSO_COMMENT_OR_LITERAL = re.compile(
    rf"(?P<comment>{_RE_TSO_COMMENT})|'(?:[^'\n]|''|[-+][ \t]*\r?\n)*'",
    re.MULTILINE,
)
# TSO continuation: a trailing ``-`` or ``+`` joins the next line.  ``+``
# also drops the next line's leading blanks, so it can continue a word
# (``NAME(A.K+`` / ``  SDS)`` is ``NAME(A.KSDS)``).
_RE_TSO_CONTINUATION = re.compile(r"-[ \t]*\r?\n")
_RE_TSO_PLUS_CONTINUATION = re.compile(r"\+[ \t]*\r?\n[ \t]*")

# TSO command: CALL 'HLQ.LOADLIB(MEMBER)' / CALL MEMBER / CALL *(MEMBER)
_RE_CALL = re.compile(r"\bCALL\s+(?:'([^']*)'|(\S+))", re.IGNORECASE)

# TSO exec/CLIST calls (#217): ``%NAME ...`` runs member NAME of
# SYSEXEC/SYSPROC; ``EXEC 'dsn(member)'`` / ``EX dsn(member)`` names it.  A
# bare command word could be an implicit exec too, but cannot be told from
# an unknown TSO command, so it is left out.
_RE_IMPLICIT_EXEC = re.compile(r"^\s*%([A-Za-z@#$][A-Za-z0-9@#$]{0,7})\b", re.MULTILINE)
_RE_EXPLICIT_EXEC = re.compile(
    r"^\s*EX(?:EC)?\s+'?[A-Za-z0-9@#$.]+\(([A-Za-z@#$][A-Za-z0-9@#$]{0,7})\)'?",
    re.IGNORECASE | re.MULTILINE,
)

# A bare load-module / member name (no qualifiers).
_RE_SIMPLE_NAME = re.compile(r"^[A-Za-z0-9@#$]+$")
# ``dsname(member)``: an optional data set name (``*`` for the search order,
# empty for ``userid.LOAD``) and a member name, which must start with a
# letter or national character and has at most eight characters.  A quoted
# parameter, ``;`` or blank may follow the ``)`` with no blank before it.
_DSN_QUALIFIER = r"[A-Za-z@#$][A-Za-z0-9@#$-]{0,7}"
_RE_DSN_MEMBER = re.compile(
    rf"^(\*|(?:{_DSN_QUALIFIER}(?:\.{_DSN_QUALIFIER})*)?)"
    r"\(([A-Za-z@#$][A-Za-z0-9@#$]{0,7})\)(?=$|[\s',;])"
)
# SQL ``CALL [schema.]procedure[(args)]``: the procedure is the last qualifier.
_RE_SQL_CALL = re.compile(r"^(?:[A-Za-z0-9@#$_]+\.)*([A-Za-z0-9@#$_]+)(?=$|[\s(;])")


@dataclass(frozen=True)
class InvokedProgram:
    """A program named inside SYSTSIN/SYSIN control text.

    Attributes:
        name: Upper-cased program / load-module name.
        via: The construct it was recovered from ("RUN PROGRAM", "CALL", or
            "EXEC" for a REXX exec / CLIST run by ``%name`` or ``EXEC``).
    """

    name: str
    via: str


def _resolve_call_target(raw: str) -> str | None:
    """Resolve a TSO ``CALL`` operand to a load-module name, or None.

    The first operand of TSO ``CALL`` names a load library and, in
    parentheses, the member to run (#256): ``'HLQ.LOADLIB(MEMBER)'``,
    ``LIB(MEMBER)`` (``userid.LIB.LOAD``), ``(MEMBER)`` (``userid.LOAD``) and
    ``*(MEMBER)`` all run MEMBER.  Run-time parameters are a separate quoted
    operand, so only the first comma-delimited operand is read
    (``PGM,'PARM(MEM)'`` resolves to ``PGM``).  A parenthesised name that is
    not a valid member (``PROC(1)``) yields None.

    A name with no member strictly runs member TEMPNAME of that library;
    a bare ``NAME`` / ``'NAME'`` is still reported as the program NAME, the
    best guess for the common ``CALL PGM 'parms'`` usage.  A dotted data set
    name without a member has no such guess and yields None.
    """
    operand = raw.strip().split(",", 1)[0].strip().strip("'").strip()
    if not operand:
        return None

    if "(" in operand:
        match = _RE_DSN_MEMBER.match(operand)
        return match.group(2).upper() if match else None

    if _RE_SIMPLE_NAME.match(operand):
        return operand.upper()
    return None


def _mask_literals(text: str) -> str:
    """*text* with the inside of each quoted string blanked, same length.

    The scans run over this copy, so a ``CALL``, ``RUN ... PROGRAM(x)`` or
    ``/*`` inside a parameter string is not read as a command or a comment
    (#255); a match's operand is then read from *text* at the same offsets.
    """
    return _RE_TSO_LITERAL.sub(lambda m: "'" + " " * (len(m.group()) - 2) + "'", text)


def _resolve_sql_call_target(raw: str) -> str | None:
    """Resolve an SQL ``CALL`` operand to the stored procedure name, or None.

    In the SQL a DB2 batch driver runs, ``CALL PROC(1)`` and
    ``CALL SCHEMA.PROC(:HV);`` call PROC: the parentheses hold arguments.
    """
    match = _RE_SQL_CALL.match(raw.strip())
    return match.group(1).upper() if match else None


def _normalize_control_text(text: str) -> str:
    """Drop TSO comments and join continued lines, so each command is whole.

    Comments go first: a comment line ending in ``-`` is not a continuation.
    A ``/*`` inside a quoted string does not start a comment, and an
    apostrophe inside a comment does not start a string.
    """
    text = _RE_TSO_COMMENT_OR_LITERAL.sub(
        lambda m: " " if m.group("comment") is not None else m.group(), text
    )
    text = _RE_TSO_PLUS_CONTINUATION.sub("", text)
    return _RE_TSO_CONTINUATION.sub(" ", text)


def extract_invoked_programs(
    text: str | None, *, sql_call: bool = False
) -> list[InvokedProgram]:
    """Return the programs named in *text* via RUN PROGRAM / CALL / EXEC,
    de-duplicated.

    Order is preserved (first occurrence wins). Returns an empty list when
    *text* is falsy or contains no recognised invocation.  With *sql_call*,
    ``CALL`` is read as the SQL statement (``CALL PROC(args)`` calls PROC),
    as in the SYSIN of a DB2 batch driver; otherwise as the TSO command.
    """
    if not text:
        return []
    text = _normalize_control_text(text)

    found: list[InvokedProgram] = []
    seen: set[str] = set()

    def _add(name: str | None, via: str) -> None:
        if not name:
            return
        upper = name.upper()
        if upper in seen:
            return
        seen.add(upper)
        found.append(InvokedProgram(name=upper, via=via))

    # Commands are found in the masked text and their operands read from the
    # original, so nothing inside a parameter string reads as a command.
    masked = _mask_literals(text)

    for m in _RE_RUN_PROGRAM.finditer(masked):
        name = _RE_RUN_PROGRAM_NAME.match(text[m.start(1) : m.end(1)].strip())
        _add(name.group(1) if name else None, "RUN PROGRAM")

    for m in _RE_CALL.finditer(masked):
        group = 1 if m.group(1) is not None else 2
        # A quoted operand is never an SQL procedure name: it is the TSO
        # command's library and member.
        sql = sql_call and group == 2
        resolve = _resolve_sql_call_target if sql else _resolve_call_target
        _add(resolve(text[m.start(group) : m.end(group)]), "CALL")

    # The exec forms are anchored at the start of a line, which a literal
    # (one line long) never spans, and name the exec inside a literal.
    for pattern in (_RE_IMPLICIT_EXEC, _RE_EXPLICIT_EXEC):
        for m in pattern.finditer(text):
            _add(m.group(1), "EXEC")

    return found


def collect_control_text(step: Step, *, include_sysin: bool = False) -> str:
    """Join the control text of a TSO/DB2 driver *step*.

    That is the in-stream data of its SYSTSIN DD -- and its ``PARM``,
    which carries exactly the same TSO command stream when the caller has
    nothing else to put in it::

        //RUNIT EXEC PGM=IKJEFT01,
        //      PARM='DSN SYSTEM(DB2P) RUN PROGRAM(MYPROG) PLAN(MYPLAN)'
        //SYSTSIN DD DUMMY

    Reading only the DD misses the real program in that shape entirely, and
    ``SYSTSIN DD DUMMY`` alongside a PARM-borne command is common enough on
    a real site to leave a visible hole in the dependency graph.

    SYSIN is not a TSO command stream: it is the input of the program that
    runs (``RUN PROGRAM(X)`` reads it), so a data record holding ``CALL x``
    must not read as an invoked program (#224).  *include_sysin* adds it for
    a caller that wants the whole control text (the DB2 batch drivers, whose
    work is their SYSIN), never for the command scan.
    """
    texts: list[str] = []
    parm = _parm_text(step)
    if parm:
        texts.append(parm)
    dd_names = ("SYSTSIN", "SYSIN") if include_sysin else ("SYSTSIN",)
    for dd_name in dd_names:
        data = _concatenated_inline_data(step, dd_name)
        if data:
            texts.append(control_card_text(data))
    return "\n".join(texts)


def _parm_text(step: Step) -> str:
    """The step's ``PARM`` as one string, whatever shape the parser left it in.

    ``PARM=(sub,parm)`` arrives as a list and ``PARM='text'`` as a plain
    string; both are joined to a single line so the command scanners above
    see the same text either way.
    """
    raw = step.parameters.get("PARM")
    if isinstance(raw, list):
        return " ".join(str(part) for part in raw)
    return str(raw) if raw else ""


def invoked_and_sql_notes(
    step: Step, combined: str, *, sql_call: bool = False
) -> tuple[list[InvokedProgram], list[str]]:
    """Recover invoked programs from *combined* and embedded SQL from *step*.

    Returns ``(invoked_programs, notes)`` where *notes* lists each invoked
    program (``VIA(NAME)``) followed by a single embedded-SQL summary line when
    SQL is present.

    The SQL comes from :func:`~lucille.jcl.sql_detector.detect_sql_in_step`, not
    from a scan of *combined*: SYSTSIN holds TSO commands, where ``DELETE`` /
    ``ALTER`` are dataset commands rather than SQL, and that function keeps
    only DB2 subcommands such as ``BIND`` there.  Sharing it means a profile
    note and ``detect_sql_in_step`` can never disagree (issue #66).
    *sql_call* is passed to :func:`extract_invoked_programs`.
    """
    invoked = extract_invoked_programs(combined, sql_call=sql_call)
    notes = [f"{prog.via}({prog.name})" for prog in invoked]
    categories = sorted({cat for _, cat, _ in detect_sql_in_step(step).sql_statements})
    if categories:
        notes.append(f"embedded SQL: {', '.join(categories)}")
    return invoked, notes


__all__ = [
    "InvokedProgram",
    "collect_control_text",
    "extract_invoked_programs",
    "invoked_and_sql_notes",
]
