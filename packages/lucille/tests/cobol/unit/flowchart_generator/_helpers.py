"""Report builders shared by the flowchart generator tests."""

from __future__ import annotations

from lucille.cobol.analysis.program_flow import (
    BranchArm,
    BranchNode,
    FlowEdge,
    FlowEdgeType,
    FlowNode,
    ProgramFlowReport,
)
from lucille.cobol.models.ast_base import SourceLocation

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _loc(line: int = 1, col: int = 8) -> SourceLocation:
    return SourceLocation(line=line, column=col)


def _para(
    name: str,
    *,
    entry: bool = False,
    exit_: bool = False,
    stmt_count: int = 0,
    unreachable: bool = False,
) -> FlowNode:
    return FlowNode(
        name=name,
        procedure_type="PARAGRAPH",
        location=_loc(),
        is_entry_point=entry,
        is_exit_point=exit_,
        statement_count=stmt_count,
    )


def _simple_report() -> ProgramFlowReport:
    """Two paragraphs connected by PERFORM, one is entry and the other is exit."""
    nodes = [
        _para("MAIN-LOGIC", entry=True, stmt_count=3),
        _para("PROCESS-RECORD", exit_=True, stmt_count=5),
    ]
    edges = [
        FlowEdge(
            source="MAIN-LOGIC",
            target="PROCESS-RECORD",
            edge_type=FlowEdgeType.PERFORM,
            location=_loc(),
        )
    ]
    return ProgramFlowReport(
        program_name="TEST-PROG",
        nodes=nodes,
        edges=edges,
        entry_points=["MAIN-LOGIC"],
        exit_points=["PROCESS-RECORD"],
    )


def _goto_report() -> ProgramFlowReport:
    """Three paragraphs with a GO TO edge."""
    nodes = [
        _para("SECTION-A", entry=True, stmt_count=2),
        _para("SECTION-B", stmt_count=1),
        _para("END-PARA", exit_=True, stmt_count=1),
    ]
    edges = [
        FlowEdge(
            source="SECTION-A",
            target="SECTION-B",
            edge_type=FlowEdgeType.GOTO,
            location=_loc(),
        ),
        FlowEdge(
            source="SECTION-B",
            target="END-PARA",
            edge_type=FlowEdgeType.FALL_THROUGH,
            location=_loc(),
        ),
    ]
    return ProgramFlowReport(
        program_name="GOTO-PROG",
        nodes=nodes,
        edges=edges,
        entry_points=["SECTION-A"],
        exit_points=["END-PARA"],
    )


def _call_report() -> ProgramFlowReport:
    """A paragraph that CALLs an external program."""
    nodes = [_para("CALL-PARA", entry=True, exit_=True, stmt_count=2)]
    edges = [
        FlowEdge(
            source="CALL-PARA",
            target="EXTPGM",
            edge_type=FlowEdgeType.CALL,
            location=_loc(),
        )
    ]
    return ProgramFlowReport(
        program_name="CALL-PROG",
        nodes=nodes,
        edges=edges,
        entry_points=["CALL-PARA"],
        exit_points=["CALL-PARA"],
        # Real EdgeCollector.process_call shape: the called program is under
        # "program" (original case), not "target".
        external_calls=[
            {
                "program": "EXTPGM",
                "is_dynamic": False,
                "called_from": "CALL-PARA",
                "location": _loc().to_dict(),
            }
        ],
    )


def _loop_report() -> ProgramFlowReport:
    """A PERFORM UNTIL that forms a loop."""
    nodes = [
        _para("MAIN", entry=True, stmt_count=1),
        _para("LOOP-BODY", stmt_count=3),
    ]
    edges = [
        FlowEdge(
            source="MAIN",
            target="LOOP-BODY",
            edge_type=FlowEdgeType.PERFORM,
            location=_loc(),
            is_loop=True,
            perform_type="UNTIL",
            condition="WS-EOF-SW = 'Y'",
        )
    ]
    return ProgramFlowReport(
        program_name="LOOP-PROG",
        nodes=nodes,
        edges=edges,
        entry_points=["MAIN"],
        exit_points=["MAIN"],
    )


def _unreachable_report() -> ProgramFlowReport:
    """One reachable paragraph and one unreachable paragraph."""
    nodes = [
        _para("MAIN", entry=True, stmt_count=1),
        _para("DEAD-CODE", stmt_count=2),
    ]
    edges: list[FlowEdge] = []
    return ProgramFlowReport(
        program_name="DEAD-PROG",
        nodes=nodes,
        edges=edges,
        entry_points=["MAIN"],
        exit_points=["MAIN"],
        unreachable_nodes=["DEAD-CODE"],
    )


def _if_branch_report() -> ProgramFlowReport:
    """Report with a single IF BranchNode (THEN + ELSE arms)."""
    then_arm = BranchArm(
        arm_id="MAIN-LOGIC__IF_1__THEN",
        arm_type="THEN",
        label="THEN",
        statement_count=2,
    )
    else_arm = BranchArm(
        arm_id="MAIN-LOGIC__IF_1__ELSE",
        arm_type="ELSE",
        label="ELSE",
        statement_count=1,
    )
    bn = BranchNode(
        node_id="MAIN-LOGIC__IF_1",
        branch_type="IF",
        parent_proc="MAIN-LOGIC",
        location=_loc(),
        condition_text="COMPARISON",
        arms=[then_arm, else_arm],
    )
    nodes = [_para("MAIN-LOGIC", entry=True, exit_=True, stmt_count=3)]
    edges = [
        FlowEdge(
            source="MAIN-LOGIC",
            target="MAIN-LOGIC__IF_1",
            edge_type=FlowEdgeType.IF_BRANCH,
            location=_loc(),
        ),
        FlowEdge(
            source="MAIN-LOGIC__IF_1",
            target="MAIN-LOGIC__IF_1__THEN",
            edge_type=FlowEdgeType.IF_THEN,
            location=_loc(),
        ),
        FlowEdge(
            source="MAIN-LOGIC__IF_1",
            target="MAIN-LOGIC__IF_1__ELSE",
            edge_type=FlowEdgeType.IF_ELSE,
            location=_loc(),
        ),
    ]
    return ProgramFlowReport(
        program_name="IF-PROG",
        nodes=nodes,
        edges=edges,
        entry_points=["MAIN-LOGIC"],
        exit_points=["MAIN-LOGIC"],
        branch_nodes=[bn],
    )


def _eval_branch_report() -> ProgramFlowReport:
    """Report with a single EVALUATE BranchNode (WHEN + WHEN OTHER arms)."""
    when1_arm = BranchArm(
        arm_id="MAIN-LOGIC__EVAL_1__WHEN_1",
        arm_type="WHEN",
        label="WHEN 1",
        statement_count=1,
    )
    when_other_arm = BranchArm(
        arm_id="MAIN-LOGIC__EVAL_1__WHEN_OTHER",
        arm_type="WHEN_OTHER",
        label="WHEN OTHER",
        statement_count=1,
    )
    bn = BranchNode(
        node_id="MAIN-LOGIC__EVAL_1",
        branch_type="EVALUATE",
        parent_proc="MAIN-LOGIC",
        location=_loc(),
        condition_text="WS-VAR",
        arms=[when1_arm, when_other_arm],
    )
    nodes = [_para("MAIN-LOGIC", entry=True, exit_=True, stmt_count=2)]
    edges = [
        FlowEdge(
            source="MAIN-LOGIC",
            target="MAIN-LOGIC__EVAL_1",
            edge_type=FlowEdgeType.EVALUATE_BRANCH,
            location=_loc(),
        ),
        FlowEdge(
            source="MAIN-LOGIC__EVAL_1",
            target="MAIN-LOGIC__EVAL_1__WHEN_1",
            edge_type=FlowEdgeType.EVALUATE_WHEN,
            location=_loc(),
            condition="WHEN 1",
        ),
        FlowEdge(
            source="MAIN-LOGIC__EVAL_1",
            target="MAIN-LOGIC__EVAL_1__WHEN_OTHER",
            edge_type=FlowEdgeType.EVALUATE_WHEN_OTHER,
            location=_loc(),
        ),
    ]
    return ProgramFlowReport(
        program_name="EVAL-PROG",
        nodes=nodes,
        edges=edges,
        entry_points=["MAIN-LOGIC"],
        exit_points=["MAIN-LOGIC"],
        branch_nodes=[bn],
    )
