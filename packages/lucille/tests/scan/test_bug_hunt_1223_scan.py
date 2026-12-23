"""Regression unit tests for scan bug fixes:
- Control-card member tracking in ``auxiliary_stamps`` / ``_up_to_date``
- Extensionless HLASM DSECT copybook sniffing & COPY resolution
- Extensionless definition member (CSD/BMS/DDL/DBD/PSB/MFS/ACB) sniffing
- Mutually exclusive IF/THEN/ELSE ``&&TEMP`` dataset origins in ``data_relations``
"""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from lucille.scan import discover, map_cli, mock_results, runner


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _query(db: Path, sql: str) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(db)) as con:
        return con.execute(sql).fetchall()


# -- 1. Control members invalidate _up_to_date() -----------------------------


def test_up_to_date_invalidates_on_control_member_add_edit_and_delete(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _write(
        repo,
        "jcl/JOB1.jcl",
        "//JOB1     JOB (ACCT),'CTL',CLASS=A\n"
        "//S1       EXEC PGM=IDCAMS\n"
        "//SYSIN    DD DSN=APP.CTLLIB(MYCTL),DISP=SHR\n",
    )
    db = repo / ".lucille" / "lucille-connections.db"
    runner.scan_repository(repo, db, store_results=False)
    assert map_cli._up_to_date(db, repo) is True

    # Adding a control member invalidates _up_to_date
    ctl = _write(repo, "ctl/MYCTL.ctl", "  DELETE PROD.OLD.DS\n")
    assert map_cli._up_to_date(db, repo) is False
    runner.scan_repository(repo, db, incremental=True, store_results=False)
    assert map_cli._up_to_date(db, repo) is True
    assert _query(
        db, "SELECT target_name FROM connections WHERE type='names_dataset'"
    ) == [("PROD.OLD.DS",)]

    # Editing the control member invalidates _up_to_date
    time.sleep(0.05)
    ctl.write_text("  DELETE PROD.NEW.DS\n", encoding="utf-8")
    assert map_cli._up_to_date(db, repo) is False
    runner.scan_repository(repo, db, incremental=True, store_results=False)
    assert map_cli._up_to_date(db, repo) is True
    assert _query(
        db, "SELECT target_name FROM connections WHERE type='names_dataset'"
    ) == [("PROD.NEW.DS",)]

    # Deleting the control member invalidates _up_to_date
    ctl.unlink()
    assert map_cli._up_to_date(db, repo) is False
    runner.scan_repository(repo, db, incremental=True, store_results=False)
    assert map_cli._up_to_date(db, repo) is True
    assert (
        _query(db, "SELECT target_name FROM connections WHERE type='names_dataset'")
        == []
    )


def test_auxiliary_stamps_skips_control_member_symlink_outside_root(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "secret.ctl"
    outside.write_text("  DELETE SECRET.DS\n", encoding="utf-8")
    (repo / "ctl").mkdir()
    _write(repo, "ctl/OWN.ctl", "  DELETE OWN.DS\n")
    os.symlink(outside, repo / "ctl" / "ESC.ctl")

    stamps = mock_results.auxiliary_stamps(repo)
    assert "ctl/OWN.ctl" in stamps
    assert "ctl/ESC.ctl" not in stamps


# -- 2. Extensionless HLASM DSECT copybook sniffing --------------------------


def test_sniff_classifies_extensionless_asm_dsect_as_copybook(tmp_path: Path) -> None:
    dsect_text = "APPDSECT DSECT\nFLD1     DS    CL8\nFLD2     DS    F\n"
    short_dsect = "SHORTDS  DSECT\nFLD1     DS    F\n"
    prog_with_dsect = (
        "MYPROG   CSECT\n"
        "         USING MYPROG,12\n"
        "         BR    14\n"
        "WORK     DSECT\n"
        "W1       DS    F\n"
        "         END   MYPROG\n"
    )
    assert discover.sniff(dsect_text) == ("asm", "copybook")
    assert discover.sniff(short_dsect) == ("asm", "copybook")
    assert discover.sniff(prog_with_dsect) == ("asm", "program")

    repo = tmp_path / "repo"
    _write(repo, "maclib/APPDSECT", dsect_text)
    _write(
        repo,
        "asm/USEDS.asm",
        "USEDS    CSECT\n         COPY  APPDSECT\n         END   USEDS\n",
    )
    db = tmp_path / "scan.db"
    runner.scan_repository(repo, db, store_results=False)
    assert _query(db, "SELECT kind FROM files WHERE path='maclib/APPDSECT'") == [
        ("copybook",)
    ]
    assert _query(
        db, "SELECT resolution FROM connections WHERE target_name='APPDSECT'"
    ) == [("resolved",)]


# -- 3. Extensionless definition member sniffing -----------------------------


def test_sniff_discovers_extensionless_definitions_without_hijacking_code(
    tmp_path: Path,
) -> None:
    csd = "DEFINE TRANSACTION(ORDT) GROUP(APPGRP) PROGRAM(ORDPOST)\n"
    ddl = (
        "CREATE TABLESPACE TS1 IN DB1 USING STOGROUP SYSDEFLT;\n"
        "CREATE TABLESPACE TS2 IN DB1 USING STOGROUP SYSDEFLT;\n"
        "CREATE TABLESPACE TS3 IN DB1 USING STOGROUP SYSDEFLT;\n"
        "CREATE TABLE PROD.ORDERS (ORD_ID CHAR(6) NOT NULL);\n"
    )
    bms = (
        "CUSTSET  DFHMSD TYPE=&SYSPARM,MODE=INOUT,LANG=COBOL\n"
        "CUSTMAP  DFHMDI SIZE=(24,80)\n"
        "         DFHMDF POS=(1,1),LENGTH=10,INITIAL='HELLO'\n"
        "         DFHMSD TYPE=FINAL\n"
        "         END\n"
    )
    dbd = (
        "         DBD   NAME=CUSTDBD,ACCESS=HDAM\n"
        "         SEGM  NAME=CUSTSEG,BYTES=80\n"
        "         DBDGEN\n"
        "         FINISH\n"
        "         END\n"
    )
    psb = (
        "         PCB   TYPE=DB,DBDNAME=CUSTDBD,PROCOPT=G\n"
        "         SENSEG NAME=CUSTSEG\n"
        "         PSBGEN LANG=COBOL,PSBNAME=CUSTPSB\n"
        "         END\n"
    )
    mfs = "MFSFMT   FMT\n         DEV   TYPE=(3270,2),FEAT=IGNORE\n         FMTEND\n"

    for sample in (csd, ddl, bms, dbd, psb, mfs):
        assert discover.sniff(sample) == ("defs", "definition")

    # COBOL, JCL, PL/I, REXX, and ASM programs are not hijacked
    cobol_ddl = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SQLPGM.\n"
        "       PROCEDURE DIVISION.\n"
        "           EXEC SQL CREATE TABLE T1 (C1 INT) END-EXEC.\n"
        "           STOP RUN.\n"
    )
    pl1_prog = (
        "PLIPGM: PROC OPTIONS(MAIN);\n"
        "  /* CREATE TABLE PROD.IGNORED (ID INT); */\n"
        "  PUT LIST('OK');\n"
        "END PLIPGM;\n"
    )
    rexx_exec = "/* REXX */\nSAY 'DEFINE TRANSACTION(X)'\nEXIT 0\n"
    assert discover.sniff(cobol_ddl) == ("cobol", "program")
    assert discover.sniff(pl1_prog) == ("pl1", "program")
    assert discover.sniff(rexx_exec) == ("rexx", "exec")

    repo = tmp_path / "repo"
    _write(repo, "defs/APPCSD", csd)
    _write(repo, "defs/APPDDL", ddl)
    _write(repo, "defs/APPBMS", bms)
    _write(repo, "defs/CUSTDBD", dbd)
    _write(repo, "defs/CUSTPSB", psb)
    db = tmp_path / "defs.db"
    runner.scan_repository(repo, db, store_results=False)
    kinds = dict(_query(db, "SELECT path, kind FROM files"))
    assert kinds == {
        "defs/APPCSD": "csd",
        "defs/APPDDL": "ddl",
        "defs/APPBMS": "bms",
        "defs/CUSTDBD": "dbd",
        "defs/CUSTPSB": "psb",
    }


# -- 4. IF/THEN/ELSE exclusive temp dataset origins -------------------------


def test_data_relations_filters_exclusive_if_else_temp_origins(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _write(
        repo,
        "jcl/BRANCH.jcl",
        "//BRANCH   JOB (ACCT),'IF',CLASS=A\n"
        "//S0       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=PROD.BASE.IN,DISP=SHR\n"
        "//SYSUT2   DD DSN=&&WORK,DISP=(NEW,PASS)\n"
        "//IF1      IF (S0.RC = 0) THEN\n"
        "//S1       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=PROD.THEN.IN,DISP=SHR\n"
        "//SYSUT2   DD DSN=&&WORK,DISP=(OLD,PASS)\n"
        "//         ELSE\n"
        "//S2       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=&&WORK,DISP=(OLD,PASS)\n"
        "//SYSUT2   DD DSN=PROD.ELSE.OUT,DISP=(NEW,CATLG)\n"
        "//S3       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=PROD.ELSE.IN,DISP=SHR\n"
        "//SYSUT2   DD DSN=&&WORK,DISP=(OLD,PASS)\n"
        "//         ENDIF\n"
        "//S4       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=&&WORK,DISP=(OLD,DELETE)\n"
        "//SYSUT2   DD DSN=PROD.AFTER.OUT,DISP=(NEW,CATLG)\n",
    )
    db = tmp_path / "branch.db"
    runner.scan_repository(repo, db, store_results=False)
    else_sources = {
        r[0]
        for r in _query(
            db,
            "SELECT source_name FROM data_relations WHERE target_name='PROD.ELSE.OUT'",
        )
    }
    after_sources = {
        r[0]
        for r in _query(
            db,
            "SELECT source_name FROM data_relations WHERE target_name='PROD.AFTER.OUT'",
        )
    }
    # ELSE sees S0's base origin, never S1's THEN-only origin
    assert else_sources == {"PROD.BASE.IN"}
    # After ENDIF, both THEN and ELSE origins (plus base) can reach S4
    assert {"PROD.THEN.IN", "PROD.ELSE.IN"} <= after_sources


def test_data_relations_keeps_same_source_written_in_both_if_else_arms(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _write(
        repo,
        "jcl/SAME.jcl",
        "//SAME     JOB (ACCT),'SAME',CLASS=A\n"
        "//IF1      IF (RC = 0) THEN\n"
        "//S1       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=PROD.SHARED.IN,DISP=SHR\n"
        "//SYSUT2   DD DSN=&&WORK,DISP=(NEW,PASS)\n"
        "//         ELSE\n"
        "//S2       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=PROD.SHARED.IN,DISP=SHR\n"
        "//SYSUT2   DD DSN=&&WORK,DISP=(NEW,PASS)\n"
        "//S3       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=&&WORK,DISP=(OLD,PASS)\n"
        "//SYSUT2   DD DSN=PROD.ELSE.OUT,DISP=(NEW,CATLG)\n"
        "//         ENDIF\n",
    )
    db = tmp_path / "same.db"
    runner.scan_repository(repo, db, store_results=False)
    else_sources = {
        r[0]
        for r in _query(
            db,
            "SELECT source_name FROM data_relations WHERE target_name='PROD.ELSE.OUT'",
        )
    }
    assert else_sources == {"PROD.SHARED.IN"}
