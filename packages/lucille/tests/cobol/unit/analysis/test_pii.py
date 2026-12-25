"""Tests for PII classification, exposure analysis, and the pii-exposure lint rule."""

from __future__ import annotations

import json
from pathlib import Path

from lucille.cli import main as lu_main
from lucille.cobol import parse_cobol
from lucille.cobol.analysis.lint import RULES, LintAnalyzer
from lucille.cobol.analysis.pii import PiiAnalyzer, PiiCategory, classify_field

PII_SAMPLE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PIIDEMO.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-OUT ASSIGN TO CUSTOUT.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-OUT.
       01  CUST-OUT-REC.
           05  CO-CUST-ID          PIC 9(6).
           05  CO-CUST-SSN         PIC X(11).
           05  CO-CUST-EMAIL       PIC X(30).
       WORKING-STORAGE SECTION.
       01  WS-CUSTOMER.
           05  WS-FIRST-NAME       PIC X(20).
           05  WS-CARD-NUM         PIC 9(16).
           05  WS-BIRTH-DATE       PIC 9(8).
           05  WS-SALARY           PIC 9(7)V99 COMP-3.
           05  WS-USER-PASSWD      PIC X(12).
           05  WS-IBAN             PIC X(22).
           05  WS-PHONE-NUM        PIC X(12).
           05  WS-STREET-ADDR      PIC X(30).
           05  WS-PASSPORT-NO      PIC X(12).
       01  WS-FLAGS.
           05  WS-SSN-FLAG         PIC X VALUE 'N'.
           05  WS-CARD-COUNT       PIC 9(3) VALUE 0.
           05  WS-EMAIL-STATUS     PIC XX VALUE '00'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY WS-CARD-NUM
           DISPLAY WS-USER-PASSWD
           WRITE CUST-OUT-REC
           EXEC CICS SEND MAP('CUSTM') FROM(WS-CUSTOMER) END-EXEC
           STOP RUN.
"""


def test_classify_field_categories_and_exclusions() -> None:
    assert classify_field("CUST-SSN", picture="X(11)")[0] is PiiCategory.SSN  # type: ignore[index]
    assert classify_field("CARD-NUM", picture="9(16)")[0] is PiiCategory.PAYMENT_CARD  # type: ignore[index]
    assert classify_field("CUST-IBAN", picture="X(22)")[0] is PiiCategory.BANK_ACCOUNT  # type: ignore[index]
    assert classify_field("EMP-DOB", picture="9(8)")[0] is PiiCategory.DOB  # type: ignore[index]
    assert classify_field("CUST-EMAIL", picture="X(40)")[0] is PiiCategory.EMAIL  # type: ignore[index]
    assert classify_field("MOBILE-NUM", picture="X(12)")[0] is PiiCategory.PHONE  # type: ignore[index]
    assert classify_field("FIRST-NAME", picture="X(20)")[0] is PiiCategory.PERSON_NAME  # type: ignore[index]
    assert classify_field("STREET-ADDR", picture="X(30)")[0] is PiiCategory.ADDRESS  # type: ignore[index]
    assert classify_field("ANNUAL-SALARY", picture="9(7)V99")[0] is PiiCategory.SALARY  # type: ignore[index]
    assert classify_field("USER-PASSWORD", picture="X(16)")[0] is PiiCategory.CREDENTIAL  # type: ignore[index]
    assert (
        classify_field("PASSPORT-NO", picture="X(10)")[0] is PiiCategory.GOVERNMENT_ID
    )  # type: ignore[index]

    # Non-PII metadata/flag/counter suffixes and narrow items are excluded.
    assert classify_field("WS-SSN-FLAG", picture="X") is None
    assert classify_field("WS-CARD-COUNT", picture="9(4)") is None
    assert classify_field("WS-EMAIL-STATUS", picture="XX") is None
    assert classify_field("FILLER", picture="X(20)") is None
    assert classify_field("WS-SSN", picture="X(3)") is None


def test_pii_analyzer_classifies_fields_and_detects_exposures() -> None:
    ast = parse_cobol(PII_SAMPLE).ast
    assert ast is not None
    report = PiiAnalyzer().analyze(ast)
    data = report.to_dict()

    found_names = {item["field_name"] for item in data["classified_fields"]}
    assert {
        "CO-CUST-SSN",
        "CO-CUST-EMAIL",
        "WS-FIRST-NAME",
        "WS-CARD-NUM",
        "WS-BIRTH-DATE",
        "WS-SALARY",
        "WS-USER-PASSWD",
        "WS-IBAN",
        "WS-PHONE-NUM",
        "WS-STREET-ADDR",
        "WS-PASSPORT-NO",
    }.issubset(found_names)
    assert "WS-SSN-FLAG" not in found_names
    assert "WS-CARD-COUNT" not in found_names

    sinks = {(exp["field_name"], exp["sink"]) for exp in data["exposures"]}
    assert ("WS-CARD-NUM", "DISPLAY") in sinks
    assert ("WS-USER-PASSWD", "DISPLAY") in sinks
    assert ("CO-CUST-SSN", "WRITE") in sinks
    assert ("WS-CARD-NUM", "EXEC CICS SEND") in sinks


def test_pii_exposure_lint_rule_and_cli(tmp_path: Path, capsys: object) -> None:
    assert "pii-exposure" in RULES
    ast = parse_cobol(PII_SAMPLE).ast
    assert ast is not None
    lint_report = LintAnalyzer(rules=["pii-exposure"]).analyze(ast)
    assert lint_report.findings
    assert all(f.rule == "pii-exposure" for f in lint_report.findings)
    assert all(f.severity in ("error", "warning", "info") for f in lint_report.findings)

    src = tmp_path / "PIIDEMO.cbl"
    src.write_text(PII_SAMPLE, encoding="utf-8")
    out = tmp_path / "pii.json"
    rc = lu_main(["cobol", "analyze", "pii", str(src), "-o", str(out)])
    assert rc == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["summary"]["classified_count"] >= 10
    assert payload["summary"]["exposure_count"] >= 4


def test_pii_postal_zip_write_from_qualified_operands_and_lint_caveats() -> None:
    assert classify_field("POSTAL-CODE", picture="X(10)")[0] is PiiCategory.ADDRESS  # type: ignore[index]
    assert classify_field("CUST-ZIP-CODE", picture="X(10)")[0] is PiiCategory.ADDRESS  # type: ignore[index]
    assert classify_field("WS-SSN-CODE", picture="X(10)") is None

    prog = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PIIQUAL.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-FILE ASSIGN TO OUTDD.
       DATA DIVISION.
       FILE SECTION.
       FD  OUT-FILE.
       01  OUT-REC                 PIC X(11).
       WORKING-STORAGE SECTION.
       01  REC-A.
           05  CUST-SSN            PIC X(11).
       01  REC-B.
           05  CUST-SSN            PIC X(11).
       01  WS-POSTAL-CODE          PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY CUST-SSN OF REC-A
           DISPLAY CUST-SSN OF MISSING-GRP
           DISPLAY WS-POSTAL-CODE
           WRITE OUT-REC FROM CUST-SSN OF REC-B
           STOP RUN.
"""
    ast = parse_cobol(prog).ast
    assert ast is not None
    report = PiiAnalyzer().analyze(ast)
    exps = [(e.qualified_name, e.sink) for e in report.exposures]
    assert ("REC-A.CUST-SSN", "DISPLAY") in exps
    assert ("REC-B.CUST-SSN", "WRITE") in exps
    assert ("WS-POSTAL-CODE", "DISPLAY") in exps
    assert not any(
        e.qualified_name == "REC-B.CUST-SSN" and e.sink == "DISPLAY"
        for e in report.exposures
    )
    assert any("MISSING-GRP" in c for c in report.caveats)

    lint_report = LintAnalyzer(rules=["pii-exposure"]).analyze(ast)
    assert any("MISSING-GRP" in c for c in lint_report.caveats)

    # Unqualified ambiguous operand emits caveat instead of guessing;
    # distinct group operands keep both qualified findings after lint deduplication.
    ambig_prog = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PIIAMBIG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  REC-A.
           05  CUST-SSN            PIC X(11).
       01  REC-B.
           05  CUST-SSN            PIC X(11).
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY CUST-SSN
           DISPLAY REC-A REC-B
           STOP RUN.
"""
    ambig_ast = parse_cobol(ambig_prog).ast
    assert ambig_ast is not None
    ambig_rep = PiiAnalyzer().analyze(ambig_ast)
    assert any("Unqualified operand" in c for c in ambig_rep.caveats)
    assert len(ambig_rep.exposures) == 2
    assert {e.qualified_name for e in ambig_rep.exposures} == {
        "REC-A.CUST-SSN",
        "REC-B.CUST-SSN",
    }
    ambig_lint = LintAnalyzer(rules=["pii-exposure"]).analyze(ambig_ast)
    assert len(ambig_lint.findings) == 2
    assert {f.symbol for f in ambig_lint.findings} == {
        "REC-A.CUST-SSN",
        "REC-B.CUST-SSN",
    }


def test_pii_exposes_through_redefines_fd_implicit_redef_and_renames() -> None:
    prog = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PIIALIAS.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUTFILE ASSIGN TO OUTDD.
       DATA DIVISION.
       FILE SECTION.
       FD  OUTFILE.
       01  OUT-STRUCT.
           05  OUT-ID          PIC 9(6).
           05  OUT-SSN         PIC X(11).
       01  OUT-RAW             PIC X(17).
       WORKING-STORAGE SECTION.
       01  WS-CUST-REC.
           05  WS-CUST-ID      PIC 9(6).
           05  WS-CUST-SSN     PIC X(11).
       66  WS-REN-ALL RENAMES WS-CUST-ID THRU WS-CUST-SSN.
       66  WS-REN-ID  RENAMES WS-CUST-ID.
       01  WS-RAW-ALIAS REDEFINES WS-CUST-REC PIC X(17).
       01  WS-CHAIN-ALIAS REDEFINES WS-RAW-ALIAS.
           05  WS-ALT-ID       PIC X(6).
           05  WS-ALT-TAIL     PIC X(11).
       01  WS-BASE-BUF         PIC X(11).
       01  WS-OVERLAY-SSN REDEFINES WS-BASE-BUF PIC X(11).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN OUTPUT OUTFILE
           DISPLAY WS-RAW-ALIAS
           DISPLAY WS-ALT-ID
           DISPLAY WS-ALT-TAIL
           DISPLAY WS-REN-ID
           DISPLAY WS-REN-ALL
           DISPLAY WS-BASE-BUF
           WRITE OUT-RAW
           CLOSE OUTFILE
           GOBACK.
"""
    ast = parse_cobol(prog).ast
    assert ast is not None
    report = PiiAnalyzer().analyze(ast)

    # Non-PII alias names must not pollute classified_fields.
    classified_names = {c.field_name for c in report.classified_fields}
    assert classified_names == {"OUT-SSN", "WS-CUST-SSN", "WS-OVERLAY-SSN"}

    from lucille.core.lines import split_source_lines

    by_line = {(e.line, e.field_name, e.sink) for e in report.exposures}
    lines = {
        text.strip(): idx
        for idx, text in enumerate(split_source_lines(prog), start=1)
        if text.strip()
    }
    # REDEFINES whole-record alias, overlapping subfield, RENAMES range,
    # reverse REDEFINES base, and FD implicit 01 alias are all detected.
    assert (lines["DISPLAY WS-RAW-ALIAS"], "WS-CUST-SSN", "DISPLAY") in by_line
    assert (lines["DISPLAY WS-ALT-TAIL"], "WS-CUST-SSN", "DISPLAY") in by_line
    assert (lines["DISPLAY WS-REN-ALL"], "WS-CUST-SSN", "DISPLAY") in by_line
    assert (lines["DISPLAY WS-BASE-BUF"], "WS-OVERLAY-SSN", "DISPLAY") in by_line
    assert (lines["WRITE OUT-RAW"], "OUT-SSN", "WRITE") in by_line

    # Non-overlapping REDEFINES subfield and non-overlapping RENAMES stay clean.
    assert not any(e.line == lines["DISPLAY WS-ALT-ID"] for e in report.exposures)
    assert not any(e.line == lines["DISPLAY WS-REN-ID"] for e in report.exposures)
