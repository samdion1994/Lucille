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

from .utils import split_source_lines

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
#: A correlation name after a table, never the keyword that follows it.
_ALIAS = (
    r"(?:\s+(?:AS\s+)?(?!(?:JOIN|INNER|LEFT|RIGHT|FULL|CROSS|OUTER|WHERE|ON"
    r"|SET|VALUES|SELECT|GROUP|ORDER|UNION|EXCEPT|INTERSECT|HAVING|FETCH|WITH"
    r"|FOR|OPTIMIZE|QUERYNO|USING|WHEN)\b)[A-Z0-9@#$_]+)?"
)
#: A table read after FROM / JOIN (then the rest of a FROM list, see
#: :func:`_read_names`), and MERGE's ``USING`` source.
_SQL_READS = re.compile(rf"\b(FROM|JOIN|USING)\s+{_NAME}", re.I)
_ALIAS_AT = re.compile(_ALIAS, re.I)
_LIST_ITEM = re.compile(rf"\s*,\s*{_NAME}{_ALIAS}", re.I)
#: A word whose parenthesis takes ``FROM`` without a table: ``EXTRACT(YEAR
#: FROM D)``, ``TRIM(BOTH ' ' FROM C)``, ``SUBSTRING(C FROM 2)``.
_FROM_FUNCTIONS = re.compile(r"\b(?:EXTRACT|TRIM|SUBSTRING|OVERLAY|POSITION)\s*$", re.I)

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
_REPORT_UTILITY = re.compile(r"^REPORT\s+(?:RECOVERY|TABLESPACESET)\b", re.I)
_REORG_UNLOAD_OPT = re.compile(
    r"^UNLOAD\s+(?:CONTINUE|PAUSE|ONLY|EXTERNAL|NONE)\b", re.I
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
    ``/* */`` and ``--`` comments and ``*`` comment lines dropped, blanks
    collapsed."""
    lines = [
        line[:72]
        for line in split_source_lines(text)
        if not line.lstrip().startswith("*")
    ]
    plain = _without_comments("\n".join(lines))
    return [" ".join(s.split()) for s in plain.split(";") if s.strip()]


def _without_comments(text: str) -> str:
    """*text* with each literal blanked to ``''`` and each ``/* */`` and
    ``--`` comment dropped, reading both in one pass: a ``'/*'`` literal
    starts no comment and a ``'`` in a comment starts no literal."""
    out: list[str] = []
    i, size = 0, len(text)
    while i < size:
        if text[i] == "'":
            end = i + 1
            while end < size:
                if text[end] == "'":
                    if text[end + 1 : end + 2] == "'":
                        end += 2
                        continue
                    break
                end += 1
            out.append("''")
            i = end + 1
        elif text[i] == '"':
            # a delimited name ("A/*", ""-escaped) is kept as written
            end = _quote_end(text, i)
            out.append(text[i : end + 1])
            i = end + 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            out.append(" ")
            i = size if end < 0 else end + 2
        elif text.startswith("--", i):
            end = text.find("\n", i)
            i = size if end < 0 else end
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _quote_end(text: str, start: int) -> int:
    """The index of the ``"`` closing the delimited name opened at *start*
    (``""`` inside it is one quote); the last index when it is not closed."""
    end = start + 1
    while end < len(text):
        if text[end] == '"':
            if text[end + 1 : end + 2] != '"':
                return end
            end += 1
        end += 1
    return len(text) - 1


def _blank_names(text: str) -> str:
    """*text* with each delimited name's inside blanked, at the same length."""
    out, i = [], 0
    while i < len(text):
        if text[i] == '"':
            end = _quote_end(text, i)
            out.append(text[i] if end == i else '"' + " " * (end - i - 1) + text[end])
            i = end + 1
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _in_function(statement: str, at: int) -> bool:
    """Whether position *at* is inside a parenthesis that opens a function
    taking ``FROM`` without a table (``EXTRACT(YEAR FROM D)``); a
    parenthesis inside a delimited name (``"EXTRACT("``) opens nothing."""
    statement = _blank_names(statement)
    depth = 0
    for i in range(at - 1, -1, -1):
        if statement[i] == ")":
            depth += 1
        elif statement[i] == "(":
            if depth == 0:
                return bool(_FROM_FUNCTIONS.search(statement[:i]))
            depth -= 1
    return False


def _read_names(statement: str) -> list[str]:
    """The tables *statement* reads: after FROM / JOIN, every table of a
    FROM list, and a MERGE's ``USING`` table; raw names, CTEs included."""
    names: list[str] = []
    merge = statement.lstrip().upper().startswith("MERGE")
    for match in _SQL_READS.finditer(statement):
        word = match.group(1).upper()
        if (word == "USING" and not merge) or (
            word == "FROM" and _in_function(statement, match.start())
        ):
            continue
        names.append(match.group(2))
        if word != "FROM":
            continue
        alias = _ALIAS_AT.match(statement, match.end())
        at = alias.end() if alias else match.end()
        while item := _LIST_ITEM.match(statement, at):
            names.append(item.group(1))
            at = item.end()
    return names


def _table_records(text: str) -> list[str]:
    """DSNTIAUL's input without ``PARMS('SQL')``: one table (and an optional
    WHERE) per record, no semicolons; the table is the record's first word."""
    found = []
    for line in split_source_lines(text):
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
                for raw in _read_names(statement):
                    name = _table_name(raw)
                    if name in ctes:
                        continue
                    uses.append(Db2TableUse(name, "read", "DSNTIAUL SELECT", dd))
                selects += 1
            else:
                uses.extend(_statement_uses(statement, program))
        return uses
    return [u for s in _sql_statements(sysin) for u in _statement_uses(s, program)]


#: A common table expression's name: ``WITH DMY AS (``, ``, T2 AS (``.
#: ``WITH C(ID) AS (`` names its columns.
_CTE = re.compile(r"(?:\bWITH|,)\s+([A-Z0-9_#@$]+)(?:\s*\([^()]*\))?\s+AS\s*\(", re.I)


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
    for raw in _read_names(statement):
        # a DELETE's own FROM names its target, already in seen; a subquery's
        # FROM is a read
        name = _table_name(raw)
        if name not in seen:
            seen.add(name)
            uses.append(Db2TableUse(name, "read", f"{program} SELECT"))
    return uses


def _utility_starts(text: str) -> list[re.Match[str]]:
    """Utility statement starts in *text*, ignoring option lines like
    ``REPORT NO`` or a ``REORG``'s ``UNLOAD CONTINUE``."""
    starts: list[re.Match[str]] = []
    for match in _UTILITY_START.finditer(text):
        verb = match.group(1).upper()
        line_end = text.find("\n", match.start())
        rest = text[match.start(1) : len(text) if line_end < 0 else line_end]
        if verb == "REPORT" and not _REPORT_UTILITY.match(rest):
            continue
        if (
            verb == "UNLOAD"
            and starts
            and starts[-1].group(1).upper() == "REORG"
            and _REORG_UNLOAD_OPT.match(rest)
        ):
            continue
        starts.append(match)
    return starts


def _utility_uses(step: Any) -> list[Db2TableUse]:
    text = _LITERAL.sub("''", _inline(step, "SYSIN"))
    text = "\n".join(
        line for line in split_source_lines(text) if not line.lstrip().startswith("--")
    )
    starts = _utility_starts(text)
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
