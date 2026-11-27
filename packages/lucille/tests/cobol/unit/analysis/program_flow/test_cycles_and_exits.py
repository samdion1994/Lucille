"""Program flow analysis: cycles, scale, terminating branches and abends."""

import time

import pytest

from lucille.cobol import (
    ComplexityAnalyzer,
    DeadCodeAnalyzer,
    RecursionRiskAnalyzer,
)
from lucille.cobol.analysis.program_flow import (
    FlowEdge,
    FlowEdgeType,
    FlowNode,
    ProgramFlowAnalyzer,
)
from lucille.cobol.analysis.program_flow.cycles import classify_cycles, detect_cycles
from lucille.cobol.analysis.program_flow.statement_text import summarize_statement
from lucille.cobol.generators.flowchart import MermaidFlowchartGenerator
from lucille.cobol.models.ast_base import SourceLocation
from tests.cobol._builders import FAIL_FAST, parse, program

FALL_THROUGH_P2 = "       P2.\n           DISPLAY 'P2'.\n"


GOTO_P2 = (
    "       P2.\n           IF WS-A = 1\n               GO TO P3\n           END-IF.\n"
)


def _program_3(p2_first: bool, p2: str) -> str:
    performs = ["           PERFORM P2.\n", "           PERFORM P3.\n"]
    if not p2_first:
        performs.reverse()
    return program(
        program_id="T",
        working_storage="       01 WS-A PIC 9 VALUE 0.\n",
        procedure="       MAIN-PARA.\n"
        "           DISPLAY 'START'.\n"
        "       P1.\n" + "".join(performs) + p2 + "       P3.\n"
        "           PERFORM P1.\n"
        "           STOP RUN.\n",
    )


CASES = [
    pytest.param(True, FALL_THROUGH_P2, id="perform-p2-first"),
    pytest.param(False, FALL_THROUGH_P2, id="perform-p3-first"),
    pytest.param(True, GOTO_P2, id="goto-perform-p2-first"),
    pytest.param(False, GOTO_P2, id="goto-perform-p3-first"),
]


_LOC = SourceLocation(line=1, column=1)


def _graph(
    pairs: list[tuple[str, str, FlowEdgeType]],
) -> tuple[dict[str, FlowNode], list[FlowEdge]]:
    names = sorted({n for a, b, _ in pairs for n in (a, b)})
    nodes = {n: FlowNode(n, "PARAGRAPH", _LOC) for n in names}
    return nodes, [FlowEdge(a, b, t, _LOC) for a, b, t in pairs]


@pytest.mark.parametrize(("p2_first", "p2"), CASES)
def test_perform_recursion_is_a_cycle_in_either_order_issue_203(
    p2_first: bool, p2: str
) -> None:
    ast = parse(_program_3(p2_first, p2), recovery=FAIL_FAST).ast
    report = ProgramFlowAnalyzer().analyze(ast)
    recursions = [
        sorted(c["nodes"])
        for c in report.cycle_details
        if c["kind"] == "PERFORM_RECURSION"
    ]
    assert ["P1", "P3"] in recursions
    assert report.to_dict()["summary"]["recursion_cycle_count"] >= 1


def test_goto_loop_behind_a_mixed_loop_is_reported_as_goto_issue_203() -> None:
    # The merged DFS walks A -PERFORM-> B -GO TO-> C -GO TO-> A (MIXED) and
    # then finds C already finished from A, so the GO TO loop A -> C -> A
    # was never a back edge.
    p, g = FlowEdgeType.PERFORM, FlowEdgeType.GOTO
    nodes, edges = _graph([("A", "B", p), ("A", "C", g), ("B", "C", g), ("C", "A", g)])
    cycles = detect_cycles(nodes, edges, ["A", "B", "C"])
    kinds = {tuple(d["nodes"]): d["kind"] for d in classify_cycles(cycles, edges)}
    assert kinds == {("A", "B", "C"): "MIXED", ("A", "C"): "GOTO_LOOP"}


def test_merged_cycles_come_first_and_are_not_duplicated_issue_203() -> None:
    # An all-PERFORM loop the merged DFS already found is not reported again
    # by the PERFORM-only pass.
    p = FlowEdgeType.PERFORM
    nodes, edges = _graph([("A", "B", p), ("B", "A", p)])
    assert detect_cycles(nodes, edges, ["A", "B"]) == [["A", "B"]]


_SECTIONS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ANA3.
       PROCEDURE DIVISION.
       MAIN-SEC SECTION.
       MAIN-PARA.
{body}
           STOP RUN.
       S1 SECTION.
       X1.
           DISPLAY 'S1 X1 NEVER RUNS'.
       S1-EXIT.
           EXIT.
       S2 SECTION.
       X1.
           DISPLAY 'S2 X1'.
"""


def _ast_2(source: str):  # type: ignore[no-untyped-def]
    result = parse(source, recovery=FAIL_FAST, filename="issue258.cbl")
    assert result.ast is not None
    return result.ast


def _sections(body: str):  # type: ignore[no-untyped-def]
    return _ast_2(_SECTIONS.format(body=body))


class TestProgramFlowIssue258:
    def test_issue_repro_has_both_paragraphs_and_the_right_perform_target(self):
        report = ProgramFlowAnalyzer().analyze(_sections("           PERFORM X1 OF S2"))
        nodes = [(n.name, n.qualified_name, n.location.line) for n in report.nodes]
        assert nodes == [
            ("MAIN-SEC", None, 4),
            ("MAIN-PARA", None, 5),
            ("S1", None, 8),
            ("X1", "X1 OF S1", 9),
            ("S1-EXIT", None, 11),
            ("S2", None, 13),
            ("X1", "X1 OF S2", 14),
        ]
        performs = [
            (e.source, e.target) for e in report.edges if e.edge_type.value == "PERFORM"
        ]
        assert performs == [("MAIN-PARA", "X1 OF S2")]
        assert "X1 OF S1" in report.unreachable_nodes
        assert "X1 OF S2" not in report.unreachable_nodes
        # Each paragraph is scanned into its own node.
        assert [n.statement_count for n in report.nodes if n.name == "X1"] == [1, 1]

    def test_to_dict_adds_qualified_name_only_where_the_name_is_shared(self):
        data = (
            ProgramFlowAnalyzer()
            .analyze(_sections("           PERFORM X1 OF S2"))
            .to_dict()
        )
        by_line = {n["location"]["line"]: n for n in data["nodes"]}
        assert by_line[14]["name"] == "X1"
        assert by_line[14]["qualified_name"] == "X1 OF S2"
        assert "qualified_name" not in by_line[5]

    def test_ambiguous_perform_targets_every_candidate(self):
        report = ProgramFlowAnalyzer().analyze(_sections("           PERFORM X1"))
        performs = sorted(
            e.target for e in report.edges if e.edge_type.value == "PERFORM"
        )
        assert performs == ["X1 OF S1", "X1 OF S2"]

    def test_complexity_measures_each_paragraph_on_its_own(self):
        report = ComplexityAnalyzer().analyze(_sections("           PERFORM X1 OF S2"))
        x1 = {p.qualified_name: p for p in report.procedures if p.name == "X1"}
        assert set(x1) == {"X1 OF S1", "X1 OF S2"}
        assert x1["X1 OF S2"].fan_in == 1
        assert x1["X1 OF S1"].fan_in == 0

    def test_flowchart_draws_both_paragraphs(self):
        report = ProgramFlowAnalyzer().analyze(_sections("           PERFORM X1 OF S2"))
        chart = MermaidFlowchartGenerator().generate(report)
        assert "X1_OF_S1" in chart and "X1_OF_S2" in chart


def _restart_program(paragraphs: int) -> str:
    lines = [
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. R1.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 WS-A PIC 9(5).",
        "01 WS-ERR PIC X.",
        "PROCEDURE DIVISION.",
        "0000-START.",
        "    MOVE 0 TO WS-A.",
    ]
    for i in range(1, paragraphs):
        lines += [
            f"P{i:04d}.",
            "    ADD 1 TO WS-A",
            "    IF WS-ERR = 'Y' GO TO 0000-START END-IF.",
        ]
    lines += ["9999-END.", "    STOP RUN."]
    return "".join(f"       {line}\n" for line in lines)


def test_restart_idiom_at_800_paragraphs_is_fast_issue_373():
    # 17 s before the fix, ~0.4 s after; the ceiling only catches a return
    # to super-linear per-cycle work, not ordinary machine noise.
    ast = parse(_restart_program(800), recovery=FAIL_FAST).ast
    flow = ProgramFlowAnalyzer().analyze(ast)
    started = time.perf_counter()
    report = RecursionRiskAnalyzer().analyze(ast, flow_report=flow)
    assert time.perf_counter() - started < 8.0
    assert len(report.risks) == 799


# An exhaustive IF / EVALUATE whose every arm terminates ends its paragraph (#586).
#
# Both ``DeadCodeAnalyzer`` and ``ProgramFlowAnalyzer`` counted only a
# top-level statement as a terminator, so a paragraph ending in
# ``IF c GO TO A ELSE GO TO B END-IF`` (or an EVALUATE ... WHEN OTHER whose
# every arm stops) was treated as falling through, and the paragraph after it
# was reported live. A branch that is not exhaustive (no ELSE, no WHEN OTHER)
# or has one arm that does not terminate still falls through.


def _program_4(*body: str) -> str:
    head = (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. PF3.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 WS-X PIC 9 VALUE 0.",
        "PROCEDURE DIVISION.",
        "MAIN-PARA.",
    )
    tail = (
        "ORPHAN-PARA.",
        "    DISPLAY 'NEVER RUNS'.",
        "PARA-A.",
        "    DISPLAY 'A'",
        "    STOP RUN.",
        "PARA-B.",
        "    DISPLAY 'B'",
        "    STOP RUN.",
    )
    return "".join(f"       {line}\n" for line in (*head, *body, *tail))


TERMINATING = {
    "go-to-dispatch": (
        "    IF WS-X = 1",
        "       GO TO PARA-A",
        "    ELSE",
        "       GO TO PARA-B",
        "    END-IF.",
    ),
    "goback-both-arms": (
        "    IF WS-X = 1",
        "       DISPLAY 'ONE'",
        "       GOBACK",
        "    ELSE",
        "       GOBACK",
        "    END-IF.",
    ),
    "evaluate-when-other": (
        "    EVALUATE WS-X",
        "       WHEN 1 STOP RUN",
        "       WHEN OTHER GOBACK",
        "    END-EVALUATE.",
    ),
    "stacked-when": (
        "    EVALUATE WS-X",
        "       WHEN 1",
        "       WHEN 2 GO TO PARA-A",
        "       WHEN OTHER GO TO PARA-B",
        "    END-EVALUATE.",
    ),
    "nested": (
        "    IF WS-X = 1",
        "       IF WS-X = 2 GOBACK ELSE STOP RUN END-IF",
        "    ELSE",
        "       EXIT PROGRAM",
        "    END-IF.",
    ),
}


FALLING_THROUGH = {
    "if-without-else": (
        "    IF WS-X = 1",
        "       GO TO PARA-A",
        "    END-IF.",
    ),
    "one-arm-continues": (
        "    IF WS-X = 1",
        "       GO TO PARA-A",
        "    ELSE",
        "       DISPLAY 'B'",
        "    END-IF.",
    ),
    "evaluate-without-other": (
        "    EVALUATE WS-X",
        "       WHEN 1 GO TO PARA-A",
        "       WHEN 2 GO TO PARA-B",
        "    END-EVALUATE.",
    ),
    "evaluate-other-continues": (
        "    EVALUATE WS-X",
        "       WHEN 1 GO TO PARA-A",
        "       WHEN OTHER CONTINUE",
        "    END-EVALUATE.",
    ),
}


def _ast_3(body: tuple[str, ...]):
    result = parse(_program_4(*body), recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast


def _fall_through(ast) -> set[tuple[str, str]]:
    report = ProgramFlowAnalyzer().analyze(ast)
    return {
        (e.source, e.target) for e in report.edges if e.edge_type.name == "FALL_THROUGH"
    }


def _dead(ast) -> set[str]:
    return {item.name for item in DeadCodeAnalyzer().analyze(ast).dead_items}


@pytest.mark.parametrize("body", TERMINATING.values(), ids=TERMINATING.keys())
def test_exhaustive_terminating_branch_ends_the_paragraph_issue_586(body):
    ast = _ast_3(body)
    assert "ORPHAN-PARA" in _dead(ast)
    assert ("MAIN-PARA", "ORPHAN-PARA") not in _fall_through(ast)
    assert "ORPHAN-PARA" in ProgramFlowAnalyzer().analyze(ast).unreachable_nodes


@pytest.mark.parametrize("body", FALLING_THROUGH.values(), ids=FALLING_THROUGH.keys())
def test_non_exhaustive_branch_still_falls_through_issue_586(body):
    ast = _ast_3(body)
    assert "ORPHAN-PARA" not in _dead(ast)
    assert ("MAIN-PARA", "ORPHAN-PARA") in _fall_through(ast)
    assert "ORPHAN-PARA" not in ProgramFlowAnalyzer().analyze(ast).unreachable_nodes


def _source(exit_stmt: str) -> str:
    return f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 X PIC 9(4) VALUE 0.
       01 PGM PIC X(8) VALUE 'CEE3ABD'.
       PROCEDURE DIVISION.
       P1.
           ADD 1 TO X
           IF X > 5 {exit_stmt} END-IF
           GO TO P1.
"""


def test_abend_call_is_an_exit_point_issue_817() -> None:
    result = parse(_source("CALL 'CEE3ABD'"), recovery=FAIL_FAST, filename="lp.cbl")
    assert result.ast is not None
    flow = ProgramFlowAnalyzer().analyze(result.ast)
    node = next(n for n in flow.nodes if n.name == "P1")
    assert node.has_abend_call
    assert node.exit_statement_kind == "CALL 'CEE3ABD'"


_TEMPLATE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BR3.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  A PIC 9(5).
       01  B PIC 9(5).
       01  C PIC 9(5).
       01  R PIC 9(5).
       PROCEDURE DIVISION.
       MAIN.
{body}           STOP RUN.
"""


def _ast_4(body: str):  # type: ignore[no-untyped-def]
    result = parse(_TEMPLATE.format(body=body), recovery=FAIL_FAST, filename="br3.cbl")
    assert result.ast is not None and not result.errors
    return result.ast


def test_statement_text_shows_into_and_by_issue_495() -> None:
    body = (
        "           DIVIDE A INTO B GIVING C\n"
        "           DIVIDE A BY B GIVING C REMAINDER R\n"
        "           MULTIPLY A BY B GIVING C ROUNDED\n"
    )
    stmts = _ast_4(body).get_all_statements()
    assert [summarize_statement(s) for s in stmts[:3]] == [
        "DIVIDE A INTO B GIVING C",
        "DIVIDE A BY B GIVING C REMAINDER R",
        "MULTIPLY A BY B GIVING C ROUNDED",
    ]
