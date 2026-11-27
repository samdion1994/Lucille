"""Helpers shared by the boundary inventory tests."""

from __future__ import annotations

from lucille.cobol.analysis.boundary_inventory import (
    BoundaryInventoryAnalyzer,
)
from lucille.cobol.generators import ProgramLayoutIndex
from tests.cobol._builders import FAIL_FAST, parse


def _analyze(source: str, filename: str = "t.cbl"):
    result = parse(source, recovery=FAIL_FAST, filename=filename)
    assert result.ast is not None, result.errors
    assert result.errors == []
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    return result.ast, index, report


def _analyze_2(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="t.cbl")
    assert result.ast is not None and result.errors == [], result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    return result.ast, index, report


SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-K PIC 9(4).
       PROCEDURE DIVISION.
           CALL 'SUBV' USING BY VALUE 0 BY CONTENT 12 WS-K
           CALL 'SUBL' USING BY CONTENT LENGTH OF WS-K
                             BY REFERENCE ADDRESS OF WS-K
           CALL 'SUBO' USING OMITTED WS-K
           CALL 'SUBZ' USING BY CONTENT ZERO SPACES
           CALL 'SUBN' USING WS-NOPE
           GOBACK.
"""
