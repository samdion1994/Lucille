"""One program, the same PERFORM ranges in every analyzer (R10).

Two sections each hold a paragraph ``X1``; ``PERFORM X1 OF S2`` must reach
only S2's, and ``PERFORM A THRU B`` (A in S1, B in S2) runs A, the S2 header,
S2's X1 and B. Every analyzer that resolves PERFORM targets goes through
``ProcedureIndex``, so each must agree on those two ranges.
"""

from __future__ import annotations

from typing import Any

import pytest

from lucille.cobol.analysis._procedures import ProcedureIndex
from lucille.cobol.analysis.business_rules import BusinessRuleExtractor
from lucille.cobol.analysis.const_fold import (
    _ordered_paragraphs,
    _perform_body_statements,
    _perform_range_keys,
)
from lucille.cobol.analysis.program_flow import ProgramFlowAnalyzer
from lucille.cobol.models.statements.control import PerformStatement
from tests.cobol._builders import parse, program

SOURCE = program(
    working_storage="       01 WS-V PIC 9.\n",
    procedure="""\
       MAIN SECTION.
       M0.
           IF WS-V = 1
               PERFORM X1 OF S2
           ELSE
               PERFORM A THRU B
           END-IF.
           STOP RUN.
       S1 SECTION.
       X1.
           IF WS-V = 2 MOVE 1 TO WS-V END-IF.
       A.
           MOVE 2 TO WS-V.
       S2 SECTION.
       X1.
           IF WS-V = 3 MOVE 3 TO WS-V END-IF.
       B.
           MOVE 4 TO WS-V.
""",
)

QUALIFIED = ["X1 OF S2"]
THRU = ["A", "S2", "X1 OF S2", "B"]


@pytest.fixture(scope="module")
def ast() -> Any:
    result = parse(SOURCE)
    assert not result.errors
    return result.ast


def _performs(ast: Any) -> tuple[PerformStatement, PerformStatement]:
    performs = list(ast.find_all_by_type("PerformStatement"))
    qualified = next(p for p in performs if not p.thru_paragraph)
    thru = next(p for p in performs if p.thru_paragraph)
    return qualified, thru


def test_procedure_index_ranges(ast: Any) -> None:
    index = ProcedureIndex.build(ast.procedure_division)
    assert index.resolve("X1", "S2") == QUALIFIED
    assert index.thru_range("A", "B") == THRU
    assert index.span("S2") == ["S2", "X1 OF S2", "B"]
    assert index.span("A") == ["A"]
    assert index.thru_range("B", "A") is None
    assert index.thru_range("A", "NOPE") is None


def test_program_flow_ranges(ast: Any) -> None:
    edges = ProgramFlowAnalyzer().analyze(ast).edges
    performs = {
        (e.target, e.thru_target): e.range_members
        for e in edges
        if e.source == "M0" and e.edge_type.name == "PERFORM"
    }
    assert performs == {("X1 OF S2", None): [], ("A", "B"): THRU}


def test_const_fold_ranges(ast: Any) -> None:
    procs = _ordered_paragraphs(ast)
    qualified, thru = _performs(ast)
    assert _perform_range_keys(qualified, procs) == QUALIFIED
    marker = next(k for k in procs.ordered if k.endswith("S2") and "\x00" in k)
    assert _perform_range_keys(thru, procs) == ["A", marker, "X1 OF S2", "B"]
    body = _perform_body_statements(qualified, procs)
    assert body is not None
    assert [s.location.line for s in body] == [
        s.location.line for s in procs.by_key["X1 OF S2"].statements
    ]


def test_business_rules_reach_only_the_qualified_paragraph(ast: Any) -> None:
    rules = BusinessRuleExtractor(include_technical=True).analyze(ast).rules
    reached = {(r.procedure, r.section): r.reached_via for r in rules}
    assert reached[("X1", "S1")] == []
    assert reached[("X1", "S2")] == ["BR-001 THEN", "BR-001 ELSE"]


def test_business_rules_top_level_namesake_is_not_reached() -> None:
    """A paragraph written before the first SECTION is not reached by a
    PERFORM of a same-named paragraph inside a section."""
    source = program(
        working_storage="       01 WS-V PIC 9.\n",
        procedure="""\
       M0.
           IF WS-V = 1
               PERFORM X1 OF S2
           END-IF.
           STOP RUN.
       X1.
           IF WS-V = 2 MOVE 1 TO WS-V END-IF.
       S2 SECTION.
       X1.
           IF WS-V = 3 MOVE 3 TO WS-V END-IF.
""",
    )
    result = parse(source)
    assert not result.errors
    rules = BusinessRuleExtractor(include_technical=True).analyze(result.ast).rules
    reached = {(r.procedure, r.section): r.reached_via for r in rules}
    assert reached[("X1", None)] == []
    assert reached[("X1", "S2")] == ["BR-001 THEN"]
