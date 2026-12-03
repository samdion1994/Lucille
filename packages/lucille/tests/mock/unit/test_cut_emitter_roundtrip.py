"""Verify that `lu cobol generate fixtures --emit-test` parses cleanly in `lu mock`."""

from __future__ import annotations

from pathlib import Path

from lucille.cli import main as lu_main
from lucille.mock.dsl.parser import parse_cut

SAMPLE_PGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TAXCALC.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT INV-FILE ASSIGN TO INVIN
               FILE STATUS IS WS-STATUS.
       DATA DIVISION.
       FILE SECTION.
       FD  INV-FILE.
       01  INV-REC.
           05  INV-ID          PIC 9(4).
           05  INV-AMT         PIC 9(5)V99.
       WORKING-STORAGE SECTION.
       01  WS-STATUS           PIC XX VALUE SPACES.
       01  WS-EOF              PIC X VALUE 'N'.
       01  WS-TOTAL            PIC 9(7)V99 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT INV-FILE
           READ INV-FILE
               AT END MOVE 'Y' TO WS-EOF
           END-READ
           PERFORM UNTIL WS-EOF = 'Y'
               CALL 'CALCTAX' USING INV-AMT
               ADD INV-AMT TO WS-TOTAL
               READ INV-FILE
                   AT END MOVE 'Y' TO WS-EOF
               END-READ
           END-PERFORM
           CLOSE INV-FILE
           STOP RUN.
"""


def test_emitted_cut_parses_cleanly_in_mock_dsl(tmp_path: Path) -> None:
    src = tmp_path / "TAXCALC.cbl"
    cut = tmp_path / "TAXCALC.cut"
    src.write_text(SAMPLE_PGM, encoding="utf-8")
    rc = lu_main(
        [
            "cobol",
            "generate",
            "fixtures",
            str(src),
            "--scenarios",
            "all",
            "--rows",
            "2",
            "--seed",
            "42",
            "--emit-test",
            "-o",
            str(cut),
        ]
    )
    assert rc == 0
    suite = parse_cut(cut.read_text(encoding="utf-8"))
    assert suite.name == "TAXCALC"
    assert len(suite.test_cases) >= 1
    assert any(
        mock.category.value == "CALL" and mock.key == "CALCTAX"
        for tc in suite.test_cases
        for mock in tc.mocks
    )


def test_parse_cut_accepts_qualified_subscripted_rows_and_dyncall() -> None:
    cut = """\
TESTSUITE "EDGE"
PROGRAM "../src/EDGE.cbl"

TESTCASE "edge case"
    MOCK READ INFILE ROWS
        ( AMT OF REC-A(1) = 42 )
    END-MOCK
    MOCK SQL "SELECT X" ROWS
        ( AMT OF REC-B = 99, SQLCODE = -1 )
    END-MOCK
    MOCK CALL "taxCalc"
        MOVE 0 TO RETURN-CODE
    END-MOCK
    MOCK CALL WS-PGM
        CONTINUE
    END-MOCK
    MOCK WRITE OUTREC
        CONTINUE
    END-MOCK
    PERFORM MAIN
    VERIFY CALL "taxCalc" WAS CALLED 1 TIMES
    VERIFY CALL WS-PGM WAS CALLED 1 TIMES
    VERIFY WRITE OUTREC WAS CALLED 1 TIMES
"""
    parsed = parse_cut(cut)
    assert parsed.program_path == "../src/EDGE.cbl"
    assert len(parsed.test_cases) == 1
    assert len(parsed.test_cases[0].mocks) == 5
