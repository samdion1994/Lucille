"""Unit tests for analyze_file_status_fields: FD/SELECT FILE STATUS
extraction feeding the FILE-STATUS DSL sugar."""

from lucille.mock.analysis.mock_surface import analyze_file_status_fields
from tests.cobol._builders import FAIL_FAST, parse

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. STATFILE.

       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT WITH-STATUS ASSIGN TO "A.DAT"
               ORGANIZATION IS LINE SEQUENTIAL
               FILE STATUS IS WS-WITH-STATUS.
           SELECT NO-STATUS ASSIGN TO "B.DAT"
               ORGANIZATION IS LINE SEQUENTIAL.

       DATA DIVISION.
       FILE SECTION.
       FD  WITH-STATUS.
       01  WITH-STATUS-REC    PIC X(10).
       FD  NO-STATUS.
       01  NO-STATUS-REC      PIC X(10).

       WORKING-STORAGE SECTION.
       01  WS-WITH-STATUS     PIC X(2).

       PROCEDURE DIVISION.
       MAIN-PROCESS.
           OPEN INPUT WITH-STATUS NO-STATUS.
"""


def _program():
    result = parse(SOURCE, recovery=FAIL_FAST, filename="statfile.cbl")
    assert result.success, result.errors
    return result.ast


def test_file_with_file_status_clause_is_captured():
    fields = analyze_file_status_fields(_program())
    assert fields["WITH-STATUS"] == "WS-WITH-STATUS"


def test_file_without_file_status_clause_has_no_entry():
    fields = analyze_file_status_fields(_program())
    assert "NO-STATUS" not in fields


def test_program_with_no_environment_division_returns_empty():
    source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. NOENV.
       PROCEDURE DIVISION.
       MAIN-PROCESS.
           DISPLAY "HI".
"""
    result = parse(source, recovery=FAIL_FAST, filename="noenv.cbl")
    assert result.success, result.errors
    assert analyze_file_status_fields(result.ast) == {}


# Issue #266: a qualified FILE STATUS IS FS-CODE OF CUST-STAT keeps its
# qualifier, so the generated status MOVEs are not ambiguous.

PROGRAM = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. QFS.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO CUSTF
               FILE STATUS IS FS-CODE OF CUST-STAT.
           SELECT ORD-FILE ASSIGN TO ORDF
               FILE STATUS IS FS-CODE OF ORD-STAT.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE.
       01  CUST-REC          PIC X(10).
       FD  ORD-FILE.
       01  ORD-REC           PIC X(10).
       WORKING-STORAGE SECTION.
       01  CUST-STAT.
           05  FS-CODE     PIC XX.
       01  ORD-STAT.
           05  FS-CODE     PIC XX.
       01  WS-COUNT        PIC 9(3) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT CUST-FILE
           PERFORM UNTIL FS-CODE OF CUST-STAT NOT = "00"
               READ CUST-FILE
               IF FS-CODE OF CUST-STAT = "00"
                   ADD 1 TO WS-COUNT
               END-IF
           END-PERFORM
           CLOSE CUST-FILE
           GOBACK.
"""


def test_status_field_keeps_its_qualifier_for_file_and_record_issue_266():
    fields = analyze_file_status_fields(parse(PROGRAM, recovery=FAIL_FAST).ast)
    assert fields["CUST-FILE"] == "FS-CODE OF CUST-STAT"
    assert fields["ORD-FILE"] == "FS-CODE OF ORD-STAT"
    assert fields["CUST-REC"] == "FS-CODE OF CUST-STAT"


def test_unqualified_status_field_is_unchanged_issue_266():
    source = PROGRAM.replace(" OF CUST-STAT.", ".", 1)
    fields = analyze_file_status_fields(parse(source, recovery=FAIL_FAST).ast)
    assert fields["CUST-FILE"] == "FS-CODE"
