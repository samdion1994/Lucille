"""Per-statement I/O facts: the files, SQL tables and CICS files a statement
touches, read once from the AST.

The CRUD matrix (``crud_matrix``), ``lucille scan`` (``scan/cobol_sql``,
``scan/cobol_data``) and the agent's CICS file lookup all format these facts;
none of them reads OPEN modes, SQL targets or ``FILE(...)`` options from the
nodes on its own, so they cannot disagree about which statement touches what.
Each fact keeps its node, so a caller can still place it (line, program unit,
paragraph).

- :func:`file_io_facts`: OPEN (one fact per file and mode), CLOSE, READ,
  WRITE, REWRITE, DELETE, START, SORT/MERGE ``USING`` (read) and ``GIVING``
  (create), RELEASE, RETURN, and Report Writer INITIATE/GENERATE/TERMINATE.
  A WRITE/REWRITE/RELEASE names a record; its file is the FD owning it.
- :func:`sql_fact`: the verb, the tables (as compared: unquoted, upper case),
  the tables the statement writes, the nested data-change tables of
  ``FROM FINAL TABLE (INSERT ...)``, a MERGE's actions, cursor, prepared
  statement and host variables.
- :func:`cics_file_fact`: an EXEC CICS command naming a file through
  ``FILE(...)`` or the older ``DATASET(...)``, whether the name is a literal,
  and the access it makes.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from ..models.exec_statements import ExecCicsStatement
from ..models.sql_statements import ExecSQLStatement
from ..models.statements import (
    IOCloseStatement,
    IODeleteStatement,
    IOOpenStatement,
    IOReadStatement,
    IORewriteStatement,
    IOStartStatement,
    IOWriteStatement,
)
from ..models.statements.misc import (
    MergeStatement,
    ReleaseStatement,
    ReturnStatement,
    SortStatement,
)
from ._files import report_writer_files

__all__ = [
    "CICS_FILE_ACCESS",
    "CicsFileFact",
    "FileIOFact",
    "SqlFact",
    "cics_file_fact",
    "cics_file_facts",
    "file_io_facts",
    "sql_fact",
    "sql_facts",
    "sql_table_name",
]

# ----------------------------------------------------------------------
# Files
# ----------------------------------------------------------------------

#: The record verbs: (node type, verb, access).
_RECORD_VERBS: tuple[tuple[type[Any], str, str | None], ...] = (
    (IOReadStatement, "READ", "read"),
    (IOWriteStatement, "WRITE", "create"),
    (IORewriteStatement, "REWRITE", "update"),
    (IODeleteStatement, "DELETE", "delete"),
    (IOStartStatement, "START", None),
)


@dataclass(frozen=True)
class FileIOFact:
    """One file a statement touches.

    ``file`` is upper-cased, and empty when a record verb's record belongs to
    no FD the caller's record map knows. ``access`` is ``read`` / ``create``
    / ``update`` / ``delete``, or None for OPEN, CLOSE and START. ``mode`` is
    the OPEN mode (INPUT, OUTPUT, I-O, EXTEND); ``role`` is ``using`` or
    ``giving`` for a SORT/MERGE file.
    """

    node: Any
    verb: str
    file: str
    access: str | None = None
    mode: str | None = None
    record: str | None = None
    role: str | None = None

    @property
    def line(self) -> int | None:
        location = getattr(self.node, "location", None)
        return location.line if location else None


def _upper_name(value: object) -> str:
    return str(value or "").strip().strip("'\"").strip().upper()


def _open_mode(mode: object) -> str:
    return str(mode).upper().replace("_", "-")


def _open_facts(node: IOOpenStatement) -> Iterator[FileIOFact]:
    """One fact per file, under the mode group it was named in.

    ``file_modes`` is the per-file source (``OPEN INPUT A OUTPUT B``);
    ``open_mode`` is only the statement's first group, the fallback for a
    file the parser recorded no mode for.
    """
    modes = node.file_modes or {}
    names = list(node.file_names or ())
    names += [name for name in modes if name not in names]
    for name in names:
        mode = modes.get(name) or node.open_mode
        if mode:
            yield FileIOFact(node, "OPEN", _upper_name(name), mode=_open_mode(mode))


def _sort_facts(node: SortStatement | MergeStatement) -> Iterator[FileIOFact]:
    """``SORT ... USING a GIVING b`` reads every record of ``a`` and writes
    every record of ``b`` itself: no READ or WRITE of the program names them."""
    verb = "MERGE" if isinstance(node, MergeStatement) else "SORT"
    for name in node.using_files or ():
        yield FileIOFact(node, verb, _upper_name(name), "read", role="using")
    for name in node.giving_files or ():
        yield FileIOFact(node, verb, _upper_name(name), "create", role="giving")


def _statement_facts(
    node: Any, record_files: Mapping[str, str], report_files: dict[str, str]
) -> Iterator[FileIOFact]:
    if isinstance(node, IOOpenStatement):
        yield from _open_facts(node)
    elif isinstance(node, IOCloseStatement):
        for name in node.file_names or ():
            yield FileIOFact(node, "CLOSE", _upper_name(name))
    elif isinstance(node, (SortStatement, MergeStatement)):
        yield from _sort_facts(node)
    elif isinstance(node, ReleaseStatement):
        record = _upper_name(node.record_name)
        yield FileIOFact(
            node, "RELEASE", record_files.get(record, ""), "create", record=record
        )
    elif isinstance(node, ReturnStatement):
        yield FileIOFact(node, "RETURN", _upper_name(node.file_name), "read")
    else:
        for kind, verb, access in _RECORD_VERBS:
            if isinstance(node, kind):
                record = _upper_name(getattr(node, "record_name", None))
                file_name = _upper_name(node.file_name) or record_files.get(record, "")
                yield FileIOFact(node, verb, file_name, access, record=record or None)
                return
        # Report Writer: INITIATE / GENERATE / TERMINATE write the file whose
        # ``FD ... REPORT IS`` names the report (#499).
        for name in report_writer_files(node, report_files):
            yield FileIOFact(node, str(node.statement_type), name, "create")


def file_io_facts(
    statements: Iterable[Any],
    record_files: Mapping[str, str] | None = None,
    report_files: Mapping[str, str] | None = None,
) -> list[FileIOFact]:
    """The file facts of *statements*, in order.

    *record_files* maps an upper-cased FILE SECTION record to its FD (for a
    WRITE, REWRITE or RELEASE that names only its record); *report_files*
    maps a Report Writer report or report group to its file.
    """
    records = record_files or {}
    reports = dict(report_files or {})
    return [
        fact for node in statements for fact in _statement_facts(node, records, reports)
    ]


# ----------------------------------------------------------------------
# SQL
# ----------------------------------------------------------------------

_NAME = r"[A-Z0-9_@#$\"]+(?:\s*\.\s*[A-Z0-9_@#$\"]+)*"
_DML_TARGET = re.compile(
    rf"^\s*(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|DELETE|MERGE\s+INTO|"
    rf"TRUNCATE(?:\s+TABLE)?)\s+({_NAME})",
    re.IGNORECASE,
)
_LITERALS = re.compile(r"'[^']*'")
_WORD = re.compile(r"[A-Z][A-Z-]*", re.IGNORECASE)
#: ``WHEN [NOT] MATCHED [AND ...] THEN INSERT|UPDATE|DELETE`` in a MERGE.
_MERGE_ACTION_RE = re.compile(r"\bTHEN\s+(INSERT|UPDATE|DELETE)\b")
#: The verbs that write their target table.
_WRITE_VERBS = frozenset({"INSERT", "UPDATE", "DELETE", "MERGE", "TRUNCATE"})


def sql_table_name(name: str) -> str:
    """A table name as compared: unquoted, upper case, no blanks."""
    return re.sub(r"\s+", "", name).replace('"', "").upper()


def _sql_text(node: Any) -> str:
    text = str(getattr(node, "sql_text", "") or "")
    return re.sub(r"^\s*EXEC\s+SQL\s+", "", text, flags=re.IGNORECASE)


def _verb(node: Any, text: str) -> str:
    """The statement verb: the parser's class, else the first word."""
    kind = str(getattr(node, "sql_type", "") or "UNKNOWN").upper().replace("_", " ")
    if re.match(r"\s*EXECUTE\s+IMMEDIATE\b", text, re.IGNORECASE):
        return "EXECUTE IMMEDIATE"
    if kind not in ("UNKNOWN", "DECLARE TABLE"):
        return kind
    words: list[str] = _WORD.findall(_LITERALS.sub("", text)[:200])
    if not words:
        return kind
    first = str(words[0]).upper()
    if first == "DECLARE" and kind == "DECLARE TABLE":
        return "DECLARE GLOBAL" if "GLOBAL" in text.upper()[:40] else kind
    return first


@dataclass(frozen=True)
class SqlFact:
    """What one EXEC SQL statement touches.

    ``verb`` is the parser's statement class with blanks for underscores
    (``DECLARE CURSOR``), else the first word (``COMMIT``); ``EXECUTE
    IMMEDIATE`` and ``DECLARE GLOBAL`` (temporary table) are told apart.
    ``tables`` are as compared (:func:`sql_table_name`), in the parser's order
    with a written target first; ``target`` is the one table the statement's
    own verb writes (INSERT/UPDATE/DELETE/MERGE/TRUNCATE), ``written`` that
    target plus every nested data-change table, and every other table is
    read. ``data_changes`` are the
    nested ``(verb, table)`` of ``FROM FINAL TABLE (INSERT INTO T ...)``;
    ``merge_actions`` the INSERT/UPDATE/DELETE a MERGE's WHEN clauses take.
    """

    node: Any
    text: str
    verb: str
    tables: tuple[str, ...]
    written: frozenset[str]
    target: str | None
    data_changes: tuple[tuple[str, str], ...]
    merge_actions: frozenset[str]
    cursor: str | None
    prepared: str | None
    host_variables: tuple[str, ...]
    into: bool

    @property
    def line(self) -> int | None:
        location = getattr(self.node, "location", None)
        return location.line if location else None


def _tables(node: Any) -> list[str]:
    out: list[str] = []
    for name in getattr(node, "tables", None) or ():
        if isinstance(name, str) and name.strip():
            clean = sql_table_name(name)
            if clean not in out:
                out.append(clean)
    return out


def _write_target(text: str, tables: list[str]) -> str | None:
    """The table a write statement's own verb writes.

    The parser's first table: it puts the target ahead of the tables
    subqueries read (``UPDATE T ... (SELECT ... FROM S.T)``), and it reads
    names the text pattern below cuts short (``"MY TABLE"``, ``A-TAB``).
    Only when the parser found no table is the name the text gives
    (``INSERT INTO T``) used, and added to *tables*, and only when it is
    whole: the parser leaves out a delimited name with a blank or hyphen
    (``"ORDER LINES"``, ``"CUST-HIST"``), and the pattern would pin the
    write on its first part (``ORDER``, ``CUST``) instead.
    """
    blanked = _LITERALS.sub("''", text)
    match = _DML_TARGET.match(blanked)
    if match and match.group(1).count('"') % 2:
        # The target is such a left-out name: the parser's tables are only
        # the ones the statement reads (#365).
        return None
    if tables:
        return tables[0]
    if not match or blanked[match.end() :].startswith("-"):
        return None
    named = sql_table_name(match.group(1))
    tables.append(named)
    return named


def sql_fact(node: Any) -> SqlFact:
    """The facts of one EXEC SQL statement node."""
    text = _sql_text(node)
    verb = _verb(node, text)
    tables = _tables(node)
    target = _write_target(text, tables) if verb in _WRITE_VERBS else None
    written: set[str] = {target} if target else set()
    data_changes = tuple(
        (str(change_verb).upper(), sql_table_name(str(name)))
        for change_verb, name in getattr(node, "data_change_tables", None) or ()
    )
    for _change_verb, name in data_changes:
        written.add(name)
        if name not in tables:
            tables.append(name)
    merge_actions: frozenset[str] = frozenset()
    if verb == "MERGE" or any(v == "MERGE" for v, _ in data_changes):
        merge_actions = frozenset(_MERGE_ACTION_RE.findall(text.upper()))
    cursor = str(getattr(node, "cursor_name", "") or "").upper() or None
    prepared = str(getattr(node, "prepared_statement_name", "") or "").upper()
    return SqlFact(
        node=node,
        text=text,
        verb=verb,
        tables=tuple(tables),
        written=frozenset(written),
        target=target,
        data_changes=data_changes,
        merge_actions=merge_actions,
        cursor=cursor,
        prepared=prepared or None,
        host_variables=tuple(
            str(h).lstrip(":") for h in getattr(node, "host_variables", None) or ()
        ),
        into=bool(getattr(node, "into_variables", None)),
    )


def sql_facts(statements: Iterable[Any]) -> list[SqlFact]:
    """The facts of every EXEC SQL node in *statements*, in order."""
    return [sql_fact(node) for node in statements if isinstance(node, ExecSQLStatement)]


# ----------------------------------------------------------------------
# CICS file control
# ----------------------------------------------------------------------

#: EXEC CICS file-control commands and the access each one makes. A browse
#: (STARTBR/READNEXT/READPREV) reads; RESETBR/ENDBR/UNLOCK touch no record.
CICS_FILE_ACCESS: Mapping[str, str] = {
    "READ": "read",
    "READNEXT": "read",
    "READPREV": "read",
    "STARTBR": "read",
    "WRITE": "create",
    "REWRITE": "update",
    "DELETE": "delete",
}
_CICS_FILE_OPTIONS = ("FILE", "DATASET")


@dataclass(frozen=True)
class CicsFileFact:
    """An EXEC CICS command that names a file.

    ``option`` is ``FILE`` or ``DATASET``; ``value`` is what it holds (empty
    for ``FILE()``). ``literal`` tells a file name from a data item holding
    one; ``file`` is the literal name, unquoted and upper-cased (empty for a
    data item). ``access`` is ``read`` / ``create`` / ``update`` /
    ``delete``, or None for a command that touches no record (RESETBR,
    ENDBR, UNLOCK).
    """

    node: Any
    command: str
    option: str
    value: str
    literal: bool
    access: str | None

    @property
    def file(self) -> str:
        return _upper_name(self.value) if self.literal else ""

    @property
    def line(self) -> int | None:
        location = getattr(self.node, "location", None)
        return location.line if location else None


def cics_file_fact(node: Any) -> CicsFileFact | None:
    """The file an EXEC CICS command names, or None when it names none
    (``WRITE OPERATOR``, ``LINK``, any non-CICS node).

    The option is the first of FILE / DATASET holding a value, else the
    first present.
    """
    if not isinstance(node, ExecCicsStatement):
        return None
    options = node.options if isinstance(node.options, dict) else {}
    present = [o for o in _CICS_FILE_OPTIONS if o in options]
    if not present:
        return None
    option = next((o for o in present if options.get(o)), present[0])
    command = str(node.cics_command or "").upper()
    return CicsFileFact(
        node=node,
        command=command,
        option=option,
        value=str(options.get(option) or ""),
        literal=option in (node.literal_options or ()),
        access=CICS_FILE_ACCESS.get(command),
    )


def cics_file_facts(statements: Iterable[Any]) -> list[CicsFileFact]:
    """The CICS file facts of *statements*, in order."""
    facts = (cics_file_fact(node) for node in statements)
    return [fact for fact in facts if fact is not None]
