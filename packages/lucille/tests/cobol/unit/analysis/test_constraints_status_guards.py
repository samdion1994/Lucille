"""Which early-exit guards a run with no injected failure passes.

``_StatusGuards`` evaluates an IF's condition with every status register at
its success value (FILE STATUS "00", SQLCODE 0, SQLSTATE "00000") and says
whether the run stays in an arm. AND, OR and NOT combine those verdicts; any
part it cannot decide leaves the whole condition undecided (the guard stays
in the path chain).
"""

from __future__ import annotations

import pytest

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.analysis.constraints import _StatusGuards
from lucille.cobol.generators import ProgramLayoutIndex
from lucille.cobol.models.statements import IfStatement
from tests.cobol._builders import FAIL_FAST, parse


def _guards_and_if(condition: str):  # type: ignore[no-untyped-def]
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. GUARDS.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT IN-FILE ASSIGN TO INDD\n"
        "               FILE STATUS IS WS-FS.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD  IN-FILE.\n"
        "       01  IN-REC PIC X(10).\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-FS PIC XX.\n"
        "           88 FS-OK  VALUE '00'.\n"
        "           88 FS-EOF VALUE '10'.\n"
        "       01  WS-X PIC 9.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           OPEN INPUT IN-FILE\n"
        f"           IF {condition}\n"
        "               GOBACK\n"
        "           END-IF\n"
        "           GOBACK.\n"
    )
    ast = parse(source, recovery=FAIL_FAST).ast
    index = ProgramLayoutIndex.build(ast)
    report = BoundaryInventoryAnalyzer().analyze(ast, index)
    (stmt,) = [s for s in ast.get_all_statements() if isinstance(s, IfStatement)]
    return _StatusGuards(report, index), stmt


@pytest.mark.parametrize(
    ("condition", "then", "else_"),
    [
        # Plain relations and condition names on the file status.
        ("WS-FS NOT = '00'", False, True),
        ("WS-FS = '00'", True, False),
        ("FS-OK", True, False),
        ("FS-EOF", False, True),
        # NOT flips a decided verdict.
        ("NOT FS-OK", False, True),
        ("NOT WS-FS = '00'", False, True),
        # AND / OR of two decided parts, SQLCODE at 0.
        ("FS-OK AND SQLCODE = 0", True, False),
        ("WS-FS NOT = '00' OR SQLCODE NOT = 0", False, True),
        ("FS-EOF OR SQLCODE < 0", False, True),
        ("FS-EOF OR SQLCODE = 0", True, False),
        # An ordering on SQLCODE.
        ("SQLCODE > 0", False, True),
        # A part on a field no fixture feeds: undecided, so no arm is passed.
        ("FS-OK OR WS-X = 1", False, False),
        ("FS-OK AND WS-X = 1", False, False),
        ("NOT WS-X = 1", False, False),
    ],
)
def test_arms_a_success_run_stays_in(condition: str, then: bool, else_: bool) -> None:
    guards, stmt = _guards_and_if(condition)
    assert guards.passes_on_success(stmt, "THEN") is then
    assert guards.passes_on_success(stmt, "ELSE") is else_


def test_only_if_statement_arms_are_judged() -> None:
    guards, stmt = _guards_and_if("FS-OK")
    assert guards.passes_on_success(stmt, "WHEN_1") is False
