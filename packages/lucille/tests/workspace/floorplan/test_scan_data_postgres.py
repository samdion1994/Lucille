"""The floorplan reads ``data_relations`` (PR 165) from a PostgreSQL scan
database (PR 166), through the SQLite-backed fake psycopg of
``tests/scan/test_postgres.py``."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from lucille.core.db import DB_URL_ENV
from lucille.scan import api as scan_api
from lucille.workspace.floorplan import scan_data

from ...scan.test_postgres import _FakePgServer
from ...scan.test_postgres_relations import _DSN, _repo


@pytest.mark.parametrize("deny_create_schema", [False, True])
def test_load_scan_reads_postgres_data_relations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deny_create_schema: bool
) -> None:
    server = _FakePgServer(tmp_path, deny_create_schema=deny_create_schema)
    monkeypatch.setitem(sys.modules, "psycopg", server)
    monkeypatch.delenv(DB_URL_ENV, raising=False)
    scan_api.scan_repository(_repo(tmp_path), _DSN, store_results=False)

    loaded = scan_data.load_scan(_DSN)
    assert any(
        r.source_name == "PAY.MASTER.IN" and r.target_name == "PAY.MASTER.OUT"
        for r in loaded.data_relations
    )


def test_load_scan_without_relations_table_on_postgres(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A schema-12 PostgreSQL database with no ``data_relations`` table
    loads with no relations: the read is skipped, so the snapshot stays
    usable for the rest of the load."""
    server = _FakePgServer(tmp_path, deny_create_schema=False)
    monkeypatch.setitem(sys.modules, "psycopg", server)
    monkeypatch.delenv(DB_URL_ENV, raising=False)
    scan_api.scan_repository(_repo(tmp_path), _DSN, store_results=False)
    con = scan_api.connect_database(_DSN)
    try:
        con.execute("DROP TABLE data_relations")
        con.commit()
    finally:
        con.close()

    before = len(server.connections)
    loaded = scan_data.load_scan(_DSN)
    assert loaded.data_relations == []
    assert loaded.files
    # the read is skipped, not tried and caught: on PostgreSQL a failed
    # SELECT would end the snapshot
    sent = [sql for c in server.connections[before:] for sql in c.executed]
    assert not any("FROM data_relations" in sql for sql in sent)


def test_load_scan_reads_one_snapshot_past_a_failed_optional_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole load is one PostgreSQL snapshot, and an optional read that
    fails (here ``program_overview`` is gone) is rolled back to its
    savepoint, so the reads after it still run."""
    server = _FakePgServer(tmp_path, deny_create_schema=False)
    monkeypatch.setitem(sys.modules, "psycopg", server)
    monkeypatch.delenv(DB_URL_ENV, raising=False)
    scan_api.scan_repository(_repo(tmp_path), _DSN, store_results=False)
    con = scan_api.connect_database(_DSN)
    try:
        con.execute("DROP VIEW IF EXISTS program_overview")
        con.execute("DROP TABLE IF EXISTS program_overview")
        con.commit()
    finally:
        con.close()

    before = len(server.connections)
    loaded = scan_data.load_scan(_DSN)
    assert loaded.metrics == {}
    assert any(
        r.source_name == "PAY.MASTER.IN" and r.target_name == "PAY.MASTER.OUT"
        for r in loaded.data_relations
    )
    reader = server.connections[before:]
    assert any(c.snapshots[:1] == ["BEGIN"] for c in reader)
    sent = [sql for c in reader for sql in c.executed]
    assert "ROLLBACK TO SAVEPOINT floorplan_metrics" in sent
