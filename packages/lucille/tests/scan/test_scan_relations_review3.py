"""CodeRabbit's third review of the dataflow relations (Lucille PR 165):
unresolved IMS stores of two programs with one name, field flows and their
relations stored in one transaction, and a scan run token in place of the
start time."""

from __future__ import annotations

import dataclasses
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from lucille.scan import relations, results
from lucille.scan.api import lineage_from_relations, scan_repository, segment_stores
from tests.scan.test_scan_relations_review2 import _conn, _files, _lit, _run_id

PROG = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P1.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F  ASSIGN TO INDD.
           SELECT OUT-F ASSIGN TO OUTDD.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC PIC X(80).
       FD  OUT-F.
       01  OUT-REC PIC X(80).
       PROCEDURE DIVISION.
           OPEN INPUT IN-F OUTPUT OUT-F
           READ IN-F
           WRITE OUT-REC FROM IN-REC
           CLOSE IN-F OUT-F
           GOBACK.
"""

JOB = """\
//J1       JOB (ACCT),'P1'
//S1       EXEC PGM=P1
//INDD     DD DSN=APP.SRC,DISP=SHR
//OUTDD    DD DSN=APP.DST,DISP=(NEW,CATLG,DELETE)
"""


def test_two_programs_with_one_name_keep_their_unresolved_segments_apart() -> None:
    files = _files()
    files[3] = relations.RelationFile(3, "app1/W.cbl", "cobol", "program", "W")
    files[4] = relations.RelationFile(4, "app2/W.cbl", "cobol", "program", "W")
    conns = [
        _lit(3, "W", "COBOL_DATASET_READS", "APP.SRC"),
        _conn(
            3,
            "W",
            "uses_ims_segment",
            "CUSTSEG",
            "ims_segment",
            {"dli_function_code": "ISRT"},
        ),
        _conn(
            4,
            "W",
            "uses_ims_segment",
            "CUSTSEG",
            "ims_segment",
            {"dli_function_code": "GU"},
        ),
        _lit(4, "W", "COBOL_DATASET_WRITES", "APP.DST"),
    ]
    rels = relations.derive_relations(files, conns)
    assert {(r.source_name, r.target_name) for r in rels} == {
        ("APP.SRC", "CUSTSEG@app1/W.cbl"),
        ("CUSTSEG@app2/W.cbl", "APP.DST"),
    }
    down = lineage_from_relations(rels, "APP.SRC", max_depth=10)
    assert [n.name for n in down.successors] == ["CUSTSEG@app1/W.cbl"]
    # the path keeps its case: asked for as stored, in capitals, or by kind
    for name, kind in (
        ("CUSTSEG@app1/W.cbl", None),
        ("custseg@APP1/W.CBL", None),
        ("CUSTSEG@app1/W.cbl", "ims_segment"),
    ):
        up = lineage_from_relations(rels, name, store_kind=kind, max_depth=10)
        assert up.store == ("CUSTSEG@app1/W.cbl", "ims_segment")
        assert [n.name for n in up.predecessors] == ["APP.SRC"]
    # two paths differing only by case: the exact spelling wins
    twins = [
        dataclasses.replace(r, target_name="CUSTSEG@APP1/W.cbl")
        if r.target_name == "CUSTSEG@app1/W.cbl"
        else r
        for r in rels
    ] + list(rels)
    for name in ("CUSTSEG@app1/W.cbl", "CUSTSEG@APP1/W.cbl"):
        for kind in (None, "ims_segment"):
            got = lineage_from_relations(twins, name, store_kind=kind)
            assert got.store == (name, "ims_segment")
    # PR 165's unique program names keep the short form
    assert "CUSTSEG@PW" in segment_stores(
        _files(),
        [_conn(5, "PW", "uses_ims_segment", "CUSTSEG", "ims_segment", {})],
    )


def test_segment_stores_name_every_use_as_the_relations_do() -> None:
    conns = [
        _conn(3, "W", "uses_ims_segment", "CUSTSEG", "ims_segment", {"dbd": "DB1"}),
        _conn(4, "R", "uses_ims_segment", "CUSTSEG", "ims_segment", {}),
        _conn(5, "PW", "uses_ims_segment", "ONLYA", "ims_segment", {}),
    ]
    assert segment_stores(_files(), conns) == {"DB1.CUSTSEG", "CUSTSEG@R", "ONLYA"}


@pytest.fixture
def scanned(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "P1.cbl").write_text(PROG, encoding="utf-8")
    (repo / "J1.jcl").write_text(JOB, encoding="utf-8")
    db = tmp_path / "scan.db"
    scan_repository(repo, db)
    return repo, db


def _fake_results(monkeypatch: pytest.MonkeyPatch, repo: Path, db: Path) -> None:
    """One stored result for P1 whose flow moves IN-F into OUT-F."""
    with closing(sqlite3.connect(db)) as con:
        con.execute(
            "CREATE TABLE IF NOT EXISTS file_results (digest TEXT PRIMARY KEY,"
            " namespace TEXT NOT NULL, path TEXT NOT NULL, stamps TEXT NOT NULL,"
            " facts BLOB NOT NULL)"
        )
        con.execute(
            "INSERT INTO file_results VALUES ('d', 'scan', ?, '', x'')",
            (str(repo / "P1.cbl"),),
        )
        con.commit()
    monkeypatch.setattr(results, "_stamps_current", lambda *_a: True)
    monkeypatch.setattr(results, "_stored", lambda _facts: None)
    monkeypatch.setattr(results, "_lineage_reports", lambda _s: ["report"])
    monkeypatch.setattr(results, "_item_rows", lambda *_a: [])
    monkeypatch.setattr(
        results,
        "_flow_rows",
        lambda fid, *_a: [
            (
                fid,
                "P1",
                "file",
                "IN-F",
                "IN-REC",
                "file",
                "OUT-F",
                "OUT-REC",
                "move",
                "WRITE",
                17,
                "MAIN",
                0,
                1,
            )
        ],
    )


def test_field_flows_and_their_relations_commit_together(
    scanned: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, db = scanned
    _fake_results(monkeypatch, repo, db)
    counts = results.write_tables(db, repo, run_id=_run_id(db))
    assert counts["field_flows"] == 1
    assert counts["data_relations"] >= 1 and counts["relations_error"] is None
    with closing(sqlite3.connect(db)) as con:
        rows = con.execute(
            "SELECT confidence, detail_json FROM data_relations"
            " WHERE source_name = 'APP.SRC' AND target_name = 'APP.DST'"
        ).fetchall()
    assert rows and rows[0][0] == 0.9 and "field_evidence" in rows[0][1]


def test_a_failed_relation_derive_publishes_no_field_flows(
    scanned: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    # anything that stops the one transaction before its commit (here the
    # derive; a reader blocking the commit raises the same way) leaves the
    # flows and the relations as they were
    repo, db = scanned
    _fake_results(monkeypatch, repo, db)
    with closing(sqlite3.connect(db)) as con:
        before = con.execute("SELECT * FROM data_relations ORDER BY 1").fetchall()

    def blocked(con: sqlite3.Connection) -> tuple[int, str | None]:
        con.execute("DELETE FROM data_relations")
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(relations, "write_relations", blocked)
    with pytest.raises(sqlite3.OperationalError):
        results.write_tables(db, repo, run_id=_run_id(db))
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT count(*) FROM field_flows").fetchone()[0] == 0
        after = con.execute("SELECT * FROM data_relations ORDER BY 1").fetchall()
    assert after == before and before


def test_a_late_fill_leaves_a_later_scans_database_alone(
    scanned: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, db = scanned
    _fake_results(monkeypatch, repo, db)
    assert results.write_tables(db, repo, run_id="an earlier run") == {
        "superseded": True
    }
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT count(*) FROM field_flows").fetchone()[0] == 0


def test_a_storing_scan_derives_the_relations_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With results stored, the database is written without relations and
    the fill derives them with the field flows: one derivation, not two."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "P1.cbl").write_text(PROG, encoding="utf-8")
    (repo / "J1.jcl").write_text(JOB, encoding="utf-8")
    db = tmp_path / "scan.db"
    calls: list[object] = []
    real = relations.write_relations

    def counting(con: object) -> tuple[int, str | None]:
        calls.append(con)
        return real(con)  # type: ignore[arg-type]

    monkeypatch.setattr(relations, "write_relations", counting)
    summary = scan_repository(repo, db, jobs=1, store_results=True)
    assert summary.results["error"] is None and summary.relations_error is None
    assert len(calls) == 1
    with closing(sqlite3.connect(db)) as con:
        rows = con.execute("SELECT count(*) FROM data_relations").fetchone()[0]
        detail = con.execute(
            "SELECT detail_json FROM scans ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
    assert rows >= 1 and summary.data_relations == rows
    assert not relations.relations_failed(detail)


def test_write_tables_derives_on_request_even_without_new_flows(
    scanned: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, db = scanned
    _fake_results(monkeypatch, repo, db)
    results.write_tables(db, repo, run_id=_run_id(db))  # the flow goes in
    calls: list[object] = []
    real = relations.write_relations

    def counting(con: object) -> tuple[int, str | None]:
        calls.append(con)
        return real(con)  # type: ignore[arg-type]

    monkeypatch.setattr(relations, "write_relations", counting)
    # No program is left to add: by default the relations stay as they are.
    assert "data_relations" not in results.write_tables(db, repo)
    assert calls == []
    counts = results.write_tables(db, repo, derive_relations=True)
    assert len(calls) == 1 and counts["data_relations"] >= 1
