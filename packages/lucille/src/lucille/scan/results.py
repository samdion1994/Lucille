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
import sqlite3
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path
from typing import IO, Any

from lucille.cobol.api import RESULTS_TABLE, SCAN_FILL_ENV
from lucille.core import interrupt
from lucille.scan import relations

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
    offset INTEGER,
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


def create_deferred_indexes(con: sqlite3.Connection) -> None:
    """Build :data:`DEFERRED_INDEXES` (a database written with
    :data:`SCHEMA_FIRST`, once its carried rows are in)."""
    for statement in DEFERRED_INDEXES:
        con.execute(statement)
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
    "program, qualified_name, name, level, is_group, record, offset, length, usage,"
    " picture"
)
_FLOW_COLUMNS = (
    "program, source_kind, source, source_field, target_kind, target,"
    " target_field, kind, statement, line, paragraph, guarded, exact"
)


def _has_table(con: sqlite3.Connection, schema: str, table: str) -> bool:
    row = con.execute(
        f"SELECT 1 FROM {schema}.sqlite_master WHERE type = 'table' AND name = ?",  # noqa: S608
        (table,),
    ).fetchone()
    return row is not None


def _stale_paths(con: sqlite3.Connection) -> set[str]:
    """Absolute paths of files whose content or context changed since *previous*."""
    if not (_has_table(con, "previous", "files") and _has_table(con, "main", "scans")):
        return set()
    root_row = con.execute(
        "SELECT repo_root FROM scans ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if root_row is None or not root_row[0]:
        return set()
    root = Path(root_row[0])
    changed = con.execute(
        "SELECT old.path FROM previous.files AS old"
        " LEFT JOIN files AS new ON new.path = old.path"
        " WHERE new.id IS NULL"
        " OR new.sha256 != old.sha256 OR new.context != old.context"
    ).fetchall()
    return {str(root / rel) for (rel,) in changed}


def _carry_file_results(con: sqlite3.Connection) -> None:
    if not _has_table(con, "previous", "file_results"):
        return
    # The two newest per file and analysis: results stored by an
    # older lucille or under settings no longer used do not pile up.
    con.execute(
        "INSERT OR IGNORE INTO file_results"
        " SELECT digest, namespace, path, stamps, facts FROM ("
        "SELECT *, rowid AS age, row_number() OVER (PARTITION BY namespace,"
        " path ORDER BY rowid DESC) AS newest FROM previous.file_results"
        ") WHERE newest <= 2 ORDER BY age"
    )
    stale = _stale_paths(con)
    if stale:
        con.executemany(
            "DELETE FROM file_results WHERE path = ?", [(p,) for p in sorted(stale)]
        )


def _picked(con: sqlite3.Connection, table: str, columns: str) -> str:
    """*columns* of ``previous.{table}``, as a select list: a column an
    older database does not have (``picture`` before schema 9) is ``''``,
    the default it gets now."""
    have = {
        str(row[1])
        for row in con.execute(f"PRAGMA previous.table_info({table})")  # noqa: S608
    }
    return ", ".join(
        f"t.{name}" if name in have else "''"
        for name in (c.strip() for c in columns.split(","))
    )


def carry(con: sqlite3.Connection, previous: Path) -> None:
    """Copy the stored results of the database at *previous* into the new
    one *con* is writing: ``file_results`` rows for unchanged files (each
    proves itself current by its stamps when read), and the ``data_items``
    and ``field_flows`` rows of the files whose content and inputs (``sha256``
    and ``context``) are the same in both."""
    if not previous.is_file():
        return
    try:
        con.commit()
        con.execute("ATTACH DATABASE ? AS previous", (str(previous),))
    except sqlite3.Error:
        log.debug("results of %s not carried over", previous, exc_info=True)
        return
    try:
        _carry_file_results(con)
        same = (
            " FROM previous.{table} AS t"
            " JOIN previous.files AS old ON old.id = t.file_id"
            " JOIN files AS new ON new.path = old.path"
            " AND new.sha256 = old.sha256 AND new.context = old.context"
        )
        for table, columns in (
            ("data_items", _ITEM_COLUMNS),
            ("field_flows", _FLOW_COLUMNS),
        ):
            if not _has_table(con, "previous", table):
                continue
            picked = _picked(con, table, columns)
            con.execute(
                f"INSERT INTO {table} (file_id, {columns})"  # noqa: S608
                f" SELECT new.id, {picked}" + same.format(table=table)
            )
        con.commit()
    except sqlite3.Error:
        con.rollback()
        log.debug("results of %s not carried over", previous, exc_info=True)
    try:
        _carry_scope(con)
        con.commit()
    except sqlite3.Error:
        con.rollback()
        log.debug("scope rows of %s not carried over", previous, exc_info=True)
    con.execute("DETACH DATABASE previous")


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


def _carry_scope(con: sqlite3.Connection) -> None:
    """Copy the scope tables' rows of the files the new database still has
    (a row proves itself current by its stamps when read)."""
    root = con.execute(
        "SELECT repo_root FROM scans ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if root is None or not root[0]:
        return
    con.execute("CREATE TEMP TABLE kept_paths (path TEXT PRIMARY KEY)")
    con.executemany(
        "INSERT OR IGNORE INTO kept_paths VALUES (?)",
        [
            (str(Path(root[0]) / rel),)
            for (rel,) in con.execute("SELECT path FROM files")
        ],
    )
    for table, columns in _SCOPE_TABLES.items():
        if not _has_table(con, "previous", table):
            continue
        kept = {
            "scope_files": "path IN (SELECT path FROM kept_paths)",
            "statement_operands": "statement IN (SELECT id FROM statements)",
        }.get(table, "file IN (SELECT id FROM scope_files)")
        con.execute(
            f"INSERT INTO {table} ({columns}) SELECT {columns}"  # noqa: S608
            f" FROM previous.{table} WHERE {kept}"
        )
    con.execute("DROP TABLE kept_paths")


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


def _stamps_current(raw: str, root: Path) -> bool:
    """Whether every ``(mtime_ns, size)`` stamp in *raw* still holds on disk
    (or the file's content does, when only its mtime moved)."""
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
        if not facts_stamp_holds(str(target), held):
            return False
    return True


def write_tables(db: Path, root: Path, run_id: str | None = None) -> dict[str, Any]:
    """Fill ``data_items`` and ``field_flows`` for the COBOL programs that
    have a current stored result and no rows yet; the rows each table then
    holds. New field flows corroborate dataflow edges, so the relations are
    derived again in the same transaction (``data_relations``,
    ``relations_error``): a reader never sees the flows without them. With
    *run_id*, a database whose last scan is another run's (a later scan
    replaced the file) is left alone: ``{"superseded": True}``."""
    con = sqlite3.connect(db, timeout=30.0)
    try:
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
        # Many rows go in at once: the indexes are built again after them
        # rather than kept up row by row.
        bulk = len(todo) > _BULK_FILES
        if bulk:
            for statement in _TABLE_INDEXES:
                con.execute(f"DROP INDEX IF EXISTS {_index_name(statement)}")
        try:
            added = _insert_table_rows(con, todo, root)
        finally:
            # also when an earlier write was stopped before it built them
            for statement in _TABLE_INDEXES:
                con.execute(statement.replace("INDEX", "INDEX IF NOT EXISTS", 1))
        counts: dict[str, Any] = {
            table: con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: S608
            for table in ("data_items", "field_flows")
        }
        if added:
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


def _insert_table_rows(
    con: sqlite3.Connection, todo: list[tuple[int, str]], root: Path
) -> int:
    """The ``data_items`` and ``field_flows`` rows of each (file id, path)
    of *todo* that has a current stored result; the field flows added."""
    added = 0
    for file_id, rel in todo:
        rows = con.execute(
            "SELECT stamps, facts FROM file_results WHERE path = ? AND namespace = 'scan'"
            " ORDER BY rowid DESC LIMIT 1",
            (str(root / rel),),
        ).fetchall()
        if not rows or not _stamps_current(rows[0][0], root):
            continue
        for report in _lineage_reports(_stored(rows[0][1])):
            con.executemany(
                f"INSERT INTO data_items (file_id, {_ITEM_COLUMNS})"  # noqa: S608
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                _item_rows(file_id, report),
            )
            flows = _flow_rows(file_id, report, rel)
            con.executemany(
                f"INSERT INTO field_flows (file_id, {_FLOW_COLUMNS})"  # noqa: S608
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                flows,
            )
            added += len(flows)
    return added


def _copybook_args(db: Path, root: Path) -> list[str]:
    """``--copybook-path DIR`` for each folder of the checkout's copybooks:
    the scan resolves COPY against them itself, so the stored fields include
    what the copybooks declare (with no flag the commands expand no copybook
    at all). When the project config names its own folders they come first,
    in their order, and the checkout's other copybook folders follow: a
    folder added after ``lu init`` wrote the list used to be left out, and
    its copybooks' fields with it."""
    configured = _configured_folders(root)
    if configured is None:
        return []
    try:
        con = sqlite3.connect(db, timeout=30.0)
        try:
            rows = con.execute(
                "SELECT path FROM files WHERE kind = 'copybook' AND language = 'cobol'"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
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
    return [f"--copybook-path={folder}" for folder in folders]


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
    db: Path, copybooks: list[str] | None = None
) -> tuple[list[list[str]], list[list[str]]]:
    """The commands whose per-file results the scan stores, run as a user
    would run them from the checkout (so config and paths are the same):
    those started at once, and those started when the last of the first
    ones has ended. ``change-scope`` is that last one: it keeps each
    program's call-graph part as it goes, so ``copybook-impact`` after it
    parses only the programs whose part it could not keep."""
    cobol = [sys.executable, "-P", "-m", "lucille", "cobol", "analyze"]
    cache = ["--cache-dir", str(db.resolve()), *(copybooks or [])]
    return (
        [
            [*cobol, "reach", "--all-paths", FILL_FIELD, ".", "--store-only", *cache],
            [*cobol, "change-scope", FILL_FIELD, "--root", ".", *cache],
        ],
        [[*cobol, "copybook-impact", FILL_FIELD, ".", *cache]],
    )


def _read_stderr(handle: IO[bytes]) -> str:
    try:
        handle.seek(0)
        return handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    finally:
        handle.close()


def _is_expected_fill_exit(command: list[str], rc: int, stderr_text: str) -> bool:
    """Whether *rc* is an expected exit status for a fill probe command."""
    if rc == 0:
        return True
    sub = command[6] if len(command) > 6 else ""
    if sub == "reach" and rc == 2 and FILL_FIELD in stderr_text:
        return True
    return sub == "change-scope" and rc == 1 and not stderr_text.strip()


class _Fill:
    """The fill's commands as they run from *root*; :attr:`error` is why the
    last one that failed to run did (None when all ran)."""

    def __init__(self, root: Path, env: dict[str, str] | None = None) -> None:
        self.root = root
        self.env = env
        self.error: str | None = None
        self.deadline = time.monotonic() + FILL_TIMEOUT
        #: every command started and not yet waited for
        self.running: list[tuple[list[str], subprocess.Popen[bytes], IO[bytes]]] = []

    def start(
        self, commands: list[list[str]]
    ) -> list[tuple[list[str], subprocess.Popen[bytes], IO[bytes]]]:
        """Start *commands*; each is added to :attr:`running` as soon as it
        runs (so a stop part way through still finds it) and returned."""
        running: list[tuple[list[str], subprocess.Popen[bytes], IO[bytes]]] = []
        for command in commands:
            err_file = tempfile.TemporaryFile()
            try:
                with interrupt.deferred():  # started means tracked
                    process = self._start(command, err_file)
            except OSError as exc:
                err_file.close()
                self.error = f"{' '.join(command[4:7])}: {exc}"
                continue
            running.append((command, process, err_file))
        return running

    def _start(
        self, command: list[str], err_file: IO[bytes]
    ) -> subprocess.Popen[bytes]:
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
        return process

    def wait(
        self,
        command: list[str],
        process: subprocess.Popen[bytes],
        err_file: IO[bytes],
    ) -> None:
        try:
            rc = process.wait(timeout=max(0.0, self.deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            err_file.close()
            self.error = (
                f"{' '.join(command[4:7])}: still running after {FILL_TIMEOUT:.0f} s"
            )
            return
        stderr_text = _read_stderr(err_file)
        if not _is_expected_fill_exit(command, rc, stderr_text):
            first_line = (
                stderr_text.strip().splitlines()[0] if stderr_text.strip() else ""
            )
            suffix = f" ({first_line})" if first_line else ""
            self.error = f"{' '.join(command[4:7])}: exited {rc}{suffix}"


def _has_cobol_programs(db: Path) -> bool:
    """Whether the scan at *db* found a COBOL program (True when it cannot
    tell: the commands then say what is wrong)."""
    try:
        con = sqlite3.connect(db, timeout=30.0)
        try:
            row = con.execute(
                "SELECT 1 FROM files WHERE language = 'cobol' AND kind = 'program'"
                " LIMIT 1"
            ).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        log.debug("programs of %s not read", db, exc_info=True)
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
        err_file.close()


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


def fill(root: Path, db: Path, run_id: str | None = None) -> dict[str, Any]:
    """Store every COBOL program's results in the database at *db* (scanned
    from *root*): run the commands of :func:`_commands` with the database as
    their cache, then write the plain tables (with *run_id*, only while the
    database is still that scan's: :func:`write_tables`). Returns the rows
    per table and ``error``, why a command could not run (None when all
    did)."""
    if not _has_cobol_programs(db):
        # Nothing to store: the commands would only report "no COBOL program".
        return {"data_items": 0, "field_flows": 0, "error": None}
    copybooks = _copybook_args(db, root)
    first, then = _commands(db, copybooks)
    # The folders found are passed in path order: each program takes the
    # member nearest it, as its ``includes`` row does, not the first
    # folder's namesake. A configured copybook_path keeps its own order: a
    # folder found besides it must not change which member supplies fields.
    nearest = copybooks and not _configured_folders(root)
    # The commands may keep the database open while they run: this scan
    # holds it, so nothing replaces it meanwhile (``reusing_cache_connections``).
    env = {**os.environ, SCAN_FILL_ENV: "1"}
    if nearest:
        env["LUCILLE_COPYBOOK_ORDER"] = "nearest"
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
    error = run.error
    try:
        counts: dict[str, Any] = dict(write_tables(db, root, run_id=run_id))
    except (sqlite3.Error, ValueError) as exc:
        counts = {}
        error = error or f"results not stored: {exc}"
    return {**counts, "error": error}
