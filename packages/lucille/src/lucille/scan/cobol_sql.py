"""Connections out of a COBOL program's EXEC SQL statements.

Follows the LandParty backend's COBOL adapter: every table a statement names
is a ``reads_table`` (0.85), except the target of an INSERT, UPDATE, DELETE,
MERGE or TRUNCATE, which is a ``writes_table``; ``EXEC SQL CALL proc`` is a
``uses_procedure`` (0.8). The backend declares, but its parser never reaches,
the DDL, cursor, dynamic-SQL, connection and database types; lucille can tell
those statements apart, so they are written too: ``creates_table`` /
``drops_table`` (CREATE, DECLARE GLOBAL TEMPORARY TABLE, ALTER / DROP),
``declares_cursor``, ``fetches_cursor``, ``prepares_statement``,
``executes_statement``, ``connects_to`` (CONNECT TO), ``executes_sql`` (a
statement nothing else describes: COMMIT, LOCK TABLE, SET ...), and per
schema qualifier ``reads_database`` / ``writes_database`` /
``modifies_database`` / ``creates_database``.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from lucille.cobol import api as cobol_api
from lucille.cobol import ast as cobol_ast
from lucille.core.location import SourceLocation
from lucille.scan.model import (
    CONNECTS_TO,
    CREATES_DATABASE,
    CREATES_TABLE,
    DECLARES_CURSOR,
    DROPS_TABLE,
    EXECUTES_SQL,
    EXECUTES_STATEMENT,
    EXTERNAL,
    FETCHES_CURSOR,
    INTERNAL,
    MODIFIES_DATABASE,
    PREPARES_STATEMENT,
    READS_DATABASE,
    READS_TABLE,
    SYSTEM,
    USES_PROCEDURE,
    WRITES_DATABASE,
    WRITES_TABLE,
    Connection,
)
from lucille.scan.systems import DB2_CATALOG_SCHEMAS

logger = logging.getLogger(__name__)

_NAME = r"[A-Z0-9_@#$\"]+(?:\s*\.\s*[A-Z0-9_@#$\"]+)*"
_CALL = re.compile(rf"^\s*CALL\s+({_NAME})", re.IGNORECASE)
_CREATE = re.compile(
    rf"^\s*(?:CREATE|DECLARE)\s+(?:GLOBAL\s+TEMPORARY\s+)?"
    rf"(TABLE|VIEW|INDEX|UNIQUE\s+INDEX|ALIAS|SYNONYM)\s+({_NAME})",
    re.IGNORECASE,
)
_ALTER = re.compile(rf"^\s*ALTER\s+(TABLE|INDEX)\s+({_NAME})", re.IGNORECASE)
_DROP = re.compile(
    rf"^\s*DROP\s+(TABLE|VIEW|INDEX|ALIAS|SYNONYM)\s+({_NAME})", re.IGNORECASE
)
_CONNECT = re.compile(r"^\s*CONNECT\s+TO\s+:?([A-Z0-9_@#$\-]+)", re.IGNORECASE)
_LITERALS = re.compile(r"'[^']*'")

#: The backend's statement classes (``SQL_OPERATION_MAPPING``).
_OPERATIONS = {
    "SELECT": "READ",
    "FETCH": "READ",
    "INSERT": "WRITE",
    "UPDATE": "WRITE",
    "DELETE": "WRITE",
    "MERGE": "WRITE",
    "TRUNCATE": "WRITE",
    "OPEN": "CURSOR",
    "CLOSE": "CURSOR",
    "DECLARE CURSOR": "CURSOR",
    "COMMIT": "CONTROL",
    "ROLLBACK": "CONTROL",
    "WHENEVER": "CONTROL",
    "LOCK": "CONTROL",
    "PREPARE": "DYNAMIC",
    "EXECUTE": "DYNAMIC",
    "INCLUDE": "INCLUDE",
    "CALL": "PROCEDURE",
    "CREATE": "DDL",
    "DROP": "DDL",
    "ALTER": "DDL",
}
_DATABASE_TYPES = {
    "INSERT": WRITES_DATABASE,
    "UPDATE": MODIFIES_DATABASE,
    "DELETE": MODIFIES_DATABASE,
    "MERGE": MODIFIES_DATABASE,
    "TRUNCATE": MODIFIES_DATABASE,
}
#: Statements that declare or include rather than run: no ``executes_sql``.
_DECLARATIVE = frozenset(
    {"INCLUDE", "WHENEVER", "BEGIN", "END", "DECLARE TABLE", "OPEN", "CLOSE"}
)


#: A table name as compared: unquoted, upper case, no blanks.
table_name = cobol_api.sql_table_name


@dataclass
class _Statement:
    fact: cobol_api.SqlFact
    source: str
    line: int | None
    source_kind: str = "program"

    @property
    def node(self) -> Any:
        return self.fact.node

    @property
    def text(self) -> str:
        return str(self.fact.text)

    @property
    def verb(self) -> str:
        return str(self.fact.verb)

    def detail(self) -> dict[str, Any]:
        statement_type = self.verb.replace(" ", "_")
        if self.verb == "SELECT" and self.fact.into:
            statement_type = "SELECT_SINGLE"
        return {
            "operation": _OPERATIONS.get(self.verb.split()[0], "UNKNOWN"),
            "statement_type": statement_type,
            "sql_text": " ".join(self.text.split())[:512],
            "host_variables": list(self.fact.host_variables),
        }

    def row(
        self,
        kind: str,
        target: str,
        target_kind: str,
        confidence: float = 0.85,
        resolution: str | None = None,
        **extra: Any,
    ) -> Connection:
        return Connection(
            self.source,
            self.source_kind,
            kind,
            target,
            target_kind,
            confidence,
            self.line,
            {**self.detail(), **extra},
            resolution=resolution,
        )


def _write_verb(fact: cobol_api.SqlFact, table: str) -> str:
    """The verb that writes *table*: the statement's own for its target, the
    nested one for ``FROM FINAL TABLE (INSERT INTO T ...)``."""
    if table == fact.target:
        return fact.verb.split()[0]
    return next((verb for verb, t in fact.data_changes if t == table), "")


def _table_rows(stmt: _Statement) -> list[Connection]:
    written = stmt.fact.written
    return [
        stmt.row(WRITES_TABLE, t, "table", write_verb=_write_verb(stmt.fact, t))
        if t in written
        else stmt.row(READS_TABLE, t, "table")
        for t in stmt.fact.tables
    ]


def _ddl_rows(stmt: _Statement) -> list[Connection]:
    for pattern, kind in ((_CREATE, CREATES_TABLE), (_ALTER, CREATES_TABLE)):
        match = pattern.match(stmt.text)
        if match:
            temporary = "TEMPORARY" in stmt.text.upper()[: match.start(1)]
            extra: dict[str, Any] = {"object_type": " ".join(match.group(1).split())}
            if temporary:
                extra["temporary"] = True
            return [stmt.row(kind, table_name(match.group(2)), "table", **extra)]
    match = _DROP.match(stmt.text)
    if match:
        target = table_name(match.group(2))
        return [stmt.row(DROPS_TABLE, target, "table", object_type=match.group(1))]
    return []


def _named_rows(stmt: _Statement) -> list[Connection]:
    """Cursor, prepared statement, procedure and connection rows."""
    node, verb = stmt.node, stmt.verb
    cursor, prepared = stmt.fact.cursor, stmt.fact.prepared
    if isinstance(node, cobol_ast.DeclareCursorStatement) and cursor:
        return [stmt.row(DECLARES_CURSOR, cursor, "cursor", resolution=INTERNAL)]
    if verb == "FETCH" and cursor:
        return [stmt.row(FETCHES_CURSOR, cursor, "cursor", resolution=INTERNAL)]
    if verb in ("PREPARE", "EXECUTE") and prepared:
        kind = PREPARES_STATEMENT if verb == "PREPARE" else EXECUTES_STATEMENT
        return [stmt.row(kind, prepared, "statement", resolution=INTERNAL)]
    blanked = _LITERALS.sub("''", stmt.text)
    if not re.match(r"^\s*CALL\s+:", blanked, re.IGNORECASE):
        match = _CALL.match(re.sub(r":[A-Z0-9_-]+", "", blanked, flags=re.I))
        if match:
            name = table_name(match.group(1))
            return [
                stmt.row(USES_PROCEDURE, name, "procedure", 0.8, procedure_name=name)
            ]
    match = _CONNECT.match(stmt.text)
    if match:
        target = match.group(1).upper()
        return [stmt.row(CONNECTS_TO, target, "database", resolution=EXTERNAL)]
    return []


def statement_rows(
    node: Any, source: str, line: int | None, *, source_kind: str = "program"
) -> list[Connection]:
    """Every row one EXEC SQL statement gives."""
    stmt = _Statement(cobol_api.sql_fact(node), source, line, source_kind)
    rows = _named_rows(stmt) or _ddl_rows(stmt)
    if stmt.verb not in ("DECLARE GLOBAL", "DECLARE TABLE") and not any(
        r.type in (CREATES_TABLE, DROPS_TABLE, USES_PROCEDURE) for r in rows
    ):
        rows.extend(_table_rows(stmt))
    if not rows and stmt.verb not in _DECLARATIVE:
        rows.append(
            stmt.row(EXECUTES_SQL, stmt.verb, "sql_statement", resolution=INTERNAL)
        )
    return rows


def database_rows(rows: Iterable[Connection]) -> list[Connection]:
    """One row per program unit, database type and schema qualifier, from the
    table rows (the backend names the schema of a qualified table its
    ``database``)."""
    seen: dict[tuple[str, str, str, str], Connection] = {}
    for row in rows:
        kind = _database_type(row)
        if kind is None or "." not in row.target_name:
            continue
        schema = row.target_name.rsplit(".", 1)[0]
        key = (row.source_name, row.source_kind, kind, schema)
        if key in seen:
            tables = seen[key].detail["tables"]
            if row.target_name not in tables:
                tables.append(row.target_name)
            continue
        catalog = schema in DB2_CATALOG_SCHEMAS
        seen[key] = Connection(
            row.source_name,
            row.source_kind,
            kind,
            schema,
            "database",
            0.85,
            row.line,
            {"tables": [row.target_name]} | ({"system_type": "DB2"} if catalog else {}),
            resolution=SYSTEM if catalog else EXTERNAL,
        )
    return list(seen.values())


def _database_type(row: Connection) -> str | None:
    if row.type == READS_TABLE:
        return READS_DATABASE
    if row.type == CREATES_TABLE:
        return CREATES_DATABASE
    if row.type == WRITES_TABLE:
        verb = str(
            row.detail.get("write_verb")
            or str(row.detail.get("statement_type", "")).split("_")[0]
        )
        return _DATABASE_TYPES.get(verb, WRITES_DATABASE)
    return None


def sql_connections(
    statements: Iterable[Any], unit_at: Callable[[Any], tuple[str, int | None]]
) -> list[Connection]:
    """The rows of every EXEC SQL node in *statements*; *unit_at* gives a
    node's program unit and source line."""
    rows: list[Connection] = []
    for node in statements:
        if isinstance(node, cobol_ast.ExecSQLStatement):
            source, line = unit_at(node)
            rows.extend(statement_rows(node, source, line))
    return rows + database_rows(rows)


def text_sql_connections(
    statements: Iterable[tuple[str, int | None]],
    source: str,
    *,
    source_kind: str = "program",
) -> list[Connection]:
    """The rows of EXEC SQL statements given as text (PL/I, assembler, REXX): each
    ``(sql text without EXEC SQL, line)`` is read by the COBOL SQL parser."""
    rows: list[Connection] = []
    for text, line in statements:
        try:
            node = cobol_ast.parse_exec_sql(
                text, SourceLocation(line=line or 0, column=1)
            )
        except Exception:  # an unreadable statement gives no row
            logger.debug(
                "cannot parse EXEC SQL in %s at line %s", source, line, exc_info=True
            )
            continue
        rows.extend(statement_rows(node, source, line, source_kind=source_kind))
    return rows + database_rows(rows)
