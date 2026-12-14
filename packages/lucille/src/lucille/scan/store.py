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
``gdg_limit``; 12 added ``data_relations``, ``lucille.scan.relations``). Each file keeps its extraction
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
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from lucille.scan import flows, metrics, relations, results
from lucille.scan.model import INVERSE_TYPES, UNRESOLVED, Connection, ScannedFile

SCHEMA_VERSION = 12

log = logging.getLogger(__name__)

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
    db_path: Path,
) -> tuple[dict[str, StoredFile], list[tuple[Any, ...]], str | None]:
    """The files and scan history of the database at *db_path*, and why it
    cannot be used (None when it can): missing, another schema version, or
    unreadable. A database of another schema version gives no files (they
    are scanned again) but keeps its history, when its ``scans`` table can
    be read: a lucille that changes the schema does not lose the earlier
    scans."""
    if not db_path.is_file():
        return {}, [], "no database"
    try:
        # as_uri() percent-encodes the path: a raw '#', '?' or '%' would be
        # read as URI syntax and open another file, or none.
        con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            version = con.execute("PRAGMA user_version").fetchone()[0]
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
    except sqlite3.Error as exc:
        return {}, [], f"unreadable: {exc}"
    return files, history, None


def _history(con: sqlite3.Connection) -> list[tuple[Any, ...]]:
    """The ``scans`` rows of a database of another schema version, ``[]``
    when they cannot be read as this one stores them."""
    try:
        return con.execute(
            "SELECT repo_root, mode, started_at, finished_at, lucille_version,"
            " detail_json FROM scans ORDER BY id"
        ).fetchall()
    except sqlite3.Error:
        log.debug("scan history of another schema version not read", exc_info=True)
        return []


def load_copy_members(db_path: Path, tag: str = "") -> dict[str, list[str]]:
    """The ``copy_members`` table of the database at *db_path*: the members
    a copybook of each content (sha256) names, for the rows written under
    *tag* (the lucille that read them). Empty when there is none (a database
    written before the table was added, or unreadable)."""
    prefix = f"{tag}:"
    try:
        con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            rows = con.execute("SELECT sha256, members_json FROM copy_members")
            found = {sha: json.loads(names) for sha, names in rows}
        finally:
            con.close()
    except (sqlite3.Error, ValueError):
        return {}
    return {
        key[len(prefix) :]: [str(n) for n in names]
        for key, names in found.items()
        if key.startswith(prefix) and isinstance(names, list)
    }


def write_database(
    db_path: Path,
    run: ScanRun,
    files: list[ScannedFile],
    history: list[tuple[Any, ...]] | None = None,
    *,
    copy_members: dict[str, list[str]] | None = None,
    members_tag: str = "",
) -> dict[str, Any]:
    """Write a fresh database at *db_path* (replacing any old one only once
    the new one is complete). *history* is the earlier scans' rows,
    *copy_members* the ``copy_members`` rows (sha256 -> member names), stored
    under *members_tag* (``load_copy_members``). Returns ``entry_points``,
    the number stored by kind (``lucille.scan.flows``), ``error``, why none
    could be (None when they were), and the same for the metrics
    (``lucille.scan.metrics``): ``metrics``, the rows stored per table, and
    ``metrics_error``, and the dataflow relations (``lucille.scan.relations``):
    ``data_relations``, the rows stored, and ``relations_error``."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # A unique name per scan: two scans of the same database never share it.
    handle, name = tempfile.mkstemp(
        dir=db_path.parent, prefix=db_path.name + ".", suffix=".tmp"
    )
    os.close(handle)
    tmp = Path(name)
    try:
        con = sqlite3.connect(tmp)
        try:
            # A temporary file, renamed into place only once complete and
            # synced: an interrupted write leaves the old database, so the
            # new one needs no journal on disk and no sync per transaction.
            con.execute("PRAGMA journal_mode = MEMORY")
            con.execute("PRAGMA synchronous = OFF")
            rows = {f"{members_tag}:{k}": v for k, v in (copy_members or {}).items()}
            counts = _fill(con, run, files, history or [], rows)
            results.carry(con, db_path)
            results.create_deferred_indexes(con)
            # derived after the carried field flows, which corroborate edges
            rel_count, rel_error = relations.write_relations(con)
            con.commit()
            counts["data_relations"] = rel_count
            counts["relations_error"] = rel_error
        finally:
            con.close()
        _sync(tmp)
        os.replace(tmp, db_path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return counts


def _sync(path: Path) -> None:
    """Flush *path* to disk, so the file renamed into place is complete."""
    with open(path, "rb+") as handle:
        os.fsync(handle.fileno())


def _fill(
    con: sqlite3.Connection,
    run: ScanRun,
    files: list[ScannedFile],
    history: list[tuple[Any, ...]],
    copy_members: dict[str, list[str]],
) -> dict[str, Any]:
    con.executescript(SCHEMA)
    # the results tables' big indexes come once their rows are carried over
    con.executescript(results.SCHEMA_FIRST)
    con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    con.executemany(
        "INSERT INTO scans (repo_root, mode, started_at, finished_at,"
        " lucille_version, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
        [*history, _run_row(run)],
    )
    ids = _insert_files(con, files)
    _insert_connections(con, files, ids)
    _insert_rules(con, files, ids)
    con.executemany(
        "INSERT INTO copy_members (sha256, members_json) VALUES (?, ?)",
        sorted((sha, json.dumps(names)) for sha, names in copy_members.items()),
    )
    counts, error = flows.write_flows(con)
    root = Path(run.repo_root) if run.repo_root else None
    stored, metrics_error = metrics.write_metrics(
        con, files, root, reached=error is None
    )
    con.commit()
    return {
        "entry_points": dict(counts),
        "error": error,
        "metrics": stored,
        "metrics_error": metrics_error,
    }


def _run_row(run: ScanRun) -> tuple[Any, ...]:
    return (
        run.repo_root,
        run.mode,
        run.started_at,
        run.finished_at,
        run.lucille_version,
        json.dumps(run.detail, sort_keys=True),
    )


def _insert_files(con: sqlite3.Connection, files: list[ScannedFile]) -> dict[str, int]:
    ids: dict[str, int] = {}
    for f in files:
        context = json.loads(f.extract).get("context", "") if f.extract else ""
        cur = con.execute(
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
        assert cur.lastrowid is not None
        ids[f.path] = cur.lastrowid
    return ids


def _insert_rules(
    con: sqlite3.Connection, files: list[ScannedFile], ids: dict[str, int]
) -> None:
    """``business_rules`` (one row per rule, in the order ``lucille.scan.rules``
    lists them) and ``program_metrics`` (one row per program it read)."""
    rules: list[tuple[Any, ...]] = []
    metrics: list[tuple[Any, ...]] = []
    for f in files:
        if not f.rules:
            continue
        file_id = ids[f.path]
        for seq, row in enumerate(f.rules.get("rules", [])):
            text, kind, line, source, paragraph, copybook = row
            rules.append((file_id, seq, kind, text, source, line, paragraph, copybook))
        counts = f.rules.get("counts", {})
        cx = f.rules.get("complexity", {})
        metrics.append(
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
        metrics,
    )


def _insert_connections(
    con: sqlite3.Connection, files: list[ScannedFile], ids: dict[str, int]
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
