"""The JCL tools read which DDs a program opens, and the EXEC SQL that names
a table, from the scan database: after ``lu scan`` no program is parsed to
say what a step does with a dataset."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from lucille.cobol.api import ProjectConfig
from lucille.workspace.agent import CobolTools, FactsStore, Workspace

EXTRACT = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAYEXTR.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT PAY-MASTER ASSIGN TO PAYMAST.
           SELECT PAY-OUT ASSIGN TO PAYOUT.
       DATA DIVISION.
       FILE SECTION.
       FD  PAY-MASTER.
       01  PAY-REC             PIC X(80).
       FD  PAY-OUT.
       01  OUT-REC             PIC X(80).
       WORKING-STORAGE SECTION.
       01  WS-EOF              PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT PAY-MASTER
           OPEN OUTPUT PAY-OUT
           READ PAY-MASTER
               AT END MOVE 'Y' TO WS-EOF
           END-READ
           WRITE OUT-REC FROM PAY-REC
           CLOSE PAY-MASTER PAY-OUT
           GOBACK.
"""

UPDATE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAYUPDT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT PAY-MASTER ASSIGN TO PAYMAST.
       DATA DIVISION.
       FILE SECTION.
       FD  PAY-MASTER.
       01  PAY-REC             PIC X(80).
       WORKING-STORAGE SECTION.
       01  WS-ID               PIC X(6).
           EXEC SQL INCLUDE SQLCA END-EXEC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN I-O PAY-MASTER
           READ PAY-MASTER
           REWRITE PAY-REC
           EXEC SQL
               UPDATE PAYROLL.EMPLOYEE SET PAID = 'Y' WHERE ID = :WS-ID
           END-EXEC
           EXEC SQL
               SELECT ID INTO :WS-ID FROM PAYROLL.AUDIT
           END-EXEC
           CLOSE PAY-MASTER
           GOBACK.
"""

NIGHTLY = """\
//NIGHTLY  JOB (1),'NIGHTLY',CLASS=A
//EXTRACT  EXEC PGM=PAYEXTR
//PAYMAST  DD DSN=PROD.PAY.MASTER,DISP=SHR
//PAYOUT   DD DSN=PROD.PAY.EXTRACT,DISP=(NEW,CATLG)
//UPDATE   EXEC PGM=PAYUPDT
//PAYMAST  DD DSN=PROD.PAY.MASTER,DISP=OLD
//COPY     EXEC PGM=IEBGENER
//SYSUT1   DD DSN=PROD.PAY.EXTRACT,DISP=SHR
//SYSUT2   DD DSN=PROD.PAY.BACKUP,DISP=(NEW,CATLG)
//
"""

QUESTIONS = [
    ("dataset_users", "PROD.PAY.MASTER"),
    ("dataset_users", "PROD.PAY.EXTRACT"),
    ("dataset_users", "PROD.PAY.BACKUP"),
    ("dataset_users", "PROD.PAY.*"),
    ("dataset_users", "NO.SUCH.DATASET"),
    ("dataset_users", "PAYROLL.EMPLOYEE"),
    ("dataset_users", "EMPLOYEE"),
    ("dataset_users", "PAYROLL.AUDIT"),
    ("jobs_running", "PAYEXTR"),
    ("jobs_running", "PAYUPDT"),
    ("jobs_running", "IEBGENER"),
    ("jobs_running", "NOSUCH"),
]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    shop = tmp_path / "shop"
    (shop / "jcl").mkdir(parents=True)
    (shop / "src").mkdir()
    (shop / "jcl" / "nightly.jcl").write_text(NIGHTLY)
    (shop / "src" / "PAYEXTR.cbl").write_text(EXTRACT)
    (shop / "src" / "PAYUPDT.cbl").write_text(UPDATE)
    return shop


def _tools(root: Path, cache: Path | None = None) -> CobolTools:
    workspace = Workspace(root, ProjectConfig())
    if cache is not None:
        workspace.facts_store = FactsStore(workspace, workers=1, cache_dir=cache)
    return CobolTools(workspace)


def _scan(root: Path) -> Path:
    from lucille.scan.api import DEFAULT_DB, scan_repository

    scan_repository(root, root / DEFAULT_DB, jobs=1)
    return root / DEFAULT_DB


def _rows(db: Path, sql: str) -> list[tuple[object, ...]]:
    con = sqlite3.connect(db)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def _parses(tools: CobolTools, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    real = tools.workspace._parse

    def recording(path: Path) -> object:
        seen.append(Path(path).name)
        return real(path)

    monkeypatch.setattr(tools.workspace, "_parse", recording)
    return seen


@pytest.mark.parametrize(("tool", "asked"), QUESTIONS)
def test_the_scan_database_gives_the_parsed_answer(
    root: Path, tmp_path: Path, tool: str, asked: str
) -> None:
    expected = getattr(_tools(root), tool)(asked)
    _scan(root)
    cache = tmp_path / "facts"
    assert getattr(_tools(root, cache), tool)(asked) == expected  # fills
    assert getattr(_tools(root, cache), tool)(asked) == expected  # reads


def test_the_opens_are_rows_and_no_program_is_parsed(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _scan(root)
    cache = tmp_path / "facts"
    expected = _tools(root, cache).dataset_users("PROD.PAY.MASTER")
    assert _rows(
        db,
        "SELECT program, ddname, mode, file_name, opened_in FROM program_dd_uses"
        " ORDER BY program, ddname",
    ) == [
        ("PAYEXTR", "PAYMAST", "INPUT", "PAY-MASTER", "src/PAYEXTR.cbl"),
        ("PAYEXTR", "PAYOUT", "OUTPUT", "PAY-OUT", "src/PAYEXTR.cbl"),
        ("PAYUPDT", "PAYMAST", "I-O", "PAY-MASTER", "src/PAYUPDT.cbl"),
    ]
    lines = _rows(db, "SELECT line FROM program_dd_uses WHERE program = 'PAYUPDT'")
    assert lines == [(UPDATE.splitlines().index("           OPEN I-O PAY-MASTER") + 1,)]
    tools = _tools(root, cache)
    seen = _parses(tools, monkeypatch)
    assert tools.dataset_users("PROD.PAY.MASTER") == expected
    sql = tools.dataset_users("PAYROLL.EMPLOYEE")["answer"]["sql_programs"]
    assert list(sql["change_it"]["programs"]) == ["PAYUPDT"]
    assert seen == []


def test_an_edited_program_is_read_again(root: Path, tmp_path: Path) -> None:
    db = _scan(root)
    cache = tmp_path / "facts"
    _tools(root, cache).dataset_users("PROD.PAY.MASTER")
    path = root / "src" / "PAYEXTR.cbl"
    path.write_text(EXTRACT.replace("OPEN INPUT PAY-MASTER", "OPEN I-O PAY-MASTER"))
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))
    answer = _tools(root, cache).dataset_users("PROD.PAY.MASTER")
    assert answer == _tools(root).dataset_users("PROD.PAY.MASTER")
    assert _rows(
        db,
        "SELECT mode FROM program_dd_uses WHERE program = 'PAYEXTR'"
        " AND ddname = 'PAYMAST'",
    ) == [("I-O",)]


def test_a_scan_keeps_the_uses_of_the_files_still_there(
    root: Path, tmp_path: Path
) -> None:
    db = _scan(root)
    _tools(root, tmp_path / "facts").dataset_users("PROD.PAY.MASTER")
    (root / "src" / "PAYUPDT.cbl").unlink()
    _scan(root)
    assert _rows(db, "SELECT DISTINCT program FROM program_dd_uses") == [("PAYEXTR",)]
    assert _rows(db, "SELECT count(*) FROM scope_files WHERE uses IS NOT NULL") == [
        (1,)
    ]
