"""Tests for `lu testdata --mask` PII masking with key preservation."""

from __future__ import annotations

import json
from pathlib import Path

from lucille.cli import main as lu_main

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CUSTREAD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO CUSTDD.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE.
       01  CUST-REC.
           05  CUST-ID             PIC 9(6).
           05  CUST-SSN            PIC X(11).
           05  CUST-EMAIL          PIC X(24).
           05  CUST-BAL            PIC 9(5)V99.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT CUST-FILE
           READ CUST-FILE
           CLOSE CUST-FILE
           STOP RUN.
"""

JOB = """\
//CUSTJOB  JOB CLASS=A
//STEP1    EXEC PGM=CUSTREAD
//CUSTDD   DD DSN=APP.CUST.MASTER,DISP=SHR
"""


def test_lu_testdata_mask_masks_pii_and_preserves_ebcdic_output(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "CUSTREAD.cbl").write_text(PROGRAM, encoding="utf-8")
    (repo / "CUSTJOB.jcl").write_text(JOB, encoding="utf-8")
    db = tmp_path / "scan.db"
    out = tmp_path / "out"

    assert lu_main(["scan", str(repo), "--db", str(db)]) == 0
    rc = lu_main(
        [
            "testdata",
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(out),
            "--rows",
            "3",
            "--seed",
            "1",
            "--mask",
            "--format",
            "json",
        ]
    )
    assert rc == 0
    readable = (out / "readable" / "APP.CUST.MASTER.csv").read_text(encoding="utf-8")
    assert "XXX-XX-XXXX" in readable
    assert "redacted@example.invalid" in readable
    raw = (out / "APP.CUST.MASTER").read_bytes()
    rec_len = 6 + 11 + 24 + 7
    assert len(raw) == 3 * rec_len
    for i in range(3):
        rec = raw[i * rec_len : (i + 1) * rec_len]
        assert rec[6:17].decode("cp037").strip() == "XXX-XX-XXXX"
        assert rec[17:41].decode("cp037").strip() == "redacted@example.invalid"
    # Verify README was written too
    assert (out / "README.md").exists()
    assert json.dumps({"ok": True})


COMPOSITE_KEY_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMPKEY.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO CUSTDD
               ORGANIZATION IS INDEXED
               ACCESS MODE IS DYNAMIC
               RECORD KEY IS CUST-KEY.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE.
       01  CUST-REC.
           05  CUST-KEY.
               10  CUST-REGION     PIC X(2).
               10  CUST-SSN        PIC X(11).
           05  CUST-EMAIL          PIC X(24).
           05  CUST-BAL            PIC 9(7)V99.
           05  CUST-STATUS         PIC X(10).
           05  CUST-NOTES          PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT CUST-FILE
           READ CUST-FILE
           CLOSE CUST-FILE
           STOP RUN.
"""


def test_lu_testdata_mask_preserves_composite_key_pii_fields(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "COMPKEY.cbl").write_text(COMPOSITE_KEY_PROGRAM, encoding="utf-8")
    (repo / "CUSTJOB.jcl").write_text(
        JOB.replace("PGM=CUSTREAD", "PGM=COMPKEY"), encoding="utf-8"
    )
    db = tmp_path / "scan.db"
    out = tmp_path / "out"

    assert lu_main(["scan", str(repo), "--db", str(db)]) == 0
    rc = lu_main(
        [
            "testdata",
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--out",
            str(out),
            "--rows",
            "3",
            "--seed",
            "2",
            "--mask",
        ]
    )
    assert rc == 0
    readable = (out / "readable" / "APP.CUST.MASTER.csv").read_text(encoding="utf-8")
    # CUST-SSN is part of composite RECORD KEY CUST-KEY so it must NOT be masked.
    assert "XXX-XX-XXXX" not in readable
    # Non-key PII column CUST-EMAIL MUST still be masked.
    assert "redacted@example.invalid" in readable
