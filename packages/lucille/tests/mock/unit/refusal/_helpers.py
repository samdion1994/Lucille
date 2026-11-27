"""Programs and helpers shared by the refusal gate tests."""

from lucille.mock.model import MockCategory, MockDirective, MockTestCase
from tests.cobol._builders import FAIL_FAST, parse


def _case(perform_target, call_names=(), mocks=(), verifications=(), perform_thru=None):
    return MockTestCase(
        name="case",
        mocks=[MockDirective(MockCategory.CALL, n) for n in call_names] + list(mocks),
        perform_target=perform_target,
        perform_thru=perform_thru,
        verifications=list(verifications),
    )


SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SAMPLE.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-PGM-NAME        PIC X(8) VALUE "DISCRATE".
       01  WS-AMOUNT          PIC 9(5)V99.
       01  WS-RATE            PIC 9V99.

       PROCEDURE DIVISION.
       SAFE-PARAGRAPH.
           CALL "DISCRATE" USING WS-AMOUNT WS-RATE.

       DYNAMIC-PARAGRAPH.
           CALL WS-PGM-NAME USING WS-AMOUNT.

       WRAPPER-PARAGRAPH.
           PERFORM DYNAMIC-PARAGRAPH.

       SIZE-ERROR-PARAGRAPH.
           ADD 1 TO WS-AMOUNT
               ON SIZE ERROR
                   CALL "DISCRATE" USING WS-AMOUNT WS-RATE.
"""


def _result():
    result = parse(SOURCE, recovery=FAIL_FAST, filename="sample.cbl")
    assert result.success, result.errors
    return result


COPY_PROGRAM_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LOSSYPGM.

       DATA DIVISION.
       WORKING-STORAGE SECTION.
           COPY BADREC.

       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY BAD-FIELD.
"""
