"""Tests for PostgreSQL scan database support (unit, fake-PG parity, and optional live PG)."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from lucille.core.db import (
    DB_URL_ENV,
    POSTGRES_INSTALL_HINT,
    DatabaseError,
    PostgresConnection,
    PostgresUnavailableError,
    get_schema_version,
    has_table,
    list_relations,
    list_tables,
    table_columns,
    upsert_file_results,
)
from lucille.scan import (
    cli as scan_cli,
)
from lucille.scan import (
    db as scan_db,
)
from lucille.scan import (
    entry_points,
    map_cli,
    metrics_cli,
    reachability,
    runner,
    store,
)
from lucille.scan.testdata import plan as testdata_plan
from lucille.workspace import api as workspace_api

# ---------------------------------------------------------------------------
# Sample multi-language COBOL + JCL repository used by parity & live PG tests
# ---------------------------------------------------------------------------

_SAMPLE_MAIN_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAYMAIN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-AMT     PIC 9(5) VALUE 100.
       01  WS-TOTAL   PIC 9(7) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-AMT > 0
               COMPUTE WS-TOTAL = WS-AMT * 2
               CALL 'PAYSUB' USING WS-TOTAL
           END-IF
           STOP RUN.
"""

_SAMPLE_SUB_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAYSUB.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-TOTAL   PIC 9(7).
       PROCEDURE DIVISION USING LK-TOTAL.
       SUB-PARA.
           ADD 1 TO LK-TOTAL
           GOBACK.
"""

_SAMPLE_ORPHAN_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAYDEAD.
       PROCEDURE DIVISION.
       DEAD-PARA.
           STOP RUN.
"""

_SAMPLE_JCL = """\
//PAYJOB   JOB (ACCT),'PAYROLL',CLASS=A
//STEP1    EXEC PGM=PAYMAIN
//SYSPRINT DD SYSOUT=*
"""


def _write_sample_repo(root: Path) -> Path:
    repo = root / "sample_repo"
    (repo / "src").mkdir(parents=True)
    (repo / "jcl").mkdir(parents=True)
    (repo / "src" / "PAYMAIN.cbl").write_text(_SAMPLE_MAIN_CBL, encoding="utf-8")
    (repo / "src" / "PAYSUB.cbl").write_text(_SAMPLE_SUB_CBL, encoding="utf-8")
    (repo / "src" / "PAYDEAD.cbl").write_text(_SAMPLE_ORPHAN_CBL, encoding="utf-8")
    (repo / "jcl" / "PAYJOB.jcl").write_text(_SAMPLE_JCL, encoding="utf-8")
    return repo


# ---------------------------------------------------------------------------
# Lightweight SQLite-backed fake psycopg driver for offline PG parity tests
# ---------------------------------------------------------------------------


def _pg_params_to_sqlite(sql: str) -> str:
    return sql.replace("%s", "?").replace("%%", "%")


def _pg_ddl_to_sqlite(sql: str) -> str:
    out = re.sub(
        r"\bGENERATED\s+BY\s+DEFAULT\s+AS\s+IDENTITY\b", "", sql, flags=re.IGNORECASE
    )
    out = re.sub(r"\bDOUBLE\s+PRECISION\b", "REAL", out, flags=re.IGNORECASE)
    # SQLite's INTEGER is 64-bit already, and only it makes ``id`` the rowid
    out = re.sub(r"\bBIGINT\b", "INTEGER", out, flags=re.IGNORECASE)
    out = re.sub(r"\bBYTEA\b", "BLOB", out, flags=re.IGNORECASE)
    out = re.sub(r"\bIS\s+NOT\s+DISTINCT\s+FROM\b", "IS", out, flags=re.IGNORECASE)
    out = re.sub(r",\s*seq\s*=\s*DEFAULT\b", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\s+ON\s+COMMIT\s+DROP\b", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\s+CASCADE\s*$", "", out, flags=re.IGNORECASE)
    return out


class _FakePgCursor:
    def __init__(self, conn: _FakePgConn) -> None:
        self._conn = conn
        self._inner: sqlite3.Cursor | None = None
        self._rows: list[tuple[Any, ...]] | None = None
        self.description: Any = None
        self.rowcount: int = -1

    def _set_canned(
        self, rows: list[tuple[Any, ...]], cols: tuple[str, ...] = ("val",)
    ) -> None:
        self._inner = None
        self._rows = list(rows)
        self.description = [(c,) for c in cols]
        self.rowcount = len(rows)

    def execute(self, sql: str, params: Any = None) -> None:
        conn = self._conn
        upper = sql.strip().rstrip(";").upper()
        if conn.in_snapshot and upper.startswith(
            ("SAVEPOINT", "RELEASE SAVEPOINT", "ROLLBACK TO SAVEPOINT")
        ):
            # inside a read snapshot: savepoints, as on a real server
            conn.executed.append(sql)
            if upper.startswith("ROLLBACK TO"):
                conn.aborted = False
            elif conn.aborted:
                raise RuntimeError("current transaction is aborted")
            self._set_canned([])
            return
        if conn.aborted and upper != "COMMIT":
            # a failed statement ends every later one until a rollback
            conn.executed.append(sql)
            raise RuntimeError("current transaction is aborted")
        try:
            self._execute(sql, params)
        except Exception:
            if conn.in_snapshot:
                conn.aborted = True
            raise

    def _execute(self, sql: str, params: Any = None) -> None:
        self._conn.executed.append(sql)
        stripped = sql.strip().rstrip(";")
        upper = stripped.upper()

        # PostgreSQL has neither PRAGMA nor sqlite_master: a reader that
        # still asks SQLite's catalogue must fail here as on a real server
        if upper.startswith("PRAGMA") or "SQLITE_MASTER" in upper:
            raise RuntimeError(f"syntax error at or near: {stripped[:40]}")

        # Session / transaction / sequence control statements
        if upper.startswith("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY"):
            self._conn.read_only = True
            self._set_canned([])
            return
        if upper.startswith("SET LOCK_TIMEOUT"):
            self._conn.lock_timeout = stripped.split("=", 1)[1].strip()
            self._set_canned([])
            return
        if upper.startswith("BEGIN ISOLATION LEVEL REPEATABLE READ") or upper in (
            "COMMIT",
        ):
            # a read snapshot: SQLite reads one file already
            self._conn.snapshots.append(upper.split()[0])
            self._conn.in_snapshot = upper != "COMMIT"
            self._conn.aborted = False
            self._set_canned([])
            return
        if upper == "SELECT CURRENT_SCHEMA()":
            self._set_canned([(self._conn.current_schema,)], ("current_schema",))
            return
        if upper.startswith("SELECT SETVAL("):
            self._set_canned([(1,)], ("setval",))
            return

        # Schema management
        m = re.match(r'^CREATE\s+SCHEMA\s+"?([^"\s]+)"?$', stripped, re.IGNORECASE)
        if m:
            if self._conn.server.deny_create_schema:
                raise RuntimeError("permission denied for database")
            self._conn.server.create_schema(m.group(1))
            self._set_canned([])
            return
        m = re.match(
            r'^SET\s+LOCAL\s+search_path\s+TO\s+"?([^"\s]+)"?$',
            stripped,
            re.IGNORECASE,
        )
        if m:
            self._conn.switch_schema(m.group(1))
            self._set_canned([])
            return
        m = re.match(
            r'^ALTER\s+(?:TABLE|VIEW)\s+"?([^".\s]+)"?\."?([^"\s]+)"?\s+SET\s+SCHEMA\s+"?([^"\s]+)"?$',
            stripped,
            re.IGNORECASE,
        )
        if m:
            self._conn.moved_objects.append((m.group(1), m.group(2), m.group(3)))
            self._set_canned([])
            return
        m = re.match(r'^DROP\s+SCHEMA\s+"?([^"\s]+)"?$', stripped, re.IGNORECASE)
        if m:
            self._conn.finalize_swap(m.group(1))
            self._set_canned([])
            return

        # information_schema / pg_catalog metadata queries
        if self._try_catalog_query(stripped, params):
            return

        # Standard SQL translated back to SQLite
        translated = _pg_ddl_to_sqlite(_pg_params_to_sqlite(sql))
        if self._conn.current_schema == "public":
            translated = translated.replace('"public".', "")
        cur = self._conn.active_sqlite().cursor()
        if params is not None:
            cur.execute(translated, params)
        else:
            cur.execute(translated)
        self._inner = cur
        self._rows = None
        self.description = cur.description
        self.rowcount = cur.rowcount

    def _try_catalog_query(self, stripped: str, params: Any) -> bool:
        p = tuple(params) if params else ()
        if "information_schema.tables" in stripped:
            schema = (
                p[0] if "table_schema = %s" in stripped else self._conn.current_schema
            )
            types = ("table", "view") if "'VIEW'" in stripped else ("table",)
            db = self._conn.sqlite_for_schema(schema)
            if db is None:
                self._set_canned([])
                return True
            placeholders = ", ".join("?" for _ in types)
            if "table_name = %s" in stripped:
                tbl = p[-1]
                rows = db.execute(
                    f"SELECT 1 FROM sqlite_master WHERE type IN ({placeholders}) AND name = ?",
                    (*types, tbl),
                ).fetchall()
                self._set_canned(rows, ("exists",))
                return True
            if "table_type FROM" in stripped:
                rows = db.execute(
                    f"SELECT name, CASE type WHEN 'view' THEN 'VIEW' ELSE 'BASE TABLE' END"
                    f" FROM sqlite_master WHERE type IN ({placeholders})",
                    types,
                ).fetchall()
                self._set_canned(rows, ("table_name", "table_type"))
                return True
            rows = db.execute(
                f"SELECT name FROM sqlite_master WHERE type IN ({placeholders})",
                types,
            ).fetchall()
            self._set_canned(rows, ("table_name",))
            return True

        if "information_schema.columns" in stripped:
            if "table_schema = %s" in stripped:
                schema, tbl = str(p[0]), str(p[1])
            else:
                schema, tbl = self._conn.current_schema, str(p[0])
            db = self._conn.sqlite_for_schema(schema)
            if db is None:
                self._set_canned([])
                return True
            rows = [
                (r[1],) for r in db.execute(f'PRAGMA table_info("{tbl}")').fetchall()
            ]
            self._set_canned(rows, ("column_name",))
            return True

        if "FROM pg_tables" in stripped and "pg_temp" in stripped:
            tbl = str(p[0])
            rows = (
                self._conn.active_sqlite()
                .execute(
                    "SELECT 1 FROM sqlite_temp_master WHERE type = 'table' AND name = ?",
                    (tbl,),
                )
                .fetchall()
            )
            self._set_canned(rows, ("exists",))
            return True

        if "FROM pg_attribute" in stripped and "pg_temp" in stripped:
            tbl = str(p[0])
            rows = [
                (r[1],)
                for r in self._conn.active_sqlite()
                .execute(f'PRAGMA temp.table_info("{tbl}")')
                .fetchall()
            ]
            self._set_canned(rows, ("attname",))
            return True

        return False

    def executemany(self, sql: str, seq: Any) -> None:
        self._conn.executed.append(sql)
        translated = _pg_ddl_to_sqlite(_pg_params_to_sqlite(sql))
        cur = self._conn.active_sqlite().cursor()
        cur.executemany(translated, seq)
        self._inner = cur
        self._rows = None
        self.description = cur.description
        self.rowcount = cur.rowcount

    def fetchone(self) -> Any:
        if self._rows is not None:
            return self._rows.pop(0) if self._rows else None
        assert self._inner is not None
        return self._inner.fetchone()

    def fetchall(self) -> list[Any]:
        if self._rows is not None:
            out = list(self._rows)
            self._rows.clear()
            return out
        assert self._inner is not None
        return self._inner.fetchall()

    def fetchmany(self, size: int = 1) -> list[Any]:
        if self._rows is not None:
            out = self._rows[:size]
            del self._rows[:size]
            return out
        assert self._inner is not None
        return self._inner.fetchmany(size)

    def close(self) -> None:
        if self._inner is not None:
            self._inner.close()


class _FakePgConn:
    def __init__(self, server: _FakePgServer, *, autocommit: bool = False) -> None:
        self.server = server
        self.autocommit = autocommit
        self.read_only = False
        self.lock_timeout = ""
        self.snapshots: list[str] = []
        self.in_snapshot = False
        self.aborted = False
        self.current_schema = "public"
        self.executed: list[str] = []
        self.moved_objects: list[tuple[str, str, str]] = []
        self._active: sqlite3.Connection = self._open_schema_conn("public")
        self._staged_from: str | None = None

    def _open_schema_conn(self, schema: str) -> sqlite3.Connection:
        path = self.server.schema_path(schema)
        con = sqlite3.connect(path)
        if schema != "public" and self.server.schema_path("public").is_file():
            con.execute(
                f"ATTACH DATABASE '{self.server.schema_path('public')}' AS \"public\""
            )
        return con

    def active_sqlite(self) -> sqlite3.Connection:
        return self._active

    def sqlite_for_schema(self, schema: str) -> sqlite3.Connection | None:
        if schema == self.current_schema:
            return self._active
        path = self.server.schema_path(schema)
        if not path.is_file():
            return None
        return sqlite3.connect(path)

    def switch_schema(self, schema: str) -> None:
        self._active.commit()
        self._active.close()
        self.current_schema = schema
        self._staged_from = schema
        self._active = self._open_schema_conn(schema)

    def finalize_swap(self, stage_schema: str) -> None:
        self._active.commit()
        staged = {
            str(name)
            for (name,) in self._active.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
                " AND name NOT LIKE 'sqlite_%'"
            )
        }
        moved = {
            obj
            for src, obj, dst in self.moved_objects
            if src == stage_schema and dst != stage_schema
        }
        # every staged table and view must be moved before the schema goes
        assert staged <= moved, f"not moved out of {stage_schema}: {staged - moved}"
        self._active.close()
        stage_file = self.server.schema_path(stage_schema)
        public_file = self.server.schema_path("public")
        shutil.move(str(stage_file), str(public_file))
        self.current_schema = "public"
        self._staged_from = None
        self._active = self._open_schema_conn("public")

    @property
    def info(self) -> Any:
        """libpq's transaction status: INERROR 3, INTRANS 2, IDLE 0."""
        if self.aborted:
            status = 3
        elif self.in_snapshot or not self.autocommit:
            status = 2
        else:
            status = 0
        return SimpleNamespace(transaction_status=status)

    def cursor(self) -> _FakePgCursor:
        return _FakePgCursor(self)

    def commit(self) -> None:
        self._active.commit()

    def rollback(self) -> None:
        self._active.rollback()

    def close(self) -> None:
        self._active.close()


class _FakePgServer:
    def __init__(self, root: Path, *, deny_create_schema: bool = False) -> None:
        self.root = root / "fake_pg"
        self.root.mkdir(parents=True, exist_ok=True)
        self.deny_create_schema = deny_create_schema
        self.connections: list[_FakePgConn] = []

    def schema_path(self, schema: str) -> Path:
        return self.root / f"{schema}.sqlite"

    def create_schema(self, schema: str) -> None:
        con = sqlite3.connect(self.schema_path(schema))
        con.close()

    def connect(
        self, dsn: str, *, autocommit: bool = False, connect_timeout: int = 30
    ) -> _FakePgConn:
        del dsn, connect_timeout
        conn = _FakePgConn(self, autocommit=autocommit)
        self.connections.append(conn)
        return conn


# ---------------------------------------------------------------------------
# 1. Missing optional extra (lucille[postgres]) handling & password redaction
# ---------------------------------------------------------------------------


def test_missing_psycopg_raises_clear_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(sys.modules, "psycopg", None)
    dsn = "postgresql://alice:topsecret@db.example.com:5432/lucille"

    with pytest.raises(PostgresUnavailableError, match=r"lucille\[postgres\]"):
        scan_db.connect(dsn)

    with pytest.raises(PostgresUnavailableError, match=r"lucille\[postgres\]"):
        scan_db.db_exists(dsn)

    # CLI commands exit 2 with install hint and never leak the password
    repo = _write_sample_repo(tmp_path)
    for call in (
        lambda: scan_cli.main([str(repo), "--db", dsn]),
        lambda: map_cli.entry_points_main(["--repo", str(repo), "--db", dsn]),
        lambda: metrics_cli.main(["--repo", str(repo), "--db", dsn]),
        lambda: workspace_api.floorplan_main(
            ["build", str(repo), "--db", dsn, "--out", str(tmp_path / "fp")]
        ),
    ):
        assert call() == 2
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert "topsecret" not in combined
        assert POSTGRES_INSTALL_HINT in combined or "lucille[postgres]" in combined


def test_db_exists_and_connect_error_handling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # SQLite path: connect rw + ro + db_exists
    sqlite_file = tmp_path / "s.db"
    assert scan_db.db_exists(sqlite_file) is False
    con_rw = scan_db.connect(sqlite_file, readonly=False)
    con_rw.execute("CREATE TABLE t (x INTEGER)")
    con_rw.commit()
    con_rw.close()
    assert scan_db.db_exists(sqlite_file) is True
    con_ro = scan_db.connect(sqlite_file, readonly=True)
    assert con_ro.execute("SELECT COUNT(*) FROM t").fetchone() == (0,)
    con_ro.close()

    # Postgres unreachable -> db_exists returns False, connect redacts password
    class _BrokenPsycopg:
        @staticmethod
        def connect(*_a: Any, **_kw: Any) -> Any:
            raise OSError("connection refused")

    monkeypatch.setitem(sys.modules, "psycopg", _BrokenPsycopg())
    dsn = "postgresql://bob:s3cr3t@127.0.0.1:1/nope"
    assert scan_db.db_exists(dsn) is False
    with pytest.raises(DatabaseError) as exc_info:
        scan_db.connect(dsn)
    assert "s3cr3t" not in str(exc_info.value)
    assert "bob:***@127.0.0.1:1/nope" in str(exc_info.value)

    # Postgres readonly SET failure closes connection cleanly
    closed: list[bool] = []

    class _FailReadonlyConn:
        def cursor(self) -> Any:
            class _C:
                def execute(self, *_a: Any, **_kw: Any) -> None:
                    raise RuntimeError("readonly failed")

            return _C()

        def close(self) -> None:
            closed.append(True)

    class _FailReadonlyPsycopg:
        @staticmethod
        def connect(*_a: Any, **_kw: Any) -> Any:
            return _FailReadonlyConn()

    monkeypatch.setitem(sys.modules, "psycopg", _FailReadonlyPsycopg())
    with pytest.raises(DatabaseError, match="readonly failed"):
        scan_db.connect(dsn, readonly=True)
    assert closed == [True]

    # Postgres db_exists table probe failure closes connection and returns False
    probe_closed: list[bool] = []

    class _FailProbeConn:
        def __init__(self) -> None:
            self.calls = 0

        def cursor(self) -> Any:
            conn = self

            class _C:
                def execute(self, *_a: Any, **_kw: Any) -> None:
                    conn.calls += 1
                    if conn.calls > 1:
                        raise RuntimeError("table probe failed")

            return _C()

        def close(self) -> None:
            probe_closed.append(True)

    class _FailProbePsycopg:
        @staticmethod
        def connect(*_a: Any, **_kw: Any) -> Any:
            return _FailProbeConn()

    monkeypatch.setitem(sys.modules, "psycopg", _FailProbePsycopg())
    assert scan_db.db_exists(dsn) is False
    assert probe_closed == [True]


# ---------------------------------------------------------------------------
# 2. Full end-to-end parity tests via fake PostgreSQL server (both write modes)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("deny_create_schema", [False, True])
def test_postgres_end_to_end_scan_and_readers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    deny_create_schema: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    server = _FakePgServer(tmp_path, deny_create_schema=deny_create_schema)
    monkeypatch.setitem(sys.modules, "psycopg", server)
    monkeypatch.delenv(DB_URL_ENV, raising=False)

    repo = _write_sample_repo(tmp_path)
    dsn = "postgresql://lucille:pw@localhost:5432/testdb"

    assert scan_db.db_exists(dsn) is False

    # 1. Initial full scan via runner.scan_repository()
    summary = runner.scan_repository(repo, dsn, store_results=False)
    assert len(summary.files) >= 4
    assert summary.db_path == "postgresql://lucille:***@localhost:5432/testdb"
    assert scan_db.db_exists(dsn) is True

    # Verify schema version, tables, views, and data via read-only connection
    con = scan_db.connect(dsn, readonly=True)
    try:
        assert isinstance(con, PostgresConnection)
        assert get_schema_version(con) == store.SCHEMA_VERSION
        tables = list_tables(con)
        assert {
            "scans",
            "files",
            "connections",
            "entry_points",
            "file_results",
        } <= tables
        relations = list_relations(con)
        assert {"connections_all", "entry_point_members"} <= relations
        assert "seq" in table_columns(con, "file_results")

        # Entry points & reachability (uses PG WITH RECURSIVE CTE, no TEMP TABLE)
        graph = entry_points.load_graph(con)
        assert len(graph.files) >= 4
        reached = reachability.reached_file_ids(con)
        assert reached is not None
        assert len(reached) >= 2  # PAYJOB -> PAYMAIN -> PAYSUB; PAYDEAD unreachable
    finally:
        con.close()

    # 2. Upsert file_results row and verify carry across incremental replacement
    main_file = str(repo / "src" / "PAYMAIN.cbl")
    wcon = scan_db.connect(dsn, readonly=False)
    try:
        with wcon:
            upsert_file_results(wcon, "d1", "test-ns", main_file, "{}", b"blob-1")
            upsert_file_results(wcon, "d1", "test-ns", main_file, "{}", b"blob-2")
    finally:
        wcon.close()

    summary2 = runner.scan_repository(repo, dsn, incremental=True, store_results=False)
    assert summary2.mode == "incremental"
    assert summary2.detail["reused"] >= 4

    con2 = scan_db.connect(dsn, readonly=True)
    try:
        assert con2.execute("SELECT COUNT(*) FROM scans").fetchone()[0] == 2
        assert has_table(con2, "scope_files")
        assert (
            con2.execute(
                "SELECT facts FROM file_results WHERE digest = ?", ("d1",)
            ).fetchone()[0]
            == b"blob-2"
        )
        assert testdata_plan.load(con2, repo) is not None
    finally:
        con2.close()

    # 3. CLI readers: entry-points, call-tree, metrics, floorplan, docs
    assert (
        map_cli.entry_points_main(
            ["--repo", str(repo), "--db", dsn, "--format", "json"]
        )
        == 0
    )
    assert "PAYJOB" in capsys.readouterr().out

    assert (
        map_cli.call_tree_main(
            ["--all", "--repo", str(repo), "--db", dsn, "--format", "json"]
        )
        == 0
    )
    assert "PAYMAIN" in capsys.readouterr().out

    assert metrics_cli.main(["--repo", str(repo), "--db", dsn, "--format", "json"]) == 0
    assert "PAYMAIN" in capsys.readouterr().out

    assert (
        metrics_cli.main(
            ["--repo", str(repo), "--db", dsn, "--unreachable", "--format", "json"]
        )
        == 0
    )
    assert "PAYDEAD" in capsys.readouterr().out

    fp_out = tmp_path / "floorplan"
    assert (
        workspace_api.floorplan_main(
            ["build", str(repo), "--db", dsn, "--out", str(fp_out)]
        )
        == 0
    )
    assert (fp_out / "index.html").is_file()

    docs_out = tmp_path / "docs"
    assert (
        workspace_api.docs_main([str(repo), "--db", dsn, "--out", str(docs_out)]) == 0
    )
    assert (docs_out / "index.md").is_file()


def test_postgres_target_guard_refuses_a_foreign_lucille_named_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _FakePgServer(tmp_path)
    con = sqlite3.connect(server.schema_path("public"))
    try:
        con.execute("CREATE VIEW program_overview AS SELECT 1 AS x")
        con.commit()
    finally:
        con.close()
    monkeypatch.setitem(sys.modules, "psycopg", server)
    with pytest.raises(store.ForeignTablesError, match="program_overview") as exc:
        store.check_postgres_target("postgresql://u@h/db")
    assert "tables or views" in str(exc.value)


# ---------------------------------------------------------------------------
# 3. Optional real PostgreSQL integration test (runs when LUCILLE_TEST_PG_URL set)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not os.environ.get("LUCILLE_TEST_PG_URL"),
    reason="Set LUCILLE_TEST_PG_URL=postgresql://... with lucille[postgres] installed",
)
def test_live_postgres_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dsn = os.environ["LUCILLE_TEST_PG_URL"]
    repo = _write_sample_repo(tmp_path)

    # Full scan (with store_results=True to exercise results.write_tables on PG)
    summary = runner.scan_repository(repo, dsn, store_results=True)
    assert len(summary.files) >= 4
    assert scan_db.db_exists(dsn) is True

    # Incremental scan on real PostgreSQL (staging schema swap or in-schema fallback)
    summary2 = runner.scan_repository(repo, dsn, incremental=True, store_results=True)
    assert summary2.mode == "incremental"
    assert summary2.detail["reused"] >= 4

    # Exercise all readers against real PostgreSQL
    assert (
        map_cli.entry_points_main(
            ["--repo", str(repo), "--db", dsn, "--format", "json"]
        )
        == 0
    )
    assert "PAYJOB" in capsys.readouterr().out

    assert (
        map_cli.call_tree_main(
            ["--all", "--repo", str(repo), "--db", dsn, "--format", "json"]
        )
        == 0
    )
    assert "PAYMAIN" in capsys.readouterr().out

    assert metrics_cli.main(["--repo", str(repo), "--db", dsn, "--format", "json"]) == 0
    assert "PAYMAIN" in capsys.readouterr().out

    assert (
        metrics_cli.main(
            ["--repo", str(repo), "--db", dsn, "--unreachable", "--format", "json"]
        )
        == 0
    )
    assert "PAYDEAD" in capsys.readouterr().out

    out_dir = tmp_path / "floorplan"
    assert (
        workspace_api.floorplan_main(
            ["build", str(repo), "--db", dsn, "--out", str(out_dir)]
        )
        == 0
    )
    assert (out_dir / "index.html").is_file()

    docs_dir = tmp_path / "docs"
    assert (
        workspace_api.docs_main([str(repo), "--db", dsn, "--out", str(docs_dir)]) == 0
    )
    assert (docs_dir / "index.md").is_file()

    # Upsert file_results directly + verify carry across another incremental scan
    main_file = str(repo / "src" / "PAYMAIN.cbl")
    wcon = scan_db.connect(dsn, readonly=False)
    try:
        with wcon:
            upsert_file_results(wcon, "live-d1", "live-ns", main_file, "{}", b"live")
    finally:
        wcon.close()

    summary3 = runner.scan_repository(repo, dsn, incremental=True, store_results=True)
    assert summary3.detail["reused"] >= 4

    con = scan_db.connect(dsn, readonly=True)
    try:
        assert con.execute("SELECT COUNT(*) FROM scans").fetchone()[0] >= 3
        assert (
            con.execute(
                "SELECT facts FROM file_results WHERE digest = ?", ("live-d1",)
            ).fetchone()[0]
            == b"live"
        )
        assert testdata_plan.load(con, repo) is not None
    finally:
        con.close()
