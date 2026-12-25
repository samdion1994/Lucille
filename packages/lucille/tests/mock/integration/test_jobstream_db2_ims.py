"""End-to-end GnuCOBOL integration tests for real persistent DB2 (SQLite) and
IMS/DL/I (`DliDatabase` / `ImsBatchTask`) in `lu mock job` and `lu mock app`."""

from __future__ import annotations

import json
from pathlib import Path

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

_DDL = """\
CREATE TABLE ACCOUNTS (
    ACCT_ID CHAR(4) NOT NULL PRIMARY KEY,
    BAL     INTEGER NOT NULL
);
"""

_DBD = """\
         DBD   NAME=CUSTDB,ACCESS=HDAM
         SEGM  NAME=CUSTSEG,PARENT=0,BYTES=20
         FIELD NAME=(CUSTID,SEQ,U),BYTES=4,START=1,TYPE=C
         FIELD NAME=CUSTNAME,BYTES=16,START=5,TYPE=C
         DBDGEN
         FINISH
         END
"""

_PSB_LOAD = """\
         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=I,KEYLEN=4
         SENSEG NAME=CUSTSEG,PARENT=0
         PSBGEN LANG=COBOL,PSBNAME=LOADPSB,CMPAT=NO
         END
"""

_PSB_UPD = """\
         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=A,KEYLEN=4
         SENSEG NAME=CUSTSEG,PARENT=0
         PSBGEN LANG=COBOL,PSBNAME=UPDPSB,CMPAT=NO
         END
"""

_DB2_INS_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DB2INS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-ID   PIC X(4) VALUE '0001'.
       01 WS-BAL  PIC S9(9) COMP VALUE 100.
       EXEC SQL INCLUDE SQLCA END-EXEC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               INSERT INTO ACCOUNTS (ACCT_ID, BAL)
               VALUES (:WS-ID, :WS-BAL)
           END-EXEC.
           IF SQLCODE NOT = 0
               MOVE 12 TO RETURN-CODE
           END-IF.
           GOBACK.
"""

_DB2_UPD_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DB2UPD.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-ID   PIC X(4) VALUE '0001'.
       01 WS-BAL  PIC S9(9) COMP VALUE 0.
       EXEC SQL INCLUDE SQLCA END-EXEC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               SELECT BAL INTO :WS-BAL
               FROM ACCOUNTS
               WHERE ACCT_ID = :WS-ID
           END-EXEC.
           IF SQLCODE NOT = 0
               MOVE 16 TO RETURN-CODE
               GOBACK
           END-IF.
           ADD 50 TO WS-BAL.
           EXEC SQL
               UPDATE ACCOUNTS
               SET BAL = :WS-BAL
               WHERE ACCT_ID = :WS-ID
           END-EXEC.
           IF SQLCODE NOT = 0
               MOVE 12 TO RETURN-CODE
           END-IF.
           GOBACK.
"""

_IMS_LOAD_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSLOAD.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-ISRT PIC X(4) VALUE 'ISRT'.
       01 WS-SSA  PIC X(8) VALUE 'CUSTSEG '.
       01 WS-SEG  PIC X(20) VALUE '0001ALICE           '.
       LINKAGE SECTION.
       01 CUST-PCB.
          05 PCB-DBD     PIC X(8).
          05 PCB-LVL     PIC X(2).
          05 PCB-STAT    PIC X(2).
          05 PCB-OPT     PIC X(4).
          05 PCB-RES     PIC X(4).
          05 PCB-SEG     PIC X(8).
          05 PCB-KFLEN   PIC S9(9) COMP.
          05 PCB-NSEN    PIC S9(9) COMP.
          05 PCB-KFB     PIC X(12).
       PROCEDURE DIVISION.
           ENTRY 'DLITCBL' USING CUST-PCB.
       MAIN-PARA.
           CALL 'CBLTDLI' USING WS-ISRT CUST-PCB WS-SEG WS-SSA.
           IF PCB-STAT NOT = SPACES
               MOVE 12 TO RETURN-CODE
           END-IF.
           GOBACK.
"""

_IMS_UPD_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMSUPD.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-GHU  PIC X(4) VALUE 'GHU '.
       01 WS-REPL PIC X(4) VALUE 'REPL'.
       01 WS-CHKP PIC X(4) VALUE 'CHKP'.
       01 WS-CKID PIC X(8) VALUE 'CHK00001'.
       01 WS-SSA  PIC X(25) VALUE 'CUSTSEG (CUSTID  = 0001)'.
       01 WS-SEG.
          05 SEG-ID   PIC X(4).
          05 SEG-NAME PIC X(16).
       LINKAGE SECTION.
       01 IO-PCB.
          05 IO-LTERM PIC X(8).
          05 IO-RES   PIC X(2).
          05 IO-STAT  PIC X(2).
          05 IO-REST  PIC X(36).
       01 CUST-PCB.
          05 PCB-DBD     PIC X(8).
          05 PCB-LVL     PIC X(2).
          05 PCB-STAT    PIC X(2).
          05 PCB-OPT     PIC X(4).
          05 PCB-RES     PIC X(4).
          05 PCB-SEG     PIC X(8).
          05 PCB-KFLEN   PIC S9(9) COMP.
          05 PCB-NSEN    PIC S9(9) COMP.
          05 PCB-KFB     PIC X(12).
       PROCEDURE DIVISION.
           ENTRY 'DLITCBL' USING IO-PCB CUST-PCB.
       MAIN-PARA.
           CALL 'CBLTDLI' USING WS-GHU CUST-PCB WS-SEG WS-SSA.
           IF PCB-STAT NOT = SPACES
               MOVE 16 TO RETURN-CODE
               GOBACK
           END-IF.
           IF SEG-NAME(1:5) = 'ALICE'
               MOVE 'ALICE UPDATED   ' TO SEG-NAME
           END-IF.
           CALL 'CBLTDLI' USING WS-REPL CUST-PCB WS-SEG.
           IF PCB-STAT NOT = SPACES
               MOVE 12 TO RETURN-CODE
               GOBACK
           END-IF.
           CALL 'CBLTDLI' USING WS-CHKP IO-PCB WS-CKID.
           IF IO-STAT NOT = SPACES
               MOVE 8 TO RETURN-CODE
           END-IF.
           GOBACK.
"""


@requires_docker
def test_job_real_db2_multi_step_end_to_end(tmp_path: Path) -> None:
    src = tmp_path / "src"
    data = tmp_path / "data"
    expected = tmp_path / "expected"
    src.mkdir()
    data.mkdir()
    (src / "DB2INS.cbl").write_text(_DB2_INS_CBL, encoding="utf-8")
    (src / "DB2UPD.cbl").write_text(_DB2_UPD_CBL, encoding="utf-8")
    ddl = tmp_path / "schema.sql"
    ddl.write_text(_DDL, encoding="utf-8")
    seed = tmp_path / "seed.json"
    seed.write_text(
        json.dumps({"ACCOUNTS": [{"ACCT_ID": "0000", "BAL": 25}]}),
        encoding="utf-8",
    )
    jcl = tmp_path / "DB2JOB.jcl"
    jcl.write_text(
        """\
//DB2JOB JOB (1),'DB2E2E'
//STEP1 EXEC PGM=IKJEFT01
//SYSTSIN DD *
  DSN SYSTEM(DB2P)
  RUN PROGRAM(DB2INS) PLAN(P1)
  END
/*
//STEP2 EXEC PGM=IKJEFT01
//SYSTSIN DD *
  DSN SYSTEM(DB2P)
  RUN PROGRAM(DB2UPD) PLAN(P1)
  END
/*
""",
        encoding="utf-8",
    )
    report = tmp_path / "record.json"
    code = main(
        [
            "job",
            str(jcl),
            "--src",
            str(src),
            "--data",
            str(data),
            "--expected",
            str(expected),
            "--ddl",
            str(ddl),
            "--db-seed",
            str(seed),
            "--record",
            "--json-report",
            str(report),
        ]
    )
    assert code == 0, report.read_text(encoding="utf-8") if report.is_file() else ""
    snap = expected / "DB2.ACCOUNTS.json"
    assert snap.is_file()
    assert json.loads(snap.read_text(encoding="utf-8")) == [
        {"ACCT_ID": "0000", "BAL": 25},
        {"ACCT_ID": "0001", "BAL": 150},
    ]

    cmp_report = tmp_path / "compare.json"
    code2 = main(
        [
            "job",
            str(jcl),
            "--src",
            str(src),
            "--data",
            str(data),
            "--expected",
            str(expected),
            "--ddl",
            str(ddl),
            "--db-seed",
            str(seed),
            "--json-report",
            str(cmp_report),
        ]
    )
    assert code2 == 0, cmp_report.read_text(encoding="utf-8")


@requires_docker
def test_job_real_ims_multi_step_end_to_end(tmp_path: Path) -> None:
    src = tmp_path / "src"
    dbd = tmp_path / "dbd"
    psb = tmp_path / "psb"
    data = tmp_path / "data"
    expected = tmp_path / "expected"
    for folder in (src, dbd, psb, data):
        folder.mkdir()
    (src / "IMSLOAD.cbl").write_text(_IMS_LOAD_CBL, encoding="utf-8")
    (src / "IMSUPD.cbl").write_text(_IMS_UPD_CBL, encoding="utf-8")
    (dbd / "CUSTDB.dbd").write_text(_DBD, encoding="utf-8")
    (psb / "LOADPSB.psb").write_text(_PSB_LOAD, encoding="utf-8")
    (psb / "UPDPSB.psb").write_text(_PSB_UPD, encoding="utf-8")
    jcl = tmp_path / "IMSJOB.jcl"
    jcl.write_text(
        """\
//IMSJOB JOB (1),'IMSE2E'
//STEP1 EXEC PGM=DFSRRC00,PARM='DLI,IMSLOAD,LOADPSB'
//STEP2 EXEC PGM=DFSRRC00,PARM='BMP,IMSUPD,UPDPSB'
""",
        encoding="utf-8",
    )
    report = tmp_path / "ims_record.json"
    code = main(
        [
            "job",
            str(jcl),
            "--src",
            str(src),
            "--data",
            str(data),
            "--expected",
            str(expected),
            "--dbd",
            str(dbd),
            "--psb",
            str(psb),
            "--record",
            "--json-report",
            str(report),
        ]
    )
    assert code == 0, report.read_text(encoding="utf-8") if report.is_file() else ""
    snap = expected / "IMS.CUSTDB.seg"
    assert snap.is_file()
    assert b"CUSTSEG 0001ALICE UPDATED" in snap.read_bytes()

    cmp_report = tmp_path / "ims_compare.json"
    code2 = main(
        [
            "job",
            str(jcl),
            "--src",
            str(src),
            "--data",
            str(data),
            "--expected",
            str(expected),
            "--dbd",
            str(dbd),
            "--psb",
            str(psb),
            "--json-report",
            str(cmp_report),
        ]
    )
    assert code2 == 0, cmp_report.read_text(encoding="utf-8")


@requires_docker
def test_app_real_db2_and_ims_carry_across_jobs_end_to_end(tmp_path: Path) -> None:
    root = tmp_path / "shop"
    for sub in ("jcl", "src", "ddl", "dbd", "psb"):
        (root / sub).mkdir(parents=True)
    (root / "ddl" / "schema.sql").write_text(_DDL, encoding="utf-8")
    (root / "dbd" / "CUSTDB.dbd").write_text(_DBD, encoding="utf-8")
    (root / "psb" / "LOADPSB.psb").write_text(_PSB_LOAD, encoding="utf-8")
    (root / "psb" / "UPDPSB.psb").write_text(_PSB_UPD, encoding="utf-8")
    (root / "src" / "DB2INS.cbl").write_text(_DB2_INS_CBL, encoding="utf-8")
    (root / "src" / "DB2UPD.cbl").write_text(_DB2_UPD_CBL, encoding="utf-8")
    (root / "src" / "IMSLOAD.cbl").write_text(_IMS_LOAD_CBL, encoding="utf-8")
    (root / "src" / "IMSUPD.cbl").write_text(_IMS_UPD_CBL, encoding="utf-8")
    (root / "jcl" / "JOB1.jcl").write_text(
        """\
//JOB1 JOB (1),'LOAD'
//S1 EXEC PGM=IKJEFT01
//SYSTSIN DD *
  RUN PROGRAM(DB2INS) PLAN(P1)
/*
//S2 EXEC PGM=DFSRRC00,PARM='DLI,IMSLOAD,LOADPSB'
""",
        encoding="utf-8",
    )
    (root / "jcl" / "JOB2.jcl").write_text(
        """\
//JOB2 JOB (1),'POST'
//S1 EXEC PGM=IKJEFT01
//SYSTSIN DD *
  RUN PROGRAM(DB2UPD) PLAN(P1)
/*
//S2 EXEC PGM=DFSRRC00,PARM='BMP,IMSUPD,UPDPSB'
""",
        encoding="utf-8",
    )
    assert main(["app", "init", str(root), "--no-mocks", "--force"]) == 0
    rec_json = tmp_path / "app_rec.json"
    assert (
        main(
            [
                "app",
                "run",
                str(root / "app.toml"),
                "--record",
                "--json-report",
                str(rec_json),
            ]
        )
        == 0
    )
    assert json.loads(
        (root / "app" / "expected" / "JOB2" / "DB2.ACCOUNTS.json").read_text(
            encoding="utf-8"
        )
    ) == [{"ACCT_ID": "0001", "BAL": 150}]
    assert (
        b"CUSTSEG 0001ALICE UPDATED"
        in (root / "app" / "expected" / "JOB2" / "IMS.CUSTDB.seg").read_bytes()
    )
    cmp_json = tmp_path / "app_cmp.json"
    assert (
        main(
            [
                "app",
                "run",
                str(root / "app.toml"),
                "--json-report",
                str(cmp_json),
            ]
        )
        == 0
    )
