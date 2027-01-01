"""ProgramContext: one program unit's xref, flow graph and procedure index,
each built at most once and shared by every analyzer handed the context."""

from __future__ import annotations

from unittest import mock

import pytest

from lucille.cobol.analysis.business_rules import BusinessRuleExtractor
from lucille.cobol.analysis.complexity import ComplexityAnalyzer
from lucille.cobol.analysis.context import ProgramContext
from lucille.cobol.analysis.dead_code import DeadCodeAnalyzer
from lucille.cobol.analysis.field_lineage import FieldFlowAnalyzer
from lucille.cobol.analysis.lint import LintAnalyzer
from lucille.cobol.analysis.program_flow import ProgramFlowAnalyzer
from lucille.cobol.analysis.program_signature import ProgramSignatureExtractor
from lucille.cobol.analysis.recursion_risk import RecursionRiskAnalyzer
from lucille.cobol.analysis.redundancy import RedundancyAnalyzer
from lucille.cobol.analysis.technical_debt import TechnicalDebtAnalyzer
from lucille.cobol.analysis.unused_variables import UnusedVariableAnalyzer
from lucille.cobol.analysis.value_tracker import DynamicCallAnalyzer
from lucille.cobol.analysis.xref import XrefAnalyzer
from tests.cobol._builders import FAIL_FAST, parse

SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CTXTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC 9(4) VALUE 0.
       01 WS-B PIC 9(4).
       LINKAGE SECTION.
       01 LK-OUT PIC 9(4).
       PROCEDURE DIVISION USING LK-OUT.
       MAIN-PARA.
           PERFORM CALC-PARA
           IF WS-A > 10
               MOVE WS-A TO LK-OUT
           END-IF
           GOBACK.
       CALC-PARA.
           ADD 1 TO WS-A
           MOVE WS-A TO WS-B.
"""


@pytest.fixture
def ast():
    result = parse(SOURCE, recovery=FAIL_FAST)
    assert result.ast is not None
    return result.ast


def _counting(cls):
    """Patch *cls*.analyze to count the bare-AST builds it does."""
    real = cls.analyze
    calls: list[object] = []

    def counted(self, target, *args, **kwargs):
        if not isinstance(target, ProgramContext):
            calls.append(target)
        return real(self, target, *args, **kwargs)

    return mock.patch.object(cls, "analyze", counted), calls


def test_facts_are_built_once_and_shared(ast):
    ctx = ProgramContext(ast)
    assert ctx.flow is ctx.flow
    assert ctx.xref is ctx.xref
    assert ctx.procedures is ctx.procedures
    assert ctx.procedures is not None
    assert [e.name for e in ctx.procedures.entries] == ["MAIN-PARA", "CALC-PARA"]


def test_analyzers_return_the_context_fact(ast):
    ctx = ProgramContext(ast)
    assert XrefAnalyzer().analyze(ctx) is ctx.xref
    assert ProgramFlowAnalyzer().analyze(ctx) is ctx.flow


def test_of_returns_the_same_context_and_seeds_flow(ast):
    ctx = ProgramContext(ast)
    assert ProgramContext.of(ctx) is ctx
    fresh = ProgramContext.of(ast)
    assert fresh is not ctx and fresh.ast is ast

    flow = ProgramFlowAnalyzer().analyze(ast)
    assert ProgramContext.of(ast, flow=flow).flow is flow
    built = ctx.flow
    assert ProgramContext.of(ctx, flow=flow).flow is built  # never replaced


def test_no_procedure_division():
    result = parse(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. EMPTY.\n",
        recovery=FAIL_FAST,
    )
    assert ProgramContext(result.ast).procedures is None


def test_unit_contexts_are_kept(ast):
    ctx = ProgramContext(ast)
    assert ctx.unit(ast) is ctx
    other = parse(SOURCE, recovery=FAIL_FAST).ast
    child = ctx.unit(other)
    assert child.ast is other and ctx.unit(other) is child


def test_bare_ast_and_context_give_the_same_reports(ast):
    ctx = ProgramContext(ast)
    for analyzer in (
        ComplexityAnalyzer,
        RecursionRiskAnalyzer,
        ProgramSignatureExtractor,
    ):
        assert analyzer().analyze(ast).to_dict() == analyzer().analyze(ctx).to_dict()
    assert (
        LintAnalyzer().analyze(ast).to_dict() == LintAnalyzer().analyze(ctx).to_dict()
    )


def test_lint_builds_flow_and_xref_once(ast):
    flow_patch, flow_calls = _counting(ProgramFlowAnalyzer)
    xref_patch, xref_calls = _counting(XrefAnalyzer)
    with flow_patch, xref_patch:
        LintAnalyzer().analyze(ast)
    assert len(flow_calls) == 1
    assert len(xref_calls) == 1


def test_technical_debt_shares_the_callers_flow(ast):
    ctx = ProgramContext(ast)
    ctx.flow  # noqa: B018 - built before the analyzer runs
    flow_patch, flow_calls = _counting(ProgramFlowAnalyzer)
    with flow_patch:
        TechnicalDebtAnalyzer().analyze(ctx)
    assert flow_calls == []


def test_dead_code_and_dynamic_calls_are_built_once(ast):
    ctx = ProgramContext(ast)
    assert ctx.dead_code is ctx.dead_code
    assert ctx.dynamic_calls is ctx.dynamic_calls
    assert ctx.dead_code.to_dict() == DeadCodeAnalyzer().analyze(ast).to_dict()


def test_lint_and_recursion_share_dead_code_and_dynamic_calls(ast):
    """``lu scan`` runs both over one context: each fact is built once."""
    ctx = ProgramContext(ast)
    with (
        mock.patch.object(
            DeadCodeAnalyzer,
            "analyze",
            autospec=True,
            side_effect=DeadCodeAnalyzer.analyze,
        ) as dead,
        mock.patch.object(
            DynamicCallAnalyzer,
            "analyze",
            autospec=True,
            side_effect=DynamicCallAnalyzer.analyze,
        ) as calls,
    ):
        LintAnalyzer().analyze(ctx)
        RecursionRiskAnalyzer().analyze(ctx)
        LintAnalyzer().analyze(ctx)
        RecursionRiskAnalyzer().analyze(ctx)
    assert dead.call_count == 1
    assert calls.call_count == 1


def test_unused_variables_is_built_once_per_provenance(ast):
    ctx = ProgramContext(ast)
    with mock.patch.object(
        UnusedVariableAnalyzer,
        "analyze",
        autospec=True,
        side_effect=UnusedVariableAnalyzer.analyze,
    ) as unused:
        default = ctx.unused_variables()
        assert ctx.unused_variables() is default
        # an empty provenance set grades exactly like none
        assert ctx.unused_variables(copybook_item_names=set()) is default
        # a provenance set is a different view of the same unit
        provenanced = ctx.unused_variables(copybook_item_names={"WS-A"})
        assert provenanced is not default
        assert ctx.unused_variables(copybook_item_names={"WS-A"}) is provenanced
        # excluding copybook variables makes None and an empty set differ
        # (the caveat), so they are separate builds
        assert (
            ctx.unused_variables(include_copybook_variables=False)
            is not ctx.unused_variables(
                include_copybook_variables=False, copybook_item_names=set()
            )
        )
    assert unused.call_count == 4


def test_redundancy_and_business_rules_share_context_facts(ast):
    """Dead code and unused variables are built once for both readers."""
    ctx = ProgramContext(ast)
    with (
        mock.patch.object(
            DeadCodeAnalyzer,
            "analyze",
            autospec=True,
            side_effect=DeadCodeAnalyzer.analyze,
        ) as dead,
        mock.patch.object(
            UnusedVariableAnalyzer,
            "analyze",
            autospec=True,
            side_effect=UnusedVariableAnalyzer.analyze,
        ) as unused,
    ):
        redundancy = RedundancyAnalyzer().analyze(ctx)
        rules = BusinessRuleExtractor().analyze(ctx)
        RedundancyAnalyzer().analyze(ctx)
        BusinessRuleExtractor().analyze(ctx)
    assert dead.call_count == 1
    assert unused.call_count == 1
    # a bare AST gives the same reports, through a context of its own
    assert RedundancyAnalyzer().analyze(ast).to_dict() == redundancy.to_dict()
    assert BusinessRuleExtractor().analyze(ast).to_dict() == rules.to_dict()


def test_field_flow_reuses_the_context_tracker(ast):
    ctx = ProgramContext(ast)
    with mock.patch.object(
        DynamicCallAnalyzer,
        "analyze",
        autospec=True,
        side_effect=DynamicCallAnalyzer.analyze,
    ) as calls:
        first = FieldFlowAnalyzer().analyze(ctx)
        FieldFlowAnalyzer().analyze(ctx)
        _ = ctx.dynamic_calls
    assert calls.call_count == 1
    assert FieldFlowAnalyzer().analyze(ast).to_dict() == first.to_dict()
