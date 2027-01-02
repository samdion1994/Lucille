"""The SQLite database a scan writes (standard library ``sqlite3``).

Schema version 4 (``PRAGMA user_version``; 3 added ``files.traits_json``,
how a COBOL program is started, and the ``entry_points`` / ``flow_nodes``
tables and ``entry_point_members`` view of ``lucille.scan.flows``: every batch
job and transaction and everything it reaches; 4 added ``business_rules``
and ``program_metrics``, each COBOL program's business rules, their counts
and its complexity, from ``lucille.scan.rules``; 5 added the metrics of
``lucille.scan.metrics``: sizes, blast radius, code facts, field and dataset
use, what a test mocks, test status, risk and summaries; 6 added the
results of ``lucille.scan.results``: each COBOL program's analysis results,
its data items and its field flows; 9 added ``data_items.picture``; 10
added ``lint_findings`` and ``unused_code``, ``lucille.scan.findings``; 11
added ``dataset_touches.generation`` and ``dataset_metrics.gdg`` /
``gdg_limit``; 12 added ``data_relations``, ``lucille.scan.relations``; 15
added ``file_facts.core`` / ``heavy`` / ``scope``, the compact encodings of
one file's facts (see ``lucille.cobol.analysis.file_facts``) that the fill
and the facts store read instead of unpickling the whole payload). Each file keeps its extraction
before resolution (``extract_json``) and the fingerprint of the files that
extraction read (``context``), which an incremental scan reuses. Rows a
whole-scan pass derives are marked ``derived``. Inverse connections are never
stored: the ``connections_all`` view adds one inverse row (``inverse = 1``,
source and target swapped, the backend's inverse type name) for each
``calls``, ``includes``, ``executes`` and ``subroutine`` row.

``copy_members(sha256, members_json)`` keeps (``sha256`` prefixed with the
extractor version and lucille version that read it), for each copybook content a
program's COPY search looked into, the members that content names in turn
(``lucille.scan.context.CopybookFiles``), so an incremental scan parses only
the copybooks that changed. It was added within version 3: a version 3
database without it is still reused, its copybooks parsed once more.

The database is written to a temporary file beside it
(``<db>.<random>.tmp``, unique per scan) and renamed over the old one only
when complete, so an interrupted scan leaves the old database (or none).
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import tempfile
import threading
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from lucille.core.db import (
    DB_ERRORS,
    SCHEMA_META_TABLE,
    DatabaseError,
    DbConnection,
    PostgresUnavailableError,
    exec_script,
    get_schema_version,
    has_table,
    insert_returning_id,
    is_postgres_url,
    list_relations,
    list_tables,
    quote_ident,
    set_schema_version,
)
from lucille.scan import db as scan_db
from lucille.scan import derived, dirty, flows, metrics, relations, results
from lucille.scan.model import INVERSE_TYPES, UNRESOLVED, Connection, ScannedFile
from lucille.scan.timing import timed

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 15

#: Lucille-owned views dropped/swapped during atomic PostgreSQL replacement.
_LUCILLE_VIEWS: tuple[str, ...] = (
    "connections_all",
    "entry_point_members",
    "program_overview",
)

#: Lucille-owned tables dropped/swapped during atomic PostgreSQL replacement.
_LUCILLE_TABLES: tuple[str, ...] = (
    SCHEMA_META_TABLE,
    "data_relations",
    "scans",
    "files",
    "connections",
    "copy_members",
    "business_rules",
    "program_metrics",
    "entry_points",
    "flow_nodes",
    "file_metrics",
    "program_code",
    "field_metrics",
    "dataset_metrics",
    "dataset_touches",
    "mock_needs",
    "test_status",
    "risk",
    "summaries",
    "lint_findings",
    "unused_code",
    "file_results",
    "data_items",
    "field_flows",
    "scope_files",
    "program_dd_uses",
    "statements",
    "statement_operands",
    "scope_names",
    "field_declarations",
    "field_references",
    "file_facts",
)

#: Previous tables snapshotted to temp tables when in-schema PG fallback runs.
_CARRY_SNAPSHOT_TABLES: tuple[str, ...] = (
    "files",
    "file_results",
    "data_items",
    "field_flows",
    "scope_files",
    "program_dd_uses",
    "scope_names",
    "field_declarations",
    "field_references",
    "statements",
    "statement_operands",
)

_COLUMNS = (
    "source_file_id, source_name, source_kind, type, target_name, target_kind,"
    " target_file_id, resolution, confidence, line, detail_json, derived"
)
_INVERSE_CASE = " ".join(
    f"WHEN '{forward}' THEN '{inverse}'" for forward, inverse in INVERSE_TYPES.items()
)
_FORWARD = ", ".join(f"'{forward}'" for forward in INVERSE_TYPES)

SCHEMA = f"""
CREATE TABLE scans (
    id INTEGER PRIMARY KEY,
    repo_root TEXT NOT NULL,
    mode TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    lucille_version TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{{}}'
);
CREATE TABLE files (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    language TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    mtime REAL NOT NULL,
    parse_status TEXT NOT NULL,
    error TEXT,
    names_json TEXT NOT NULL DEFAULT '[]',
    defines_json TEXT NOT NULL DEFAULT '{{}}',
    context TEXT NOT NULL DEFAULT '',
    extract_json TEXT NOT NULL DEFAULT '',
    traits_json TEXT NOT NULL DEFAULT '{{}}'
);
CREATE TABLE connections (
    id INTEGER PRIMARY KEY,
    source_file_id INTEGER NOT NULL REFERENCES files(id),
    source_name TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    type TEXT NOT NULL,
    target_name TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    target_file_id INTEGER REFERENCES files(id),
    resolution TEXT NOT NULL,
    confidence REAL NOT NULL,
    line INTEGER,
    detail_json TEXT NOT NULL,
    derived INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE copy_members (
    sha256 TEXT PRIMARY KEY,
    members_json TEXT NOT NULL
);
CREATE TABLE file_facts (
    file_id INTEGER PRIMARY KEY REFERENCES files(id),
    sha256 TEXT NOT NULL,
    extract_version INTEGER NOT NULL,
    facts_version TEXT NOT NULL,
    payload BLOB NOT NULL,
    lineage BLOB,
    core BLOB,
    heavy BLOB,
    scope BLOB
);
CREATE TABLE business_rules (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id),
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    source TEXT NOT NULL,
    line INTEGER,
    paragraph TEXT NOT NULL DEFAULT '',
    copybook TEXT NOT NULL DEFAULT ''
);
CREATE TABLE program_metrics (
    file_id INTEGER PRIMARY KEY REFERENCES files(id),
    validations INTEGER NOT NULL,
    calculations INTEGER NOT NULL,
    decisions INTEGER NOT NULL,
    max_complexity INTEGER NOT NULL,
    total_complexity INTEGER NOT NULL,
    paragraphs INTEGER NOT NULL,
    worst_paragraph TEXT NOT NULL DEFAULT ''
);
CREATE INDEX ix_business_rules_file ON business_rules(file_id);
CREATE INDEX ix_connections_source ON connections(source_file_id);
CREATE INDEX ix_connections_target ON connections(target_name);
CREATE INDEX ix_connections_target_file ON connections(target_file_id);
CREATE INDEX ix_connections_type ON connections(type);
CREATE VIEW connections_all AS
    SELECT id, {_COLUMNS}, 0 AS inverse FROM connections
    UNION ALL
    SELECT id, target_file_id, target_name, target_kind,
        CASE type {_INVERSE_CASE} END,
        source_name, source_kind, source_file_id, resolution, confidence, line,
        detail_json, derived, 1 AS inverse
    FROM connections WHERE type IN ({_FORWARD});
"""


@dataclass
class ScanRun:
    """One row of ``scans``."""

    repo_root: str
    mode: str
    started_at: str
    finished_at: str
    lucille_version: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class StoredFile:
    """What an earlier scan kept of a file, for an incremental scan."""

    path: str
    language: str
    sha256: str
    context: str
    extract_json: str


def dump_extract(record: ScannedFile, context: str) -> str:
    """*record*'s extraction (before resolution) as JSON."""
    return json.dumps(
        {
            "kind": record.kind,
            "name": record.name,
            "names": list(record.names),
            "defines": {k: list(v) for k, v in record.defines.items()},
            "parse_status": record.parse_status,
            "error": record.error,
            "context": context,
            "reads": list(record.reads),
            "traits": record.traits,
            "rules": record.rules,
            "measures": record.measures,
            "connections": [asdict(c) for c in record.connections if not c.derived],
        },
        sort_keys=True,
    )


def load_extract(stored: StoredFile) -> ScannedFile | None:
    """The file an earlier scan extracted, unresolved again; None when its
    extraction cannot be read back."""
    try:
        data = json.loads(stored.extract_json)
        connections = [Connection(**c) for c in data["connections"]]
        return ScannedFile(
            stored.path,
            stored.language,
            data["kind"],
            data["name"],
            stored.sha256,
            0.0,
            data["parse_status"],
            data["error"],
            tuple(data["names"]),
            connections,
            {k: tuple(v) for k, v in data["defines"].items()},
            stored.extract_json,
            tuple(data.get("reads", ())),
            dict(data.get("traits", {})),
            dict(data.get("rules", {})),
            dict(data.get("measures", {})),
        )
    except (ValueError, KeyError, TypeError):
        return None


def load_previous(
    db_path: Path | str,
) -> tuple[dict[str, StoredFile], list[tuple[Any, ...]], str | None]:
    """The files and scan history of the database at *db_path*, and why it
    cannot be used (None when it can): missing, another schema version, or
    unreadable. A database of another schema version gives no files (they
    are scanned again) but keeps its history, when its ``scans`` table can
    be read: a lucille that changes the schema does not lose the earlier
    scans."""
    pg = is_postgres_url(db_path)
    if not pg and not Path(db_path).is_file():
        return {}, [], "no database"
    try:
        con = scan_db.connect(db_path, readonly=True)
        try:
            if pg and not has_table(con, "files"):
                return {}, [], "no database"
            version = get_schema_version(con)
            if version != SCHEMA_VERSION:
                reason = f"schema version {version}, not {SCHEMA_VERSION}"
                return {}, _history(con), reason
            files = {
                row[0]: StoredFile(*row)
                for row in con.execute(
                    "SELECT path, language, sha256, context, extract_json FROM files"
                )
            }
            history = con.execute(
                "SELECT repo_root, mode, started_at, finished_at, lucille_version,"
                " detail_json FROM scans ORDER BY id"
            ).fetchall()
        finally:
            con.close()
    except PostgresUnavailableError:
        raise
    except DB_ERRORS as exc:
        return {}, [], f"unreadable: {exc}"
    return files, history, None


def _history(con: DbConnection) -> list[tuple[Any, ...]]:
    """The ``scans`` rows of a database of another schema version, ``[]``
    when they cannot be read as this one stores them."""
    try:
        return con.execute(
            "SELECT repo_root, mode, started_at, finished_at, lucille_version,"
            " detail_json FROM scans ORDER BY id"
        ).fetchall()
    except DB_ERRORS:
        logger.debug("scan history of another schema version not read", exc_info=True)
        return []


def load_copy_members(db_path: Path | str, tag: str = "") -> dict[str, list[str]]:
    """The ``copy_members`` table of the database at *db_path*: the members
    a copybook of each content (sha256) names, for the rows written under
    *tag* (the lucille that read them). Empty when there is none (a database
    written before the table was added, or unreadable)."""
    prefix = f"{tag}:"
    try:
        con = scan_db.connect(db_path, readonly=True)
        try:
            if not has_table(con, "copy_members"):
                return {}
            rows = con.execute("SELECT sha256, members_json FROM copy_members")
            found = {sha: json.loads(names) for sha, names in rows}
        finally:
            con.close()
    except PostgresUnavailableError:
        raise
    except (sqlite3.Error, DatabaseError, ValueError):
        return {}
    return {
        key[len(prefix) :]: [str(n) for n in names]
        for key, names in found.items()
        if key.startswith(prefix) and isinstance(names, list)
    }


def write_database(
    db_path: Path | str,
    run: ScanRun,
    files: list[ScannedFile],
    history: list[tuple[Any, ...]] | None = None,
    *,
    copy_members: dict[str, list[str]] | None = None,
    members_tag: str = "",
    jobs: int | None = None,
    store_results: bool = False,
    extract_version: int = 0,
    root: Path | None = None,
    run_id: str | None = None,
    file_timeout: float | None = None,
) -> dict[str, Any]:
    """Write a fresh database at *db_path* (replacing any old one only once
    the new one is complete). *history* is the earlier scans' rows,
    *copy_members* the ``copy_members`` rows (sha256 -> member names), stored
    under *members_tag* (``load_copy_members``). Returns ``entry_points``,
    the number stored by kind (``lucille.scan.flows``), ``error``, why none
    could be (None when they were), and the same for the metrics
    (``lucille.scan.metrics``): ``metrics``, the rows stored per table, and
    ``metrics_error``, and the dataflow relations (``lucille.scan.relations``):
    ``data_relations``, the rows stored, and ``relations_error``. With
    *store_results*, the relations are not derived here: ``results.fill``
    derives them once, with the field flows it stores, so the database is
    marked pending until then (and the returned counts hold neither key).
    With *store_results* and both *root* and *run_id* given, a SQLite
    write runs the fill analyses against a sidecar of the base rows while
    the flows and metrics write here, then finalizes the plain tables
    itself: the return then holds ``filled`` and the fill's counts under
    ``results`` (see ``design/scan/overlap.md``). PostgreSQL always
    leaves the fill to the caller."""
    tagged = {f"{members_tag}:{k}": v for k, v in (copy_members or {}).items()}
    if is_postgres_url(db_path):
        check_postgres_target(str(db_path))
        return _write_postgres(
            str(db_path),
            run,
            files,
            history or [],
            tagged,
            jobs,
            store_results,
            extract_version,
        )
    return _write_sqlite(
        Path(db_path),
        run,
        files,
        history or [],
        tagged,
        jobs,
        store_results,
        extract_version,
        root=root,
        run_id=run_id,
        file_timeout=file_timeout,
    )


def _make_sidecar(main: Path, directory: Path) -> Path:
    """A copy of the main temp database holding only what the fill
    analyses read: the ``scans`` row, ``files``, ``connections``,
    ``copy_members`` and ``file_facts``. The analyses write their
    results (``file_results``, the scope tables) here while the main
    database's flows and metrics are still being written, so the two
    never contend for SQLite's single writer."""
    handle, name = tempfile.mkstemp(
        dir=directory, prefix=main.name + ".sidecar-", suffix=".db"
    )
    os.close(handle)
    sidecar = Path(name)
    con = sqlite3.connect(sidecar)
    try:
        con.execute("PRAGMA journal_mode = MEMORY")
        con.execute("PRAGMA synchronous = OFF")
        exec_script(con, SCHEMA)
        exec_script(con, results.SCHEMA_FIRST)
        con.execute("ATTACH DATABASE ? AS source", (str(main),))
        try:
            for table in (
                "scans",
                "files",
                "connections",
                "copy_members",
                "file_facts",
            ):
                con.execute(f"INSERT INTO {table} SELECT * FROM source.{table}")  # noqa: S608
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.execute("DETACH DATABASE source")
    finally:
        con.close()
    return sidecar


def _run_fill_commands(
    sidecar: Path,
    root: Path,
    file_timeout: float | None,
    workers: int | None,
    outcome: dict[str, Any],
) -> None:
    """``results.fill_commands`` against the sidecar, recording its error
    (or any exception) in *outcome* for the main thread to act on."""
    try:
        outcome["error"] = results.fill_commands(
            sidecar, root, file_timeout=file_timeout, workers=workers
        )
    except BaseException as exc:  # noqa: BLE001 - re-raised by the main thread
        outcome["exception"] = exc


def _write_sqlite(
    db_path: Path,
    run: ScanRun,
    files: list[ScannedFile],
    history: list[tuple[Any, ...]],
    copy_members: dict[str, list[str]],
    jobs: int | None = None,
    store_results: bool = False,
    extract_version: int = 0,
    root: Path | None = None,
    run_id: str | None = None,
    file_timeout: float | None = None,
) -> dict[str, Any]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # A unique name per scan: two scans of the same database never share it.
    handle, name = tempfile.mkstemp(
        dir=db_path.parent, prefix=db_path.name + ".", suffix=".tmp"
    )
    os.close(handle)
    tmp = Path(name)
    sidecar: Path | None = None
    try:
        con = sqlite3.connect(tmp)
        try:
            # A temporary file, renamed into place only once complete and
            # synced: an interrupted write leaves the old database, so the
            # new one needs no journal on disk and no sync per transaction.
            con.execute("PRAGMA journal_mode = MEMORY")
            con.execute("PRAGMA synchronous = OFF")
            prev_fp = derived.previous_fingerprints(db_path, SCHEMA_VERSION)
            # With results to store, the fill analyses only read the base
            # rows, so they run against a sidecar while the flows and
            # metrics write here (design/scan/overlap.md). Without a root
            # and run id to finalize against, the old serial order stands.
            overlap = store_results and root is not None and run_id is not None
            if overlap:
                assert root is not None and run_id is not None
                _fill_base(
                    con,
                    run,
                    files,
                    history,
                    copy_members,
                    extract_version=extract_version,
                )
                con.commit()
                # The sidecar attaches the temp file, which SQLite will
                # not do while this connection holds it: reopen around
                # the copy, and the flows and metrics write on the new one.
                con.close()
                sidecar = _make_sidecar(tmp, db_path.parent)
                con = sqlite3.connect(tmp)
                con.execute("PRAGMA journal_mode = MEMORY")
                con.execute("PRAGMA synchronous = OFF")
                outcome: dict[str, Any] = {}
                thread = threading.Thread(
                    target=_run_fill_commands,
                    args=(sidecar, root, file_timeout, jobs, outcome),
                    name="scan-fill",
                )
                thread.start()
                try:
                    counts = _fill_derived(
                        con,
                        run,
                        files,
                        jobs=jobs,
                        extract_version=extract_version,
                        previous=db_path,
                        prev_fp=prev_fp,
                    )
                finally:
                    thread.join()
                if "exception" in outcome:
                    raise outcome["exception"]
                with timed(logger, "  carrying stored results"):
                    results.carry(con, db_path)
                with timed(logger, "  creating deferred indexes"):
                    results.create_deferred_indexes(con)
                with timed(logger, "  merging the fill sidecar"):
                    results.merge_sidecar(con, sidecar)
                # Derived once, with the field flows, by the fill's
                # finalize_tables below.
                relations.mark_relations_pending(con)
                con.commit()
            else:
                counts = _fill(
                    con,
                    run,
                    files,
                    history,
                    copy_members,
                    jobs=jobs,
                    extract_version=extract_version,
                    previous=db_path,
                    prev_fp=prev_fp,
                )
                with timed(logger, "  carrying stored results"):
                    results.carry(con, db_path)
                with timed(logger, "  creating deferred indexes"):
                    results.create_deferred_indexes(con)
                if store_results:
                    # Derived once, with the field flows, by results.fill.
                    relations.mark_relations_pending(con)
                else:
                    _add_relations(
                        con,
                        counts,
                        previous=db_path,
                        prev_fp=prev_fp,
                        extract_version=extract_version,
                    )
                con.commit()
        finally:
            con.close()
        if overlap:
            assert root is not None and run_id is not None
            with timed(logger, "storing each program's analysis results"):
                fill_counts = results.finalize_tables(
                    tmp, root, run_id, outcome.get("error")
                )
            counts = {**counts, "results": fill_counts, "filled": True}
        with timed(logger, "  syncing the file to disk"):
            _sync(tmp)
        os.replace(tmp, db_path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        if sidecar is not None:
            sidecar.unlink(missing_ok=True)
        raise
    return counts


def _sync(path: Path) -> None:
    """Flush *path* to disk, so the file renamed into place is complete."""
    with open(path, "rb+") as handle:
        os.fsync(handle.fileno())


class ForeignTablesError(DatabaseError):
    """The target schema holds tables or views named like Lucille's that no
    Lucille scan wrote: a scan would drop them."""


def check_postgres_target(dsn: str) -> None:
    """Refuse a PostgreSQL schema that holds tables or views of Lucille's
    names but no ``schema_meta`` base table (the mark every Lucille scan
    leaves): they are the application's own (``statements``, ``files``...),
    and replacing the scan drops Lucille's tables and views by name, CASCADE.
    A view named ``schema_meta`` is not Lucille's mark."""
    con = scan_db.connect(dsn, readonly=True)
    try:
        row = con.execute("SELECT current_schema()").fetchone()
        schema = str(row[0]) if row and row[0] else "public"
        base_tables = set(list_tables(con, schema=schema))
        existing = set(list_relations(con, schema=schema))
    finally:
        con.close()
    if SCHEMA_META_TABLE in base_tables:
        return
    clash = sorted(existing & (set(_LUCILLE_TABLES) | set(_LUCILLE_VIEWS)))
    if clash:
        raise ForeignTablesError(
            f"schema {schema} holds tables or views Lucille would replace "
            f"({', '.join(clash[:5])}{'...' if len(clash) > 5 else ''}) but no "
            "Lucille scan: give Lucille a database of its own, or a schema "
            "of its own (options=-csearch_path%3D<schema> in the URL's query)"
        )


def _drop_lucille_objects(con: DbConnection, schema: str) -> None:
    qschema = quote_ident(schema)
    for view in _LUCILLE_VIEWS:
        con.execute(f"DROP VIEW IF EXISTS {qschema}.{quote_ident(view)} CASCADE")
    for table in _LUCILLE_TABLES:
        con.execute(f"DROP TABLE IF EXISTS {qschema}.{quote_ident(table)} CASCADE")


def _swap_staging_to_target(
    con: DbConnection, stage_schema: str, target_schema: str
) -> None:
    _drop_lucille_objects(con, target_schema)
    qstage = quote_ident(stage_schema)
    qtarget = quote_ident(target_schema)
    rows = con.execute(
        "SELECT table_name, table_type FROM information_schema.tables"
        " WHERE table_schema = ? AND table_type IN ('BASE TABLE', 'VIEW')",
        (stage_schema,),
    ).fetchall()
    tables = [str(name) for name, kind in rows if kind == "BASE TABLE"]
    views = [str(name) for name, kind in rows if kind == "VIEW"]
    for table in tables:
        con.execute(f"ALTER TABLE {qstage}.{quote_ident(table)} SET SCHEMA {qtarget}")
    for view in views:
        con.execute(f"ALTER VIEW {qstage}.{quote_ident(view)} SET SCHEMA {qtarget}")
    con.execute(f"DROP SCHEMA {qstage}")


def _try_create_stage_schema(con: DbConnection, stage_schema: str) -> bool:
    con.execute("SAVEPOINT create_stage")
    try:
        con.execute(f"CREATE SCHEMA {quote_ident(stage_schema)}")
        con.execute("RELEASE SAVEPOINT create_stage")
        return True
    except DatabaseError:
        con.execute("ROLLBACK TO SAVEPOINT create_stage")
        con.execute("RELEASE SAVEPOINT create_stage")
        logger.debug(
            "could not create staging schema %s; using in-schema transaction",
            stage_schema,
            exc_info=True,
        )
        return False


def _snapshot_prev_tables(con: DbConnection, target_schema: str, prefix: str) -> bool:
    existing = list_tables(con, schema=target_schema)
    if "files" not in existing:
        return False
    qtarget = quote_ident(target_schema)
    for table in _CARRY_SNAPSHOT_TABLES:
        if table not in existing:
            continue
        temp_name = quote_ident(f"{prefix}{table}")
        con.execute(f"DROP TABLE IF EXISTS {temp_name}")
        con.execute(
            f"CREATE TEMP TABLE {temp_name} ON COMMIT DROP AS"  # noqa: S608
            f" SELECT * FROM {qtarget}.{quote_ident(table)}"
        )
    return True


def _write_postgres(
    dsn: str,
    run: ScanRun,
    files: list[ScannedFile],
    history: list[tuple[Any, ...]],
    copy_members: dict[str, list[str]],
    jobs: int | None = None,
    store_results: bool = False,
    extract_version: int = 0,
) -> dict[str, Any]:
    """Atomically replace Lucille's scan tables on PostgreSQL.

    Uses a staging schema populated inside the transaction and swapped into the
    target schema right before ``COMMIT`` so concurrent readers see either the
    complete old scan or the complete new scan. Falls back to an in-schema
    transactional replacement when the database role lacks ``CREATE SCHEMA``
    privileges.
    """
    con = scan_db.connect(dsn, readonly=False)
    try:
        row = con.execute("SELECT current_schema()").fetchone()
        target_schema = str(row[0]) if row and row[0] else "public"
        stage_schema = f"_lucille_stage_{uuid.uuid4().hex[:12]}"
        if _try_create_stage_schema(con, stage_schema):
            con.execute(f"SET LOCAL search_path TO {quote_ident(stage_schema)}")
            counts = _fill(
                con,
                run,
                files,
                history,
                copy_members,
                commit=False,
                jobs=jobs,
                extract_version=extract_version,
            )
            if has_table(con, "files", schema=target_schema):
                results.carry_postgres(con, target_schema)
            results.create_deferred_indexes(con)
            if store_results:
                # Derived once, with the field flows, by results.fill.
                relations.mark_relations_pending(con)
            else:
                _add_relations(con, counts)
            _swap_staging_to_target(con, stage_schema, target_schema)
        else:
            prefix = f"_lu_prev_{uuid.uuid4().hex[:8]}_"
            had_prev = _snapshot_prev_tables(con, target_schema, prefix)
            _drop_lucille_objects(con, target_schema)
            counts = _fill(
                con,
                run,
                files,
                history,
                copy_members,
                commit=False,
                jobs=jobs,
                extract_version=extract_version,
            )
            if had_prev:
                results.carry_postgres(con, "pg_temp", table_prefix=prefix)
            results.create_deferred_indexes(con)
            if store_results:
                # Derived once, with the field flows, by results.fill.
                relations.mark_relations_pending(con)
            else:
                _add_relations(con, counts)
        con.commit()
    except BaseException:
        try:
            con.rollback()
        except DB_ERRORS:
            logger.debug("rollback after failed postgres write", exc_info=True)
        raise
    finally:
        con.close()
    return counts


def _add_relations(
    con: DbConnection,
    counts: dict[str, Any],
    *,
    previous: Path | None = None,
    prev_fp: dict[str, str] | None = None,
    extract_version: int = 0,
) -> None:
    """Derive ``data_relations`` after the carried field flows, which
    corroborate edges, and add their outcome to *counts*. When the
    relations input fingerprint still matches the previous scan's, the
    previous rows are carried instead (SQLite only)."""
    fingerprint = derived.relations_fingerprint(con, extract_version)
    carried = (
        relations.carry_relations(con, previous)
        if previous is not None and prev_fp and prev_fp.get("relations") == fingerprint
        else None
    )
    if carried is not None:
        derived.record_fingerprint(con, "relations", fingerprint)
        counts["data_relations"] = carried
        counts["relations_error"] = None
        return
    with timed(logger, "  data relations"):
        rel_count, rel_error = relations.write_relations(con)
    if rel_error is None and previous is not None:
        derived.record_fingerprint(con, "relations", fingerprint)
    counts["data_relations"] = rel_count
    counts["relations_error"] = rel_error


def _fill_base(
    con: DbConnection,
    run: ScanRun,
    files: list[ScannedFile],
    history: list[tuple[Any, ...]],
    copy_members: dict[str, list[str]],
    *,
    extract_version: int = 0,
) -> None:
    """The scan's own rows: the schema, the ``scans`` row, and the files,
    connections, rules, facts and copybook members. Nothing here derives
    anything, so a committed base is enough for the fill analyses to read
    (see :func:`_write_sqlite`)."""
    exec_script(con, SCHEMA)
    # the results tables' big indexes come once their rows are carried over
    exec_script(con, results.SCHEMA_FIRST)
    set_schema_version(con, SCHEMA_VERSION)
    con.executemany(
        "INSERT INTO scans (repo_root, mode, started_at, finished_at,"
        " lucille_version, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
        [*history, _run_row(run)],
    )
    with timed(logger, "  files, connections and rules"):
        ids = _insert_files(con, files)
        _insert_connections(con, files, ids)
        _insert_rules(con, files, ids)
        _insert_facts(con, files, ids, extract_version)
        con.executemany(
            "INSERT INTO copy_members (sha256, members_json) VALUES (?, ?)",
            sorted((sha, json.dumps(names)) for sha, names in copy_members.items()),
        )


def _fill_derived(
    con: DbConnection,
    run: ScanRun,
    files: list[ScannedFile],
    *,
    jobs: int | None = None,
    extract_version: int = 0,
    previous: Path | None = None,
    prev_fp: dict[str, str] | None = None,
) -> dict[str, Any]:
    """The whole-scan derivations on the base :func:`_fill_base` wrote:
    the entry points and flows, then the metrics."""
    with timed(logger, "  entry points and flows"):
        counts, error, dirty = _fill_flows(
            con,
            jobs,
            previous=previous,
            prev_fp=prev_fp,
            extract_version=extract_version,
        )
    root = Path(run.repo_root) if run.repo_root else None
    with timed(logger, "  metrics"):
        stored, metrics_error = _fill_metrics(
            con,
            files,
            root,
            reached=error is None,
            jobs=jobs,
            previous=previous,
            prev_fp=prev_fp,
            extract_version=extract_version,
            dirty=dirty,
        )
    return {
        "entry_points": dict(counts),
        "error": error,
        "metrics": stored,
        "metrics_error": metrics_error,
    }


def _fill(
    con: DbConnection,
    run: ScanRun,
    files: list[ScannedFile],
    history: list[tuple[Any, ...]],
    copy_members: dict[str, list[str]],
    *,
    commit: bool = True,
    jobs: int | None = None,
    extract_version: int = 0,
    previous: Path | None = None,
    prev_fp: dict[str, str] | None = None,
) -> dict[str, Any]:
    _fill_base(
        con,
        run,
        files,
        history,
        copy_members,
        extract_version=extract_version,
    )
    counts = _fill_derived(
        con,
        run,
        files,
        jobs=jobs,
        extract_version=extract_version,
        previous=previous,
        prev_fp=prev_fp,
    )
    if commit:
        con.commit()
    return counts


def _fill_flows(
    con: DbConnection,
    jobs: int | None,
    *,
    previous: Path | None,
    prev_fp: dict[str, str] | None,
    extract_version: int,
) -> tuple[Any, str | None, dirty.DirtySet | None]:
    """Store the flows, carrying the previous scan's rows when their
    input fingerprint still matches (SQLite only; PostgreSQL recomputes),
    or selectively carrying the clean entry points when it does not.
    The fingerprint is recorded on success either way, so a later scan
    can carry from this one. Returns the dirty set when the selective
    stage ran, for the metrics stage to share."""
    fingerprint = derived.flows_fingerprint(con, extract_version)
    carried = (
        flows.carry_flows(con, previous)
        if previous is not None and prev_fp and prev_fp.get("flows") == fingerprint
        else None
    )
    if carried is not None:
        if previous is not None:
            derived.record_fingerprint(con, "flows", fingerprint)
        return carried, None, None
    if previous is not None:
        counts, error, dirty_set = flows.selective_flows(con, previous, jobs=jobs)
        if error is None:
            derived.record_fingerprint(con, "flows", fingerprint)
            return counts, None, dirty_set
        logger.debug("selective flows fell back to a full recompute: %s", error)
    counts, error = flows.write_flows(con, jobs=jobs)
    if error is None and previous is not None:
        derived.record_fingerprint(con, "flows", fingerprint)
    return counts, error, None


def _fill_metrics(
    con: DbConnection,
    files: list[ScannedFile],
    root: Path | None,
    *,
    reached: bool,
    jobs: int | None,
    previous: Path | None,
    prev_fp: dict[str, str] | None,
    extract_version: int,
    dirty: dirty.DirtySet | None = None,
) -> tuple[dict[str, int], str | None]:
    """Store the metrics, carrying the previous scan's rows when their
    input fingerprint still matches (SQLite only; PostgreSQL recomputes),
    or selectively carrying the clean rows when the flows stage ran
    selectively and shared its *dirty* set. The fingerprint is
    recorded on success either way."""
    fingerprint = derived.metrics_fingerprint(con, root, reached, extract_version)
    carried = (
        metrics.carry_metrics(con, previous)
        if previous is not None and prev_fp and prev_fp.get("metrics") == fingerprint
        else None
    )
    if carried is not None:
        if previous is not None:
            derived.record_fingerprint(con, "metrics", fingerprint)
        return carried, None
    if previous is not None and dirty is not None:
        stored, error = metrics.selective_metrics(
            con,
            files,
            root,
            reached=reached,
            jobs=jobs,
            previous=previous,
            dirty_set=dirty,
        )
        if error is None:
            derived.record_fingerprint(con, "metrics", fingerprint)
            return stored, None
        logger.debug("selective metrics fell back to a full recompute: %s", error)
    stored, error = metrics.write_metrics(con, files, root, reached=reached, jobs=jobs)
    if error is None and previous is not None:
        derived.record_fingerprint(con, "metrics", fingerprint)
    return stored, error


def _run_row(run: ScanRun) -> tuple[Any, ...]:
    return (
        run.repo_root,
        run.mode,
        run.started_at,
        run.finished_at,
        run.lucille_version,
        json.dumps(run.detail, sort_keys=True),
    )


def _insert_files(con: DbConnection, files: list[ScannedFile]) -> dict[str, int]:
    ids: dict[str, int] = {}
    for f in files:
        context = json.loads(f.extract).get("context", "") if f.extract else ""
        ids[f.path] = insert_returning_id(
            con,
            "INSERT INTO files (path, language, kind, name, sha256, mtime,"
            " parse_status, error, names_json, defines_json, context, extract_json,"
            " traits_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f.path,
                f.language,
                f.kind,
                f.name,
                f.sha256,
                f.mtime,
                f.parse_status,
                f.error,
                json.dumps(list(f.names)),
                json.dumps({k: list(v) for k, v in f.defines.items()}, sort_keys=True),
                context,
                f.extract,
                json.dumps(f.traits, sort_keys=True),
            ),
        )
    return ids


def _insert_rules(
    con: DbConnection, files: list[ScannedFile], ids: dict[str, int]
) -> None:
    """``business_rules`` (one row per rule, in the order ``lucille.scan.rules``
    lists them) and ``program_metrics`` (one row per program it read)."""
    rules: list[tuple[Any, ...]] = []
    metrics_rows: list[tuple[Any, ...]] = []
    for f in files:
        if not f.rules:
            continue
        file_id = ids[f.path]
        for seq, row in enumerate(f.rules.get("rules", [])):
            text, kind, line, source, paragraph, copybook = row
            rules.append((file_id, seq, kind, text, source, line, paragraph, copybook))
        counts = f.rules.get("counts", {})
        cx = f.rules.get("complexity", {})
        metrics_rows.append(
            (
                file_id,
                counts.get("validation", 0),
                counts.get("calculation", 0),
                counts.get("decision", 0),
                cx.get("max", 0),
                cx.get("total", 0),
                cx.get("procedures", 0),
                cx.get("worst", ""),
            )
        )
    con.executemany(
        "INSERT INTO business_rules (file_id, seq, kind, text, source, line,"
        " paragraph, copybook) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        rules,
    )
    con.executemany(
        "INSERT INTO program_metrics (file_id, validations, calculations,"
        " decisions, max_complexity, total_complexity, paragraphs,"
        " worst_paragraph) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        metrics_rows,
    )


def _insert_facts(
    con: DbConnection,
    files: list[ScannedFile],
    ids: dict[str, int],
    extract_version: int,
) -> None:
    """``file_facts``: the facts each extraction derived, so a later
    question reads them instead of re-parsing. A file whose extraction
    derived none has no row and is computed on demand, as before."""
    from lucille.cobol.api import FACTS_VERSION

    rows = [
        (
            ids[f.path],
            f.sha256,
            extract_version,
            FACTS_VERSION,
            f.facts_blob,
            f.lineage_blob,
            f.core_blob,
            f.heavy_blob,
            f.scope_blob,
        )
        for f in files
        if f.facts_blob is not None
    ]
    con.executemany(
        "INSERT INTO file_facts (file_id, sha256, extract_version,"
        " facts_version, payload, lineage, core, heavy, scope)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )


def _insert_connections(
    con: DbConnection, files: list[ScannedFile], ids: dict[str, int]
) -> None:
    rows = [
        (
            ids[f.path],
            c.source_name,
            c.source_kind,
            c.type,
            c.target_name,
            c.target_kind,
            ids.get(c.target_path) if c.target_path else None,
            c.resolution or UNRESOLVED,
            round(c.confidence, 4),
            c.line,
            json.dumps(c.detail, sort_keys=True),
            int(c.derived),
        )
        for f in files
        for c in f.connections
    ]
    con.executemany(
        f"INSERT INTO connections ({_COLUMNS})"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
