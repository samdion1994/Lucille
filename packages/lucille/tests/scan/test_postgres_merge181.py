"""PR 181's faster scan on a PostgreSQL database: the results tables'
indexes are built after the carry-over inside the scan's one transaction,
and ``write_tables`` drops and rebuilds them in its bulk path without a
statement PostgreSQL would refuse."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from lucille.core.db import DB_URL_ENV, DatabaseError
from lucille.scan import results, runner

from .test_postgres import _FakePgServer, _write_sample_repo

_DSN = "postgresql://lucille@localhost:5432/testdb"


def _scanned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Path]:
    server = _FakePgServer(tmp_path, deny_create_schema=False)
    monkeypatch.setitem(sys.modules, "psycopg", server)
    monkeypatch.delenv(DB_URL_ENV, raising=False)
    repo = _write_sample_repo(tmp_path)
    runner.scan_repository(repo, _DSN, store_results=False)
    return server, repo


def _sql(server: Any, start: int = 0) -> list[str]:
    return [sql for con in server.connections[start:] for sql in con.executed]


def test_scan_builds_the_deferred_indexes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, _repo = _scanned(tmp_path, monkeypatch)
    sql = _sql(server)
    for statement in results.DEFERRED_INDEXES:
        assert statement in sql


def test_write_tables_bulk_path_rebuilds_indexes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, repo = _scanned(tmp_path, monkeypatch)
    monkeypatch.setattr(results, "_BULK_FILES", -1)
    before = len(server.connections)
    counts = results.write_tables(_DSN, repo)
    assert counts["data_items"] == 0
    sql = _sql(server, before)
    assert not any(s.startswith("PRAGMA") for s in sql)
    assert "DROP INDEX IF EXISTS ix_data_items_name" in sql
    assert any(
        s.startswith("CREATE INDEX IF NOT EXISTS ix_data_items_name") for s in sql
    )


def test_failed_bulk_write_sends_nothing_after_the_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, repo = _scanned(tmp_path, monkeypatch)
    monkeypatch.setattr(results, "_BULK_FILES", -1)

    def fail(*_args: Any) -> int:
        raise DatabaseError("insert failed")

    monkeypatch.setattr(results, "_insert_table_rows", fail)
    before = len(server.connections)
    with pytest.raises(DatabaseError):
        results.write_tables(_DSN, repo)
    sql = _sql(server, before)
    assert "DROP INDEX IF EXISTS ix_data_items_name" in sql
    # a failed PostgreSQL transaction takes no more statements; its rollback
    # restores the dropped indexes
    assert not any(s.startswith("CREATE INDEX IF NOT EXISTS") for s in sql)
