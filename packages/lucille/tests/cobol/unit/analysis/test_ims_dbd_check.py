"""DL/I calls and qualified SSAs checked against IMS DBDs (`ims-dli --dbd`)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from lucille.cobol.analysis.ims_dbd_check import (
    DbdCheckReport,
    check_against_dbds,
)
from lucille.cobol.analysis.ims_psb_check import check_against_psb
from lucille.cobol.cli.parse import main
from lucille.core.lines import split_source_lines
from lucille.defs import parse_dbd, parse_psb
from tests.cobol._builders import FAIL_FAST, parse

SAMPLES = Path(__file__).parents[2] / "samples" / "definitions"
DEFS = Path(__file__).parents[3] / "defs" / "samples"

CUST_DBD = """\
         DBD   NAME=CUSTDB,ACCESS=(HIDAM,VSAM)
         DATASET DD1=CUSTDD,DEVICE=3390,SIZE=4096
         SEGM  NAME=CUSTOMER,PARENT=0,BYTES=120
         FIELD NAME=(CUSTNO,SEQ,U),BYTES=8,START=1,TYPE=C
         FIELD NAME=CUSTNAME,BYTES=30,START=9,TYPE=C
         FIELD NAME=ZIPCODE,BYTES=6,START=39,TYPE=Z
         FIELD NAME=FLAGS,BYTES=2,START=45,TYPE=H
         FIELD NAME=COUNTER,BYTES=4,START=47,TYPE=F
         FIELD NAME=RAWKEY,BYTES=4,START=51
         XDFLD NAME=XNAME,SRCH=CUSTNAME
         SEGM  NAME=ADDRESS,PARENT=CUSTOMER,BYTES=60
         FIELD NAME=(ADDRNO,SEQ,U),BYTES=4,START=1,TYPE=C
         SEGM  NAME=ACCOUNT,PARENT=CUSTOMER,BYTES=80
         FIELD NAME=(ACCTNO,SEQ,M),BYTES=10,START=1,TYPE=P
         SEGM  NAME=TXN,PARENT=ACCOUNT,BYTES=60
         FIELD NAME=(TXNID,SEQ,U),BYTES=10,START=1,TYPE=C
         DBDGEN
         FINISH
         END
"""

ORD_DBD = """\
         DBD   NAME=ORDDB,ACCESS=(HDAM,VSAM)
         SEGM  NAME=ORDER,PARENT=0,BYTES=100
         FIELD NAME=(ORDNO,SEQ,U),BYTES=10,START=1,TYPE=C
         SEGM  NAME=ITEM,PARENT=ORDER,BYTES=40
         FIELD NAME=(ITEMNO,SEQ,U),BYTES=4,START=1,TYPE=C
         DBDGEN
         END
"""


def _program(
    body: str,
    *,
    ws: str = "",
    using: str = "",
    entry: str = "IO-PCB DB-PCB",
) -> object:
    body_lines = "".join(
        f"           {line}\n" for line in split_source_lines(body.strip())
    )
    entry_line = f"           ENTRY 'DLITCBL' USING {entry}.\n" if entry else ""
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. DBDTEST.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  DLI-GU      PIC X(4) VALUE 'GU  '.\n"
        "       01  DLI-GN      PIC X(4) VALUE 'GN  '.\n"
        "       01  DLI-ISRT    PIC X(4) VALUE 'ISRT'.\n"
        "       01  DLI-CHKP    PIC X(4) VALUE 'CHKP'.\n"
        "       01  IO-AREA     PIC X(120).\n"
        f"{ws}"
        "       LINKAGE SECTION.\n"
        "       01  IO-PCB      PIC X(32).\n"
        "       01  DB-PCB      PIC X(32).\n"
        "       01  DB2-PCB     PIC X(32).\n"
        f"       PROCEDURE DIVISION{' USING ' + using if using else ''}.\n"
        f"{entry_line}"
        f"{body_lines}"
        "           GOBACK.\n"
    )
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    return result.ast


def _dbds(text: str = CUST_DBD):
    return parse_dbd(text).databases


def _run_cli(argv: list[str], capsys) -> tuple[int, dict | None, str]:
    saved = sys.argv
    sys.argv = ["lu cobol", *argv]
    code = 0
    try:
        main()
    except SystemExit as exc:
        code = int(exc.code or 0)
    finally:
        sys.argv = saved
    captured = capsys.readouterr()
    payload = json.loads(captured.out) if captured.out.strip() else None
    return code, payload, captured.err


# ── Segment existence & hierarchy ─────────────────────────────────────────────


def test_valid_unqualified_and_hierarchy_chain():
    ws = (
        "       01  CUST-SSA    PIC X(9) VALUE 'CUSTOMER '.\n"
        "       01  ACCT-SSA    PIC X(9) VALUE 'ACCOUNT  '.\n"
        "       01  TXN-SSA     PIC X(9) VALUE 'TXN      '.\n"
        "       01  CMD-SSA     PIC X(12) VALUE 'CUSTOMER*D  '.\n"
    )
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA CUST-SSA ACCT-SSA TXN-SSA.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA CUST-SSA TXN-SSA.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA CMD-SSA.\n"
        "CALL 'CBLTDLI' USING DLI-CHKP IO-PCB IO-AREA.\n",
        ws=ws,
    )
    report = check_against_dbds(ast, _dbds())
    assert isinstance(report, DbdCheckReport)
    assert report.dbds == ["CUSTDB"]
    assert report.findings == []
    assert report.qualifications == []
    assert report.caveats == []


def test_unknown_segment_and_single_dbd_instance():
    ws = "       01  BAD-SSA     PIC X(9) VALUE 'INVOICE  '.\n"
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA BAD-SSA.",
        ws=ws,
    )
    report = check_against_dbds(ast, _dbds()[0])
    assert len(report.findings) == 1
    finding = report.findings[0]
    assert finding.kind == "unknown-segment"
    assert finding.severity == "error"
    assert finding.segment == "INVOICE"
    assert finding.dbd_name == "CUSTDB"
    assert finding.ssa_name == "BAD-SSA"
    assert finding.line is not None


def test_invalid_hierarchy_reversed_sibling_and_duplicate():
    ws = (
        "       01  CUST-SSA    PIC X(9) VALUE 'CUSTOMER '.\n"
        "       01  ADDR-SSA    PIC X(9) VALUE 'ADDRESS  '.\n"
        "       01  ACCT-SSA    PIC X(9) VALUE 'ACCOUNT  '.\n"
    )
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA ACCT-SSA CUST-SSA.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA ADDR-SSA ACCT-SSA.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA CUST-SSA CUST-SSA.\n",
        ws=ws,
    )
    report = check_against_dbds(ast, _dbds())
    assert [(f.kind, f.segment) for f in report.findings] == [
        ("invalid-hierarchy", "CUSTOMER"),
        ("invalid-hierarchy", "ACCOUNT"),
        ("invalid-hierarchy", "CUSTOMER"),
    ]
    assert all("status AC" in f.message for f in report.findings)


def test_multi_candidate_segment_flags_unknown_and_adds_caveat():
    ws = (
        "       01  CUST-SSA    PIC X(9) VALUE 'CUSTOMER '.\n"
        "       01  VAR-SSA.\n"
        "           05 VAR-SEG  PIC X(8) VALUE 'ACCOUNT '.\n"
        "           05 FILLER   PIC X    VALUE SPACE.\n"
    )
    ast = _program(
        "MOVE 'GHOST   ' TO VAR-SEG.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA CUST-SSA VAR-SSA.\n",
        ws=ws,
    )
    report = check_against_dbds(ast, _dbds())
    assert [(f.kind, f.segment) for f in report.findings] == [
        ("unknown-segment", "GHOST")
    ]
    assert any("dynamically varying segment" in c for c in report.caveats)
    assert any("multiple candidate segment" in c for c in report.caveats)


# ── Qualified SSA extraction (group & elementary) ─────────────────────────────


def test_group_ssa_key_nonkey_xdfield_and_unknown_field():
    ws = (
        "       01  SSA-KEY.\n"
        "           05 FILLER       PIC X(8)  VALUE 'CUSTOMER'.\n"
        "           05 FILLER       PIC X(2)  VALUE '*D'.\n"
        "           05 FILLER       PIC X(1)  VALUE '('.\n"
        "           05 FILLER       PIC X(8)  VALUE 'CUSTNO  '.\n"
        "           05 FILLER       PIC X(2)  VALUE ' ='.\n"
        "           05 WS-CUST-KEY  PIC X(8).\n"
        "           05 FILLER       PIC X(1)  VALUE ')'.\n"
        "       01  SSA-NONKEY.\n"
        "           05 FILLER       PIC X(19) VALUE 'CUSTOMER(CUSTNAMEEQ'.\n"
        "           05 WS-CUST-NAME PIC X(30).\n"
        "           05 FILLER       PIC X(1)  VALUE ')'.\n"
        "       01  SSA-XD.\n"
        "           05 FILLER       PIC X(8)  VALUE 'CUSTOMER'.\n"
        "           05 FILLER       PIC X(11) VALUE '(XNAME   = '.\n"
        "           05 WS-XD-VAL    PIC X(30).\n"
        "           05 FILLER       PIC X(1)  VALUE ')'.\n"
        "       01  SSA-BAD-FLD.\n"
        "           05 FILLER       PIC X(8)  VALUE 'CUSTOMER'.\n"
        "           05 FILLER       PIC X(11) VALUE '(NOSUCH  = '.\n"
        "           05 WS-BAD-VAL   PIC X(8).\n"
        "           05 FILLER       PIC X(1)  VALUE ')'.\n"
    )
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-KEY.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-NONKEY.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-XD.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-BAD-FLD.\n",
        ws=ws,
    )
    report = check_against_dbds(ast, _dbds())
    assert [
        (q.field, q.is_key_field, q.is_xdfield, q.value_bytes)
        for q in report.qualifications
    ] == [
        ("CUSTNO", True, False, 8),
        ("CUSTNAME", False, False, 30),
        ("XNAME", False, True, 30),
        ("NOSUCH", None, False, 8),
    ]
    assert [(f.kind, f.field) for f in report.findings] == [("unknown-field", "NOSUCH")]
    assert report.caveats == []


def test_group_ssa_compound_redefines_and_composite_key():
    ws = (
        "       01  SSA-COMP.\n"
        "           05 FILLER       PIC X(8) VALUE 'CUSTOMER'.\n"
        "           05 FILLER       PIC X(1) VALUE '('.\n"
        "           05 FILLER       PIC X(8) VALUE 'CUSTNO  '.\n"
        "           05 FILLER       PIC X(2) VALUE '=='.\n"
        "           05 WS-CKEY.\n"
        "              10 WS-CK-A   PIC 9(4).\n"
        "              10 WS-CK-B   PIC 9(4).\n"
        "           05 WS-CKEY-R REDEFINES WS-CKEY PIC X(8).\n"
        "           05 FILLER       PIC X(1) VALUE '&'.\n"
        "           05 FILLER       PIC X(8) VALUE 'ZIPCODE '.\n"
        "           05 FILLER       PIC X(2) VALUE '>='.\n"
        "           05 WS-ZIP       PIC 9(6).\n"
        "           05 FILLER       PIC X(1) VALUE ')'.\n"
    )
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-COMP.",
        ws=ws,
    )
    report = check_against_dbds(ast, _dbds())
    assert report.findings == []
    assert [
        (q.field, q.operator, q.value_bytes, q.value_kind)
        for q in report.qualifications
    ] == [
        ("CUSTNO", "=", 8, "zoned"),
        ("ZIPCODE", ">=", 6, "zoned"),
    ]


def test_elementary_ssa_literal_and_compound_and_move():
    ws = (
        "       01  SSA-LIT    PIC X(29) VALUE 'CUSTOMER(CUSTNO  = 00001234)'.\n"
        "       01  SSA-SHORT  PIC X(25) VALUE 'CUSTOMER(CUSTNO  =1234)'.\n"
        "       01  SSA-BOTH   PIC X(45) VALUE\n"
        "           'CUSTOMER(CUSTNO  = 00001234&ZIPCODE = 123456)'.\n"
        "       01  SSA-MOVED  PIC X(29).\n"
    )
    ast = _program(
        "MOVE 'CUSTOMER(CUSTNO  = 87654321)' TO SSA-MOVED.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-LIT.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-SHORT.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-BOTH.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-MOVED.\n",
        ws=ws,
    )
    report = check_against_dbds(ast, _dbds())
    assert [(f.kind, f.field, f.ssa_name) for f in report.findings] == [
        ("value-length-mismatch", "CUSTNO", "SSA-SHORT"),
    ]
    assert len(report.qualifications) == 5
    assert report.qualifications[0].value_literal == "00001234"
    assert report.qualifications[4].value_literal == "87654321"


# ── Value length & type validation ────────────────────────────────────────────


def test_value_length_and_type_checks_across_dbd_types():
    ws = (
        # Packed OK (10 bytes COMP-3)
        "       01  SSA-P-OK.\n"
        "           05 FILLER    PIC X(19) VALUE 'ACCOUNT (ACCTNO  = '.\n"
        "           05 P-OK      PIC S9(19) COMP-3.\n"
        "           05 FILLER    PIC X     VALUE ')'.\n"
        # Packed wrong type (zoned) + wrong length (6 != 10)
        "       01  SSA-P-BAD.\n"
        "           05 FILLER    PIC X(19) VALUE 'ACCOUNT (ACCTNO  = '.\n"
        "           05 P-BAD     PIC 9(6).\n"
        "           05 FILLER    PIC X     VALUE ')'.\n"
        # Packed with alphanumeric warning
        "       01  SSA-P-WARN.\n"
        "           05 FILLER    PIC X(19) VALUE 'ACCOUNT (ACCTNO  = '.\n"
        "           05 P-WARN    PIC X(10).\n"
        "           05 FILLER    PIC X     VALUE ')'.\n"
        # Zoned mismatches: non-digit literal, alphanumeric no-value, packed
        "       01  SSA-Z-LIT    PIC X(27) VALUE 'CUSTOMER(ZIPCODE = ABCDEF)'.\n"
        "       01  SSA-Z-ALPHA.\n"
        "           05 FILLER    PIC X(19) VALUE 'CUSTOMER(ZIPCODE = '.\n"
        "           05 Z-ALPHA   PIC X(6).\n"
        "           05 FILLER    PIC X     VALUE ')'.\n"
        "       01  SSA-Z-PACK.\n"
        "           05 FILLER    PIC X(19) VALUE 'CUSTOMER(ZIPCODE = '.\n"
        "           05 Z-PACK    PIC S9(11) COMP-3.\n"
        "           05 FILLER    PIC X     VALUE ')'.\n"
        # Binary H (2 bytes) OK and F (4 bytes) wrong type
        "       01  SSA-H-OK.\n"
        "           05 FILLER    PIC X(19) VALUE 'CUSTOMER(FLAGS   = '.\n"
        "           05 H-OK      PIC S9(4) COMP.\n"
        "           05 FILLER    PIC X     VALUE ')'.\n"
        "       01  SSA-F-BAD.\n"
        "           05 FILLER    PIC X(19) VALUE 'CUSTOMER(COUNTER = '.\n"
        "           05 F-BAD     PIC 9(4).\n"
        "           05 FILLER    PIC X     VALUE ')'.\n"
        # TYPE=C with COMP-3 warning, and omitted TYPE= with COMP-3 (no warning)
        "       01  SSA-C-PACK.\n"
        "           05 FILLER    PIC X(19) VALUE 'CUSTOMER(CUSTNO  = '.\n"
        "           05 C-PACK    PIC S9(15) COMP-3.\n"
        "           05 FILLER    PIC X     VALUE ')'.\n"
        "       01  SSA-RAW-OK.\n"
        "           05 FILLER    PIC X(19) VALUE 'CUSTOMER(RAWKEY  = '.\n"
        "           05 RAW-PACK  PIC S9(7) COMP-3.\n"
        "           05 FILLER    PIC X     VALUE ')'.\n"
        # XDFLD wrong length (20 != 30)
        "       01  SSA-XD-LEN.\n"
        "           05 FILLER    PIC X(19) VALUE 'CUSTOMER(XNAME   = '.\n"
        "           05 XD-SHORT  PIC X(20).\n"
        "           05 FILLER    PIC X     VALUE ')'.\n"
    )
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-P-OK.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-P-BAD.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-P-WARN.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-Z-LIT.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-Z-ALPHA.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-Z-PACK.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-H-OK.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-F-BAD.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-C-PACK.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-RAW-OK.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-XD-LEN.\n",
        ws=ws,
    )
    report = check_against_dbds(ast, _dbds())
    summary = [(f.ssa_name, f.kind, f.severity) for f in report.findings]
    assert summary == [
        ("SSA-P-BAD", "value-length-mismatch", "error"),
        ("SSA-P-BAD", "value-type-mismatch", "error"),
        ("SSA-P-WARN", "value-type-mismatch", "warning"),
        ("SSA-Z-LIT", "value-type-mismatch", "error"),
        ("SSA-Z-ALPHA", "value-type-mismatch", "warning"),
        ("SSA-Z-PACK", "value-type-mismatch", "error"),
        ("SSA-F-BAD", "value-type-mismatch", "error"),
        ("SSA-C-PACK", "value-type-mismatch", "warning"),
        ("SSA-XD-LEN", "value-length-mismatch", "error"),
    ]


# ── EXEC DLI WHERE(...) ───────────────────────────────────────────────────────


def test_exec_dli_where_validation_and_fieldlength():
    ws = (
        "       01  WS-CUST-KEY  PIC X(8).\n"
        "       01  WS-BAD-KEY   PIC X(4).\n"
        "       01  WS-ACCT-KEY  PIC S9(19) COMP-3.\n"
        "       01  WS-DYN-SEG   PIC X(8).\n"
    )
    ast = _program(
        "EXEC DLI GU USING PCB(2)\n"
        "     SEGMENT(CUSTOMER) WHERE(CUSTNO = WS-CUST-KEY AND ZIPCODE = 123456)\n"
        "     SEGMENT(ACCOUNT)  WHERE(ACCTNO = WS-ACCT-KEY)\n"
        "     INTO(IO-AREA)\n"
        "END-EXEC.\n"
        "EXEC DLI GU USING PCB(2)\n"
        "     SEGMENT(CUSTOMER) WHERE(CUSTNO = WS-BAD-KEY)\n"
        "     FIELDLENGTH(8)\n"
        "     INTO(IO-AREA)\n"
        "END-EXEC.\n"
        "EXEC DLI GU USING PCB(2)\n"
        "     SEGMENT(CUSTOMER) WHERE(NOFIELD = WS-CUST-KEY)\n"
        "     INTO(IO-AREA)\n"
        "END-EXEC.\n"
        "EXEC DLI GU USING PCB(2)\n"
        "     SEGMENT(CUSTOMER) WHERE(CUSTNO = UNDECLARED-VAR)\n"
        "     INTO(IO-AREA)\n"
        "END-EXEC.\n"
        "EXEC DLI GU USING PCB(2)\n"
        "     SEGMENT((WS-DYN-SEG)) WHERE(CUSTNO = WS-CUST-KEY)\n"
        "     INTO(IO-AREA)\n"
        "END-EXEC.\n",
        ws=ws,
    )
    report = check_against_dbds(ast, _dbds())
    assert [(f.kind, f.field) for f in report.findings] == [
        ("unknown-field", "NOFIELD")
    ]
    assert any("UNDECLARED-VAR" in c for c in report.caveats)
    assert any("unresolved segment" in c for c in report.caveats)
    # FIELDLENGTH(8) satisfied BYTES=8 despite WS-BAD-KEY being PIC X(4)
    fl_quals = [q for q in report.qualifications if q.value_source == "WS-BAD-KEY"]
    assert len(fl_quals) == 1 and fl_quals[0].value_bytes == 8


# ── PSB mapping, multi-DBD ambiguity, and caveats ─────────────────────────────


def test_psb_routes_calls_to_exact_dbd_and_reports_missing_dbd():
    dup_dbd = ORD_DBD + (
        "         DBD   NAME=DUPDB,ACCESS=HDAM\n"
        "         SEGM  NAME=CUSTOMER,PARENT=0,BYTES=50\n"
        "         FIELD NAME=(ALTID,SEQ,U),BYTES=4,START=1,TYPE=C\n"
        "         DBDGEN\n"
        "         END\n"
    )
    psb_text = (
        "         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=G\n"
        "         SENSEG NAME=CUSTOMER,PARENT=0\n"
        "         PCB   TYPE=DB,DBDNAME=MISSINGDB,PROCOPT=G\n"
        "         SENSEG NAME=ORDER,PARENT=0\n"
        "         PSBGEN LANG=COBOL,PSBNAME=DBDTEST,CMPAT=YES\n"
    )
    ws = (
        "       01  SSA-CUST.\n"
        "           05 FILLER    PIC X(19) VALUE 'CUSTOMER(CUSTNO  = '.\n"
        "           05 WS-CNO    PIC X(8).\n"
        "           05 FILLER    PIC X     VALUE ')'.\n"
        "       01  SSA-ORD      PIC X(9)  VALUE 'ORDER    '.\n"
    )
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-CUST.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB2-PCB IO-AREA SSA-ORD.\n"
        "CALL 'CBLTDLI' USING DLI-GU IO-PCB IO-AREA SSA-CUST.\n",
        ws=ws,
        entry="IO-PCB DB-PCB DB2-PCB",
    )
    psb = parse_psb(psb_text).psbs[0]
    psb_report = check_against_psb(ast, psb)
    dbds = parse_dbd(CUST_DBD + dup_dbd).databases
    report = check_against_dbds(ast, dbds, psb_report=psb_report)

    # DB-PCB resolved unambiguously to CUSTDB despite DUPDB also defining CUSTOMER
    assert report.findings == []
    assert len(report.qualifications) == 1
    assert report.qualifications[0].dbd_name == "CUSTDB"
    assert any("MISSINGDB" in c for c in report.caveats)


def test_multiple_dbds_without_psb_unique_ambiguous_and_unknown():
    overlap = (
        "         DBD   NAME=ALTDB,ACCESS=HDAM\n"
        "         SEGM  NAME=CUSTOMER,PARENT=0,BYTES=50\n"
        "         DBDGEN\n"
        "         END\n"
    )
    ws = (
        "       01  CUST-SSA    PIC X(9) VALUE 'CUSTOMER '.\n"
        "       01  ORD-SSA     PIC X(9) VALUE 'ORDER    '.\n"
        "       01  GHOST-SSA   PIC X(9) VALUE 'GHOST    '.\n"
        "       01  ANY-SSA     PIC X(9).\n"
    )
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA CUST-SSA.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA ORD-SSA.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA ORD-SSA GHOST-SSA.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA GHOST-SSA.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA ANY-SSA.\n",
        ws=ws,
    )
    dbds = parse_dbd(CUST_DBD + ORD_DBD + overlap).databases
    report = check_against_dbds(ast, dbds)

    # CUSTOMER matches CUSTDB + ALTDB -> caveat (ambiguous)
    assert any(
        "match multiple supplied DBDs" in c and "CUSTOMER" in c for c in report.caveats
    )
    # ORD-SSA GHOST-SSA uniquely partially matches ORDDB -> unknown-segment in ORDDB
    # GHOST-SSA alone matches no DBD -> unknown-segment with dbd_name=None
    assert [(f.kind, f.segment, f.dbd_name) for f in report.findings] == [
        ("unknown-segment", "GHOST", "ORDDB"),
        ("unknown-segment", "GHOST", None),
    ]
    assert any("multiple DBDs supplied without --psb" in c for c in report.caveats)


def test_empty_dbds_duplicates_and_dynamic_ssa_caveats():
    ws = (
        "       01  DYN-TAIL.\n"
        "           05 FILLER     PIC X(8) VALUE 'CUSTOMER'.\n"
        "           05 DYN-REST   PIC X(20).\n"
        "       01  DYN-FLD.\n"
        "           05 FILLER     PIC X(8) VALUE 'CUSTOMER'.\n"
        "           05 FILLER     PIC X(1) VALUE '('.\n"
        "           05 FLD-NAME   PIC X(8).\n"
        "           05 FILLER     PIC X(2) VALUE ' ='.\n"
        "           05 FLD-VAL    PIC X(8).\n"
        "           05 FILLER     PIC X(1) VALUE ')'.\n"
        "       01  MULTI-SSA     PIC X(30).\n"
    )
    ast = _program(
        "MOVE 'CUSTOMER(CUSTNO  = 00000001)' TO MULTI-SSA.\n"
        "MOVE 'CUSTOMER(CUSTNO  = 00000002)' TO MULTI-SSA.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA DYN-TAIL.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA DYN-FLD.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA MULTI-SSA.\n",
        ws=ws,
    )
    empty_report = check_against_dbds(ast, [])
    assert any("no IMS DBD definitions supplied" in c for c in empty_report.caveats)

    dbds = _dbds(CUST_DBD) + _dbds(CUST_DBD)
    report = check_against_dbds(ast, dbds)
    assert any("duplicate DBD" in c for c in report.caveats)
    assert any("DYN-TAIL" in c and "dynamic bytes" in c for c in report.caveats)
    assert any("DYN-FLD" in c and "could not be resolved" in c for c in report.caveats)
    assert any(
        "MULTI-SSA" in c and "multiple runtime values" in c for c in report.caveats
    )

    serialized = json.loads(json.dumps(report.to_dict()))
    assert serialized["dbds"] == ["CUSTDB"]
    assert serialized["finding_count"] == 0
    assert serialized["qualification_count"] == 0


# ── CLI: `lu cobol ims-dli --dbd` ─────────────────────────────────────────────


class TestImsDliDbdCli:
    def test_ims_dli_with_psb_and_dbd(self, capsys):
        code, payload, _ = _run_cli(
            [
                "ims-dli",
                str(SAMPLES / "CUSTUPD.cbl"),
                "--psb",
                str(DEFS / "CUSTPSB.psb"),
                "--dbd",
                str(DEFS / "CUSTDBD.dbd"),
                "--compact",
            ],
            capsys,
        )
        assert code == 0
        assert payload is not None
        assert payload["dbd"]["dbds"] == ["CUSTDB"]
        assert payload["dbd"]["files"] == [str(DEFS / "CUSTDBD.dbd")]
        # CUSTUPD accesses CUSTOMER and TXN, both exist in CUSTDBD.dbd
        assert payload["dbd"]["finding_count"] == 0
        assert payload["dbd"]["caveats"] == []

    def test_ims_dli_without_dbd_omits_dbd_section(self, capsys):
        code, payload, _ = _run_cli(
            ["ims-dli", str(SAMPLES / "CUSTUPD.cbl"), "--compact"],
            capsys,
        )
        assert code == 0
        assert payload is not None
        assert "dbd" not in payload

    def test_ims_dli_repeatable_dbd_and_caveat_merge(self, tmp_path, capsys):
        prog = tmp_path / "PROG.cbl"
        prog.write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. PROG.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  DLI-GU    PIC X(4) VALUE 'GU  '.\n"
            "       01  SSA-1.\n"
            "           05 FILLER PIC X(19) VALUE 'CUSTOMER(CUSTNO  = '.\n"
            "           05 KEY-1  PIC X(4).\n"
            "           05 FILLER PIC X     VALUE ')'.\n"
            "       01  IO-AREA   PIC X(100).\n"
            "       LINKAGE SECTION.\n"
            "       01  IO-PCB    PIC X(32).\n"
            "       01  DB-PCB    PIC X(32).\n"
            "       PROCEDURE DIVISION.\n"
            "           ENTRY 'DLITCBL' USING IO-PCB DB-PCB.\n"
            "           CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-1.\n"
            "           GOBACK.\n",
            encoding="utf-8",
        )
        ord_dbd = tmp_path / "ORD.dbd"
        ord_dbd.write_text(ORD_DBD, encoding="utf-8")

        code, payload, _ = _run_cli(
            [
                "ims-dli",
                str(prog),
                "--dbd",
                str(DEFS / "CUSTDBD.dbd"),
                "--dbd",
                str(ord_dbd),
                "--compact",
            ],
            capsys,
        )
        assert code == 0
        assert payload is not None
        assert payload["dbd"]["dbds"] == ["CUSTDB", "ORDDB"]
        assert payload["dbd"]["finding_count"] == 1
        assert payload["dbd"]["findings"][0]["kind"] == "value-length-mismatch"
        assert payload["dbd"]["qualifications"][0]["is_key_field"] is True

    def test_ims_dli_dbd_missing_dbd_statement_fails(self, capsys):
        code, _, err = _run_cli(
            [
                "ims-dli",
                str(SAMPLES / "CUSTUPD.cbl"),
                "--dbd",
                str(DEFS / "CUSTPSB.psb"),
            ],
            capsys,
        )
        assert code == 2
        assert "no DBD statement" in err

    def test_ims_dli_dbd_forwards_dbd_warnings_and_merges_caveats(
        self, tmp_path, capsys
    ):
        bad_dbd = tmp_path / "WARN.dbd"
        bad_dbd.write_text(
            "         DBD   NAME=WARNDB,ACCESS=HDAM\n"
            "         SEGM  NAME=CHILD,PARENT=MISSING,BYTES=40\n"
            "         DBDGEN\n"
            "         END\n",
            encoding="utf-8",
        )
        code, payload, err = _run_cli(
            [
                "ims-dli",
                str(SAMPLES / "CUSTUPD.cbl"),
                "--psb",
                str(DEFS / "CUSTPSB.psb"),
                "--dbd",
                str(bad_dbd),
                "--compact",
            ],
            capsys,
        )
        assert code == 0
        assert "WARN.dbd:2" in err
        assert payload is not None
        assert any("CUSTDB" in c for c in payload["dbd"]["caveats"])
        assert payload["dbd"]["caveats"][0] in payload["caveats"]


def test_qualified_move_figurative_edited_float_and_ssa_edge_cases():
    ws = (
        # Exact 8-byte elementary SSA (no tail)
        "       01  SSA-EXACT8   PIC X(8)  VALUE 'CUSTOMER'.\n"
        # Command code *D at end of SSA (unqualified)
        "       01  SSA-CMD-END  PIC X(10) VALUE 'CUSTOMER*D'.\n"
        # Invalid command code char (*1) and stray byte-9 char ('X') -> dynamic caveat
        "       01  SSA-BAD-CMD  PIC X(10) VALUE 'CUSTOMER*1'.\n"
        "       01  SSA-STRAY    PIC X(10) VALUE 'CUSTOMERX '.\n"
        # Missing closing paren on inline literal -> caveat
        "       01  SSA-UNCLOSED PIC X(26) VALUE 'CUSTOMER(CUSTNO  = 123456)'.\n"
        "       01  SSA-NOCLOSE  PIC X(26) VALUE 'CUSTOMER(CUSTNO  = 123456 '.\n"
        # Parenthesized boolean group + leaf containing value and ')'
        "       01  SSA-PAREN.\n"
        "           05 FILLER    PIC X(10) VALUE 'CUSTOMER(('.\n"
        "           05 SSA-FLD   PIC X(8).\n"
        "           05 FILLER    PIC X(2)  VALUE ' ='.\n"
        "           05 FILLER    PIC X(10) VALUE '00001234))'.\n"
        # Alphanumeric with digit literal against TYPE=Z -> OK
        "       01  SSA-Z-DIG.\n"
        "           05 FILLER    PIC X(19) VALUE 'CUSTOMER(ZIPCODE = '.\n"
        "           05 Z-DIG     PIC X(6)  VALUE '123456'.\n"
        "           05 FILLER    PIC X     VALUE ')'.\n"
        # COMP-1 (float) and numeric-edited against typed fields
        "       01  SSA-FLT.\n"
        "           05 FILLER    PIC X(19) VALUE 'CUSTOMER(COUNTER = '.\n"
        "           05 FLT-VAL   USAGE COMP-1.\n"
        "           05 FILLER    PIC X     VALUE ')'.\n"
        "       01  SSA-EDITED.\n"
        "           05 FILLER    PIC X(19) VALUE 'CUSTOMER(ZIPCODE = '.\n"
        "           05 ED-VAL    PIC ZZ,ZZ9.\n"
        "           05 FILLER    PIC X     VALUE ')'.\n"
        # Unresolved segment SSA alongside resolved SSA
        "       01  UNRES-SSA    PIC X(9).\n"
    )
    ast = _program(
        "MOVE 'CUSTNO  ' TO SSA-FLD OF SSA-PAREN.\n"
        "MOVE SPACES TO IO-AREA.\n"
        "MOVE 12345 TO IO-AREA.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-EXACT8.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-CMD-END.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-BAD-CMD.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-STRAY.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-UNCLOSED.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-NOCLOSE.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-PAREN.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-Z-DIG.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-FLT.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-EDITED.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-EXACT8 UNRES-SSA.\n",
        ws=ws,
    )
    report = check_against_dbds(ast, _dbds())
    assert any("SSA-BAD-CMD" in c for c in report.caveats)
    assert any("SSA-STRAY" in c for c in report.caveats)
    assert any("SSA-NOCLOSE" in c for c in report.caveats)
    assert any("SSA segment name(s) could not be resolved" in c for c in report.caveats)
    assert any(
        f.ssa_name == "SSA-FLT" and f.kind == "value-type-mismatch"
        for f in report.findings
    )
    assert any(
        f.ssa_name == "SSA-EDITED" and f.kind == "value-type-mismatch"
        for f in report.findings
    )
    assert not any(f.ssa_name == "SSA-Z-DIG" for f in report.findings)
    assert not any(f.ssa_name == "SSA-PAREN" for f in report.findings)

    d = report.to_dict()
    assert d["qualification_count"] == len(d["qualifications"]) > 0
    assert d["finding_count"] == len(d["findings"]) > 0
    assert d["qualifications"][0]["location"]["line"] is not None
    assert d["findings"][0]["location"]["line"] is not None


def test_exec_dli_parens_ops_malformed_where_and_xdfld_subseq():
    dbd_with_subseq = (
        "         DBD   NAME=SUBDB,ACCESS=HIDAM\n"
        "         SEGM  NAME=CUSTOMER,PARENT=0,BYTES=120\n"
        "         FIELD NAME=(CUSTNO,SEQ,U),BYTES=8,START=1,TYPE=C\n"
        "         FIELD NAME=CUSTNAME,BYTES=30,START=9,TYPE=C\n"
        "         XDFLD NAME=XSUB,SRCH=CUSTNAME,SUBSEQ=CUSTNO\n"
        "         DBDGEN\n"
        "         END\n"
    )
    overlap = (
        "         DBD   NAME=ALTDB,ACCESS=HDAM\n"
        "         SEGM  NAME=CUSTOMER,PARENT=0,BYTES=50\n"
        "         DBDGEN\n"
        "         END\n"
    )
    ws = (
        "       01  WS-CUST-KEY  PIC X(8).\n"
        "       01  WS-SUB-KEY   PIC X(20).\n"
        "       01  CUST-SSA     PIC X(9) VALUE 'CUSTOMER '.\n"
        "       01  GHOST-SSA    PIC X(9) VALUE 'GHOST    '.\n"
        "       01  UNRES-SSA    PIC X(9).\n"
    )
    ast = _program(
        "EXEC DLI GU USING PCB(2)\n"
        "     SEGMENT(CUSTOMER)\n"
        "     WHERE((CUSTNO == WS-CUST-KEY) OR (XSUB <> WS-SUB-KEY))\n"
        "     INTO(IO-AREA)\n"
        "END-EXEC.\n"
        "EXEC DLI GU USING PCB(2)\n"
        "     SEGMENT(CUSTOMER) WHERE(MALFORMED)\n"
        "     INTO(IO-AREA)\n"
        "END-EXEC.\n",
        ws=ws,
    )
    report = check_against_dbds(ast, parse_dbd(dbd_with_subseq).databases)
    assert report.findings == []
    assert [(q.field, q.operator, q.is_xdfield) for q in report.qualifications] == [
        ("CUSTNO", "=", False),
        ("XSUB", "!=", True),
    ]
    assert any("MALFORMED" in c for c in report.caveats)

    # Partial multi-DBD ambiguity (CUSTOMER in both SUBDB and ALTDB, plus GHOST)
    ast_ambig = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA CUST-SSA GHOST-SSA.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA GHOST-SSA UNRES-SSA.\n",
        ws=ws,
    )
    report2 = check_against_dbds(
        ast_ambig, parse_dbd(dbd_with_subseq + overlap).databases
    )
    assert any("match multiple supplied DBDs" in c for c in report2.caveats)
    assert [(f.kind, f.segment) for f in report2.findings] == [
        ("unknown-segment", "GHOST")
    ]


def test_leaf_value_chunks_preserved_when_following_chunk_contains_closing_paren():
    ws = (
        "       01  SSA-SPLIT-KEY.\n"
        "           05 FILLER  PIC X(8) VALUE 'CUSTOMER'.\n"
        "           05 FILLER  PIC X(1) VALUE '('.\n"
        "           05 FILLER  PIC X(8) VALUE 'CUSTNO  '.\n"
        "           05 FILLER  PIC X(2) VALUE ' ='.\n"
        "           05 WS-P1   PIC X(5).\n"
        "           05 WS-P2   PIC X(4) VALUE '999)'.\n"
        "       01  SSA-PAD-KEY.\n"
        "           05 FILLER  PIC X(8) VALUE 'CUSTOMER'.\n"
        "           05 FILLER  PIC X(1) VALUE '('.\n"
        "           05 FILLER  PIC X(8) VALUE 'CUSTNO  '.\n"
        "           05 FILLER  PIC X(2) VALUE ' ='.\n"
        "           05 WS-KEY  PIC X(7).\n"
        "           05 FILLER  PIC X(2) VALUE ' )'.\n"
    )
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-SPLIT-KEY.\n"
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-PAD-KEY.\n",
        ws=ws,
    )
    report = check_against_dbds(ast, _dbds())
    assert [(q.field, q.value_bytes) for q in report.qualifications] == [
        ("CUSTNO", 8),
        ("CUSTNO", 8),
    ]
    assert report.findings == []


def test_psb_unmapped_pcb_does_not_fall_back_to_unrelated_single_dbd():
    # 2-DBD PSB with CMPAT=NO and 2 USING params -> io_pcb_passed=None, call_pcbs=[None]
    psb_text = (
        "         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=G\n"
        "         SENSEG NAME=CUSTOMER,PARENT=0\n"
        "         PCB   TYPE=DB,DBDNAME=ORDDB,PROCOPT=G\n"
        "         SENSEG NAME=ORDER,PARENT=0\n"
        "         PSBGEN LANG=COBOL,PSBNAME=DBDTEST,CMPAT=NO\n"
    )
    ws = "       01  ORD-SSA  PIC X(9) VALUE 'ORDER    '.\n"
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB2-PCB IO-AREA ORD-SSA.",
        ws=ws,
        entry="DB-PCB DB2-PCB",
    )
    psb = parse_psb(psb_text).psbs[0]
    psb_report = check_against_psb(ast, psb)
    assert psb_report.io_pcb_passed is None

    # Only CUSTDB supplied: must emit caveat, NOT false unknown-segment for ORDER
    report = check_against_dbds(ast, _dbds(CUST_DBD), psb_report=psb_report)
    assert report.findings == []
    assert any("could not be mapped" in c for c in report.caveats)

    # 1-DBD PSB with CMPAT=YES where EXEC DLI omits USING PCB -> sole DBD still resolves
    single_psb_text = (
        "         PCB   TYPE=DB,DBDNAME=CUSTDB,PROCOPT=G\n"
        "         SENSEG NAME=CUSTOMER,PARENT=0\n"
        "         PSBGEN LANG=COBOL,PSBNAME=DBDTEST,CMPAT=YES\n"
    )
    ast_dli = _program(
        "EXEC DLI GU SEGMENT(CUSTOMER) INTO(IO-AREA) END-EXEC.",
        entry="IO-PCB DB-PCB",
    )
    single_psb_rep = check_against_psb(ast_dli, parse_psb(single_psb_text).psbs[0])
    rep_single = check_against_dbds(ast_dli, _dbds(CUST_DBD), psb_report=single_psb_rep)
    assert rep_single.findings == []
    assert rep_single.caveats == []


def test_dynamic_op_after_field_ending_in_op_letters_not_misparsed():
    ws = (
        "       01  SSA-DYN-OP.\n"
        "           05 FILLER  PIC X(8) VALUE 'CUSTOMER'.\n"
        "           05 FILLER  PIC X(1) VALUE '('.\n"
        "           05 FILLER  PIC X(8) VALUE 'CUSTLE  '.\n"
        "           05 WS-OP   PIC X(2).\n"
        "           05 WS-VAL  PIC X(8).\n"
        "           05 FILLER  PIC X(1) VALUE ')'.\n"
    )
    ast = _program(
        "CALL 'CBLTDLI' USING DLI-GU DB-PCB IO-AREA SSA-DYN-OP.",
        ws=ws,
    )
    report = check_against_dbds(ast, _dbds())
    assert report.findings == []
    assert any("could not be resolved statically" in c for c in report.caveats)


def test_exec_dli_where_preserves_quoted_connectors_and_unary_plus():
    from lucille.cobol.analysis.ims_dbd_check import _split_where_clauses

    assert _split_where_clauses("STATUS = 'A&B  '") == ["STATUS = 'A&B  '"]
    assert _split_where_clauses("AMT = +0100") == ["AMT = +0100"]
    assert _split_where_clauses(
        "STATUS = 'A|B+C AND D' + AMT EQ +0100 AND NOTE = 'IT''S&OK'"
    ) == [
        "STATUS = 'A|B+C AND D'",
        "AMT EQ +0100",
        "NOTE = 'IT''S&OK'",
    ]

    ast = _program(
        "EXEC DLI GU USING PCB(2)\n"
        "     SEGMENT(CUSTOMER)\n"
        "     WHERE(ZIPCODE = +010000 AND ZIPCODE EQ +000001)\n"
        "     INTO(IO-AREA)\n"
        "END-EXEC.\n"
    )
    report = check_against_dbds(ast, _dbds())
    assert report.findings == []
    assert report.caveats == []
    assert [
        (q.field, q.value_literal, q.value_bytes) for q in report.qualifications
    ] == [
        ("ZIPCODE", "+010000", 6),
        ("ZIPCODE", "+000001", 6),
    ]
