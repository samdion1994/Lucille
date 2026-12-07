"""The scan's stored lint findings and unused code in the Health panel
(``scan_data._findings``, ``health._stored_lint_issues``, ``_unused_issue``)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from lucille.scan.api import scan_repository
from lucille.workspace.floorplan.health import build_health
from lucille.workspace.floorplan.scan_data import load_scan

MAIN = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-NEVER-USED           PIC X(8).
       COPY CUSTREC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 1 TO CUST-ID
           STOP RUN.
       ORPHAN-PARA.
           DISPLAY 'NEVER'.
"""

LONELY = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LONELY.
       PROCEDURE DIVISION.
           GOBACK.
"""

JOB = """\
//JOB1     JOB (ACCT),'FINDINGS'
//STEP1    EXEC PGM=MAINPGM
"""


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for rel, text in {
        "copy/CUSTREC.cpy": "       01  CUST-REC.\n           05  CUST-ID PIC 9(6).\n",
        "copy/NOBODY.cpy": "       01  NOB-REC PIC X.\n",
        "src/MAINPGM.cbl": MAIN,
        "src/LONELY.cbl": LONELY,
        "jcl/JOB1.jcl": JOB,
    }.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


@pytest.fixture
def db(repo: Path, tmp_path: Path) -> Path:
    path = tmp_path / "scan.db"
    scan_repository(repo, path)
    return path


def test_the_health_panel_shows_the_stored_findings(db: Path, repo: Path) -> None:
    scan = load_scan(db)
    assert scan.lint is not None and scan.unused

    def never(_path: str, _text: str) -> list[tuple[str, str, str, int | None]]:
        raise AssertionError("the stored findings are used")

    issues = {i["id"]: i for i in build_health(scan, repo, never)["issues"]}
    unused = issues["scan:unused"]
    assert unused["severity"] == "low"
    assert set(unused["items"]) == {"f:src/LONELY.cbl", "f:copy/NOBODY.cpy"}
    dead = issues["lint:dead-code"]
    assert dead["severity"] == "medium"
    assert dead["locations"] == [{"file": "src/MAINPGM.cbl", "line": 11}]
    assert "lint:unused-variables" in issues


def test_a_finding_in_a_copybook_names_it(db: Path, repo: Path) -> None:
    scan = load_scan(db)
    assert scan.lint is not None
    file_id = next(f.id for f in scan.files if f.name == "MAINPGM")
    scan.lint.append((file_id, "own-rule", "error", "bad", "copy/CUSTREC.cpy", 2))
    issues = {i["id"]: i for i in build_health(scan, repo)["issues"]}
    own = issues["lint:own-rule"]
    assert own["severity"] == "high"
    assert own["notes"]["f:src/MAINPGM.cbl"] == "copy/CUSTREC.cpy: bad"
    assert own["locations"] == [{"file": "copy/CUSTREC.cpy", "line": 2}]


def test_an_older_scan_falls_back_to_lint(db: Path, repo: Path) -> None:
    scan = load_scan(db)
    scan.lint = None
    scan.unused = []

    def fake(_path: str, _text: str) -> list[tuple[str, str, str, int | None]]:
        return [("own-rule", "error", "found here", 3)]

    issues = {i["id"]: i for i in build_health(scan, repo, fake)["issues"]}
    assert "lint:own-rule" in issues and "scan:unused" not in issues
    assert "lint:dead-code" not in issues


def test_a_failed_metrics_write_falls_back_to_lint(db: Path) -> None:
    with closing(sqlite3.connect(db)) as con:
        con.execute("DELETE FROM file_metrics")
        con.commit()
    scan = load_scan(db)
    assert scan.lint is None and scan.unused == []
