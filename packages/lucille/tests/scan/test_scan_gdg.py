"""GDG identification in the scan database (connections, dataset_touches,
dataset_metrics, and ``lu metrics``)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from lucille.scan.api import metrics_main, scan_repository

DEFGDG = """\
//DEFGDG   JOB (ACCT),'DEF GDG'
//DEFINE   EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//SYSIN    DD *
  DEFINE GENERATIONDATAGROUP ( -
    NAME(PROD.SALES.HIST) -
    LIMIT(5) -
    SCRATCH NOEMPTY )
  DEFINE GDG (NAME(PROD.SALES.ARCH) LIMIT(30) SCRATCH)
/*
"""

IEHGDG = """\
//IEHGDG   JOB (ACCT),'IEHPROGM GDG'
//BLDG     EXEC PGM=IEHPROGM
//SYSPRINT DD SYSOUT=*
//SYSIN    DD *
  BLDG INDEX=PROD.AUDIT.LOG,ENTRIES=3,EMPTY,DELETE
/*
"""

WRITEGEN = """\
//WRITEGEN JOB (ACCT),'WRITE'
//WRITE    EXEC PGM=SALESWR
//SALESOUT DD DSN=PROD.SALES.HIST(+1),DISP=(NEW,CATLG,DELETE)
//AUDIT    EXEC PGM=SORT
//SORTOUT  DD DSN=PROD.AUDIT.LOG(+1),DISP=(NEW,CATLG,DELETE)
//PLAIN    EXEC PGM=IEBGENER
//SYSUT1   DD DSN=PROD.PLAIN.FILE,DISP=SHR
//SYSUT2   DD DSN=PROD.PLAIN.OUT,DISP=(NEW,CATLG,DELETE)
"""

READGEN = """\
//READGEN  JOB (ACCT),'READ'
//READ     EXEC PGM=SALESRD
//SALESIN  DD DSN=PROD.SALES.HIST(0),DISP=SHR
//PREVIN   DD DSN=PROD.SALES.HIST(-1),DISP=SHR
"""

READALL = """\
//READALL  JOB (ACCT),'READ ALL'
//COPY     EXEC PGM=IEBGENER
//SYSUT1   DD DSN=PROD.SALES.HIST,DISP=SHR
//SYSUT2   DD SYSOUT=*
"""

READABS = """\
//READABS  JOB (ACCT),'READ ABS'
//COPY     EXEC PGM=IEBGENER
//SYSUT1   DD DSN=PROD.SALES.HIST.G0001V00,DISP=SHR
//SYSUT2   DD SYSOUT=*
"""

SALESWR = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SALESWR.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT SALES-OUT ASSIGN TO SALESOUT.
       DATA DIVISION.
       FILE SECTION.
       FD  SALES-OUT.
       01  SALES-OUT-REC PIC X(80).
       PROCEDURE DIVISION.
           OPEN OUTPUT SALES-OUT
           WRITE SALES-OUT-REC
           CLOSE SALES-OUT
           GOBACK.
"""

SALESRD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SALESRD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT SALES-IN ASSIGN TO SALESIN.
           SELECT PREV-IN  ASSIGN TO PREVIN.
       DATA DIVISION.
       FILE SECTION.
       FD  SALES-IN.
       01  SALES-IN-REC PIC X(80).
       FD  PREV-IN.
       01  PREV-IN-REC PIC X(80).
       PROCEDURE DIVISION.
           OPEN INPUT SALES-IN PREV-IN
           READ SALES-IN
           READ PREV-IN
           CLOSE SALES-IN PREV-IN
           GOBACK.
"""


def _scan_fixture(tmp_path: Path) -> Path:
    (tmp_path / "jcl").mkdir()
    (tmp_path / "cobol").mkdir()
    for name, text in (
        ("DEFGDG.jcl", DEFGDG),
        ("IEHGDG.jcl", IEHGDG),
        ("WRITEGEN.jcl", WRITEGEN),
        ("READGEN.jcl", READGEN),
        ("READALL.jcl", READALL),
        ("READABS.jcl", READABS),
    ):
        (tmp_path / "jcl" / name).write_text(text, encoding="utf-8")
    (tmp_path / "cobol" / "SALESWR.cbl").write_text(SALESWR, encoding="utf-8")
    (tmp_path / "cobol" / "SALESRD.cbl").write_text(SALESRD, encoding="utf-8")
    db = tmp_path / "gdg.db"
    scan_repository(tmp_path, db)
    return db


def test_idcams_and_iehprogm_gdg_definitions_stored_with_attributes(
    tmp_path: Path,
) -> None:
    db = _scan_fixture(tmp_path)
    with closing(sqlite3.connect(db)) as con:
        rows = {
            target: json.loads(detail)
            for target, detail in con.execute(
                "SELECT target_name, detail_json FROM connections "
                "WHERE type = 'names_dataset'"
            )
        }
    assert rows["PROD.SALES.HIST"]["command"] == "IDCAMS DEFINE GDG"
    assert rows["PROD.SALES.HIST"]["use"] == "define"
    assert rows["PROD.SALES.HIST"]["gdg"] == {
        "limit": 5,
        "empty": False,
        "scratch": True,
    }
    assert rows["PROD.SALES.ARCH"]["gdg"] == {
        "limit": 30,
        "empty": False,
        "scratch": True,
    }
    assert rows["PROD.AUDIT.LOG"]["command"] == "IEHPROGM BLDG"
    assert rows["PROD.AUDIT.LOG"]["use"] == "define"
    assert rows["PROD.AUDIT.LOG"]["gdg"] == {
        "limit": 3,
        "empty": True,
        "scratch": True,
    }


def test_dataset_rows_carry_gdg_base_and_generation(tmp_path: Path) -> None:
    db = _scan_fixture(tmp_path)
    with closing(sqlite3.connect(db)) as con:
        by_target = {
            (ctype, target): json.loads(detail)
            for ctype, target, detail in con.execute(
                "SELECT type, target_name, detail_json FROM connections "
                "WHERE target_kind = 'dataset'"
            )
        }
    plus1 = by_target[("creates_dataset", "PROD.SALES.HIST(+1)")]
    assert plus1["gdg_base"] == "PROD.SALES.HIST"
    assert plus1["generation"] == "+1"

    abs_row = by_target[("depends_on_dataset", "PROD.SALES.HIST.G0001V00")]
    assert abs_row["gdg_base"] == "PROD.SALES.HIST"
    assert abs_row["generation"] == "G0001V00"

    plain = by_target[("depends_on_dataset", "PROD.PLAIN.FILE")]
    assert "gdg_base" not in plain
    assert "generation" not in plain

    # Derived COBOL rows carry gdg_base and generation too
    cobol_wr = by_target[("COBOL_DATASET_WRITES", "PROD.SALES.HIST(+1)")]
    assert cobol_wr["gdg_base"] == "PROD.SALES.HIST"
    assert cobol_wr["generation"] == "+1"


def test_dataset_touches_records_generation_and_define_mode(tmp_path: Path) -> None:
    db = _scan_fixture(tmp_path)
    with closing(sqlite3.connect(db)) as con:
        touches = con.execute(
            "SELECT dataset, job, ddname, mode, generation "
            "FROM dataset_touches WHERE dataset LIKE 'PROD.SALES.HIST%' "
            "ORDER BY job, ddname, line"
        ).fetchall()
    # Absolute generation folds under the base dataset, never a separate dataset
    assert all(row[0] == "PROD.SALES.HIST" for row in touches)
    assert ("PROD.SALES.HIST", "DEFGDG", "", "define", "") in touches
    assert ("PROD.SALES.HIST", "WRITEGEN", "SALESOUT", "write", "+1") in touches
    assert ("PROD.SALES.HIST", "READGEN", "SALESIN", "read", "0") in touches
    assert ("PROD.SALES.HIST", "READGEN", "PREVIN", "read", "-1") in touches
    assert ("PROD.SALES.HIST", "READALL", "SYSUT1", "read", "") in touches
    assert ("PROD.SALES.HIST", "READABS", "SYSUT1", "read", "G0001V00") in touches


def test_dataset_metrics_marks_gdg_limit_and_excludes_define_from_writes(
    tmp_path: Path, capsys: object
) -> None:
    db = _scan_fixture(tmp_path)
    with closing(sqlite3.connect(db)) as con:
        by_name = {
            name: (gdg, gdg_limit, jobs, read_steps, write_steps)
            for name, gdg, gdg_limit, jobs, read_steps, write_steps in con.execute(
                "SELECT name, gdg, gdg_limit, jobs, read_steps, write_steps "
                "FROM dataset_metrics"
            )
        }
    assert "PROD.SALES.HIST.G0001V00" not in by_name
    assert by_name["PROD.SALES.HIST"] == (1, 5, 5, 3, 1)
    assert by_name["PROD.AUDIT.LOG"] == (1, 3, 2, 0, 1)
    assert by_name["PROD.PLAIN.FILE"][:2] == (0, None)

    assert metrics_main(["PROD.SALES.HIST", "--db", str(db), "--format", "json"]) == 0
    [out_json] = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert out_json["gdg"] is True
    assert out_json["gdg_limit"] == 5
    gens = {(u["job"], u["ddname"]): u["generation"] for u in out_json["touches"]}
    assert gens[("READGEN", "SALESIN")] == "0"
    assert gens[("READGEN", "PREVIN")] == "-1"
    assert gens[("READABS", "SYSUT1")] == "G0001V00"

    assert metrics_main(["PROD.SALES.HIST", "--db", str(db)]) == 0
    out_text = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "(dataset, GDG, LIMIT 5)" in out_text
    assert "(0)" in out_text
    assert "(all generations)" in out_text
    assert "(G0001V00)" in out_text
    assert "define" in out_text
