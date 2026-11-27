"""Issue #379: a PERFORM or CALL between zeroing a pointer and the STRING /
UNSTRING that uses it may set the pointer without naming it, so the
``string-pointer`` rule must not report POINTER_BELOW_ONE across one."""

from __future__ import annotations

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.code_patterns import CodePatternAnalyzer

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. T2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-OUT PIC X(20).
       01 WS-GRP.
          05 WS-PTR PIC 9(3).
       01 WS-FLAG PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 0 TO WS-PTR
{between}           STRING 'ABC' DELIMITED BY SIZE INTO WS-OUT
               WITH POINTER WS-PTR
           END-STRING
           STOP RUN.
       INIT-PTR.
           ADD 1 TO WS-PTR.
       INIT-END.
           EXIT.
"""


def _kinds(between: str) -> list[str]:
    ast = parse_cobol(PROGRAM.format(between=between)).ast
    report = CodePatternAnalyzer(rules=["string-pointer"]).analyze(ast)
    return [f.kind for f in report.findings]


@pytest.mark.parametrize(
    "between",
    [
        pytest.param("           PERFORM INIT-PTR\n", id="perform"),
        pytest.param("           PERFORM INIT-PTR THRU INIT-END\n", id="perform-thru"),
        pytest.param(
            "           IF WS-FLAG = 'Y'\n               PERFORM INIT-PTR\n"
            "           END-IF\n",
            id="perform-in-if",
        ),
        pytest.param("           CALL 'SETPTR' USING WS-GRP\n", id="call-group"),
    ],
)
def test_no_finding_across_a_perform_or_call(between: str) -> None:
    assert "POINTER_BELOW_ONE" not in _kinds(between)


@pytest.mark.parametrize(
    "between",
    [
        pytest.param("", id="straight-line"),
        pytest.param("           DISPLAY 'X'\n", id="unrelated-statement"),
        pytest.param(
            "           PERFORM 2 TIMES\n               DISPLAY 'X'\n"
            "           END-PERFORM\n",
            id="inline-perform",
        ),
    ],
)
def test_still_reported_when_nothing_can_set_it(between: str) -> None:
    assert "POINTER_BELOW_ONE" in _kinds(between)
