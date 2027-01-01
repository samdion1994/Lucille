"""What each COBOL program's analysis found, kept in the scan database.

A question about the whole checkout ("what changes if this field changes",
"who copies this member") used to parse every program again. The scan now
stores each program's result, so the question reads rows:

``file_results``
    The per-file results of ``lucille.cobol``'s analyzers, exactly as they
    return them (JSON), each with the stamps of the files it was computed
    from. The commands that read every program (``reach --all-paths``,
    ``field-impact``, ``widen-check``, ``codebase-graph``,
    ``copybook-impact``, ``unused``) look a file up here before they parse
    it, so their answers are the ones a parse would give.
``data_items``
    Every data item of every program: its record, level, byte offset,
    length, usage and PICTURE.
``field_flows``
    Every flow of a value from one field (or file, call argument, SQL
    column...) to another: the statement, its line and paragraph.

The last two are the same results as plain rows with indexes by name, for
queries and pictures. ``fill`` runs the commands themselves over the
checkout, so the rows are stored under the very settings a later question
uses; ``carry`` copies them from the previous database when a scan
replaces it, for the files that have not changed.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path
from typing import IO, Any

from lucille.cobol.api import RESULTS_TABLE, SCAN_FILL_ENV
from lucille.core import interrupt, tracing
from lucille.core.db import (
    DB_ERRORS,
    DatabaseError,
    DbConnection,
    has_table,
    is_postgres,
    is_postgres_url,
    quote_ident,
    redact_db_url,
    split_db_password,
    sync_identity,
    table_columns,
)
from lucille.core.isolated import ITEM_TIMEOUT_ENV
from lucille.core.lines import split_source_lines
from lucille.core.selfexec import module_command
from lucille.scan import db as scan_db
from lucille.scan import relations, timing
from lucille.scan.timing import timed

log = logging.getLogger(__name__)

#: The field name the fill asks about: no program declares it, so the
#: command reads every program and reports nothing.
FILL_FIELD = "LUCILLE-SCAN-FILL"

#: Seconds one fill command may take before the scan carries on without it.
FILL_TIMEOUT = 3600.0

SCHEMA = (
    RESULTS_TABLE
    + """;
CREATE INDEX ix_file_results_path ON file_results(path, namespace);
CREATE TABLE data_items (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id),
    program TEXT NOT NULL,
    qualified_name TEXT NOT NULL,
    name TEXT NOT NULL,
    level INTEGER,
    is_group INTEGER NOT NULL,
    record TEXT NOT NULL DEFAULT '',
    "offset" INTEGER,
    length INTEGER,
    usage TEXT NOT NULL DEFAULT '',
    picture TEXT NOT NULL DEFAULT ''
);
CREATE TABLE field_flows (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id),
    program TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source TEXT NOT NULL,
    source_field TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    target TEXT NOT NULL,
    target_field TEXT NOT NULL,
    kind TEXT NOT NULL,
    statement TEXT NOT NULL DEFAULT '',
    line INTEGER,
    paragraph TEXT NOT NULL DEFAULT '',
    guarded INTEGER NOT NULL DEFAULT 0,
    exact INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE scope_files (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    key TEXT NOT NULL,
    stamps TEXT NOT NULL,
    usable INTEGER NOT NULL,
    is_copybook INTEGER NOT NULL,
    units TEXT NOT NULL,
    unresolved TEXT NOT NULL,
    rows BLOB,
    display TEXT NOT NULL DEFAULT '',
    failed TEXT,
    caveats TEXT NOT NULL DEFAULT '[]',
    has_statements INTEGER NOT NULL DEFAULT 0,
    uses TEXT,
    core BLOB,
    heavy BLOB
);
CREATE TABLE program_dd_uses (
    file INTEGER NOT NULL REFERENCES scope_files(id),
    unit INTEGER NOT NULL,
    program TEXT NOT NULL,
    ddname TEXT NOT NULL,
    mode TEXT NOT NULL,
    file_name TEXT NOT NULL,
    opened_in TEXT NOT NULL,
    line INTEGER
);
CREATE INDEX ix_program_dd_uses_file ON program_dd_uses(file);
CREATE INDEX ix_program_dd_uses_ddname ON program_dd_uses(ddname);
CREATE INDEX ix_program_dd_uses_program ON program_dd_uses(program);
CREATE TABLE statements (
    id INTEGER PRIMARY KEY,
    file INTEGER NOT NULL REFERENCES scope_files(id),
    seq INTEGER NOT NULL,
    program TEXT NOT NULL,
    source_file TEXT NOT NULL,
    line INTEGER NOT NULL,
    verb TEXT NOT NULL,
    verb_words TEXT NOT NULL,
    paragraph TEXT,
    section TEXT,
    text TEXT NOT NULL,
    operands TEXT NOT NULL
);
CREATE TABLE statement_operands (
    statement INTEGER NOT NULL REFERENCES statements(id),
    name TEXT NOT NULL,
    leaf TEXT NOT NULL,
    roles TEXT NOT NULL
);
CREATE INDEX ix_statements_file ON statements(file);
CREATE INDEX ix_statements_verb ON statements(verb_words);
CREATE INDEX ix_statement_operands_name ON statement_operands(name);
CREATE INDEX ix_statement_operands_leaf ON statement_operands(leaf);
CREATE INDEX ix_statement_operands_statement ON statement_operands(statement);
CREATE TABLE scope_names (
    file INTEGER NOT NULL REFERENCES scope_files(id),
    name TEXT NOT NULL
);
CREATE TABLE field_declarations (
    id INTEGER PRIMARY KEY,
    file INTEGER NOT NULL REFERENCES scope_files(id),
    unit INTEGER NOT NULL,
    program TEXT NOT NULL,
    seq INTEGER NOT NULL,
    name TEXT NOT NULL,
    declared_in TEXT NOT NULL DEFAULT '',
    parent TEXT NOT NULL DEFAULT ''
);
CREATE TABLE field_references (
    id INTEGER PRIMARY KEY,
    file INTEGER NOT NULL REFERENCES scope_files(id),
    program TEXT NOT NULL,
    field TEXT NOT NULL,
    referenced_in TEXT NOT NULL,
    line INTEGER NOT NULL
);
CREATE INDEX ix_scope_names_name ON scope_names(name);
CREATE INDEX ix_scope_names_file ON scope_names(file);
CREATE INDEX ix_field_declarations_file ON field_declarations(file);
CREATE INDEX ix_field_declarations_name ON field_declarations(name);
CREATE INDEX ix_field_references_field ON field_references(field);
CREATE INDEX ix_field_references_file ON field_references(file);
CREATE INDEX ix_data_items_name ON data_items(name);
CREATE INDEX ix_data_items_file ON data_items(file_id);
CREATE INDEX ix_field_flows_source ON field_flows(source_field);
CREATE INDEX ix_field_flows_target ON field_flows(target_field);
CREATE INDEX ix_field_flows_file ON field_flows(file_id);
"""
)


def _statements(script: str) -> list[str]:
    return [part.strip() for part in script.split(";") if part.strip()]


#: The results tables' indexes a fresh database builds only once the rows
#: carried over from the previous one are in (an index built over the rows
#: in one go is several times faster than one kept up row by row). The
#: index of ``file_results`` is not among them: the carry-over looks rows up
#: through it.
DEFERRED_INDEXES = tuple(
    part
    for part in _statements(SCHEMA)
    if part.upper().startswith("CREATE INDEX") and "ix_file_results_path" not in part
)

#: :data:`SCHEMA` without :data:`DEFERRED_INDEXES`.
SCHEMA_FIRST = ";\n".join(
    part for part in _statements(SCHEMA) if part not in DEFERRED_INDEXES
)


def create_deferred_indexes(con: DbConnection) -> None:
    """Build :data:`DEFERRED_INDEXES` (a database written with
    :data:`SCHEMA_FIRST`, once its carried rows are in). On PostgreSQL the
    scan's one transaction stays open: the caller commits."""
    for statement in DEFERRED_INDEXES:
        con.execute(statement)
    if not is_postgres(con):
        con.commit()


#: The indexes :func:`write_tables` drops while it inserts, and builds again.
_TABLE_INDEXES = tuple(
    part
    for part in DEFERRED_INDEXES
    if " ON data_items(" in part or " ON field_flows(" in part
)


def _index_name(statement: str) -> str:
    return statement.split()[2]


_ITEM_COLUMNS = (
    'program, qualified_name, name, level, is_group, record, "offset", length, usage,'
    " picture"
)
_FLOW_COLUMNS = (
    "program, source_kind, source, source_field, target_kind, target,"
    " target_field, kind, statement, line, paragraph, guarded, exact"
)


def _qual_prev(
    con: DbConnection, prev_schema: str, table: str, table_prefix: str = ""
) -> str:
    full = f"{table_prefix}{table}"
    if is_postgres(con):
        if prev_schema == "pg_temp":
            return quote_ident(full)
        return f"{quote_ident(prev_schema)}.{quote_ident(full)}"
    return f"{prev_schema}.{full}"


def _has_prev_table(
    con: DbConnection, prev_schema: str, table: str, table_prefix: str = ""
) -> bool:
    full = f"{table_prefix}{table}"
    if is_postgres(con) and prev_schema == "pg_temp":
        row = con.execute(
            "SELECT 1 FROM pg_tables WHERE schemaname LIKE 'pg_temp%'"
            " AND tablename = ?",
            (full,),
        ).fetchone()
        return row is not None
    return has_table(con, full, schema=prev_schema)


def _prev_columns(
    con: DbConnection, prev_schema: str, table: str, table_prefix: str = ""
) -> set[str]:
    full = f"{table_prefix}{table}"
    if is_postgres(con) and prev_schema == "pg_temp":
        rows = con.execute(
            "SELECT a.attname FROM pg_attribute a"
            " JOIN pg_class c ON c.oid = a.attrelid"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname LIKE 'pg_temp%' AND c.relname = ?"
            " AND a.attnum > 0 AND NOT a.attisdropped",
            (full,),
        ).fetchall()
        return {str(row[0]) for row in rows}
    return set(table_columns(con, full, schema=prev_schema))


def _stale_paths(
    con: DbConnection, prev_schema: str = "previous", table_prefix: str = ""
) -> set[str]:
    """Absolute paths of files whose content or context changed since *previous*."""
    has_scans = (
        has_table(con, "scans") if is_postgres(con) else has_table(con, "scans", "main")
    )
    if not (_has_prev_table(con, prev_schema, "files", table_prefix) and has_scans):
        return set()
    root_row = con.execute(
        "SELECT repo_root FROM scans ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if root_row is None or not root_row[0]:
        return set()
    root = Path(root_row[0])
    prev_files = _qual_prev(con, prev_schema, "files", table_prefix)
    changed = con.execute(
        f"SELECT old.path FROM {prev_files} AS old"  # noqa: S608
        " LEFT JOIN files AS new ON new.path = old.path"
        " WHERE new.id IS NULL"
        " OR new.sha256 != old.sha256 OR new.context != old.context"
    ).fetchall()
    return {str(root / rel) for (rel,) in changed}


def _carry_file_results(
    con: DbConnection, prev_schema: str = "previous", table_prefix: str = ""
) -> None:
    if not _has_prev_table(con, prev_schema, "file_results", table_prefix):
        return
    prev_fr = _qual_prev(con, prev_schema, "file_results", table_prefix)
    # The two newest per file and analysis: results stored by an
    # older lucille or under settings no longer used do not pile up.
    if is_postgres(con):
        cols = _prev_columns(con, prev_schema, "file_results", table_prefix)
        order_col = "seq" if "seq" in cols else "ctid"
        con.execute(
            "INSERT INTO file_results (digest, namespace, path, stamps, facts)"
            " SELECT digest, namespace, path, stamps, facts FROM ("
            f"SELECT digest, namespace, path, stamps, facts, {order_col} AS age,"  # noqa: S608
            f" row_number() OVER (PARTITION BY namespace, path ORDER BY {order_col} DESC)"
            f" AS newest FROM {prev_fr}"
            ") AS sub WHERE newest <= 2 ORDER BY age"
            " ON CONFLICT (digest) DO NOTHING"
        )
    else:
        con.execute(
            "INSERT OR IGNORE INTO file_results"
            " SELECT digest, namespace, path, stamps, facts FROM ("
            "SELECT *, rowid AS age, row_number() OVER (PARTITION BY namespace,"
            f" path ORDER BY rowid DESC) AS newest FROM {prev_fr}"  # noqa: S608
            ") WHERE newest <= 2 ORDER BY age"
        )
    stale = _stale_paths(con, prev_schema, table_prefix)
    if stale:
        con.executemany(
            "DELETE FROM file_results WHERE path = ?", [(p,) for p in sorted(stale)]
        )


def _picked(
    con: DbConnection,
    table: str,
    columns: str,
    prev_schema: str = "previous",
    table_prefix: str = "",
) -> str:
    """*columns* of previous *table*, as a select list: a column an
    older database does not have (``picture`` before schema 9) is ``''``,
    the default it gets now."""
    have = _prev_columns(con, prev_schema, table, table_prefix)
    parts: list[str] = []
    for raw in columns.split(","):
        col = raw.strip()
        bare = col.strip('"')
        parts.append(f"t.{col}" if bare in have else "''")
    return ", ".join(parts)


def _carry_data_and_flows(
    con: DbConnection, prev_schema: str = "previous", table_prefix: str = ""
) -> None:
    prev_files = _qual_prev(con, prev_schema, "files", table_prefix)
    for table, columns in (
        ("data_items", _ITEM_COLUMNS),
        ("field_flows", _FLOW_COLUMNS),
    ):
        if not _has_prev_table(con, prev_schema, table, table_prefix):
            continue
        prev_tbl = _qual_prev(con, prev_schema, table, table_prefix)
        picked = _picked(con, table, columns, prev_schema, table_prefix)
        con.execute(
            f"INSERT INTO {table} (file_id, {columns})"  # noqa: S608
            f" SELECT new.id, {picked}"
            f" FROM {prev_tbl} AS t"
            f" JOIN {prev_files} AS old ON old.id = t.file_id"
            " JOIN files AS new ON new.path = old.path"
            " AND new.sha256 = old.sha256 AND new.context = old.context"
        )


def carry(con: DbConnection, previous: Path) -> None:
    """Copy the stored results of the SQLite database at *previous* into the
    new one *con* is writing: ``file_results`` rows for unchanged files (each
    proves itself current by its stamps when read), and the ``data_items``
    and ``field_flows`` rows of the files whose content and inputs (``sha256``
    and ``context``) are the same in both."""
    if not previous.is_file():
        return
    try:
        con.commit()
        con.execute("ATTACH DATABASE ? AS previous", (str(previous),))
    except DB_ERRORS:
        log.debug("results of %s not carried over", previous, exc_info=True)
        return
    try:
        _carry_file_results(con)
        _carry_data_and_flows(con)
        con.commit()
    except DB_ERRORS:
        con.rollback()
        log.debug("results of %s not carried over", previous, exc_info=True)
    try:
        _carry_scope(con)
        con.commit()
    except DB_ERRORS:
        con.rollback()
        log.debug("scope rows of %s not carried over", previous, exc_info=True)
    con.execute("DETACH DATABASE previous")


def carry_postgres(con: DbConnection, prev_schema: str, table_prefix: str = "") -> None:
    """Copy stored results and scope tables from *prev_schema* into the current
    PostgreSQL schema inside savepoints so errors never abort the outer
    transaction."""
    con.execute("SAVEPOINT carry_results")
    try:
        _carry_file_results(con, prev_schema, table_prefix)
        _carry_data_and_flows(con, prev_schema, table_prefix)
        con.execute("RELEASE SAVEPOINT carry_results")
    except DB_ERRORS:
        con.execute("ROLLBACK TO SAVEPOINT carry_results")
        con.execute("RELEASE SAVEPOINT carry_results")
        log.debug("results of schema %s not carried over", prev_schema, exc_info=True)
    con.execute("SAVEPOINT carry_scope")
    try:
        _carry_scope(con, prev_schema, table_prefix)
        con.execute("RELEASE SAVEPOINT carry_scope")
    except DB_ERRORS:
        con.execute("ROLLBACK TO SAVEPOINT carry_scope")
        con.execute("RELEASE SAVEPOINT carry_scope")
        log.debug(
            "scope rows of schema %s not carried over", prev_schema, exc_info=True
        )


#: The tables ``lucille.workspace`` keeps ``change-scope``'s facts in
#: (``lucille.workspace.agent.scope_store`` reads and writes them;
#: ``scope_files.path`` is the absolute path of the program file, the other
#: tables name it by ``scope_files.id``).
_SCOPE_TABLES = {
    "scope_files": "id, path, key, stamps, usable, is_copybook, units, unresolved,"
    " rows, display, failed, caveats, has_statements, uses, core, heavy",
    "program_dd_uses": "file, unit, program, ddname, mode, file_name, opened_in, line",
    "scope_names": "file, name",
    "field_declarations": "file, unit, program, seq, name, declared_in, parent",
    "field_references": "file, program, field, referenced_in, line",
    "statements": "id, file, seq, program, source_file, line, verb, verb_words,"
    " paragraph, section, text, operands",
    "statement_operands": "statement, name, leaf, roles",
}


def _carry_scope(
    con: DbConnection, prev_schema: str = "previous", table_prefix: str = ""
) -> None:
    """Copy the scope tables' rows of the files the new database still has
    (a row proves itself current by its stamps when read)."""
    root = con.execute(
        "SELECT repo_root FROM scans ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if root is None or not root[0]:
        return
    con.execute("DROP TABLE IF EXISTS kept_paths")
    con.execute("CREATE TEMP TABLE kept_paths (path TEXT PRIMARY KEY)")
    con.executemany(
        "INSERT OR IGNORE INTO kept_paths VALUES (?)",
        [
            (str(Path(root[0]) / rel),)
            for (rel,) in con.execute("SELECT path FROM files")
        ],
    )
    for table, columns in _SCOPE_TABLES.items():
        if not _has_prev_table(con, prev_schema, table, table_prefix):
            continue
        prev_tbl = _qual_prev(con, prev_schema, table, table_prefix)
        kept = {
            "scope_files": "path IN (SELECT path FROM kept_paths)",
            "statement_operands": "statement IN (SELECT id FROM statements)",
        }.get(table, "file IN (SELECT id FROM scope_files)")
        con.execute(
            f"INSERT INTO {table} ({columns}) SELECT {columns}"  # noqa: S608
            f" FROM {prev_tbl} WHERE {kept}"
        )
    con.execute("DROP TABLE IF EXISTS kept_paths")
    sync_identity(con, "scope_files")
    sync_identity(con, "statements")


def merge_sidecar(con: DbConnection, sidecar: Path) -> None:
    """Copy the fill analyses' results from the *sidecar* database into
    the new one *con* is writing: the sidecar held the analyses while
    the store's flows and metrics wrote here (see
    ``lucille.scan.store._write_sqlite``). ``file_results`` dedupes on
    ``digest``, so a carried row and the sidecar's recomputation of the
    same result collapse. The scope tables are replaced per file: the
    sidecar's rows for a file are the fresh ones, the main database's
    carried rows for it are not."""
    con.execute("ATTACH DATABASE ? AS sidecar", (str(sidecar),))
    try:
        con.execute(
            "INSERT OR IGNORE INTO file_results"
            " (digest, namespace, path, stamps, facts)"
            " SELECT digest, namespace, path, stamps, facts"
            " FROM sidecar.file_results"
        )
        # The paths the sidecar has scope rows for, and the main
        # database's ids for them: scope_files ids are per-database
        # sequences, so rows are matched by path, not by id. The
        # statement ids are captured before any replacement, as the
        # operands name statements, not files.
        con.execute("DROP TABLE IF EXISTS sidecar_scope_paths")
        con.execute(
            "CREATE TEMP TABLE sidecar_scope_paths AS SELECT path FROM sidecar.scope_files"
        )
        con.execute("DROP TABLE IF EXISTS sidecar_scope_ids")
        con.execute(
            "CREATE TEMP TABLE sidecar_scope_ids AS"
            " SELECT id FROM scope_files WHERE path IN (SELECT path FROM sidecar_scope_paths)"
        )
        con.execute("DROP TABLE IF EXISTS sidecar_statement_ids")
        con.execute(
            "CREATE TEMP TABLE sidecar_statement_ids AS"
            " SELECT id FROM statements WHERE file IN (SELECT id FROM sidecar_scope_ids)"
        )
        for table, columns in _SCOPE_TABLES.items():
            if table == "scope_files":
                con.execute(
                    "DELETE FROM scope_files"
                    " WHERE path IN (SELECT path FROM sidecar_scope_paths)"
                )
                con.execute(
                    f"INSERT INTO scope_files ({columns})"  # noqa: S608
                    f" SELECT {columns} FROM sidecar.scope_files"
                )
            elif table == "statements":
                con.execute(
                    "DELETE FROM statements"
                    " WHERE id IN (SELECT id FROM sidecar_statement_ids)"
                )
                con.execute(
                    f"INSERT INTO statements ({columns})"  # noqa: S608
                    f" SELECT {columns} FROM sidecar.statements"
                )
            elif table == "statement_operands":
                con.execute(
                    "DELETE FROM statement_operands"
                    " WHERE statement IN (SELECT id FROM sidecar_statement_ids)"
                )
                con.execute(
                    f"INSERT INTO statement_operands ({columns})"  # noqa: S608
                    f" SELECT {columns} FROM sidecar.statement_operands"
                )
            else:
                con.execute(
                    f"DELETE FROM {table} WHERE file IN"  # noqa: S608
                    " (SELECT id FROM sidecar_scope_ids)"
                )
                con.execute(
                    f"INSERT INTO {table} ({columns})"  # noqa: S608
                    f" SELECT {columns} FROM sidecar.{table}"
                )
        con.execute("DROP TABLE sidecar_scope_paths")
        con.execute("DROP TABLE sidecar_scope_ids")
        con.execute("DROP TABLE sidecar_statement_ids")
        sync_identity(con, "scope_files")
        sync_identity(con, "statements")
        con.commit()
    finally:
        con.execute("DETACH DATABASE sidecar")


def _field(name: Any) -> str:
    """The last name of a qualified one (``REC.GROUP.FIELD`` -> ``FIELD``)."""
    return str(name or "").rsplit(".", 1)[-1]


def _item_rows(file_id: int, report: dict[str, Any]) -> list[tuple[Any, ...]]:
    program = str(report.get("program_id") or "")
    return [
        (
            file_id,
            program,
            str(item.get("qualified_name") or ""),
            str(item.get("name") or ""),
            item.get("level"),
            1 if item.get("is_group") else 0,
            str(item.get("record") or ""),
            item.get("offset"),
            item.get("length"),
            str(item.get("usage") or ""),
            str(item.get("picture") or ""),
        )
        for item in report.get("items") or []
        if isinstance(item, dict)
    ]


def _origin_line(edge: dict[str, Any], rel: str | None = None) -> Any:
    """The line of *edge*'s statement in the program file *rel* (its
    ``origin``), not in the source with the copybooks expanded; that one
    without an origin. A statement a copybook holds has no line in the
    program file (its origin line counts in the copybook): None, since the
    row is stored under the program."""
    origin = edge.get("origin")
    if isinstance(origin, dict) and isinstance(origin.get("line"), int):
        if rel and not _same_file(origin.get("file"), rel):
            return None
        return origin["line"]
    return edge.get("line")


def _same_file(origin_file: Any, rel: str) -> bool:
    """Whether the origin file names the program file *rel* (absent: yes)."""
    if not origin_file:
        return True
    path = str(origin_file).replace("\\", "/")
    rel = rel.replace("\\", "/")
    if path == rel or path.endswith("/" + rel):
        return True
    # a bare member name (no folder) names the program by its file name
    return "/" not in path and path == rel.rsplit("/", 1)[-1]


def _flow_rows(
    file_id: int, report: dict[str, Any], rel: str | None = None
) -> list[tuple[Any, ...]]:
    program = str(report.get("program_id") or "")
    rows = []
    for edge in [*(report.get("edges") or []), *(report.get("in_place") or [])]:
        source, target = edge.get("source"), edge.get("target")
        if not isinstance(source, dict) or not isinstance(target, dict):
            continue
        rows.append(
            (
                file_id,
                program,
                str(source.get("kind") or ""),
                str(source.get("name") or ""),
                _field(source.get("name")),
                str(target.get("kind") or ""),
                str(target.get("name") or ""),
                _field(target.get("name")),
                str(edge.get("kind") or ""),
                str(edge.get("statement") or ""),
                _origin_line(edge, rel),
                str(edge.get("paragraph") or ""),
                1 if edge.get("guarded") else 0,
                1 if edge.get("exact") else 0,
            )
        )
    return rows


def _lineage_reports(facts: Any) -> list[dict[str, Any]]:
    """The ``lineage`` report of each unit of one stored file scan."""
    if not isinstance(facts, dict) or facts.get("error"):
        return []
    reports = []
    for unit in facts.get("units") or []:
        report = (unit.get("reports") or {}).get("lineage")
        if isinstance(report, dict):
            reports.append(report)
    return reports


def _stored(facts: bytes) -> Any:
    """One ``file_results.facts`` value."""
    try:
        return json.loads(zlib.decompress(facts).decode("utf-8"))
    except (ValueError, zlib.error):
        return None


def _stamps_current(raw: str, root: Path, seen: dict[str, bool] | None = None) -> bool:
    """Whether every ``(mtime_ns, size)`` stamp in *raw* still holds on disk
    (or the file's content does, when only its mtime moved). *seen* memoizes
    the verdict per path across the files of one pass: every stored result
    carries the same copybook folders, so a pass over a thousand programs
    would otherwise stamp each folder a thousand times."""
    try:
        stamps = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(stamps, dict):
        return False
    from lucille.cobol.api import facts_stamp_holds

    for name, held in stamps.items():
        target = Path(name)
        if not target.is_absolute():
            target = root / target
        key = str(target)
        if seen is not None:
            ok = seen.get(key)
            if ok is None:
                ok = facts_stamp_holds(key, held)
                seen[key] = ok
        else:
            ok = facts_stamp_holds(key, held)
        if not ok:
            return False
    return True


def _results_order_col(con: DbConnection) -> str:
    if is_postgres(con):
        return "seq" if "seq" in table_columns(con, "file_results") else "ctid"
    return "rowid"


def write_tables(
    db: Path | str,
    root: Path,
    run_id: str | None = None,
    *,
    derive_relations: bool = False,
) -> dict[str, Any]:
    """Fill ``data_items`` and ``field_flows`` for the COBOL programs that
    have a current stored result and no rows yet; the rows each table then
    holds. New field flows corroborate dataflow edges, so the relations
    are derived in the same transaction (``data_relations``,
    ``relations_error``): a reader never sees the flows without them. With
    *derive_relations*, the relations are derived even when no new field
    flows were added, as when a scan that stores its results wrote the
    database without them and this is their one derivation. With
    *run_id*, a database whose last scan is another run's (a later scan
    replaced the file) is left alone: ``{"superseded": True}``."""
    con = scan_db.connect(db, timeout=30.0)
    try:
        if not is_postgres(con):
            # The tables are rebuilt from the stored results if lost.
            con.execute("PRAGMA synchronous = NORMAL")
            con.execute("BEGIN IMMEDIATE")
        if run_id is not None and not relations.scanned_by(con, run_id):
            con.rollback()
            return {"superseded": True}
        done = {
            row[0] for row in con.execute("SELECT DISTINCT file_id FROM data_items")
        }
        done |= {
            row[0] for row in con.execute("SELECT DISTINCT file_id FROM field_flows")
        }
        programs = con.execute(
            "SELECT id, path FROM files WHERE language = 'cobol'"
        ).fetchall()
        todo = [(file_id, rel) for file_id, rel in programs if file_id not in done]
        with timed(log, "  results: inserting table rows"):
            added = _insert_table_rows_indexed(con, todo, root)
        counts: dict[str, Any] = {
            table: con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: S608
            for table in ("data_items", "field_flows")
        }
        if added or derive_relations:
            with timed(log, "  results: deriving relations"):
                rel_count, rel_error = relations.write_relations(con)
            counts["data_relations"] = rel_count
            counts["relations_error"] = rel_error
        con.commit()
    finally:
        con.close()
    return counts


#: Above this many programs to add, :func:`write_tables` rebuilds the two
#: tables' indexes instead of keeping them up.
_BULK_FILES = 50


def _insert_table_rows_indexed(
    con: DbConnection, todo: list[tuple[int, str]], root: Path
) -> int:
    """:func:`_insert_table_rows`; many rows go in at once, so the indexes
    are built again after them rather than kept up row by row."""
    if len(todo) > _BULK_FILES:
        for statement in _TABLE_INDEXES:
            con.execute(f"DROP INDEX IF EXISTS {_index_name(statement)}")
    try:
        added = _insert_table_rows(con, todo, root)
    except BaseException:
        # PostgreSQL's failed transaction takes no more statements, and its
        # rollback restores the dropped indexes anyway
        if not is_postgres(con):
            _build_table_indexes(con)
        raise
    _build_table_indexes(con)
    return added


def _build_table_indexes(con: DbConnection) -> None:
    # also when an earlier write was stopped before it built them
    for statement in _TABLE_INDEXES:
        con.execute(statement.replace("INDEX", "INDEX IF NOT EXISTS", 1))


def _insert_table_rows(
    con: DbConnection, todo: list[tuple[int, str]], root: Path
) -> int:
    """The ``data_items`` and ``field_flows`` rows of each (file id, path)
    of *todo* that has a current stored result; the field flows added."""
    order_col = _results_order_col(con)
    item_rows: list[tuple[Any, ...]] = []
    flow_rows: list[tuple[Any, ...]] = []
    seen: dict[str, bool] = {}
    for file_id, rel in todo:
        rows = con.execute(
            "SELECT stamps, facts FROM file_results WHERE path = ? AND namespace = 'scan'"
            f" ORDER BY {order_col} DESC LIMIT 1",  # noqa: S608
            (str(root / rel),),
        ).fetchall()
        if not rows or not _stamps_current(rows[0][0], root, seen):
            continue
        for report in _lineage_reports(_stored(rows[0][1])):
            item_rows.extend(_item_rows(file_id, report))
            flow_rows.extend(_flow_rows(file_id, report, rel))
    if item_rows:
        con.executemany(
            f"INSERT INTO data_items (file_id, {_ITEM_COLUMNS})"  # noqa: S608
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            item_rows,
        )
    if flow_rows:
        con.executemany(
            f"INSERT INTO field_flows (file_id, {_FLOW_COLUMNS})"  # noqa: S608
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            flow_rows,
        )
    return len(flow_rows)


def _copybook_args(db: Path | str, root: Path) -> list[str]:
    """``--copybook-path DIR`` for each folder of the checkout's copybooks:
    the scan resolves COPY against them itself, so the stored fields include
    what the copybooks declare (with no flag the commands expand no copybook
    at all). When the project config names its own folders they come first,
    in their order, and the checkout's other copybook folders follow: a
    folder added after ``lu init`` wrote the list used to be left out, and
    its copybooks' fields with it."""
    from lucille.core.discovery import path_excluded, scan_exclusions

    excluded = scan_exclusions(root)
    configured = _configured_folders(root)
    if configured is None:
        return []
    configured = [
        folder for folder in configured if not path_excluded(root / folder, excluded)
    ]
    try:
        con = scan_db.connect(db, timeout=30.0)
        try:
            rows = con.execute(
                "SELECT path FROM files WHERE kind = 'copybook' AND language = 'cobol'"
            ).fetchall()
        finally:
            con.close()
    except DB_ERRORS:
        log.debug("copybook folders not read", exc_info=True)
        return []
    folders = sorted({Path(rel).parent.as_posix() for (rel,) in rows})
    if configured:
        seen = {_same_dir(root, entry) for entry in configured}
        extra = [f for f in folders if _same_dir(root, f) not in seen]
        if not extra:
            return []
        folders = [*configured, *extra]
    # --copybook-path=DIR: a folder named -cpy is not read as an option
    args = [f"--copybook-path={folder}" for folder in folders]
    if sum(len(arg) + 1 for arg in args) <= _COPYBOOK_ARGV_LIMIT:
        return args
    config = _write_copybook_config(root, folders)
    if config is None:
        return args
    return [f"--config={config}"]


#: Longest total length of the ``--copybook-path=DIR`` words a child command
#: gets: Windows limits a whole command line to 32767 characters, and the
#: rest of the command and its quoting need room too.
_COPYBOOK_ARGV_LIMIT = 8192


def _write_copybook_config(root: Path, folders: list[str]) -> Path | None:
    """A temporary ``lucille.toml`` with *folders* as its ``copybook_path``,
    written when the folders do not fit on a command line; ``None`` when it
    cannot be written."""
    from dataclasses import replace

    from lucille.cobol.api import ConfigError, config_to_toml, load_project_config

    try:
        config = load_project_config(root)
        text = config_to_toml(
            replace(
                config,
                copybook_path=tuple(_same_dir(root, folder) for folder in folders),
            )
        )
    except ConfigError:
        log.debug("copybook config not prepared", exc_info=True)
        return None
    try:
        fd, name = tempfile.mkstemp(prefix="lucille-scan-copybooks-", suffix=".toml")
    except OSError:
        log.debug("copybook config not created", exc_info=True)
        return None
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode("utf-8"))
    except OSError:
        Path(name).unlink(missing_ok=True)
        log.debug("copybook config not written", exc_info=True)
        return None
    return Path(name)


def _remove_copybook_config(args: list[str]) -> None:
    """Remove the temporary config :func:`_copybook_args` wrote for a fill."""
    for arg in args:
        if not arg.startswith("--config="):
            continue
        path = Path(arg[len("--config=") :])
        if not path.name.startswith("lucille-scan-copybooks-"):
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError:
            log.debug("copybook config %s not removed", path, exc_info=True)


def _configured_folders(root: Path) -> list[str] | None:
    """The project config's ``copybook_path`` (``[]`` when it names none);
    ``None`` when the config cannot be read."""
    from lucille.cobol.api import ConfigError, load_project_config

    try:
        return list(load_project_config(root).copybook_path)
    except ConfigError:
        log.debug("cobol config not read", exc_info=True)
        return None


def _same_dir(root: Path, entry: str) -> str:
    """*entry* (relative to *root*, or absolute) as a comparable path."""
    path = Path(entry)
    try:
        return str((path if path.is_absolute() else root / path).resolve())
    except OSError:
        return str(path)


def _commands(
    db: Path | str,
    copybooks: list[str] | None = None,
    workers: int | None = None,
) -> tuple[list[list[str]], list[list[str]]]:
    """The commands whose per-file results the scan stores, run as a user
    would run them from the checkout (so config and paths are the same):
    those started at once, and those started when the last of the first
    ones has ended. ``change-scope`` is that last one: it keeps each
    program's call-graph part as it goes, so ``copybook-impact`` after it
    parses only the programs whose part it could not keep. The first two
    start together, so each gets half the scan's workers: both at the
    full count oversubscribes the cores."""
    cobol = [*module_command("lucille"), "cobol", "analyze"]
    # a PostgreSQL password never goes on a command line, which other
    # local users can read: the commands get it as PGPASSWORD (fill)
    cache_target = (
        split_db_password(str(db))[0]
        if is_postgres_url(db)
        else str(Path(db).resolve())
    )
    cache = ["--cache-dir", cache_target, *(copybooks or [])]
    total = max(1, workers or (os.cpu_count() or 1))
    pair = max(1, total // 2)
    return (
        [
            [
                *cobol,
                "reach",
                "--all-paths",
                FILL_FIELD,
                ".",
                "--store-only",
                *cache,
                "--workers",
                str(pair),
            ],
            [
                *cobol,
                "change-scope",
                FILL_FIELD,
                "--root",
                ".",
                *cache,
                "--workers",
                str(pair),
            ],
        ],
        [
            [
                *cobol,
                "copybook-impact",
                FILL_FIELD,
                ".",
                *cache,
                "--workers",
                str(total),
            ]
        ],
    )


#: Seconds between the "still running" lines of a fill command.
_HEARTBEAT = 15.0


def _tail(handle: IO[bytes], size: int = 2000) -> str:
    """The last line a fill command wrote to its stderr file so far."""
    try:
        end = handle.seek(0, os.SEEK_END)
        handle.seek(max(0, end - size))
        text = handle.read().decode("utf-8", errors="replace")
        handle.seek(end)
    except (OSError, ValueError):
        return ""
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-1].strip() if lines else ""


#: ``lucille.workspace.agent.facts``'s end-of-compute line, as replayed
#: from a fill command's stderr.
_FACTS_COMPUTED = re.compile(r"computed facts of (\d+) file\(s\) in ([\d.]+)s")


def _facts_summary(logged: list[str]) -> tuple[int, float] | None:
    """(files, seconds) of the last facts computation in *logged*, or None
    when the command computed no facts (all read from the cache)."""
    summary = None
    for line in logged:
        match = _FACTS_COMPUTED.search(line)
        if match:
            summary = (int(match.group(1)), float(match.group(2)))
    return summary


_ERR_FILE_PREFIX = "lucille-fill-stderr-"


def _open_err_file() -> IO[bytes]:
    """Temporary file for a fill command's stderr: unlinked ``TemporaryFile``
    where ``os.pread`` reads it without touching its offset, else a named
    temporary file (Windows) so :func:`_last_logged` can open an independent
    read handle with its own file position."""
    if hasattr(os, "pread"):
        return tempfile.TemporaryFile()
    return tempfile.NamedTemporaryFile(
        prefix=_ERR_FILE_PREFIX, suffix=".log", delete=False
    )


def _close_err_file(handle: IO[bytes]) -> None:
    """Close *handle* and remove its file when :func:`_open_err_file` created
    a named temporary file."""
    name = getattr(handle, "name", None)
    try:
        handle.close()
    finally:
        if isinstance(name, (str, os.PathLike)):
            path = Path(name)
            if path.name.startswith(_ERR_FILE_PREFIX):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    log.debug("fill stderr file %s not removed", path, exc_info=True)


def _read_stderr(handle: IO[bytes]) -> str:
    try:
        handle.seek(0)
        return handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    finally:
        _close_err_file(handle)


#: How much of the end of a running command's stderr the heartbeat reads
#: for its last log line.
_TAIL_BYTES = 4096


def _last_logged(handle: IO[bytes]) -> str:
    """The last log line (``lucille.core.tracing``) a running command has
    written to *handle*, its stderr, without changing the file position it
    writes at; ``""`` when there is none yet."""
    try:
        fd = handle.fileno()
        size = os.fstat(fd).st_size
        start = max(0, size - _TAIL_BYTES)
        if hasattr(os, "pread"):
            tail = os.pread(fd, size - start, start)
        else:
            # Windows: open an independent handle by path so reading the tail
            # has its own file position and never moves or races with the
            # child's inherited stderr offset.
            name = getattr(handle, "name", None)
            if not isinstance(name, (str, os.PathLike)):
                return ""
            with open(name, "rb") as again:  # noqa: PTH123
                again.seek(start)
                tail = again.read(size - start)
    except (OSError, AttributeError, TypeError, ValueError):
        return ""
    logged, _ = tracing.split(tail.decode("utf-8", errors="replace"))
    return logged[-1] if logged else ""


def _child_log_env(env: dict[str, str]) -> None:
    """Under ``lu scan -v``, ask each command to log where it is on its
    stderr (:mod:`lucille.core.tracing`), at the scan's level, at most down
    to TRACE; the heartbeat shows its last line, ``-vv`` copies them all."""
    if not log.isEnabledFor(logging.INFO):
        return
    level = max(tracing.TRACE, log.getEffectiveLevel())
    env[tracing.ENV] = logging.getLevelName(level)


def _words(command: list[str]) -> list[str]:
    """The ``cobol analyze <subcommand>`` words of a fill command, after
    however many words start Lucille (``python -P -m lucille``, or the
    standalone binary's own three)."""
    start = len(module_command("lucille"))
    return command[start : start + 3]


def _running(command: list[str], process: subprocess.Popen[bytes]) -> str:
    """How the heartbeat names a running command."""
    return f"results: {_label(command)} (pid {getattr(process, 'pid', '?')})"


def _label(command: list[str]) -> str:
    return " ".join(_words(command))


def _is_expected_fill_exit(command: list[str], rc: int, stderr_text: str) -> bool:
    """Whether *rc* is an expected exit status for a fill probe command."""
    if rc == 0:
        return True
    words = _words(command)
    sub = words[2] if len(words) > 2 else ""
    if sub == "reach" and rc == 2 and FILL_FIELD in stderr_text:
        return True
    if sub == "copybook-impact" and rc == 2:
        return _only_files_failed(stderr_text)
    return sub == "change-scope" and rc == 1 and not stderr_text.strip()


#: How ``copybook-impact`` ends when some programs failed to parse
#: (``lucille.cobol.cli.commands.codebase._exit_on_graph_errors``).
_FILES_FAILED = re.compile(
    r"warning: \d+ file\(s\) failed \(see the JSON output's errors\); "
    r"the graph is incomplete"
)


def _only_files_failed(stderr_text: str) -> bool:
    """Whether ``copybook-impact`` exited 2 only because some programs did
    not parse: each failed program keeps no call-graph part, as ``reach``
    (which exits 0 for the same programs) keeps no report for it, and the
    rest are stored. Counting it as a failed fill marked every such scan
    incomplete, so each later ``lu`` command scanned the checkout again,
    and a first scan for a reader deleted the database it had just
    written. Any other error line (a missing file, a traceback) is still a
    failure."""
    lines = [line for line in split_source_lines(stderr_text) if line.strip()]
    if not lines or not _FILES_FAILED.fullmatch(lines[-1].strip()):
        return False
    return not any(line.startswith(("error:", "Traceback")) for line in lines[:-1])


class _Fill:
    """The fill's commands as they run from *root*; :attr:`error` is why the
    last one that failed to run did (None when all ran)."""

    def __init__(self, root: Path, env: dict[str, str] | None = None) -> None:
        self.root = root
        self.env = env
        self.error: str | None = None
        self.deadline = time.monotonic() + FILL_TIMEOUT
        #: when each command started, by its process object (``lu scan -v``)
        self.started: dict[int, float] = {}
        #: every command started and not yet waited for
        self.running: list[tuple[list[str], subprocess.Popen[bytes], IO[bytes]]] = []

    def start(
        self, commands: list[list[str]]
    ) -> list[tuple[list[str], subprocess.Popen[bytes], IO[bytes]]]:
        """Start *commands*; each is added to :attr:`running` as soon as it
        runs (so a stop part way through still finds it) and returned."""
        running: list[tuple[list[str], subprocess.Popen[bytes], IO[bytes]]] = []
        for command in commands:
            err_file = _open_err_file()
            try:
                with interrupt.deferred():  # started means tracked
                    process = self._start(command, err_file)
            except OSError as exc:
                _close_err_file(err_file)
                self.error = f"{_label(command)}: {exc}"
                continue
            running.append((command, process, err_file))
        return running

    def _start(
        self, command: list[str], err_file: IO[bytes]
    ) -> subprocess.Popen[bytes]:
        label = _label(command)
        log.debug("results: started %s", label)
        timing.flush()
        process = subprocess.Popen(  # noqa: S603 -- our own interpreter and module
            command,
            cwd=self.root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=err_file,
            env=self.env,
            # its own group, so a stop that has to kill reaches the
            # command's parser workers too (_kill_group)
            start_new_session=sys.platform != "win32",
        )
        self.running.append((command, process, err_file))
        self.started[id(process)] = time.monotonic()
        timing.begin(_running(command, process), lambda: _last_logged(err_file))
        return process

    def _wait_logging(
        self,
        command: list[str],
        process: subprocess.Popen[bytes],
        err_file: IO[bytes],
    ) -> int:
        """Wait for *process* until the deadline, saying every
        :data:`_HEARTBEAT` seconds (``lu scan -v``) that it still runs, how
        long, and the last line it wrote to stderr."""
        label = " ".join(command[4:7])
        began = self.started.get(id(process), time.monotonic())
        while True:
            left = self.deadline - time.monotonic()
            try:
                return process.wait(timeout=max(0.0, min(_HEARTBEAT, left)))
            except subprocess.TimeoutExpired:
                if left <= _HEARTBEAT:
                    raise
            log.info(
                "  results: %s: still running after %.0fs (pid %s, %.0fs left): %s",
                label,
                time.monotonic() - began,
                getattr(process, "pid", "?"),
                self.deadline - time.monotonic(),
                _tail(err_file) or "no output yet",
            )

    def wait(
        self,
        command: list[str],
        process: subprocess.Popen[bytes],
        err_file: IO[bytes],
    ) -> None:
        try:
            rc = self._wait_logging(command, process, err_file)
        except subprocess.TimeoutExpired:
            log.warning(
                "  results: %s: killed after %.0fs; what it printed last: %s",
                " ".join(command[4:7]),
                FILL_TIMEOUT,
                _tail(err_file) or "(nothing)",
            )
            process.kill()
            process.wait()
            err_file.close()
            _kill_group(process)
            try:
                process.wait(timeout=_STOP_GRACE)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            timing.end(_running(command, process))
            last = _last_logged(err_file)
            _close_err_file(err_file)
            self.error = f"{_label(command)}: still running after {FILL_TIMEOUT:.0f} s"
            if last:
                self.error += f" (its last log line: {last})"
            return
        timing.end(_running(command, process))
        logged, stderr_text = tracing.split(_read_stderr(err_file))
        label = _label(command)
        for line in logged:
            log.debug("  results: %s | %s", label, line)
        facts = _facts_summary(logged)
        if facts is not None:
            files, seconds = facts
            log.info(
                "  results: %s: facts computed for %d file(s) in %.1fs",
                label,
                files,
                seconds,
            )
        # the commands run side by side and are waited for in turn: a time
        # is when it was seen done, at most that long. A non-zero exit the
        # probe expects (no program declares the fill field) is not a
        # failure, so say so: the line alone reads like one.
        expected = rc != 0 and _is_expected_fill_exit(command, rc, stderr_text)
        log.info(
            "  results: %s: done within %.2fs (exit %s%s)",
            label,
            time.monotonic() - self.started.get(id(process), time.monotonic()),
            rc,
            ", expected" if expected else "",
        )
        if not _is_expected_fill_exit(command, rc, stderr_text):
            err_lines = split_source_lines(stderr_text.strip())
            first_line = err_lines[0] if err_lines else ""
            suffix = f" ({first_line})" if first_line else ""
            self.error = f"{label}: exited {rc}{suffix}"


def _has_cobol_programs(db: Path | str) -> bool:
    """Whether the scan at *db* found a COBOL program (True when it cannot
    tell: the commands then say what is wrong)."""
    try:
        con = scan_db.connect(db, timeout=30.0)
        try:
            row = con.execute(
                "SELECT 1 FROM files WHERE language = 'cobol' AND kind = 'program'"
                " LIMIT 1"
            ).fetchone()
        finally:
            con.close()
    except DB_ERRORS:
        log.debug("programs of %s not read", redact_db_url(db), exc_info=True)
        return True
    return row is not None


def _stop_all(
    running: list[tuple[list[str], subprocess.Popen[bytes], IO[bytes]]],
) -> None:
    """Stop each fill command still running and close its stderr file:
    SIGTERM first, which the command turns into a clean exit that stops its
    own parser workers (``lucille.core.interrupt``), then SIGKILL to its
    group after :data:`_STOP_GRACE` seconds. Windows has no SIGTERM: the
    command's process tree is killed at once (:func:`_kill_group`)."""
    for _, process, _ in running:
        try:
            if process.poll() is None and sys.platform == "win32":
                _kill_group(process)  # terminate would kill the command alone
            elif process.poll() is None:
                process.terminate()
        except OSError:
            log.debug("fill command %s not stopped", process.pid, exc_info=True)
    deadline = time.monotonic() + _STOP_GRACE
    for _, process, err_file in running:
        try:
            process.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            _kill_group(process)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                log.debug("fill command %s not stopped", process.pid, exc_info=True)
        except OSError:
            log.debug("fill command %s not stopped", process.pid, exc_info=True)
        _close_err_file(err_file)


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    """Kill a fill command with its parser workers: on POSIX its process
    group (the command starts a session of its own), on Windows its process
    tree (``taskkill /T``; a worker busy on a task would not notice its
    command was gone). The command alone is killed when that fails."""
    if sys.platform == "win32":
        try:
            done = subprocess.run(  # noqa: S603, S607 -- a Windows system tool
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=_STOP_GRACE,
                check=False,
            )
            if done.returncode == 0:
                return
            log.debug("taskkill of %s: %r", process.pid, done.stderr)
        except (OSError, subprocess.TimeoutExpired):
            log.debug("fill tree %s not killed", process.pid, exc_info=True)
    else:
        import signal

        try:
            os.killpg(process.pid, signal.SIGKILL)
            return
        except OSError:
            log.debug("fill group %s not killed", process.pid, exc_info=True)
    process.kill()


#: Seconds a stopped fill command gets to stop its workers before SIGKILL.
_STOP_GRACE = 5.0


def _no_programs(db: Path | str, root: Path, run_id: str | None) -> dict[str, Any]:
    """Store nothing but the relations, for a scan with no COBOL program:
    the database was written without them, as results are stored."""
    try:
        counts: dict[str, Any] = dict(
            write_tables(db, root, run_id=run_id, derive_relations=True)
        )
    except (sqlite3.Error, DatabaseError, ValueError) as exc:
        error = f"results not stored: {exc}"
        _mark_incomplete(db, run_id, error)
        return {"data_items": 0, "field_flows": 0, "error": error}
    if counts.pop("superseded", False):
        return {"error": _SUPERSEDED}
    _mark_complete(db, run_id)
    return {**counts, "error": None}


def fill_commands(
    db: Path | str,
    root: Path,
    *,
    file_timeout: float | None = None,
    workers: int | None = None,
) -> str | None:
    """Run the commands of :func:`_commands` with the database at *db* as
    their cache. The folders found are passed in path order: each program
    takes the member nearest it, as its ``includes`` row does, not the
    first folder's namesake. A configured copybook_path keeps its own
    order: a folder found besides it must not change which member supplies
    fields. With *file_timeout*, each command's parser workers give up on
    one program after that many seconds, as the scan's own workers do (the
    program then fails alone; without it one program the analyses cannot
    finish held the whole step for :data:`FILL_TIMEOUT`). Returns the
    first command's error, or None when all ran; on interruption the
    commands are stopped and the interruption re-raised. The plain
    tables are not written here: :func:`finalize_tables` does that, once
    the results are in the database a reader will see."""
    copybooks = _copybook_args(db, root)
    first, then = _commands(db, copybooks, workers=workers)
    nearest = copybooks and not _configured_folders(root)
    # The commands may keep the database open while they run: this scan
    # holds it, so nothing replaces it meanwhile (``reusing_cache_connections``).
    from lucille.core.discovery import SCAN_EXCLUDES_ENV, scan_exclusions

    env = {
        **os.environ,
        SCAN_FILL_ENV: "1",
        SCAN_EXCLUDES_ENV: json.dumps([str(path) for path in scan_exclusions(root)]),
    }
    _child_log_env(env)
    if file_timeout is not None:
        env[ITEM_TIMEOUT_ENV] = f"{file_timeout:g}"
    if nearest:
        env["LUCILLE_COPYBOOK_ORDER"] = "nearest"
    password = split_db_password(str(db))[1] if is_postgres_url(db) else None
    if password is not None:
        env["PGPASSWORD"] = password
    run = _Fill(root, env)
    try:
        started = run.start(first)
        if started:
            run.wait(*started[-1])
            run.running.remove(started[-1])
        run.start(then)
        while run.running:
            run.wait(*run.running[0])
            run.running.pop(0)
    except BaseException:
        # Stopped (Ctrl+C, SIGTERM: ``lucille.core.interrupt``), even part
        # way through starting them: the commands must not go on writing
        # into the database after the scan is gone.
        _stop_all(run.running)
        raise
    finally:
        _remove_copybook_config(copybooks)
    return run.error


def finalize_tables(
    db: Path | str,
    root: Path,
    run_id: str | None,
    error: str | None,
) -> dict[str, Any]:
    """Write the plain tables (``data_items``, ``field_flows``) from the
    stored results in *db*, deriving the relations with them, and mark
    the scan complete, or incomplete with *error* (a command's failure
    from :func:`fill_commands`, or why the tables could not be written).
    With *run_id*, a database whose last scan is another run's (a later
    scan replaced the file) is left alone: ``{"superseded": True}``."""
    try:
        with timed(log, "  results: writing the tables"):
            counts: dict[str, Any] = dict(
                write_tables(db, root, run_id=run_id, derive_relations=True)
            )
    except (sqlite3.Error, DatabaseError, ValueError) as exc:
        counts = {}
        error = error or f"results not stored: {exc}"
    except BaseException:
        _mark_incomplete(db, run_id, _STOPPED)
        raise
    if counts.pop("superseded", False):
        # another scan of the same database finished in the meantime: its
        # results are the stored ones, so this scan says it stored none
        # (no mark: the scan row is the other run's)
        return {"error": error or _SUPERSEDED}
    if error:
        _mark_incomplete(db, run_id, error)
    else:
        _mark_complete(db, run_id)
    return {**counts, "error": error}


def fill(
    root: Path,
    db: Path | str,
    run_id: str | None = None,
    file_timeout: float | None = None,
    workers: int | None = None,
) -> dict[str, Any]:
    """Store every COBOL program's results in the database at *db* (scanned
    from *root*): run the commands of :func:`_commands` with the database as
    their cache, then write the plain tables (with *run_id*, only while the
    database is still that scan's: :func:`write_tables`). With
    *file_timeout*, each command's parser workers give up on one program
    after that many seconds, as the scan's own workers do (the program then
    fails alone; without it one program the analyses cannot finish held the
    whole step for :data:`FILL_TIMEOUT`). Returns the rows per table and
    ``error``, why a command could not run (None when all did)."""
    if not _has_cobol_programs(db):
        return _no_programs(db, root, run_id)
    try:
        error = fill_commands(db, root, file_timeout=file_timeout, workers=workers)
    except BaseException:
        # the scan row is committed already: a later reader must not take
        # its results for complete (a SQLite file in place is marked too)
        _mark_incomplete(db, run_id, _STOPPED)
        raise
    return finalize_tables(db, root, run_id, error)


#: What a scan reports when another scan replaced the database before its
#: results were stored.
_SUPERSEDED = (
    "results not stored: another scan of the same database finished while "
    "this one ran (its results are the ones stored)"
)


#: The key of ``scans.detail_json`` that says why the scan's stored results
#: are incomplete: a reader scans again rather than trust them (a SQLite
#: database is removed instead, ``map_cli._scan_first``; a PostgreSQL one is
#: kept, so it needs the mark).
RESULTS_ERROR = "results_error"
RESULTS_COMPLETE = "results_complete"

#: What a fill that was stopped (or failed outright) records.
_STOPPED = "results not stored: the scan was stopped"


def _mark_complete(db: Path | str, run_id: str | None) -> None:
    """Mark a completed fill only on the scan that requested it."""
    if run_id is None:
        return
    try:
        con = scan_db.connect(db, timeout=30.0)
        try:
            if not is_postgres(con):
                con.execute("BEGIN IMMEDIATE")
            if not relations.scanned_by(con, run_id):
                con.rollback()
                return
            row = con.execute(
                "SELECT id, detail_json FROM scans ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if row is not None:
                detail = json.loads(row[1] or "{}")
                if isinstance(detail, dict):
                    detail[RESULTS_COMPLETE] = True
                    con.execute(
                        "UPDATE scans SET detail_json = ? WHERE id = ?",
                        (json.dumps(detail, sort_keys=True), row[0]),
                    )
            con.commit()
        finally:
            con.close()
    except DB_ERRORS:
        log.debug("completed results not marked", exc_info=True)
    except ValueError:
        log.debug("completed results not marked", exc_info=True)


def results_failed(detail_json: str | None) -> bool:
    """Whether the scan whose ``scans.detail_json`` is *detail_json* could
    not store all its results."""
    try:
        detail = json.loads(detail_json or "{}")
    except ValueError:
        return False
    return isinstance(detail, dict) and bool(detail.get(RESULTS_ERROR))


def _mark_incomplete(db: Path | str, run_id: str | None, error: str) -> None:
    """Record *error* in the last ``scans`` row (:data:`RESULTS_ERROR`),
    while that row is still the run *run_id*'s."""
    try:
        con = scan_db.connect(db, timeout=30.0)
    except DB_ERRORS:
        log.debug("incomplete results not marked", exc_info=True)
        return
    try:
        if not is_postgres(con):
            con.execute("BEGIN IMMEDIATE")
        if run_id is not None and not relations.scanned_by(con, run_id):
            con.rollback()
            return
        row = con.execute(
            "SELECT id, detail_json FROM scans ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row is not None:
            try:
                detail = json.loads(row[1] or "{}")
            except ValueError:
                detail = {}
            detail = detail if isinstance(detail, dict) else {}
            detail[RESULTS_ERROR] = error[:500]
            con.execute(
                "UPDATE scans SET detail_json = ? WHERE id = ?",
                (json.dumps(detail, sort_keys=True), row[0]),
            )
        con.commit()
    except DB_ERRORS:
        log.debug("incomplete results not marked", exc_info=True)
    finally:
        con.close()
