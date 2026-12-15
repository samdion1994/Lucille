"""The DB2 tables a batch step's own control statements move data into or
out of, without an application program: the DB2 utilities' ``LOAD`` (a
dataset into a table) and ``UNLOAD`` (a table into a dataset) under
``DSNUTILB``, and the SQL that ``DSNTEP2`` / ``DSNTEP4`` / ``DSNTIAD`` run
and that ``DSNTIAUL`` unloads, called directly or by TSO ``RUN PROGRAM``.

Only in-stream control statements are read (a SYSIN member is not at hand
here). Data definition (``CREATE`` / ``DROP`` / ``ALTER``) moves no data and
is left out.
"""

from __future__ import annotations

import re
from typing import Any, NamedTuple

#: The DB2 sample programs that run the SQL statements in their SYSIN.
SQL_PROGRAMS = frozenset({"DSNTEP2", "DSNTEP4", "DSNTIAD", "DSNTIAUL"})

_NAME = r'((?:"[^"]+"|[A-Z0-9@#$_]+)(?:\s*\.\s*(?:"[^"]+"|[A-Z0-9@#$_]+)){0,2})'

#: SQL that changes a table: its verb as ``write_verb``.
_SQL_CHANGES = (
    (re.compile(rf"^\s*INSERT\s+INTO\s+{_NAME}", re.I), "INSERT"),
    (re.compile(rf"^\s*UPDATE\s+{_NAME}", re.I), "UPDATE"),
    (re.compile(rf"^\s*DELETE\s+FROM\s+{_NAME}", re.I), "DELETE"),
    (re.compile(rf"^\s*MERGE\s+INTO\s+{_NAME}", re.I), "MERGE"),
    (re.compile(rf"^\s*TRUNCATE\s+(?:TABLE\s+)?{_NAME}", re.I), "DELETE"),
)
_SQL_DDL = re.compile(r"^\s*(?:CREATE|DROP|ALTER|GRANT|REVOKE|COMMENT|LABEL)\b", re.I)
_SQL_READS = re.compile(rf"\b(?:FROM|JOIN)\s+{_NAME}", re.I)
#: A ``/* ... */`` comment (DSNTEP2 / DSNTEP4 / DSNTIAD read them).
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)

#: ``RUN PROGRAM(DSNTEP2)`` in a TSO step's commands.
_RUN_PROGRAM = re.compile(r"\bRUN\s+PROG(?:RAM)?\s*\(\s*([A-Z0-9@#$]+)\s*\)", re.I)
_PARMS_SQL = re.compile(r"\bPARMS?\s*\([^)]*\bSQL\b", re.I)

#: A DB2 utility control statement starts with one of these words (after
#: an optional label).
_UTILITY_START = re.compile(
    r"^\s*(?:[A-Z@#$][\w@#$]*\s+)?"
    r"(LOAD|UNLOAD|REORG|COPY|COPYTOCOPY|RUNSTATS|CHECK|REBUILD|RECOVER|QUIESCE"
    r"|MODIFY|LISTDEF|TEMPLATE|EXEC|REPAIR|OPTIONS|MERGECOPY|REPORT|DIAGNOSE"
    r"|STOSPACE|ALTER)\b",
    re.I | re.M,
)
_INTO_TABLE = re.compile(rf"\bINTO\s+TABLE\s+{_NAME}", re.I)
_FROM_TABLE = re.compile(rf"\bFROM\s+TABLE\s+{_NAME}", re.I)
_INDDN = re.compile(r"\bINDDN\s*\(?\s*([A-Z@#$][A-Z0-9@#$]{0,7})", re.I)
_UNLDDN = re.compile(r"\bUNLDDN\s*\(?\s*([A-Z@#$][A-Z0-9@#$]{0,7})", re.I)
_LITERAL = re.compile(r"'(?:[^']|'')*'")


class Db2TableUse(NamedTuple):
    """One table a step's control statements read or write."""

    table: str
    #: ``read`` or ``write``.
    access: str
    #: What does it: ``DSNUTILB LOAD``, ``DSNUTILB UNLOAD``, ``DSNTEP2
    #: INSERT``, ``DSNTIAUL SELECT``.
    verb: str
    #: The DD on the other side of the move when the statement names it:
    #: a LOAD's ``INDDN``, an UNLOAD's ``UNLDDN``, a DSNTIAUL SELECT's
    #: ``SYSRECnn``; ``""`` otherwise.
    dd: str = ""


def _table_name(raw: str) -> str:
    return "".join(part.strip().strip('"') for part in re.split(r"(\.)", raw)).upper()


def _inline(step: Any, ddname: str) -> str:
    from .program_profiles.base import _concatenated_inline_data

    return _concatenated_inline_data(step, ddname) or ""


def _parm(step: Any) -> str:
    """*step*'s PARM as one text (``PARM='DSN SYSTEM(...) RUN ...'``)."""
    from .program_profiles._launched import parm_text

    parameters = getattr(step, "parameters", None) or {}
    return parm_text(parameters.get("PARM"))


def _sql_program(step: Any) -> str:
    """The DB2 SQL program *step* runs, directly or by TSO RUN PROGRAM."""
    from .sql_detector import TSO_BATCH_PROGRAMS

    program = (getattr(step, "program", None) or "").strip().upper()
    if program in SQL_PROGRAMS:
        return program
    if program not in TSO_BATCH_PROGRAMS:
        return ""
    for text in (_inline(step, "SYSTSIN"), _parm(step)):
        for match in _RUN_PROGRAM.finditer(str(text)):
            if match.group(1).upper() in SQL_PROGRAMS:
                return match.group(1).upper()
    return ""


def _sql_statements(text: str) -> list[str]:
    """The ``;``-ended statements of SQL control text, literals blanked,
    ``--`` comments and ``*`` comment lines dropped, blanks collapsed."""
    lines = []
    text = _BLOCK_COMMENT.sub(" ", text)  # /* licence headers */
    for line in text.splitlines():
        if line.lstrip().startswith("*"):
            continue
        line = _LITERAL.sub("''", line[:72])
        cut = line.find("--")
        lines.append(line[:cut] if cut >= 0 else line)
    return [" ".join(s.split()) for s in " ".join(lines).split(";") if s.strip()]


def _table_records(text: str) -> list[str]:
    """DSNTIAUL's input without ``PARMS('SQL')``: one table (and an optional
    WHERE) per record, no semicolons; the table is the record's first word."""
    found = []
    for line in text.splitlines():
        line = line[:72].strip()
        if line and not line.startswith(("*", "--")):
            found.append(line.split()[0].rstrip(";"))
    return found


def _sql_uses(step: Any, program: str) -> list[Db2TableUse]:
    sysin = _inline(step, "SYSIN")
    if program == "DSNTIAUL":
        control = _inline(step, "SYSTSIN") + " " + _parm(step)
        uses: list[Db2TableUse] = []
        if not _PARMS_SQL.search(control):
            # the input mode decides the split: a record per table here
            for n, table in enumerate(_table_records(sysin)):
                dd = f"SYSREC{n:02d}"
                uses.append(Db2TableUse(_table_name(table), "read", "DSNTIAUL", dd))
            return uses
        selects = 0
        for statement in _sql_statements(sysin):
            if statement.upper().startswith(("SELECT", "WITH")):
                dd = f"SYSREC{selects:02d}"
                ctes = _ctes(statement)
                for match in _SQL_READS.finditer(statement):
                    name = _table_name(match.group(1))
                    if name in ctes:
                        continue
                    uses.append(Db2TableUse(name, "read", "DSNTIAUL SELECT", dd))
                selects += 1
            else:
                uses.extend(_statement_uses(statement, program))
        return uses
    return [u for s in _sql_statements(sysin) for u in _statement_uses(s, program)]


#: A common table expression's name: ``WITH DMY AS (``, ``, T2 AS (``.
_CTE = re.compile(r"(?:\bWITH|,)\s+([A-Z0-9_#@$]+)\s+AS\s*\(", re.I)


def _ctes(statement: str) -> set[str]:
    """The names *statement*'s WITH clause defines: no tables."""
    return {_table_name(name) for name in _CTE.findall(statement)}


def _statement_uses(statement: str, program: str) -> list[Db2TableUse]:
    if _SQL_DDL.match(statement):
        return []
    uses: list[Db2TableUse] = []
    changed = ""
    for regex, verb in _SQL_CHANGES:
        match = regex.match(statement)
        if match:
            changed = _table_name(match.group(1))
            uses.append(Db2TableUse(changed, "write", f"{program} {verb}"))
            break
    seen = {changed, *_ctes(statement)}
    for match in _SQL_READS.finditer(statement):
        name = _table_name(match.group(1))
        if name not in seen and not (
            changed and statement.upper().startswith("DELETE")
        ):
            seen.add(name)
            uses.append(Db2TableUse(name, "read", f"{program} SELECT"))
    return uses


def _utility_uses(step: Any) -> list[Db2TableUse]:
    text = _LITERAL.sub("''", _inline(step, "SYSIN"))
    text = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("--")
    )
    starts = list(_UTILITY_START.finditer(text))
    uses: list[Db2TableUse] = []
    for i, start in enumerate(starts):
        verb = start.group(1).upper()
        end = starts[i + 1].start() if i + 1 < len(starts) else len(text)
        body = text[start.end() : end]
        if verb == "LOAD":
            dd = _INDDN.search(body)
            for match in _INTO_TABLE.finditer(body):
                name = _table_name(match.group(1))
                uses.append(
                    Db2TableUse(
                        name,
                        "write",
                        "DSNUTILB LOAD",
                        dd.group(1).upper() if dd else "SYSREC",
                    )
                )
        elif verb == "UNLOAD":
            dd = _UNLDDN.search(body)
            for match in _FROM_TABLE.finditer(body):
                name = _table_name(match.group(1))
                uses.append(
                    Db2TableUse(
                        name,
                        "read",
                        "DSNUTILB UNLOAD",
                        dd.group(1).upper() if dd else "SYSREC",
                    )
                )
    return uses


def db2_step_tables(step: Any) -> list[Db2TableUse]:
    """The tables *step*'s in-stream control statements load, unload, read
    or change: ``DSNUTILB`` ``LOAD ... INTO TABLE`` (a write fed by its
    ``INDDN``) and ``UNLOAD ... FROM TABLE`` (a read into its ``UNLDDN``),
    the SQL of ``DSNTEP2`` / ``DSNTEP4`` / ``DSNTIAD``, and ``DSNTIAUL``'s
    unloads (each SELECT into the next ``SYSRECnn``). Empty for any other
    step."""
    program = (getattr(step, "program", None) or "").strip().upper()
    if program == "DSNUTILB":
        uses = _utility_uses(step)
    else:
        runs = _sql_program(step)
        uses = _sql_uses(step, runs) if runs else []
    # the DB2 catalog (SYSIBM.SYSDUMMY1 in INSERT ... SELECT) is no
    # table of the application
    return [use for use in uses if not use.table.startswith("SYSIBM.")]
