"""Regression tests for the scan findings of the second 2026-12-09 install /
CLI bug hunt: XCTL entry points, library DDs in job summaries, `lu metrics
--by`, content stamps."""

from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main
from lucille.scan.api import scan_repository

SCREEN = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. {name}.
       PROCEDURE DIVISION.
           EXEC CICS XCTL PROGRAM('{to}') END-EXEC
           GOBACK.
"""


def _lu(argv: list[str], monkeypatch: pytest.MonkeyPatch, cwd: Path) -> int:
    monkeypatch.chdir(cwd)
    try:
        return int(lucille_main(argv) or 0)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1


def test_xctl_does_not_hand_every_screen_every_transaction(tmp_path: Path) -> None:
    # 3: a menu and screens XCTLing to each other were each "reached by 4
    # entry points".
    (tmp_path / "cbl").mkdir()
    (tmp_path / "csd").mkdir()
    csd = []
    for n, (name, to) in enumerate(
        (("MENU", "SCRA"), ("SCRA", "SCRB"), ("SCRB", "MENU")), start=1
    ):
        (tmp_path / "cbl" / f"{name}.cbl").write_text(SCREEN.format(name=name, to=to))
        csd.append(
            f" DEFINE TRANSACTION(TRN{n}) GROUP(G)\n        PROGRAM({name})\n"
            f" DEFINE PROGRAM({name}) GROUP(G)\n"
        )
    (tmp_path / "csd" / "APP.CSD").write_text("".join(csd))
    db = tmp_path / "scan.db"
    scan_repository(tmp_path, db, jobs=1)
    con = sqlite3.connect(db)
    try:
        counts = dict(
            con.execute(
                "SELECT f.name, m.blast_entry_points FROM file_metrics m"
                " JOIN files f ON f.id = m.file_id WHERE f.kind = 'program'"
            )
        )
    finally:
        con.close()
    assert counts == {"MENU": 1, "SCRA": 1, "SCRB": 1}


RPT = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RPT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT INF ASSIGN TO INDD.
       DATA DIVISION.
       FILE SECTION.
       FD INF.
       01 IN-REC PIC X(80).
       PROCEDURE DIVISION.
           OPEN INPUT INF
           CLOSE INF
           GOBACK.
"""
RPTJOB = """\
//RPTJOB   JOB 'X',CLASS=A
//STEP01   EXEC PGM=RPT
//STEPLIB  DD DISP=SHR,DSN=SYS1.MY.LOADLIB
//INDD     DD DISP=SHR,DSN=PROD.DAILY.INPUT
"""


def test_a_job_summary_leaves_load_libraries_out_of_its_reads(
    tmp_path: Path,
) -> None:
    # 4a: "Reads SYS1.MY.LOADLIB, PROD.DAILY.INPUT".
    (tmp_path / "cbl").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "cbl" / "RPT.cbl").write_text(RPT)
    (tmp_path / "jcl" / "RPTJOB.jcl").write_text(RPTJOB)
    db = tmp_path / "scan.db"
    scan_repository(tmp_path, db, jobs=1)
    con = sqlite3.connect(db)
    try:
        [text] = con.execute(
            "SELECT s.text FROM summaries s JOIN files f ON f.id = s.file_id"
            " WHERE f.name = 'RPTJOB'"
        ).fetchone()
    finally:
        con.close()
    assert "PROD.DAILY.INPUT" in text and "LOADLIB" not in text


def test_metrics_by_a_key_shows_that_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # 6: `--by dead` ranked by dead paragraphs and printed none.
    (tmp_path / "cbl").mkdir()
    (tmp_path / "cbl" / "RPT.cbl").write_text(RPT)
    assert _lu(["scan", "."], monkeypatch, tmp_path) == 0
    capsys.readouterr()
    _lu(["metrics", "--by", "dead"], monkeypatch, tmp_path)
    out = capsys.readouterr().out
    # the ranked row itself, not the `unused:` summary, names the key
    [row] = [line for line in out.splitlines() if line.lstrip().startswith("RPT ")]
    assert re.search(r"dead paragraphs\s+\d+", row)


def test_a_touched_file_keeps_its_stamp_and_an_edit_changes_it(
    tmp_path: Path,
) -> None:
    # 5: results were stamped by mtime, so a `touch` re-parsed everything.
    from lucille.cobol.api import facts_stamp

    path = tmp_path / "A.cpy"
    path.write_text("       01 A PIC X.\n")
    before = facts_stamp(str(path))
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 10**9))
    assert facts_stamp(str(path)) == before
    path.write_text("       01 A PIC 9.\n")
    assert facts_stamp(str(path)) != before
