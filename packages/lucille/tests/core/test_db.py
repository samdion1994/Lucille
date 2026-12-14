"""Unit tests for lucille.core.db (dialect translation, URL resolution, adapters)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from lucille.core import db as core_db
from lucille.core.db import (
    DB_URL_ENV,
    POSTGRES,
    SCHEMA_META_TABLE,
    SQLITE,
    DatabaseError,
    DbRow,
    PostgresConnection,
    PostgresCursor,
    configured_db,
    dialect_of,
    exec_script,
    get_schema_version,
    has_table,
    insert_returning_id,
    is_postgres,
    is_postgres_url,
    list_relations,
    list_tables,
    quote_ident,
    redact_db_url,
    resolve_db,
    set_schema_version,
    split_sql_statements,
    sync_identity,
    table_columns,
    translate_ddl,
    translate_sql,
    upsert_file_results,
)


class _FakeInfo:
    def __init__(self, status: int = 0) -> None:
        self.transaction_status = status


class _FakePsycopgCursor:
    """Minimal psycopg-like cursor recording executed SQL and yielding canned rows."""

    def __init__(
        self,
        log: list[tuple[str, Any]],
        *,
        rows: list[tuple[Any, ...]] | None = None,
        description: list[tuple[str, ...]] | None = None,
        rowcount: int = 0,
        fail_on: str | None = None,
    ) -> None:
        self._log = log
        self._rows = list(rows or [])
        self.description = description
        self.rowcount = rowcount
        self._fail_on = fail_on
        self.closed = False

    def execute(self, sql: str, params: Any = None) -> None:
        if self._fail_on == "execute":
            raise RuntimeError("boom execute")
        self._log.append((sql, params))

    def executemany(self, sql: str, seq: Any) -> None:
        if self._fail_on == "executemany":
            raise RuntimeError("boom executemany")
        self._log.append((sql, list(seq)))

    def fetchone(self) -> Any:
        if self._fail_on == "fetchone":
            raise RuntimeError("boom fetchone")
        return self._rows.pop(0) if self._rows else None

    def fetchall(self) -> list[Any]:
        if self._fail_on == "fetchall":
            raise RuntimeError("boom fetchall")
        out = list(self._rows)
        self._rows.clear()
        return out

    def fetchmany(self, size: int = 1) -> list[Any]:
        if self._fail_on == "fetchmany":
            raise RuntimeError("boom fetchmany")
        out = self._rows[:size]
        del self._rows[:size]
        return out

    def close(self) -> None:
        if self._fail_on == "close":
            raise RuntimeError("boom close")
        self.closed = True


class _FakePsycopgConnection:
    """Minimal psycopg-like connection with queued cursor responses."""

    def __init__(
        self,
        *,
        responses: list[tuple[list[tuple[Any, ...]], list[tuple[str, ...]] | None]]
        | None = None,
        fail_on: str | None = None,
        info: _FakeInfo | None = None,
        autocommit: bool = False,
    ) -> None:
        self.log: list[tuple[str, Any]] = []
        self._responses = list(responses or [])
        self._fail_on = fail_on
        if info is not None:
            self.info = info
        self.autocommit = autocommit
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def cursor(self) -> _FakePsycopgCursor:
        rows: list[tuple[Any, ...]] = []
        desc: list[tuple[str, ...]] | None = None
        if self._responses:
            rows, desc = self._responses.pop(0)
        return _FakePsycopgCursor(
            self.log,
            rows=rows,
            description=desc,
            rowcount=len(rows),
            fail_on=self._fail_on,
        )

    def commit(self) -> None:
        if self._fail_on == "commit":
            raise RuntimeError("boom commit")
        self.commits += 1

    def rollback(self) -> None:
        if self._fail_on == "rollback":
            raise RuntimeError("boom rollback")
        self.rollbacks += 1

    def close(self) -> None:
        if self._fail_on == "close":
            raise RuntimeError("boom close")
        self.closed = True


def test_is_postgres_url() -> None:
    assert is_postgres_url("postgresql://user:pass@localhost:5432/db")
    assert is_postgres_url("postgres://localhost/db")
    assert is_postgres_url("  POSTGRESQL://host/db  ")
    assert not is_postgres_url(None)
    assert not is_postgres_url(Path("postgresql://fake"))
    assert not is_postgres_url("/tmp/scan.db")
    assert not is_postgres_url("sqlite:///tmp/scan.db")


def test_redact_db_url() -> None:
    assert redact_db_url(Path("/tmp/scan.db")) == "/tmp/scan.db"
    assert redact_db_url("postgresql://localhost/lucille") == (
        "postgresql://localhost/lucille"
    )
    assert (
        redact_db_url(
            "postgresql://alice:s3cr3t@db.example.com:5432/lucille?sslmode=require"
        )
        == "postgresql://alice:***@db.example.com:5432/lucille?sslmode=require"
    )
    assert (
        redact_db_url("postgres://bob:pw@[::1]:5432/app")
        == "postgres://bob:***@[::1]:5432/app"
    )
    assert (
        redact_db_url("postgresql://:onlypass@host/db") == "postgresql://:***@host/db"
    )


def test_configured_and_resolve_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(DB_URL_ENV, raising=False)
    assert configured_db(tmp_path) is None
    assert (
        resolve_db(None, tmp_path) == tmp_path / ".lucille" / "lucille-connections.db"
    )
    assert resolve_db(None, tmp_path, default_dir=tmp_path / "alt") == (
        tmp_path / "alt" / ".lucille" / "lucille-connections.db"
    )

    # lucille.toml without [scan] table
    (tmp_path / "lucille.toml").write_text("[cobol]\n", encoding="utf-8")
    assert configured_db(tmp_path) is None

    # lucille.toml with blank db
    (tmp_path / "lucille.toml").write_text('[scan]\ndb = "   "\n', encoding="utf-8")
    assert configured_db(tmp_path) is None

    # lucille.toml with postgres URL
    (tmp_path / "lucille.toml").write_text(
        '[scan]\ndb = "postgresql://u:p@host/db"\n', encoding="utf-8"
    )
    assert configured_db(tmp_path) == "postgresql://u:p@host/db"
    assert resolve_db(None, tmp_path) == "postgresql://u:p@host/db"

    # lucille.toml with file path
    (tmp_path / "lucille.toml").write_text(
        '[scan]\ndb = "custom.db"\n', encoding="utf-8"
    )
    # relative to lucille.toml's folder, not the current one (bug hunt 1214)
    assert resolve_db(None, tmp_path) == tmp_path / "custom.db"

    # ENV overrides config
    monkeypatch.setenv(DB_URL_ENV, "postgres://envhost/db")
    assert configured_db(tmp_path) == "postgres://envhost/db"
    assert resolve_db(None, tmp_path) == "postgres://envhost/db"

    # Explicit --db overrides ENV
    assert resolve_db("explicit.db", tmp_path) == Path("explicit.db")
    assert resolve_db("  postgresql://cli/db ", tmp_path) == "postgresql://cli/db"

    # Broken config returns None cleanly
    monkeypatch.delenv(DB_URL_ENV, raising=False)
    (tmp_path / "lucille.toml").write_text("not = [valid toml", encoding="utf-8")
    assert configured_db(tmp_path) is None


def test_quote_ident_and_db_row() -> None:
    assert quote_ident("files") == '"files"'
    assert quote_ident('a"b') == '"a""b"'

    row = DbRow(("id", "name", "val"), (1, "PAYROLL", 42))
    assert row[0] == 1
    assert row[1:3] == ("PAYROLL", 42)
    assert row["name"] == "PAYROLL"
    assert row.keys() == ["id", "name", "val"]
    assert len(row) == 3
    assert list(row) == [1, "PAYROLL", 42]
    assert row == DbRow(("a", "b", "c"), (1, "PAYROLL", 42))
    assert row == (1, "PAYROLL", 42)
    assert (row == "other") is False
    assert "name='PAYROLL'" in repr(row)
    with pytest.raises(IndexError, match="missing"):
        _ = row["missing"]


def test_split_sql_statements() -> None:
    script = """
    -- leading comment with ; semicolon
    CREATE TABLE t (a TEXT DEFAULT 'x;y', "b;c" TEXT DEFAULT 'it''s;ok');
    /* block ; comment */
    INSERT INTO t VALUES ('hello'); -- trailing comment
    /* unterminated comment only
    """
    stmts = split_sql_statements(script)
    assert len(stmts) == 2
    assert stmts[0].startswith("-- leading")
    assert "CREATE TABLE t" in stmts[0]
    assert stmts[1].endswith("INSERT INTO t VALUES ('hello')")

    # Trailing statement without final semicolon and unterminated string literal
    assert split_sql_statements("SELECT 1") == ["SELECT 1"]
    assert split_sql_statements("SELECT 'abc") == ["SELECT 'abc"]


def test_translate_sql() -> None:
    raw = "INSERT OR IGNORE INTO t (a, b) VALUES (?, 'keep?%');"
    assert translate_sql(raw, SQLITE, has_params=True) == raw

    pg = translate_sql(raw, POSTGRES, has_params=True)
    assert pg == ("INSERT INTO t (a, b) VALUES (%s, 'keep?%%') ON CONFLICT DO NOTHING;")

    no_semi = translate_sql(
        "INSERT OR IGNORE INTO t VALUES (?)", POSTGRES, has_params=True
    )
    assert no_semi == "INSERT INTO t VALUES (%s) ON CONFLICT DO NOTHING"

    no_params = translate_sql(
        "SELECT * FROM t WHERE a LIKE 'foo%'", POSTGRES, has_params=False
    )
    assert no_params == "SELECT * FROM t WHERE a LIKE 'foo%'"

    with_params = translate_sql(
        "SELECT * FROM t WHERE a LIKE 'foo%' AND b = ? -- comment ? %",
        POSTGRES,
        has_params=True,
    )
    assert with_params == (
        "SELECT * FROM t WHERE a LIKE 'foo%%' AND b = %s -- comment ? %%"
    )


def test_translate_ddl() -> None:
    ddl = """
    CREATE TABLE files (
        id INTEGER PRIMARY KEY,
        mtime REAL NOT NULL,
        raw BLOB
    );
    CREATE TABLE metrics (
        file_id INTEGER PRIMARY KEY REFERENCES files(id)
    );
    CREATE VIEW v AS SELECT * FROM a n JOIN b e ON n.file_id IS e.file_id;
    CREATE TABLE IF NOT EXISTS file_results (
        digest TEXT PRIMARY KEY,
        facts BLOB NOT NULL
    );
    """
    assert translate_ddl(ddl, SQLITE) == ddl

    pg = translate_ddl(ddl, POSTGRES)
    # 64-bit, as SQLite's INTEGER is (bug hunt 1214: lengths past 2**31)
    assert "id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY" in pg
    assert "file_id BIGINT PRIMARY KEY REFERENCES files(id)" in pg
    assert "INTEGER" not in pg
    assert "mtime DOUBLE PRECISION NOT NULL" in pg
    assert "raw BYTEA" in pg
    assert "n.file_id IS NOT DISTINCT FROM e.file_id" in pg
    assert "seq BIGINT GENERATED BY DEFAULT AS IDENTITY" in pg

    # Idempotent if seq is already present
    assert translate_ddl(pg, POSTGRES) == pg


def test_postgres_connection_and_cursor_basics() -> None:
    raw = _FakePsycopgConnection(
        responses=[
            ([(1, memoryview(b"abc")), (2, b"xyz")], [("id",), ("data",)]),
            ([(3, b"one"), (4, b"two"), (5, b"three")], [("id",), ("data",)]),
            ([(9,)], [("n",)]),
            ([], [("x",)]),
        ],
        info=_FakeInfo(status=2),
    )
    con = PostgresConnection(raw)
    assert dialect_of(con) == POSTGRES
    assert is_postgres(con)
    assert con.in_transaction is True
    raw.info.transaction_status = 0
    assert con.in_transaction is False

    # Without info attribute, falls back to autocommit
    raw_no_info = _FakePsycopgConnection(autocommit=True)
    assert PostgresConnection(raw_no_info).in_transaction is False
    raw_no_info.autocommit = False
    assert PostgresConnection(raw_no_info).in_transaction is True

    # row_factory = sqlite3.Row -> returns DbRow with memoryview converted to bytes
    con.row_factory = sqlite3.Row
    cur = con.execute("SELECT id, data FROM t WHERE id > ?", (0,))
    assert cur.description == [("id",), ("data",)]
    assert cur.rowcount == 2
    assert cur.lastrowid is None
    rows = cur.fetchall()
    assert isinstance(rows[0], DbRow)
    assert rows[0]["data"] == b"abc"
    assert rows[1][1] == b"xyz"
    cur.close()

    # row_factory = None -> plain tuples + fetchmany + iter
    con.row_factory = None
    cur2 = con.execute("SELECT id, data FROM t")
    assert cur2.fetchmany(2) == [(3, b"one"), (4, b"two")]
    assert list(cur2) == [(5, b"three")]

    # custom row_factory
    con.row_factory = lambda _c, vals: {"custom": vals[0]}
    assert con.execute("SELECT 9").fetchone() == {"custom": 9}

    # empty fetchone returns None
    assert con.execute("SELECT 1 WHERE 0=1").fetchone() is None

    # executemany empty vs non-empty
    con.executemany("INSERT INTO t VALUES (?)", [])
    con.executemany("INSERT INTO t VALUES (?)", [(1,), (2,)])
    assert raw.log[-1] == ("INSERT INTO t VALUES (%s)", [(1,), (2,)])

    # exec_script
    exec_script(
        con, "CREATE TABLE a (id INTEGER PRIMARY KEY); CREATE TABLE b (x REAL);"
    )
    assert "GENERATED BY DEFAULT AS IDENTITY" in raw.log[-2][0]
    assert "DOUBLE PRECISION" in raw.log[-1][0]

    # context manager commit & rollback
    with con:
        pass
    assert raw.commits == 1
    with pytest.raises(ValueError, match="fail"), con:
        raise ValueError("fail")
    assert raw.rollbacks == 1

    con.close()
    assert raw.closed is True


def test_postgres_error_wrapping() -> None:
    assert core_db._wrap_error(DatabaseError("already")).args == ("already",)

    for op in ("execute", "executemany", "commit", "rollback", "close"):
        con = PostgresConnection(_FakePsycopgConnection(fail_on=op))
        with pytest.raises(DatabaseError, match=f"boom {op}"):
            if op == "execute":
                con.execute("SELECT 1")
            elif op == "executemany":
                con.executemany("INSERT INTO t VALUES (?)", [(1,)])
            elif op == "commit":
                con.commit()
            elif op == "rollback":
                con.rollback()
            else:
                con.close()

    for op in ("fetchone", "fetchall", "fetchmany", "close"):
        cur = PostgresCursor(_FakePsycopgCursor([], fail_on=op))
        with pytest.raises(DatabaseError, match=f"boom {op}"):
            if op == "fetchone":
                cur.fetchone()
            elif op == "fetchall":
                cur.fetchall()
            elif op == "fetchmany":
                cur.fetchmany(2)
            else:
                cur.close()


def test_sqlite_metadata_and_helpers() -> None:
    con = sqlite3.connect(":memory:")
    assert dialect_of(con) == SQLITE
    assert not is_postgres(con)

    exec_script(
        con,
        """
        CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT);
        CREATE VIEW item_view AS SELECT id, name FROM items;
        CREATE TABLE file_results (
            digest TEXT PRIMARY KEY,
            namespace TEXT NOT NULL,
            path TEXT NOT NULL,
            stamps TEXT NOT NULL,
            facts BLOB NOT NULL
        );
        """,
    )
    assert list_tables(con) == {"items", "file_results"}
    assert list_relations(con) == {"items", "item_view", "file_results"}
    assert has_table(con, "items") is True
    assert has_table(con, "missing") is False
    assert table_columns(con, "items") == ["id", "name"]
    assert get_schema_version(con) == 0
    set_schema_version(con, 7)
    assert get_schema_version(con) == 7

    new_id = insert_returning_id(con, "INSERT INTO items (name) VALUES (?)", ("a",))
    assert new_id == 1
    sync_identity(con, "items")  # no-op on SQLite

    upsert_file_results(con, "d1", "ns", "p.cbl", "{}", b"blob1")
    upsert_file_results(con, "d1", "ns", "p.cbl", "{}", b"blob2")
    assert con.execute(
        "SELECT facts FROM file_results WHERE digest = 'd1'"
    ).fetchone() == (b"blob2",)

    with pytest.raises(DatabaseError, match="invalid SQL identifier"):
        table_columns(con, "bad;name")
    con.close()


def test_postgres_metadata_and_helpers() -> None:
    # list_tables / list_relations / has_table / table_columns (default & explicit schema)
    raw = _FakePsycopgConnection(
        responses=[
            ([("files",), ("calls",)], None),
            ([("files",)], None),
            ([("files",), ("entry_point_members",)], None),
            ([("files",)], None),
            ([(1,)], None),
            ([], None),
            ([("id",), ("path",)], None),
            ([("id",)], None),
        ]
    )
    con = PostgresConnection(raw)
    assert list_tables(con) == {"files", "calls"}
    assert list_tables(con, schema="staging") == {"files"}
    assert list_relations(con) == {"files", "entry_point_members"}
    assert list_relations(con, schema="staging") == {"files"}
    assert has_table(con, "files") is True
    assert has_table(con, "missing", schema="staging") is False
    assert table_columns(con, "files") == ["id", "path"]
    assert table_columns(con, "files", schema="staging") == ["id"]

    # schema version: missing table -> 0, missing row -> 0, bad value -> 0, valid -> int
    raw_v = _FakePsycopgConnection(
        responses=[
            ([], None),  # has_table -> False
            ([(1,)], None),
            ([], None),  # SELECT value -> None
            ([(1,)], None),
            ([("not-an-int",)], None),
            ([(1,)], None),
            ([("4",)], None),
        ]
    )
    con_v = PostgresConnection(raw_v)
    assert get_schema_version(con_v) == 0
    assert get_schema_version(con_v) == 0
    assert get_schema_version(con_v) == 0
    assert get_schema_version(con_v) == 4
    set_schema_version(con_v, 5)
    assert SCHEMA_META_TABLE in raw_v.log[-2][0]
    assert "ON CONFLICT (key) DO UPDATE" in raw_v.log[-1][0]
    assert raw_v.log[-1][1] == ("5",)

    # insert_returning_id & sync_identity & upsert_file_results
    raw_ins = _FakePsycopgConnection(
        responses=[
            ([(42,)], None),
            ([(43,)], None),
            ([], None),  # no row -> DatabaseError
            ([], None),  # sync_identity
            ([("digest",), ("seq",)], None),  # table_columns -> has seq
            ([], None),  # upsert with seq
            ([("digest",)], None),  # table_columns -> no seq
            ([], None),  # upsert without seq
        ]
    )
    con_ins = PostgresConnection(raw_ins)
    assert (
        insert_returning_id(con_ins, "INSERT INTO files (path) VALUES (?)", ("a.cbl",))
        == 42
    )
    assert raw_ins.log[0][0].endswith("RETURNING id")
    assert (
        insert_returning_id(
            con_ins, "INSERT INTO files (path) VALUES (?) RETURNING id", ("b.cbl",)
        )
        == 43
    )
    assert raw_ins.log[1][0].count("RETURNING") == 1
    with pytest.raises(DatabaseError, match="RETURNING id yielded no row"):
        insert_returning_id(con_ins, "INSERT INTO files (path) VALUES (?)", ("c.cbl",))

    sync_identity(con_ins, "files")
    assert "pg_get_serial_sequence('files', 'id')" in raw_ins.log[-1][0]
    with pytest.raises(DatabaseError, match="invalid SQL identifier"):
        sync_identity(con_ins, "bad;table")

    upsert_file_results(con_ins, "d1", "ns", "a.cbl", "{}", b"x")
    assert "seq = DEFAULT" in raw_ins.log[-1][0]
    upsert_file_results(con_ins, "d2", "ns", "b.cbl", "{}", b"y")
    assert "seq = DEFAULT" not in raw_ins.log[-1][0]


def test_redact_db_url_masks_query_passwords_and_keeps_host_lists() -> None:
    assert (
        core_db.redact_db_url("postgresql://u@host/db?sslmode=require&password=pw1")
        == "postgresql://u@host/db?sslmode=require&password=***"
    )
    assert (
        core_db.redact_db_url("postgresql://u:pw@host/db?sslpassword=k#frag")
        == "postgresql://u:***@host/db?sslpassword=***#frag"
    )
    # a libpq host list has no single port: kept as written, password masked
    assert (
        core_db.redact_db_url("postgresql://u:pw@host1:5432,host2:5432/db")
        == "postgresql://u:***@host1:5432,host2:5432/db"
    )


def test_split_db_password_moves_the_secret_out_of_the_url() -> None:
    assert core_db.split_db_password("postgresql://u:p%40ss@h:5432/db") == (
        "postgresql://u@h:5432/db",
        "p@ss",
    )
    assert core_db.split_db_password("postgresql://u@h/db?password=x&sslmode=on") == (
        "postgresql://u@h/db?sslmode=on",
        "x",
    )
    assert core_db.split_db_password("postgresql://h/db") == ("postgresql://h/db", None)


class _Raw:
    def __init__(self) -> None:
        self.autocommit = True
        self.sql: list[str] = []

    def cursor(self) -> Any:
        raw = self

        class _Cur:
            description = None
            rowcount = -1

            def execute(self, sql: str, *_a: Any) -> None:
                raw.sql.append(sql)

        return _Cur()

    def commit(self) -> None:
        self.sql.append("<commit>")

    def close(self) -> None:
        pass


def test_open_postgres_scrubs_the_password_from_the_driver_error() -> None:
    secret = "pa%zzword"

    class _Psycopg:
        @staticmethod
        def connect(dsn: str, **_kw: Any) -> Any:
            raise ValueError(f'invalid percent-encoded token: "{secret}"')

    with pytest.raises(core_db.DatabaseError) as caught:
        core_db.open_postgres(_Psycopg, f"postgresql://u:{secret}@h/db")
    assert secret not in str(caught.value)
    assert "u:***@h/db" in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


def test_open_postgres_bounds_lock_waits() -> None:
    raw = _Raw()

    class _Psycopg:
        @staticmethod
        def connect(dsn: str, **_kw: Any) -> Any:
            return raw

    core_db.open_postgres(_Psycopg, "postgresql://h/db", readonly=True, timeout=2.5)
    assert raw.sql[0] == "SET lock_timeout = 2500"
    assert "READ ONLY" in raw.sql[1]


def test_read_snapshot_wraps_postgres_reads_in_one_transaction() -> None:
    raw = _Raw()
    con = core_db.PostgresConnection(raw)
    with core_db.read_snapshot(con):
        con.execute("SELECT 1")
    assert raw.sql[0].startswith("BEGIN ISOLATION LEVEL REPEATABLE READ")
    assert raw.sql[-1] == "COMMIT"
    plain = sqlite3.connect(":memory:")
    with core_db.read_snapshot(plain):
        plain.execute("SELECT 1")
    plain.close()
