"""An IF arm that ends with EXEC CICS RETURN / XCTL / ABEND ends the run
(issue #109): the planner merges nothing into or out of it. The generated
cases are checked in tests/mock/unit/test_cics_return_ends_arm.py."""

from __future__ import annotations

import pytest

from lucille.cobol.analysis.constraints import ConstraintExtractor
from tests.cobol.unit.analysis.boundary_inventory._helpers import _analyze_2

COMMR = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMMR.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-COMM.
           05  COMM-ACTION  PIC X.
           05  COMM-COUNT   PIC S9(5) COMP-3.
       01  WS-OUT           PIC X(20).
       LINKAGE SECTION.
       01  DFHCOMMAREA      PIC X(200).
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF EIBCALEN = 0
               MOVE 'NO COMMAREA' TO WS-OUT
               EXEC CICS {leave} END-EXEC
           END-IF
           MOVE DFHCOMMAREA(1:LENGTH OF WS-COMM) TO WS-COMM
           EVALUATE COMM-ACTION
               WHEN 'A' MOVE 'ADD' TO WS-OUT
               WHEN 'D' MOVE 'DELETE' TO WS-OUT
               WHEN OTHER MOVE 'BAD' TO WS-OUT
           END-EVALUATE
           IF COMM-COUNT > 100
               MOVE 'MANY' TO WS-OUT
           END-IF
           EXEC CICS RETURN TRANSID('COMM') COMMAREA(WS-COMM) END-EXEC.
"""

LEAVES = [
    "RETURN TRANSID('COMM')",
    "RETURN TRANSID('COMM') RESP(WS-OUT)",
    "XCTL PROGRAM('MENU')",
    "ABEND ABCODE('COMM')",
]


@pytest.mark.parametrize("leave", LEAVES)
def test_the_arm_that_leaves_is_marked_as_ending(leave: str):
    ast, index, report = _analyze_2(COMMR.format(leave=leave))
    branches = ConstraintExtractor().extract(ast, index, report).branches
    first = min(branches, key=lambda b: b.line)
    assert first.ending_arms == frozenset({"THEN"})


def test_a_command_that_comes_back_does_not_end_the_arm():
    ast, index, report = _analyze_2(COMMR.format(leave="SEND TEXT FROM(WS-OUT)"))
    branches = ConstraintExtractor().extract(ast, index, report).branches
    assert not min(branches, key=lambda b: b.line).ending_arms
