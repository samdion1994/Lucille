"""The scan's stored metrics on the map (``scan_data._metrics``, the
program panel's "Risk and reach")."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from lucille.scan.api import scan_repository
from lucille.workspace.floorplan.graph import _add_measures
from lucille.workspace.floorplan.scan_data import _metrics, load_scan

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAYCALC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY 'PAY'
           GOBACK.
"""
JOB = "//PAYJOB   JOB (A),'PAY'\n//STEP1    EXEC PGM=PAYCALC\n"


def _scan(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "PAYCALC.cbl").write_text(PROGRAM, encoding="utf-8")
    (repo / "PAYJOB.jcl").write_text(JOB, encoding="utf-8")
    db = tmp_path / "scan.db"
    scan_repository(repo, db)
    return db


def test_the_map_reads_each_programs_metrics(tmp_path: Path) -> None:
    scan = load_scan(_scan(tmp_path))
    assert scan.version == 11
    found = scan.metrics["PAYCALC.cbl"]
    assert found["tests"] == "none"
    assert "no tests" in found["reasons"]
    assert (found["programs"], found["jobs"], found["entries"]) == (0, 1, 1)
    assert found["level"] in ("low", "medium")
    assert found["tokens"] > 0
    code: dict[str, dict[str, object]] = {}
    _add_measures(code, {"PAYCALC.cbl": {"max": 1}}, scan.metrics)
    assert code["PAYCALC.cbl"]["metrics"] == found
    assert code["PAYCALC.cbl"]["complexity"] == {"max": 1}


def test_a_scan_without_metrics_reads_as_none(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "empty.db")) as con:
        assert _metrics(con) == {}
