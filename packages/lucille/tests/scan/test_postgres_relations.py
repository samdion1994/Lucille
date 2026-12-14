"""Data lineage relations (``data_relations``, PR 165) on a PostgreSQL scan
database (PR 166), through the SQLite-backed fake psycopg of
``test_postgres.py``."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from lucille.core.db import DB_URL_ENV, has_table
from lucille.scan import db as scan_db
from lucille.scan import relations, runner
from lucille.workspace.floorplan import scan_data

from .test_postgres import _FakePgServer

_COPY_JOB = """\
//COPYJOB  JOB (ACCT),'COPY',CLASS=A
//STEP1    EXEC PGM=IEBGENER
//SYSUT1   DD DSN=PAY.MASTER.IN,DISP=SHR
//SYSUT2   DD DSN=PAY.MASTER.OUT,DISP=(NEW,CATLG,DELETE)
//SYSPRINT DD SYSOUT=*
//SYSIN    DD DUMMY
"""

_DSN = "postgresql://lucille:pw@localhost:5432/testdb"


def _repo(root: Path) -> Path:
    repo = root / "repo"
    (repo / "jcl").mkdir(parents=True)
    (repo / "jcl" / "COPYJOB.jcl").write_text(_COPY_JOB, encoding="utf-8")
    return repo


def _edges(con: scan_db.DbConnection) -> set[tuple[str, str]]:
    return {
        (str(r[0]), str(r[1]))
        for r in con.execute("SELECT source_name, target_name FROM data_relations")
    }


@pytest.mark.parametrize("deny_create_schema", [False, True])
def test_postgres_scan_stores_and_reads_data_relations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deny_create_schema: bool
) -> None:
    server = _FakePgServer(tmp_path, deny_create_schema=deny_create_schema)
    monkeypatch.setitem(sys.modules, "psycopg", server)
    monkeypatch.delenv(DB_URL_ENV, raising=False)
    repo = _repo(tmp_path)

    summary = runner.scan_repository(repo, _DSN, store_results=False)
    assert summary.data_relations >= 1

    con = scan_db.connect(_DSN, readonly=True)
    try:
        assert has_table(con, "data_relations")
        assert ("PAY.MASTER.IN", "PAY.MASTER.OUT") in _edges(con)
        detail = json.loads(
            con.execute(
                "SELECT detail_json FROM scans ORDER BY id DESC LIMIT 1"
            ).fetchone()[0]
        )
        assert not relations.relations_failed(json.dumps(detail))
        down = relations.query_lineage(con, "PAY.MASTER.IN")
        assert any(
            e.target_name == "PAY.MASTER.OUT" for e in down.downstream_edges
        )
    finally:
        con.close()

    # an incremental scan replaces the rows, never doubles them
    runner.scan_repository(repo, _DSN, incremental=True, store_results=False)
    con = scan_db.connect(_DSN, readonly=True)
    try:
        rows = con.execute("SELECT COUNT(*) FROM data_relations").fetchone()[0]
        assert rows == summary.data_relations
    finally:
        con.close()

    # the floorplan reads the stored rows
    loaded = scan_data.load_scan(_DSN)
    assert any(
        r.source_name == "PAY.MASTER.IN" and r.target_name == "PAY.MASTER.OUT"
        for r in loaded.data_relations
    )

    # a rewrite after the scan (results.write_tables' path) works on PostgreSQL
    assert relations.rewrite_relations(_DSN) == (summary.data_relations, None)
