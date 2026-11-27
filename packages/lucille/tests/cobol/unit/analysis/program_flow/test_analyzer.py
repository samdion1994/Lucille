"""Program flow analysis: edges, entry and exit points, fall-through, report and public API."""

from lucille.cobol.analysis.program_flow import (
    FlowEdge,
    FlowEdgeType,
    FlowNode,
    ProgramFlowAnalyzer,
    ProgramFlowReport,
)
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.program import CobolDivision, CobolProgram
from lucille.cobol.models.statements.base import CobolExpression
from lucille.cobol.models.statements.call import EntryStatement
from lucille.cobol.models.statements.control import PerformStatement
from lucille.cobol.models.statements.misc import (
    AlterStatement,
    MergeStatement,
    SortStatement,
)
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.program_flow._helpers import (
    LOC,
    _call,
    _continue,
    _evaluate,
    _exit_program,
    _goback,
    _goto,
    _goto_depending,
    _if_stmt,
    _make_program,
    _perform,
    _stop_run,
)


def _perform_until(target: str) -> PerformStatement:
    stmt = PerformStatement(LOC)
    stmt.set_target_paragraph(target)
    expr = CobolExpression("COMPARISON", LOC)
    stmt.set_until_clause(expr)
    return stmt


def _perform_times(target: str, times: int) -> PerformStatement:
    stmt = PerformStatement(LOC)
    stmt.set_target_paragraph(target)
    stmt.set_times_clause(times)
    return stmt


def _entry(name: str) -> EntryStatement:
    stmt = EntryStatement(LOC)
    stmt.set_entry_name(name)
    return stmt


def _sort_with_procedures(
    input_proc: str | None = None,
    output_proc: str | None = None,
) -> SortStatement:
    stmt = SortStatement(LOC)
    stmt.set_file_name("SORT-FILE")
    if input_proc:
        stmt.set_input_procedure(input_proc)
    if output_proc:
        stmt.set_output_procedure(output_proc)
    return stmt


def _merge_with_procedure(output_proc: str) -> MergeStatement:
    stmt = MergeStatement(LOC)
    stmt.set_file_name("MERGE-FILE")
    stmt.set_output_procedure(output_proc)
    return stmt


def _alter(from_para: str, to_para: str) -> AlterStatement:
    stmt = AlterStatement(LOC)
    stmt.add_alteration(from_para, to_para)
    return stmt


# ---------------------------------------------------------------------------
# Tests: ProgramFlowAnalyzer - basic structure
# ---------------------------------------------------------------------------


class TestProgramFlowAnalyzerBasic:
    """Basic tests for node and edge collection."""

    def test_no_procedure_division(self) -> None:
        """Program without PROCEDURE DIVISION returns empty report."""
        loc = SourceLocation(1, 1)
        prog = CobolProgram("EMPTY", loc)
        prog.add_division(CobolDivision("IDENTIFICATION", loc))

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        assert report.node_count == 0
        assert report.edge_count == 0
        assert report.program_name == "EMPTY"

    def test_empty_procedure_division(self) -> None:
        """Empty PROCEDURE DIVISION returns empty report."""
        loc = SourceLocation(1, 1)
        prog = CobolProgram("EMPTY", loc)
        proc_div = CobolDivision("PROCEDURE", loc)
        prog.add_division(proc_div)

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        assert report.node_count == 0

    def test_single_paragraph(self) -> None:
        """Single paragraph becomes one node, marked as entry point."""
        prog = _make_program([("MAIN-LOGIC", [_continue()])])

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        assert report.node_count == 1
        assert report.nodes[0].name == "MAIN-LOGIC"
        assert report.nodes[0].is_entry_point
        assert report.entry_points == ["MAIN-LOGIC"]

    def test_multiple_paragraphs_collected(self) -> None:
        """All paragraphs are collected as nodes."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_continue()]),
                ("PROCESS", [_continue()]),
                ("CLEANUP", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        assert report.node_count == 3
        names = [n.name for n in report.nodes]
        assert names == ["MAIN-LOGIC", "PROCESS", "CLEANUP"]

    def test_sections_and_paragraphs(self) -> None:
        """Sections and their paragraphs are collected."""
        prog = _make_program(
            paragraphs=[],
            sections=[
                ("MAIN-SECTION", [("MAIN-PARA", [_continue()])]),
                ("UTIL-SECTION", [("UTIL-PARA", [_continue()])]),
            ],
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        names = [n.name for n in report.nodes]
        assert "MAIN-SECTION" in names
        assert "MAIN-PARA" in names
        assert "UTIL-SECTION" in names
        assert "UTIL-PARA" in names

    def test_statement_count(self) -> None:
        """Statement count is tracked per node."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_continue(), _continue(), _continue()]),
                ("OTHER", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        main_node = report.nodes[0]
        assert main_node.statement_count == 3
        other_node = report.nodes[1]
        assert other_node.statement_count == 1


# ---------------------------------------------------------------------------
# Tests: PERFORM edges
# ---------------------------------------------------------------------------


class TestProgramFlowPerform:
    """Tests for PERFORM statement edge generation."""

    def test_simple_perform(self) -> None:
        """PERFORM creates a PERFORM edge."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_perform("PROCESS")]),
                ("PROCESS", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        perform_edges = [e for e in report.edges if e.edge_type == FlowEdgeType.PERFORM]
        assert len(perform_edges) == 1
        assert perform_edges[0].source == "MAIN-LOGIC"
        assert perform_edges[0].target == "PROCESS"
        assert not perform_edges[0].is_loop

    def test_perform_thru(self) -> None:
        """PERFORM THRU creates both PERFORM and PERFORM_THRU edges."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_perform("STEP-A", thru="STEP-C")]),
                ("STEP-A", [_continue()]),
                ("STEP-B", [_continue()]),
                ("STEP-C", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        types = {e.edge_type for e in report.edges if e.source == "MAIN-LOGIC"}
        assert FlowEdgeType.PERFORM in types
        assert FlowEdgeType.PERFORM_THRU in types

    def test_perform_until_is_loop(self) -> None:
        """PERFORM UNTIL creates a loop edge."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_perform_until("READ-LOOP")]),
                ("READ-LOOP", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        perform_edges = [e for e in report.edges if e.edge_type == FlowEdgeType.PERFORM]
        assert len(perform_edges) == 1
        assert perform_edges[0].is_loop
        assert perform_edges[0].perform_type == "UNTIL"

    def test_perform_times_is_loop(self) -> None:
        """PERFORM TIMES creates a loop edge."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_perform_times("WORK", 5)]),
                ("WORK", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        perform_edges = [e for e in report.edges if e.edge_type == FlowEdgeType.PERFORM]
        assert len(perform_edges) == 1
        assert perform_edges[0].is_loop
        assert perform_edges[0].perform_type == "TIMES"

    def test_perform_count_metric(self) -> None:
        """PERFORM statements are counted in node metrics."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_perform("A"), _perform("B")]),
                ("A", [_continue()]),
                ("B", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        assert report.nodes[0].perform_count == 2


# ---------------------------------------------------------------------------
# Tests: GO TO edges
# ---------------------------------------------------------------------------


class TestProgramFlowGoTo:
    """Tests for GO TO statement edge generation."""

    def test_simple_goto(self) -> None:
        """GO TO creates a GOTO edge."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_goto("ERROR-HANDLER")]),
                ("ERROR-HANDLER", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        goto_edges = [e for e in report.edges if e.edge_type == FlowEdgeType.GOTO]
        assert len(goto_edges) == 1
        assert goto_edges[0].source == "MAIN-LOGIC"
        assert goto_edges[0].target == "ERROR-HANDLER"

    def test_goto_depending(self) -> None:
        """GO TO DEPENDING creates GOTO_DEPENDING edges for each target."""
        prog = _make_program(
            [
                (
                    "MAIN-LOGIC",
                    [_goto_depending(["STEP-1", "STEP-2", "STEP-3"], "WS-IDX")],
                ),
                ("STEP-1", [_continue()]),
                ("STEP-2", [_continue()]),
                ("STEP-3", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        dep_edges = [
            e for e in report.edges if e.edge_type == FlowEdgeType.GOTO_DEPENDING
        ]
        targets = {e.target for e in dep_edges}
        assert targets == {"STEP-1", "STEP-2", "STEP-3"}
        assert all("DEPENDING ON WS-IDX" in (e.condition or "") for e in dep_edges)

    def test_goto_count_metric(self) -> None:
        """GO TO statements are counted in node metrics."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_goto("NEXT")]),
                ("NEXT", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        assert report.nodes[0].goto_count == 1


# ---------------------------------------------------------------------------
# Tests: CALL edges and external calls
# ---------------------------------------------------------------------------


class TestProgramFlowCall:
    """Tests for CALL statement edge generation and external call tracking."""

    def test_static_call(self) -> None:
        """Static CALL creates a CALL edge and records external call."""
        prog = _make_program([("MAIN-LOGIC", [_call("'SUBPROG'")])])

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        call_edges = [e for e in report.edges if e.edge_type == FlowEdgeType.CALL]
        assert len(call_edges) == 1
        assert call_edges[0].target == "SUBPROG"

        assert len(report.external_calls) == 1
        assert report.external_calls[0]["program"] == "SUBPROG"
        assert not report.external_calls[0]["is_dynamic"]

    def test_dynamic_call(self) -> None:
        """Dynamic CALL creates a CALL_DYNAMIC edge."""
        prog = _make_program([("MAIN-LOGIC", [_call("WS-PROG-NAME", is_dynamic=True)])])

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        dynamic_edges = [
            e for e in report.edges if e.edge_type == FlowEdgeType.CALL_DYNAMIC
        ]
        assert len(dynamic_edges) == 1
        assert report.external_calls[0]["is_dynamic"]

    def test_call_count_metric(self) -> None:
        """CALL statements are counted in node metrics."""
        prog = _make_program([("MAIN-LOGIC", [_call("'A'"), _call("'B'")])])

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        assert report.nodes[0].call_count == 2


# ---------------------------------------------------------------------------
# Tests: Exit points
# ---------------------------------------------------------------------------


class TestProgramFlowExitPoints:
    """Tests for exit point detection."""

    def test_stop_run_marks_exit(self) -> None:
        """STOP RUN marks the paragraph as an exit point."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_stop_run()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        assert report.nodes[0].has_stop_run
        assert report.nodes[0].is_exit_point
        assert "MAIN-LOGIC" in report.exit_points

    def test_goback_marks_exit(self) -> None:
        """GOBACK marks the paragraph as an exit point."""
        prog = _make_program([("MAIN-LOGIC", [_goback()])])

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        assert report.nodes[0].has_goback
        assert report.nodes[0].is_exit_point

    def test_exit_program_marks_exit(self) -> None:
        """EXIT PROGRAM marks the paragraph as an exit point."""
        prog = _make_program([("MAIN-LOGIC", [_exit_program()])])

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        assert report.nodes[0].has_exit_program
        assert report.nodes[0].is_exit_point

    def test_multiple_exit_points(self) -> None:
        """Multiple paragraphs with terminators are all reported."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_perform("WORK"), _stop_run()]),
                ("WORK", [_continue()]),
                ("ERROR-EXIT", [_goback()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        assert set(report.exit_points) == {"MAIN-LOGIC", "ERROR-EXIT"}


# ---------------------------------------------------------------------------
# Tests: Entry points (ENTRY statement)
# ---------------------------------------------------------------------------


class TestProgramFlowEntryPoints:
    """Tests for entry point detection including ENTRY statements."""

    def test_first_paragraph_is_entry(self) -> None:
        """The first procedure is always the primary entry point."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_continue()]),
                ("OTHER", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        assert report.entry_points[0] == "MAIN-LOGIC"

    def test_entry_statement_adds_entry_point(self) -> None:
        """ENTRY statements register their *containing paragraph* -- not the
        ENTRY literal name -- as an additional entry point, since the
        literal is never a node key in the paragraph graph."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_stop_run()]),
                ("ALT-ENTRY-PARA", [_entry("'ALTENTRY'"), _continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        assert "ALT-ENTRY-PARA" in report.entry_points
        assert "ALTENTRY" not in report.entry_points
        assert "ALT-ENTRY-PARA" not in report.unreachable_nodes

    def test_entry_paragraph_not_reported_unreachable_real_source(self) -> None:
        """Regression test for the audit finding: a paragraph holding an
        ENTRY statement is a legitimate alternate external entry point
        (callable via CALL 'ALTENTRY') and must not show up as unreachable,
        even though nothing internally PERFORMs or GOes to it."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ALTENTRYPROG.
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY "IN MAIN".
           STOP RUN.
       ALT-ENTRY-PARA.
           ENTRY 'ALTENTRY'.
           DISPLAY "IN ALT ENTRY".
           GOBACK.
"""
        result = parse(source, recovery=FAIL_FAST, filename="altentry.cbl")
        assert result.errors == []

        report = ProgramFlowAnalyzer().analyze(result.ast)

        assert "ALT-ENTRY-PARA" in report.entry_points
        assert "ALT-ENTRY-PARA" not in report.unreachable_nodes


# ---------------------------------------------------------------------------
# Tests: Branching metrics (IF, EVALUATE)
# ---------------------------------------------------------------------------


class TestProgramFlowBranching:
    """Tests for branching statement metrics."""

    def test_if_count(self) -> None:
        """IF statements are counted in node metrics."""
        prog = _make_program(
            [("MAIN-LOGIC", [_if_stmt([_continue()]), _if_stmt([_continue()])])]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        assert report.nodes[0].if_count == 2

    def test_evaluate_count(self) -> None:
        """EVALUATE statements are counted in node metrics."""
        prog = _make_program([("MAIN-LOGIC", [_evaluate(when_count=3)])])

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        assert report.nodes[0].evaluate_count == 1

    def test_nested_perform_in_if(self) -> None:
        """PERFORM inside IF branches still generates edges."""
        prog = _make_program(
            [
                (
                    "MAIN-LOGIC",
                    [_if_stmt([_perform("A")], [_perform("B")])],
                ),
                ("A", [_continue()]),
                ("B", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        perform_targets = {
            e.target for e in report.edges if e.edge_type == FlowEdgeType.PERFORM
        }
        assert perform_targets == {"A", "B"}


# ---------------------------------------------------------------------------
# Tests: SORT/MERGE procedure edges
# ---------------------------------------------------------------------------


class TestProgramFlowSortMerge:
    """Tests for SORT/MERGE procedure edge generation."""

    def test_sort_input_output_procedures(self) -> None:
        """SORT INPUT/OUTPUT PROCEDURE creates edges."""
        prog = _make_program(
            [
                (
                    "MAIN-LOGIC",
                    [_sort_with_procedures("IN-PROC", "OUT-PROC")],
                ),
                ("IN-PROC", [_continue()]),
                ("OUT-PROC", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        edge_types = {
            (e.edge_type, e.target) for e in report.edges if e.source == "MAIN-LOGIC"
        }
        assert (FlowEdgeType.SORT_INPUT_PROCEDURE, "IN-PROC") in edge_types
        assert (FlowEdgeType.SORT_OUTPUT_PROCEDURE, "OUT-PROC") in edge_types

    def test_merge_output_procedure(self) -> None:
        """MERGE OUTPUT PROCEDURE creates an edge."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_merge_with_procedure("MERGE-OUT")]),
                ("MERGE-OUT", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        merge_edges = [
            e
            for e in report.edges
            if e.edge_type == FlowEdgeType.MERGE_OUTPUT_PROCEDURE
        ]
        assert len(merge_edges) == 1
        assert merge_edges[0].target == "MERGE-OUT"


# ---------------------------------------------------------------------------
# Tests: ALTER edges
# ---------------------------------------------------------------------------


class TestProgramFlowAlter:
    """Tests for ALTER statement edge generation."""

    def test_alter_creates_edge(self) -> None:
        """ALTER creates an ALTER edge from source to target."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_alter("SWITCH", "NEW-TARGET")]),
                ("SWITCH", [_continue()]),
                ("NEW-TARGET", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        alter_edges = [e for e in report.edges if e.edge_type == FlowEdgeType.ALTER]
        assert len(alter_edges) == 1
        assert alter_edges[0].source == "SWITCH"
        assert alter_edges[0].target == "NEW-TARGET"


# ---------------------------------------------------------------------------
# Tests: Fall-through edges
# ---------------------------------------------------------------------------


class TestProgramFlowFallThrough:
    """Tests for implicit fall-through edge generation."""

    def test_fall_through_between_paragraphs(self) -> None:
        """Sequential paragraphs get fall-through edges."""
        prog = _make_program(
            [
                ("PARA-A", [_continue()]),
                ("PARA-B", [_continue()]),
                ("PARA-C", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        ft_edges = [e for e in report.edges if e.edge_type == FlowEdgeType.FALL_THROUGH]
        pairs = [(e.source, e.target) for e in ft_edges]
        assert ("PARA-A", "PARA-B") in pairs
        assert ("PARA-B", "PARA-C") in pairs

    def test_no_fall_through_after_stop_run(self) -> None:
        """STOP RUN prevents fall-through to next paragraph."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_stop_run()]),
                ("UNREACHABLE", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        ft_edges = [e for e in report.edges if e.edge_type == FlowEdgeType.FALL_THROUGH]
        assert len(ft_edges) == 0

    def test_no_fall_through_after_goback(self) -> None:
        """GOBACK prevents fall-through to next paragraph."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_goback()]),
                ("NEXT", [_continue()]),
            ]
        )

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        ft_edges = [e for e in report.edges if e.edge_type == FlowEdgeType.FALL_THROUGH]
        assert len(ft_edges) == 0

    def test_conditional_goto_inside_if_does_not_suppress_fall_through(self) -> None:
        """A GO TO nested inside an IF (with no ELSE) only fires when the
        condition is true -- the paragraph still falls through to the next
        one whenever it isn't, so it must not be treated the same as an
        unconditional trailing GO TO.
        """
        prog = _make_program(
            [
                ("PARA-A", [_if_stmt([_goto("PARA-C")])]),
                ("PARA-B", [_continue()]),
                ("PARA-C", [_stop_run()]),
            ]
        )
        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        ft_edges = [
            e
            for e in report.edges
            if e.edge_type == FlowEdgeType.FALL_THROUGH
            and e.source == "PARA-A"
            and e.target == "PARA-B"
        ]
        assert len(ft_edges) == 1
        assert "PARA-B" not in report.unreachable_nodes

    def test_unconditional_trailing_goto_still_suppresses_fall_through(self) -> None:
        """A bare GO TO as a paragraph's own last top-level statement is a
        true unconditional terminator and must still suppress fall-through.
        """
        prog = _make_program(
            [
                ("PARA-A", [_goto("PARA-C")]),
                ("PARA-B", [_continue()]),
                ("PARA-C", [_stop_run()]),
            ]
        )
        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        ft_edges = [
            e
            for e in report.edges
            if e.edge_type == FlowEdgeType.FALL_THROUGH
            and e.source == "PARA-A"
            and e.target == "PARA-B"
        ]
        assert len(ft_edges) == 0

    def test_terminator_earlier_in_paragraph_still_suppresses_fall_through(
        self,
    ) -> None:
        """A hard terminator that isn't the paragraph's LAST top-level
        statement still suppresses fall-through -- once reached it always
        fires, so anything physically written after it in the same
        paragraph is itself unreachable and doesn't change whether the
        paragraph as a whole falls through."""
        prog = _make_program(
            [
                ("PARA-A", [_stop_run(), _continue()]),
                ("PARA-B", [_continue()]),
            ]
        )
        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        ft_edges = [
            e
            for e in report.edges
            if e.edge_type == FlowEdgeType.FALL_THROUGH
            and e.source == "PARA-A"
            and e.target == "PARA-B"
        ]
        assert len(ft_edges) == 0

    def test_conditional_stop_run_inside_if_does_not_suppress_fall_through(
        self,
    ) -> None:
        """A STOP RUN nested inside an IF (with no ELSE) only fires when the
        condition is true -- the paragraph still falls through to the next
        one whenever it isn't. Unlike node.has_stop_run (set whenever the
        recursive statement walk encounters STOP RUN anywhere, including
        nested), fall-through suppression must only consider the
        paragraph's own top-level statements.
        """
        prog = _make_program(
            [
                ("PARA-A", [_if_stmt([_stop_run()])]),
                ("PARA-B", [_continue()]),
            ]
        )
        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(prog)

        ft_edges = [
            e
            for e in report.edges
            if e.edge_type == FlowEdgeType.FALL_THROUGH
            and e.source == "PARA-A"
            and e.target == "PARA-B"
        ]
        assert len(ft_edges) == 1


# ---------------------------------------------------------------------------
# Tests: Report serialization
# ---------------------------------------------------------------------------


class TestProgramFlowReport:
    """Tests for the ProgramFlowReport data class."""

    def test_to_dict_structure(self) -> None:
        """to_dict() produces the expected JSON structure."""
        report = ProgramFlowReport(program_name="TEST")
        report.nodes = [
            FlowNode("MAIN", "PARAGRAPH", SourceLocation(10, 8), is_entry_point=True)
        ]
        report.edges = [
            FlowEdge(
                "MAIN",
                "SUB",
                FlowEdgeType.PERFORM,
                SourceLocation(11, 12),
            )
        ]
        report.entry_points = ["MAIN"]
        report.exit_points = []
        report.external_calls = []

        d = report.to_dict()

        assert d["program_name"] == "TEST"
        assert len(d["nodes"]) == 1
        assert d["nodes"][0]["name"] == "MAIN"
        assert d["nodes"][0]["is_entry_point"] is True
        assert len(d["edges"]) == 1
        assert d["edges"][0]["type"] == "PERFORM"
        assert d["summary"]["node_count"] == 1
        assert d["summary"]["edge_count"] == 1

    def test_empty_report(self) -> None:
        """Empty report has correct defaults."""
        report = ProgramFlowReport()
        assert report.node_count == 0
        assert report.edge_count == 0

    def test_flow_node_to_dict(self) -> None:
        """FlowNode.to_dict() includes branching and call metrics."""
        node = FlowNode(
            "MAIN",
            "PARAGRAPH",
            SourceLocation(10, 8),
            if_count=2,
            evaluate_count=1,
            perform_count=3,
        )
        d = node.to_dict()
        assert d["branching"]["if_count"] == 2
        assert d["branching"]["evaluate_count"] == 1
        assert d["calls"]["perform_count"] == 3

    def test_flow_edge_to_dict_with_loop(self) -> None:
        """FlowEdge.to_dict() includes loop info when present."""
        edge = FlowEdge(
            "A",
            "B",
            FlowEdgeType.PERFORM,
            SourceLocation(1, 1),
            is_loop=True,
            perform_type="UNTIL",
        )
        d = edge.to_dict()
        assert d["is_loop"] is True
        assert d["perform_type"] == "UNTIL"


# ---------------------------------------------------------------------------
# Tests: Integration with real COBOL parsing
# ---------------------------------------------------------------------------


class TestProgramFlowIntegration:
    """Integration tests using the parser to build the AST."""

    def test_basic_program_flow(self) -> None:
        """Parse a real COBOL program and analyze its flow."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FLOWTEST.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM INIT-DATA
           PERFORM PROCESS-DATA
           STOP RUN.
       INIT-DATA.
           DISPLAY "INIT".
       PROCESS-DATA.
           DISPLAY "PROCESS".
"""
        result = parse(source, recovery=FAIL_FAST, filename="flowtest.cbl")
        assert result.ast is not None

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(result.ast)

        assert report.program_name == "FLOWTEST"
        node_names = [n.name for n in report.nodes]
        assert "MAIN-LOGIC" in node_names
        assert "INIT-DATA" in node_names
        assert "PROCESS-DATA" in node_names

        perform_targets = {
            e.target for e in report.edges if e.edge_type == FlowEdgeType.PERFORM
        }
        assert "INIT-DATA" in perform_targets
        assert "PROCESS-DATA" in perform_targets

        assert "MAIN-LOGIC" in report.exit_points

    def test_goto_flow(self) -> None:
        """GO TO statements are tracked in parsed COBOL."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GOTOTEST.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           IF WS-FLAG = 1
               GO TO ERROR-EXIT
           END-IF
           STOP RUN.
       ERROR-EXIT.
           DISPLAY "ERROR"
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="gototest.cbl")
        assert result.ast is not None

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(result.ast)

        goto_edges = [e for e in report.edges if e.edge_type == FlowEdgeType.GOTO]
        assert any(e.target == "ERROR-EXIT" for e in goto_edges)

    def test_goto_depending_target_sharing_name_with_variable(self) -> None:
        """A computed GO TO target that shares its name with the DEPENDING
        ON variable must still get its own GOTO_DEPENDING edge.
        """
        # PARA-A ends in STOP RUN so RUN-FLAG is not also reachable via
        # fall-through -- isolates this as a regression test for the
        # operand-filtering bug specifically, independent of fall-through
        # edge handling.
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GOTOSHARE.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           GO TO PARA-A RUN-FLAG DEPENDING ON RUN-FLAG
           STOP RUN.
       PARA-A.
           DISPLAY "A"
           STOP RUN.
       RUN-FLAG.
           DISPLAY "FLAG".
"""
        result = parse(source, recovery=FAIL_FAST, filename="gotoshare.cbl")
        assert result.ast is not None

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(result.ast)

        dep_targets = {
            e.target for e in report.edges if e.edge_type == FlowEdgeType.GOTO_DEPENDING
        }
        assert dep_targets == {"PARA-A", "RUN-FLAG"}

    def test_call_flow(self) -> None:
        """CALL statements are tracked in parsed COBOL."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLTEST.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           CALL 'SUBPROG' USING WS-PARAM
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="calltest.cbl")
        assert result.ast is not None

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(result.ast)

        assert len(report.external_calls) >= 1
        assert any(c["program"] == "SUBPROG" for c in report.external_calls)

    def test_perform_until_loop(self) -> None:
        """PERFORM UNTIL is detected as a loop in parsed COBOL."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LOOPTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-EOF PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM READ-FILE UNTIL WS-EOF = 'Y'
           STOP RUN.
       READ-FILE.
           DISPLAY "READING".
"""
        result = parse(source, recovery=FAIL_FAST, filename="looptest.cbl")
        assert result.ast is not None

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(result.ast)

        loop_edges = [
            e for e in report.edges if e.edge_type == FlowEdgeType.PERFORM and e.is_loop
        ]
        assert len(loop_edges) >= 1

    def test_complex_program_flow(self) -> None:
        """Complex program with multiple flow constructs."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COMPLEX.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM INIT-PARA
           PERFORM PROCESS-PARA
           PERFORM CLEANUP-PARA
           STOP RUN.
       INIT-PARA.
           DISPLAY "INIT".
       PROCESS-PARA.
           IF WS-FLAG = 1
               PERFORM SPECIAL-LOGIC
           END-IF
           DISPLAY "PROCESS".
       SPECIAL-LOGIC.
           DISPLAY "SPECIAL".
       CLEANUP-PARA.
           DISPLAY "CLEANUP"
           GOBACK.
"""
        result = parse(source, recovery=FAIL_FAST, filename="complex.cbl")
        assert result.ast is not None

        analyzer = ProgramFlowAnalyzer()
        report = analyzer.analyze(result.ast)

        assert report.node_count >= 4
        assert report.edge_count >= 3
        assert len(report.entry_points) >= 1
        assert len(report.exit_points) >= 1

        # Verify the report serializes cleanly
        d = report.to_dict()
        assert "nodes" in d
        assert "edges" in d
        assert "summary" in d


# ---------------------------------------------------------------------------
# Tests: Public API imports
# ---------------------------------------------------------------------------


class TestProgramFlowPublicAPI:
    """Tests for public API availability."""

    def test_import_from_analysis(self) -> None:
        """Classes are importable from lucille.cobol.analysis."""
        from lucille.cobol.analysis import (  # noqa: F401
            FlowEdge,
            FlowEdgeType,
            FlowNode,
            ProgramFlowAnalyzer,
            ProgramFlowReport,
        )

    def test_import_from_top_level(self) -> None:
        """Classes are importable from lucille.cobol."""
        from lucille.cobol import (  # noqa: F401
            FlowEdge,
            FlowEdgeType,
            FlowNode,
            ProgramFlowAnalyzer,
            ProgramFlowReport,
        )
