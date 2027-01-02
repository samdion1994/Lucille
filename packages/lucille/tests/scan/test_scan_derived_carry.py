"""Incremental scans carry the derived tables (flows, metrics, relations)
from the previous database when their input fingerprints still match."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from lucille.scan.api import scan_repository

MAINPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO CUSTIN.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE.
       01  CUST-FILE-REC           PIC X(50).
       WORKING-STORAGE SECTION.
       01  WS-EOF                  PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT CUST-FILE
           READ CUST-FILE INTO CUST-FILE-REC
               AT END MOVE 'Y' TO WS-EOF
           END-READ
           STOP RUN.
"""

JOB = """\
//JOB1     JOB (ACCT),'CARRY'
//STEP1    EXEC PGM=MAINPGM
//CUSTIN   DD DSN=PROD.CUST.IN,DISP=SHR
"""

CUT = """\
TESTSUITE "MAINPGM"
TESTCASE "reads a customer"
    PERFORM MAIN-PARA
"""


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    _write(root, "src/MAINPGM.cbl", MAINPGM)
    _write(root, "jcl/JOB1.jcl", JOB)
    return root


def _fingerprints(db: Path) -> dict[str, str]:
    con = sqlite3.connect(db)
    try:
        detail = json.loads(
            con.execute(
                "SELECT detail_json FROM scans ORDER BY id DESC LIMIT 1"
            ).fetchone()[0]
        )
    finally:
        con.close()
    return detail["derived_fingerprints"]


def _natural(db: Path, table: str, sql: str) -> list[tuple[Any, ...]]:
    con = sqlite3.connect(db)
    try:
        return sorted(tuple(r) for r in con.execute(sql))
    finally:
        con.close()


def _derived_dump(db: Path) -> dict[str, list[tuple[Any, ...]]]:
    """The derived tables with file ids replaced by paths, so a carried
    database and a freshly derived one compare equal."""
    return {
        "entry_points": _natural(
            db,
            "entry_points",
            "SELECT e.kind, e.name, f.path, e.programs_json, e.detail_json"
            " FROM entry_points e JOIN files f ON f.id = e.file_id ORDER BY e.id",
        ),
        "flow_nodes": _natural(
            db,
            "flow_nodes",
            "SELECT n.name, n.kind, n.depth, n.via, COALESCE(f.path, ''),"
            " n.resolution, n.seen, COALESCE(n.category, ''), n.detail_json"
            " FROM flow_nodes n LEFT JOIN files f ON f.id = n.file_id ORDER BY n.id",
        ),
        "file_metrics": _natural(
            db,
            "file_metrics",
            "SELECT f.path, m.* FROM file_metrics m JOIN files f ON f.id = m.file_id",
        ),
        "program_code": _natural(
            db,
            "program_code",
            "SELECT f.path, pc.* FROM program_code pc JOIN files f ON f.id = pc.file_id",
        ),
        "field_metrics": _natural(
            db,
            "field_metrics",
            "SELECT f.path, fm.* FROM field_metrics fm JOIN files f ON f.id = fm.file_id",
        ),
        "dataset_metrics": _natural(
            db, "dataset_metrics", "SELECT * FROM dataset_metrics"
        ),
        "dataset_touches": _natural(
            db,
            "dataset_touches",
            "SELECT f.path, dt.* FROM dataset_touches dt JOIN files f ON f.id = dt.file_id",
        ),
        "mock_needs": _natural(
            db,
            "mock_needs",
            "SELECT f.path, mn.* FROM mock_needs mn JOIN files f ON f.id = mn.file_id",
        ),
        "test_status": _natural(
            db,
            "test_status",
            "SELECT f.path, ts.* FROM test_status ts JOIN files f ON f.id = ts.file_id",
        ),
        "risk": _natural(
            db,
            "risk",
            "SELECT f.path, r.* FROM risk r JOIN files f ON f.id = r.file_id",
        ),
        "summaries": _natural(
            db,
            "summaries",
            "SELECT f.path, s.* FROM summaries s JOIN files f ON f.id = s.file_id",
        ),
        "lint_findings": _natural(
            db,
            "lint_findings",
            "SELECT f.path, lf.* FROM lint_findings lf JOIN files f ON f.id = lf.file_id",
        ),
        "unused_code": _natural(
            db,
            "unused_code",
            "SELECT f.path, uc.* FROM unused_code uc JOIN files f ON f.id = uc.file_id",
        ),
        "data_relations": _natural(
            db,
            "data_relations",
            "SELECT dr.source_name, dr.source_kind, dr.target_name, dr.target_kind,"
            " dr.program, COALESCE(p.path, ''), dr.job, COALESCE(j.path, ''), dr.step,"
            " dr.via, dr.confidence, dr.detail_json FROM data_relations dr"
            " LEFT JOIN files p ON p.id = dr.program_file_id"
            " LEFT JOIN files j ON j.id = dr.job_file_id",
        ),
    }


CHILD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CHILD.
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
"""

JOB2 = """\
//JOB2     JOB (ACCT),'SECOND'
//STEP1    EXEC PGM=MAINPGM
"""


def _add_call(root: Path, callee: str) -> None:
    path = root / "src" / "MAINPGM.cbl"
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace(
            "           STOP RUN.", f"           CALL '{callee}'.\n           STOP RUN."
        ),
        encoding="utf-8",
    )


def _assert_incremental_matches_fresh(
    repo: Path, tmp_path: Path, name: str, mutate: Any, *, prepare: Any = None
) -> None:
    """Scan, mutate the source, then scan incrementally into the same
    database (selective carry) and compare the derived tables with a
    fresh scan of the mutated source."""
    path = tmp_path / f"{name}.db"
    if prepare is not None:
        prepare()
    scan_repository(repo, path)
    mutate()
    scan_repository(repo, path, incremental=True)
    fresh = tmp_path / f"{name}-fresh.db"
    scan_repository(repo, fresh)
    assert _derived_dump(path) == _derived_dump(fresh)


def test_selective_after_adding_a_called_program(repo: Path, tmp_path: Path) -> None:
    def mutate() -> None:
        _write(repo, "src/CHILD.cbl", CHILD)
        _add_call(repo, "CHILD")

    _assert_incremental_matches_fresh(repo, tmp_path, "added", mutate)


def test_selective_after_deleting_a_program(repo: Path, tmp_path: Path) -> None:
    def prepare() -> None:
        _write(repo, "src/CHILD.cbl", CHILD)
        _add_call(repo, "CHILD")

    def mutate() -> None:
        (repo / "src" / "CHILD.cbl").unlink()
        path = repo / "src" / "MAINPGM.cbl"
        path.write_text(
            path.read_text(encoding="utf-8").replace("           CALL 'CHILD'.\n", ""),
            encoding="utf-8",
        )

    _assert_incremental_matches_fresh(
        repo, tmp_path, "deleted", mutate, prepare=prepare
    )


def test_selective_after_adding_a_job(repo: Path, tmp_path: Path) -> None:
    _assert_incremental_matches_fresh(
        repo, tmp_path, "job", lambda: _write(repo, "jcl/JOB2.jcl", JOB2)
    )


def test_selective_flows_used_instead_of_full_recompute(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "flows.db"
    scan_repository(repo, path)
    _write(repo, "src/CHILD.cbl", CHILD)
    _add_call(repo, "CHILD")

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("write_flows called: selective flows did not run")

    monkeypatch.setattr("lucille.scan.flows.write_flows", boom)
    scan_repository(repo, path, incremental=True)
    monkeypatch.undo()
    fresh = tmp_path / "flows-fresh.db"
    scan_repository(repo, fresh)
    assert _derived_dump(path) == _derived_dump(fresh)


def test_selective_metrics_used_instead_of_full_recompute(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "metrics.db"
    scan_repository(repo, path)
    _write(repo, "src/CHILD.cbl", CHILD)
    _add_call(repo, "CHILD")

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("write_metrics called: selective metrics did not run")

    monkeypatch.setattr("lucille.scan.metrics.write_metrics", boom)
    scan_repository(repo, path, incremental=True)
    monkeypatch.undo()
    fresh = tmp_path / "metrics-fresh.db"
    scan_repository(repo, fresh)
    assert _derived_dump(path) == _derived_dump(fresh)


def test_noop_incremental_carries_derived_tables(repo: Path, tmp_path: Path) -> None:
    path = tmp_path / "scan.db"
    scan_repository(repo, path)
    first = _fingerprints(path)
    scan_repository(repo, path, incremental=True)
    second = _fingerprints(path)
    assert second == first
    fresh = tmp_path / "fresh.db"
    scan_repository(repo, fresh)
    assert _fingerprints(fresh) == first
    assert _derived_dump(path) == _derived_dump(fresh)


def test_artifact_only_change_invalidates_metrics_only(
    repo: Path, tmp_path: Path
) -> None:
    _write(repo, "tests/MAINPGM.cut", CUT)
    _write(
        repo,
        "tests/.lucille/MAINPGM.run.json",
        json.dumps({"summary": {"testsRun": 1, "casesFailed": 1, "casesCrashed": 0}}),
    )
    path = tmp_path / "scan.db"
    scan_repository(repo, path)
    first = _fingerprints(path)
    assert _natural(
        path,
        "test_status",
        "SELECT result FROM test_status WHERE file_id"
        " = (SELECT id FROM files WHERE name = 'MAINPGM')",
    ) == [("failed",)]
    _write(
        repo,
        "tests/.lucille/MAINPGM.run.json",
        json.dumps({"summary": {"testsRun": 1, "casesFailed": 0, "casesCrashed": 0}}),
    )
    scan_repository(repo, path, incremental=True)
    second = _fingerprints(path)
    assert second["flows"] == first["flows"]
    assert second["relations"] == first["relations"]
    assert second["metrics"] != first["metrics"]
    assert _natural(
        path,
        "test_status",
        "SELECT result FROM test_status WHERE file_id"
        " = (SELECT id FROM files WHERE name = 'MAINPGM')",
    ) == [("passed",)]
