"""Unit and CLI tests for ``lucille.workspace.field_impact``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.workspace.field_impact import (
    analyze_field_impact,
    main,
    parse_pic_size,
    render_report,
)

# ---------------------------------------------------------------------------
# 1. PIC / USAGE byte-size calculator tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pic", "usage", "occurs", "expected_bytes", "expected_digits", "expected_cat"),
    [
        ("X(10)", "", 1, 10, 0, "alphanumeric"),
        ("XXX", "", 1, 3, 0, "alphanumeric"),
        ("A(8)", "", 1, 8, 0, "alphabetic"),
        ("9(5)V99", "", 1, 7, 7, "numeric"),
        ("99999", "", 1, 5, 5, "numeric"),
        ("S9(9)V99", "COMP-3", 1, 6, 11, "numeric"),
        ("S9(11)V99 COMP-3", "", 1, 7, 13, "numeric"),
        ("PIC S9(9)V99 USAGE IS PACKED-DECIMAL.", "", 1, 6, 11, "numeric"),
        ("S9(4)", "COMP", 1, 2, 4, "numeric"),
        ("S9(4) BINARY", "", 1, 2, 4, "numeric"),
        ("S9(9)", "COMP", 1, 4, 9, "numeric"),
        ("S9(18)", "COMP", 1, 8, 18, "numeric"),
        ("S9(20)", "COMP", 1, 16, 20, "numeric"),
        ("X(10)", "", 5, 50, 0, "alphanumeric"),
        ("X(10) OCCURS 4 TIMES", "", 1, 40, 0, "alphanumeric"),
        ("X(4) OCCURS 1 TO 6", "", 1, 24, 0, "alphanumeric"),
        ("ZZZ,ZZ9.99-", "", 1, 11, 3, "numeric-edited"),
        ("9(5)V99CR", "", 1, 9, 7, "numeric-edited"),
        ("9(3)P(2)", "", 1, 3, 5, "numeric"),
        ("VP(2)9(3)", "", 1, 3, 5, "numeric"),
        ("N(5)", "NATIONAL", 1, 10, 0, "alphanumeric"),
        ("G(4)", "", 1, 8, 0, "alphanumeric"),
        ("", "COMP-1", 1, 4, 0, "float"),
        ("", "COMP-2", 1, 8, 0, "float"),
        ("", "POINTER", 1, 4, 0, "pointer"),
        ("", "INDEX", 1, 4, 0, "pointer"),
    ],
)
def test_parse_pic_size_variants(
    pic: str,
    usage: str,
    occurs: int,
    expected_bytes: int,
    expected_digits: int,
    expected_cat: str,
) -> None:
    info = parse_pic_size(pic, usage, occurs=occurs)
    assert info["valid"] is True
    assert info["bytes"] == expected_bytes
    assert info["digits"] == expected_digits
    assert info["category"] == expected_cat


def test_parse_pic_size_invalid_and_empty() -> None:
    assert parse_pic_size("")["valid"] is False
    assert parse_pic_size("")["bytes"] == 0
    assert parse_pic_size("INVALID")["valid"] is False
    assert parse_pic_size("X(0)")["valid"] is False
    assert parse_pic_size("S")["valid"] is False


def test_parse_pic_size_sign_and_decimal_breakdown() -> None:
    info = parse_pic_size("S9(9)V99", "COMP-3")
    assert info["signed"] is True
    assert info["integerDigits"] == 9
    assert info["decimalDigits"] == 2
    assert info["displayLength"] == 11
    assert info["elementBytes"] == 6


# ---------------------------------------------------------------------------
# 2. Record layout offsets, OCCURS, and REDEFINES collisions
# ---------------------------------------------------------------------------


def _write(base: Path, rel: str, text: str) -> Path:
    path = base / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_offset_shifts_with_filler_and_occurs(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "copybooks/CUSTREC.cpy",
        """\
       01  CUST-RECORD.
           05  FILLER              PIC X(4).
           05  CUST-ID             PIC X(10).
           05  CUST-NAME           PIC X(30).
           05  CUST-BAL            PIC S9(9)V99 COMP-3.
""",
    )
    report = analyze_field_impact(tmp_path, "CUST-ID", new_pic="X(16)")
    assert report["field"] == "CUST-ID"
    assert report["newPic"] == "X(16)"
    assert report["oldBytes"] == 10
    assert report["newBytes"] == 16
    assert report["deltaBytes"] == 6
    assert len(report["definitions"]) == 1
    defn = report["definitions"][0]
    assert defn["offset"] == 4
    assert defn["recordBytes"] == 50
    assert defn["newRecordBytes"] == 56

    shifts = {s["field"]: s for s in report["offsetShifts"]}
    assert set(shifts.keys()) == {"CUST-NAME", "CUST-BAL"}
    assert shifts["CUST-NAME"]["oldOffset"] == 14
    assert shifts["CUST-NAME"]["newOffset"] == 20
    assert shifts["CUST-NAME"]["deltaBytes"] == 6
    assert shifts["CUST-BAL"]["oldOffset"] == 44
    assert shifts["CUST-BAL"]["newOffset"] == 50
    assert report["summary"]["severity"] == "medium"


def test_offset_shifts_inside_occurs_group(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "copybooks/ORDREC.cpy",
        """\
       01  ORDER-RECORD.
           05  ORDER-LINES OCCURS 5 TIMES.
               10  ITEM-CODE       PIC X(6).
               10  ITEM-QTY        PIC S9(4) COMP.
           05  ORDER-TOTAL         PIC S9(9)V99 COMP-3.
""",
    )
    report = analyze_field_impact(tmp_path, "ITEM-CODE", new_pic="X(10)")
    assert report["deltaBytes"] == 4
    shifts = {s["field"]: s for s in report["offsetShifts"]}
    assert shifts["ITEM-QTY"]["oldOffset"] == 6
    assert shifts["ITEM-QTY"]["newOffset"] == 10
    assert shifts["ORDER-TOTAL"]["oldOffset"] == 40
    assert shifts["ORDER-TOTAL"]["newOffset"] == 60
    assert shifts["ORDER-TOTAL"]["deltaBytes"] == 20


def test_redefines_collision_both_directions(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "copybooks/KEYREC.cpy",
        """\
       01  KEY-RECORD.
           05  CUST-ID             PIC X(10).
           05  CUST-ID-PARTS REDEFINES CUST-ID.
               10  CUST-PREFIX     PIC X(4).
               10  CUST-SEQ        PIC 9(6).
           05  CUST-TRAILER        PIC X(8).
""",
    )
    # Widening the redefined base item -> overlay no longer covers full width
    r1 = analyze_field_impact(tmp_path, "CUST-ID", new_pic="X(16)")
    assert len(r1["redefinesRisks"]) == 1
    assert r1["redefinesRisks"][0]["redefiningField"] == "CUST-ID-PARTS"
    assert r1["redefinesRisks"][0]["targetField"] == "CUST-ID"
    assert r1["redefinesRisks"][0]["targetBytes"] == 16
    assert r1["redefinesRisks"][0]["redefiningBytes"] == 10
    assert r1["redefinesRisks"][0]["severity"] == "medium"

    # Widening a child inside the REDEFINES group -> redefining item overflows base
    r2 = analyze_field_impact(tmp_path, "CUST-PREFIX", new_pic="X(8)")
    assert len(r2["redefinesRisks"]) == 1
    assert r2["redefinesRisks"][0]["severity"] == "high"
    assert r2["redefinesRisks"][0]["redefiningBytes"] == 14
    assert r2["redefinesRisks"][0]["targetBytes"] == 10
    assert "exceeds target width" in r2["redefinesRisks"][0]["message"]


def test_bare_copybook_and_copy_replacing(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "copybooks/TAGFLDS.cpy",
        """\
           05  :TAG:-CUST-ID       PIC X(10).
           05  :TAG:-CUST-NAME     PIC X(20).
""",
    )
    _write(
        tmp_path,
        "src/PROGA.cbl",
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROGA.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-REC.
           COPY TAGFLDS REPLACING ==:TAG:== BY ==WS==.
       01  WS-SHORT                PIC X(8).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE WS-CUST-ID TO WS-SHORT.
           GOBACK.
""",
    )
    report = analyze_field_impact(tmp_path, "WS-CUST-ID", new_pic="X(14)")
    assert report["oldBytes"] == 10
    assert report["newBytes"] == 14
    assert len(report["truncationRisks"]) == 1
    assert report["truncationRisks"][0]["targetField"] == "WS-SHORT"


# ---------------------------------------------------------------------------
# 3. Cross-program MOVE truncation, CALL USING -> LINKAGE, JCL, DDL, BMS
# ---------------------------------------------------------------------------


def _build_full_workspace(tmp_path: Path) -> Path:
    _write(
        tmp_path,
        "copybooks/CUSTREC.cpy",
        """\
       01  CUST-RECORD.
           05  CUST-ID             PIC X(10).
           05  CUST-ID-SPLIT REDEFINES CUST-ID.
               10  CUST-REGION     PIC X(2).
               10  CUST-NUM        PIC 9(8).
           05  CUST-NAME           PIC X(30).
           05  CUST-BAL            PIC S9(9)V99 COMP-3.
""",
    )
    _write(
        tmp_path,
        "src/CUSTMAIN.cbl",
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CUSTMAIN.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO CUSTDD.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE.
       COPY CUSTREC.
       WORKING-STORAGE SECTION.
       01  WS-HEADER               PIC X(4).
       01  WS-SHORT-ID             PIC X(10).
       01  WS-WIDE-ID              PIC X(20).
       01  WS-STATUS               PIC X(2).
       PROCEDURE DIVISION.
       MAIN-PARA.
           READ CUST-FILE.
           IF CUST-ID NOT = SPACES
               MOVE CUST-ID TO WS-SHORT-ID WS-WIDE-ID
               CALL 'CUSTSUB' USING WS-HEADER CUST-ID WS-STATUS
           END-IF.
           GOBACK.
""",
    )
    _write(
        tmp_path,
        "src/CUSTSUB.cbl",
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CUSTSUB.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-LOCAL-KEY            PIC X(12).
       LINKAGE SECTION.
       01  LK-HEADER               PIC X(4).
       01  LK-CUST-ID              PIC X(10).
       01  LK-STATUS               PIC X(2).
       PROCEDURE DIVISION USING LK-HEADER LK-CUST-ID LK-STATUS.
       SUB-MAIN.
           MOVE LK-CUST-ID TO WS-LOCAL-KEY.
           GOBACK.
""",
    )
    _write(
        tmp_path,
        "jcl/RUNCUST.jcl",
        """\
//CUSTJOB  JOB (ACCT),'CUST RUN',CLASS=A
//* Daily customer extract
//STEP01   EXEC PGM=CUSTMAIN
//CUSTDD   DD DSN=PROD.CUST.MASTER,DISP=SHR,
//            DCB=(RECFM=FB,LRECL=46,BLKSIZE=460)
//STEP02   EXEC PGM=OTHERPGM
//CUSTDD   DD DSN=OTHER.FILE,DISP=SHR,DCB=(RECFM=FB,LRECL=20)
""",
    )
    _write(
        tmp_path,
        "src/OTHERPGM.cbl",
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OTHERPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DUMMY                PIC X(20).
       PROCEDURE DIVISION.
           GOBACK.
""",
    )
    _write(
        tmp_path,
        "ddl/CUST.sql",
        """\
CREATE TABLE PROD.CUSTOMER (
    CUST_ID   CHAR(10) NOT NULL,
    CUST_NAME VARCHAR(30),
    CUST_BAL  DECIMAL(11, 2)
);
""",
    )
    _write(
        tmp_path,
        "bms/CUSTMAP.bms",
        """\
CUSTMS   DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
CUSTM1   DFHMDI SIZE=(24,80)
CUSTID   DFHMDF POS=(5,10),LENGTH=10,ATTRB=(UNPROT,IC)
CUSTNAME DFHMDF POS=(6,10),LENGTH=30,ATTRB=ASKIP
         DFHMSD TYPE=FINAL
""",
    )
    # Hidden files must be ignored
    _write(tmp_path, ".git/ignored.cbl", "       01 CUST-ID PIC X(5).\n")
    return tmp_path


def test_full_cross_program_field_impact(tmp_path: Path) -> None:
    repo = _build_full_workspace(tmp_path)
    report = analyze_field_impact(repo, "CUST-ID", new_pic="X(16)")

    # Core sizing
    assert report["oldBytes"] == 10
    assert report["newBytes"] == 16
    assert report["deltaBytes"] == 6

    # Definitions & offset shifts
    assert len(report["definitions"]) == 1
    assert report["definitions"][0]["path"] == "copybooks/CUSTREC.cpy"
    shifted_names = {s["field"] for s in report["offsetShifts"]}
    assert {"CUST-NAME", "CUST-BAL"} <= shifted_names

    # REDEFINES collision
    assert len(report["redefinesRisks"]) == 1

    # Affected programs include both CUSTMAIN (copybook/ref) and CUSTSUB (call_using)
    progs = {p["program"]: p for p in report["programs"]}
    assert set(progs.keys()) == {"CUSTMAIN", "CUSTSUB"}
    assert "copybook" in progs["CUSTMAIN"]["reasons"]
    assert "call_using" in progs["CUSTSUB"]["reasons"]
    assert "LK-CUST-ID" in progs["CUSTSUB"]["trackedFields"]
    assert progs["CUSTMAIN"]["counts"]["reads"] >= 1
    assert progs["CUSTMAIN"]["counts"]["passes"] >= 1

    # Truncation risks: MOVE to WS-SHORT-ID, CALL USING -> LK-CUST-ID, and MOVE in CUSTSUB to WS-LOCAL-KEY
    trunc_keys = {
        (r["kind"], r["program"], r["targetField"]) for r in report["truncationRisks"]
    }
    assert ("move_truncation", "CUSTMAIN", "WS-SHORT-ID") in trunc_keys
    assert ("linkage_mismatch", "CUSTSUB", "LK-CUST-ID") in trunc_keys
    assert ("move_truncation", "CUSTSUB", "WS-LOCAL-KEY") in trunc_keys
    # WS-WIDE-ID (20B >= 16B) must NOT be flagged
    assert ("move_truncation", "CUSTMAIN", "WS-WIDE-ID") not in trunc_keys

    # JCL LRECL mismatch (only STEP01 for CUSTMAIN, NOT STEP02 for OTHERPGM)
    assert len(report["jclRisks"]) == 1
    jcl_r = report["jclRisks"][0]
    assert jcl_r["ddName"] == "CUSTDD"
    assert jcl_r["lrecl"] == 46
    assert jcl_r["newRecordBytes"] == 52
    assert jcl_r["step"] == "STEP01"
    assert jcl_r["dsn"] == "PROD.CUST.MASTER"

    # DB2 DDL width mismatch (CUST-ID <-> CUST_ID)
    assert len(report["ddlRisks"]) == 1
    ddl_r = report["ddlRisks"][0]
    assert ddl_r["table"] == "PROD.CUSTOMER"
    assert ddl_r["column"] == "CUST_ID"
    assert ddl_r["columnWidth"] == 10
    assert ddl_r["requiredWidth"] == 16

    # BMS truncation (CUST-ID <-> CUSTID)
    assert len(report["bmsRisks"]) == 1
    bms_r = report["bmsRisks"][0]
    assert bms_r["map"] == "CUSTM1"
    assert bms_r["bmsField"] == "CUSTID"
    assert bms_r["bmsLength"] == 10
    assert bms_r["requiredLength"] == 16

    # Summary rollup
    summary = report["summary"]
    assert summary["programsAffected"] == 2
    assert summary["copybooksAffected"] == 1
    assert summary["totalRisks"] == (
        len(report["redefinesRisks"])
        + len(report["truncationRisks"])
        + len(report["jclRisks"])
        + len(report["ddlRisks"])
        + len(report["bmsRisks"])
    )
    assert summary["severity"] == "critical"


def test_numeric_comp3_widening_ddl_decimal_and_move(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "copybooks/FINREC.cpy",
        """\
       01  FIN-RECORD.
           05  ACCT-BAL            PIC S9(9)V99 COMP-3.
           05  ACCT-CNT            PIC S9(4) COMP.
""",
    )
    _write(
        tmp_path,
        "src/FINPGM.cbl",
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FINPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY FINREC.
       01  WS-SMALL-BAL            PIC S9(9)V99 COMP-3.
       01  WS-BIG-BAL              PIC S9(13)V99 COMP-3.
       01  WS-SHORT-CNT            PIC S9(4) COMP.
       PROCEDURE DIVISION.
           MOVE ACCT-BAL TO WS-SMALL-BAL WS-BIG-BAL.
           MOVE ACCT-CNT TO WS-SHORT-CNT.
           GOBACK.
""",
    )
    _write(
        tmp_path,
        "ddl/FIN.sql",
        """\
CREATE TABLE FIN_ACCT (
    ACCT_BAL DECIMAL(11, 2),
    ACCT_CNT SMALLINT
);
""",
    )
    r_bal = analyze_field_impact(tmp_path, "ACCT-BAL", new_pic="S9(11)V99 COMP-3")
    assert r_bal["oldBytes"] == 6
    assert r_bal["newBytes"] == 7
    assert r_bal["deltaBytes"] == 1
    assert len(r_bal["truncationRisks"]) == 1
    assert r_bal["truncationRisks"][0]["targetField"] == "WS-SMALL-BAL"
    assert len(r_bal["ddlRisks"]) == 1
    assert r_bal["ddlRisks"][0]["column"] == "ACCT_BAL"

    r_cnt = analyze_field_impact(tmp_path, "ACCT-CNT", new_pic="S9(9) COMP")
    assert r_cnt["oldBytes"] == 2
    assert r_cnt["newBytes"] == 4
    assert len(r_cnt["ddlRisks"]) == 1
    assert r_cnt["ddlRisks"][0]["column"] == "ACCT_CNT"
    assert r_cnt["ddlRisks"][0]["columnWidth"] == 4


def test_jcl_vb_rdw_and_move_corresponding_and_record_call(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "src/CALLER.cbl",
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLER.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-FILE ASSIGN TO OUTDD.
       DATA DIVISION.
       FILE SECTION.
       FD  OUT-FILE.
       01  OUT-REC.
           05  CUST-CODE           PIC X(10).
           05  CUST-DESC           PIC X(20).
       WORKING-STORAGE SECTION.
       01  WS-TARGET-REC.
           05  CUST-CODE           PIC X(8).
           05  CUST-DESC           PIC X(20).
       PROCEDURE DIVISION.
           MOVE CORR OUT-REC TO WS-TARGET-REC.
           CALL "CALLEE" USING BY REFERENCE OUT-REC.
           GOBACK.
""",
    )
    _write(
        tmp_path,
        "src/CALLEE.cbl",
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLEE.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-REC                  PIC X(30).
       PROCEDURE DIVISION USING BY REFERENCE LK-REC.
           GOBACK.
""",
    )
    _write(
        tmp_path,
        "jcl/VARJOB.jcl",
        """\
//VARJOB   JOB (1),'VB TEST'
//S1       EXEC PGM=CALLER
//OUTDD    DD DSN=TEST.VB,DISP=(NEW,CATLG),DCB=(RECFM=VB,LRECL=38)
""",
    )
    # 10 -> 16 makes OUT-REC = 36 bytes; with VB + 4B RDW = 40 > LRECL 38!
    report = analyze_field_impact(tmp_path, "CUST-CODE", new_pic="X(16)")
    assert len(report["jclRisks"]) == 1
    assert "RDW" in report["jclRisks"][0]["message"]
    kinds = {r["kind"] for r in report["truncationRisks"]}
    assert "move_truncation" in kinds
    assert "linkage_mismatch" in kinds


def test_copybook_filter_and_readonly_inspection(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "copybooks/CPYA.cpy",
        "       01  REC-A.\n           05  DUP-ID PIC X(8).\n",
    )
    _write(
        tmp_path,
        "copybooks/CPYB.cpy",
        "       01  REC-B.\n           05  DUP-ID PIC X(12).\n",
    )
    _write(
        tmp_path,
        "src/USEA.cbl",
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. USEA.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY CPYA.
       PROCEDURE DIVISION.
           DISPLAY DUP-ID.
           GOBACK.
""",
    )
    _write(
        tmp_path,
        "src/USEB.cbl",
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. USEB.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY CPYB.
       PROCEDURE DIVISION.
           DISPLAY DUP-ID.
           GOBACK.
""",
    )
    filtered = analyze_field_impact(tmp_path, "DUP-ID", copybook="CPYA")
    assert filtered["oldBytes"] == 8
    assert filtered["newBytes"] == 8
    assert filtered["deltaBytes"] == 0
    assert filtered["newPic"] is None
    assert len(filtered["definitions"]) == 1
    assert filtered["definitions"][0]["path"] == "copybooks/CPYA.cpy"
    assert [p["program"] for p in filtered["programs"]] == ["USEA"]
    assert filtered["summary"]["severity"] == "low"

    missing = analyze_field_impact(tmp_path, "NON-EXISTENT-FIELD")
    assert missing["oldBytes"] is None
    assert missing["newBytes"] is None
    assert missing["summary"]["severity"] == "none"


def test_exec_sql_include_and_ddl_prefix_matching(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "copybooks/DCLCUST.cpy",
        "       01  DCL-CUSTOMER.\n           10  WS-CUST-ID PIC X(10).\n",
    )
    _write(
        tmp_path,
        "src/SQLPGM.cbl",
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQLPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL INCLUDE DCLCUST END-EXEC.
       PROCEDURE DIVISION.
           DISPLAY WS-CUST-ID.
           GOBACK.
""",
    )
    _write(
        tmp_path,
        "ddl/SCHEMA.ddl",
        "CREATE TABLE CUSTOMER (CUST_ID VARCHAR(10));\n",
    )
    report = analyze_field_impact(tmp_path, "WS-CUST-ID", new_pic="X(18)")
    assert len(report["ddlRisks"]) == 1
    assert report["ddlRisks"][0]["column"] == "CUST_ID"
    assert report["summary"]["programsAffected"] == 1
    assert report["summary"]["severity"] == "high"


# ---------------------------------------------------------------------------
# 4. CLI and report renderer tests
# ---------------------------------------------------------------------------


def test_cli_text_json_markdown_and_out_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _build_full_workspace(tmp_path)

    # Text format
    rc = main(["CUST-ID", str(repo), "--new-pic", "X(16)", "--format", "text"])
    assert rc == 0
    out_text = capsys.readouterr().out
    assert "Field Impact Report: CUST-ID" in out_text
    assert "10B -> 16B (+6B, new PIC X(16))" in out_text
    assert "REDEFINES Collisions" in out_text
    assert "Truncation & Linkage Risks" in out_text
    assert "JCL LRECL Risks" in out_text
    assert "DB2 DDL Width Risks" in out_text
    assert "BMS Screen Field Risks" in out_text
    assert "Affected Programs" in out_text

    # JSON format
    rc = main(["CUST-ID", str(repo), "--new-pic", "X(16)", "--format", "json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["field"] == "CUST-ID"
    assert payload["deltaBytes"] == 6
    assert payload["summary"]["severity"] == "critical"

    # Markdown format written to --out file
    out_md = tmp_path / "reports" / "impact.md"
    rc = main(
        [
            "CUST-ID",
            str(repo),
            "--new-pic",
            "X(16)",
            "--copybook",
            "CUSTREC",
            "--format",
            "markdown",
            "--out",
            str(out_md),
        ]
    )
    assert rc == 0
    md_text = out_md.read_text(encoding="utf-8")
    assert "# Field Impact Report: `CUST-ID`" in md_text
    assert "## Record Offset Shifts" in md_text
    assert "## JCL LRECL Risks" in md_text

    # Direct render_report without --new-pic
    plain_report = analyze_field_impact(repo, "CUST-ID")
    assert "10B" in render_report(plain_report, "text")


def test_cli_help_and_error_cases(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # --help exits 0
    assert main(["--help"]) == 0
    assert "lu field-impact" in capsys.readouterr().out

    # Missing repo directory -> 2
    assert main(["CUST-ID", str(tmp_path / "does-not-exist")]) == 2
    assert "not a directory" in capsys.readouterr().err

    # Invalid field name -> 2
    assert main(["$$$BAD", str(tmp_path)]) == 2
    assert "Invalid COBOL field name" in capsys.readouterr().err

    # Invalid --new-pic -> 2
    assert main(["CUST-ID", str(tmp_path), "--new-pic", "NOTAPIC"]) == 2
    assert "Invalid COBOL PICTURE" in capsys.readouterr().err

    # --out pointing to a directory -> 2
    assert main(["CUST-ID", str(tmp_path), "--out", str(tmp_path)]) == 2
    assert "is a directory" in capsys.readouterr().err

    # Programmatic ValueError checks
    with pytest.raises(ValueError, match="not a directory"):
        analyze_field_impact(tmp_path / "nope", "CUST-ID")
    with pytest.raises(ValueError, match="Invalid COBOL field name"):
        analyze_field_impact(tmp_path, "   ")


def test_edge_cases_multiline_cyclic_copybooks_and_binary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Cyclic copybooks + missing copybook + level 77 / 88 + multi-line PIC
    _write(
        tmp_path,
        "copybooks/CYCA.cpy",
        """\
       01  CYC-REC.
           05  CUST-KEY
               PIC X(10).
           88  CUST-EMPTY          VALUE SPACES.
           COPY CYCB.
           COPY MISSINGCPY.
""",
    )
    _write(
        tmp_path,
        "copybooks/CYCB.cpy",
        """\
           05  CYC-EXTRA           PIC X(4).
           COPY CYCA.
""",
    )
    _write(
        tmp_path,
        "src/EDGEPGM.cbl",
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EDGEPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       77  WS-STANDALONE           PIC X(5).
       COPY CYCA.
       01  WS-SMALL-GRP.
           05  G-A                 PIC X(4).
           05  G-B                 PIC X(4).
       01  WS-UNRELATED-GRP.
           05  OTHER-FLD           PIC X(4).
       PROCEDURE DIVISION.
       P1.
           IF WS-STANDALONE = 'A'
               MOVE CUST-KEY TO WS-SMALL-GRP UNKNOWN-VAR END-IF.
           MOVE 'LITERAL' TO WS-SMALL-GRP.
           MOVE CUST-KEY TO CUST-KEY.
           MOVE CORR NO-SUCH-GRP TO WS-SMALL-GRP.
           MOVE CORR WS-UNRELATED-GRP TO WS-SMALL-GRP.
           MOVE CORR CYC-REC TO NO-SUCH-TARGET.
           CALL 'UNKNOWNPGM' USING CUST-KEY.
           CALL 'SHAREDCPY' USING CUST-KEY WS-STANDALONE.
           GOBACK.
""",
    )
    _write(
        tmp_path,
        "src/SHAREDCPY.cbl",
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SHAREDCPY.
       DATA DIVISION.
       LINKAGE SECTION.
       COPY CYCA.
       PROCEDURE DIVISION
           USING CUST-KEY.
           GOBACK.
""",
    )
    _write(
        tmp_path,
        "ddl/MIXED.sql",
        """\
CREATE TABLE MIXED_TBL (
    CUST_KEY  DECIMAL(8, 0),
    CREATED   DATE
);
CREATE TABLE MIXED_TBL2 (
    CUST_KEY  DATE
);
CREATE TABLE MIXED_TBL3 (
    CUST_KEY  BIGINT
);
""",
    )
    _write(
        tmp_path,
        "bms/EDGE.bms",
        """\
EDGEMS   DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
EDGEM1   DFHMDI SIZE=(24,80)
         DFHMDF POS=(1,1),LENGTH=10,INITIAL='HEADER'
CUSTKEY  DFHMDF POS=(2,1),LENGTH=30,ATTRB=UNPROT
         DFHMSD TYPE=FINAL
""",
    )
    # Binary file that cannot be decoded as text must be skipped cleanly
    bin_path = tmp_path / "src" / "BAD.cbl"
    bin_path.parent.mkdir(parents=True, exist_ok=True)
    bin_path.write_bytes(b"\x00\x01\x02\x03\x00\xff\xfe" * 20)

    report = analyze_field_impact(tmp_path, "CUST-KEY", new_pic="X(16)")
    assert report["oldBytes"] == 10
    assert report["newBytes"] == 16
    # Group receiver WS-SMALL-GRP (8B < 16B) flagged; self-move & shared copybook linkage NOT flagged
    assert any(
        r["kind"] == "move_truncation" and r["targetField"] == "WS-SMALL-GRP"
        for r in report["truncationRisks"]
    )
    assert not any(r["kind"] == "linkage_mismatch" for r in report["truncationRisks"])
    # DECIMAL(8, 0) flagged against X(16), DATE ignored, BIGINT(18) >= 16 not flagged
    assert len(report["ddlRisks"]) == 1
    assert report["ddlRisks"][0]["table"] == "MIXED_TBL"
    # BMS LENGTH=30 >= 16 -> no BMS risk
    assert report["bmsRisks"] == []

    # CLI rendering when field has zero definitions
    rc = main(["NO-SUCH-FIELD", str(tmp_path), "--format", "text"])
    assert rc == 0
    assert "unknown" in capsys.readouterr().out
