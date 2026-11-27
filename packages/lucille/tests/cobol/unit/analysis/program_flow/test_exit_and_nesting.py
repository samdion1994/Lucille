"""Program flow analysis: EXIT statement locations, deep nesting and exception bodies."""

import sys
from typing import Any

from lucille.cobol.analysis.program_flow import (
    FlowEdgeType,
    ProgramFlowAnalyzer,
)
from lucille.cobol.analysis.program_flow.edges import EdgeCollector
from lucille.cobol.analysis.program_flow.scanner import ProcedureScanner
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.program import CobolDivision, CobolParagraph
from lucille.cobol.models.statements.control import (
    EvaluateStatement,
    PerformStatement,
    WhenClause,
)
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.program_flow._helpers import (
    LOC,
    _continue,
    _if_stmt,
    _perform,
)


class TestExitStatementLocation:
    def test_stop_run_records_kind_and_location(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           DISPLAY "DONE".
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        report = ProgramFlowAnalyzer().analyze(result.ast)
        node = next(n for n in report.nodes if n.name == "MAIN-LOGIC")
        assert node.exit_statement_kind == "STOP RUN"
        assert node.exit_statement_location is not None
        assert node.exit_statement_location.line == 6

    def test_goback_records_kind(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           GOBACK.
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        report = ProgramFlowAnalyzer().analyze(result.ast)
        node = next(n for n in report.nodes if n.name == "MAIN-LOGIC")
        assert node.exit_statement_kind == "GOBACK"

    def test_stop_literal_is_not_recorded_as_stop_run_exit(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           STOP "HALT".
       NEXT-PARA.
           DISPLAY "AFTER STOP LITERAL".
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        report = ProgramFlowAnalyzer().analyze(result.ast)
        main = next(n for n in report.nodes if n.name == "MAIN-LOGIC")
        assert main.has_stop_run is False
        assert main.exit_statement_kind is None
        assert "MAIN-LOGIC" not in report.exit_points
        assert any(
            e.source == "MAIN-LOGIC"
            and e.target == "NEXT-PARA"
            and e.edge_type == FlowEdgeType.FALL_THROUGH
            for e in report.edges
        )

    def test_no_exit_statement_leaves_both_none(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           DISPLAY "NO EXIT HERE".
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        report = ProgramFlowAnalyzer().analyze(result.ast)
        node = next(n for n in report.nodes if n.name == "MAIN-LOGIC")
        assert node.exit_statement_kind is None
        assert node.exit_statement_location is None

    # ------------------------------------------------------------------
    # Fix 6: FlowNode exit-statement field coverage gaps
    # ------------------------------------------------------------------

    def test_to_dict_includes_exit_statement_fields_when_set(self) -> None:
        """to_dict() includes exit_statement_kind and exit_statement_location
        (as a dict, via SourceLocation.to_dict()) when both are set."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           DISPLAY "DONE".
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        report = ProgramFlowAnalyzer().analyze(result.ast)
        node = next(n for n in report.nodes if n.name == "MAIN-LOGIC")
        d = node.to_dict()
        assert d["exit_statement_kind"] == "STOP RUN"
        assert isinstance(d["exit_statement_location"], dict)
        assert d["exit_statement_location"] == node.exit_statement_location.to_dict()
        assert d["exit_statement_location"]["line"] == 6

    def test_to_dict_omits_exit_statement_fields_when_absent(self) -> None:
        """to_dict() omits both exit_statement_kind and exit_statement_location
        entirely when no exit statement was recorded."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           DISPLAY "NO EXIT HERE".
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        report = ProgramFlowAnalyzer().analyze(result.ast)
        node = next(n for n in report.nodes if n.name == "MAIN-LOGIC")
        d = node.to_dict()
        assert "exit_statement_kind" not in d
        assert "exit_statement_location" not in d

    def test_exit_program_records_kind(self) -> None:
        """EXIT PROGRAM sets exit_statement_kind == 'EXIT PROGRAM'."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           EXIT PROGRAM.
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        report = ProgramFlowAnalyzer().analyze(result.ast)
        node = next(n for n in report.nodes if n.name == "MAIN-LOGIC")
        assert node.exit_statement_kind == "EXIT PROGRAM"

    def test_return_does_not_record_exit_statement_kind(self) -> None:
        """Regression guard for Fix 4: RETURN reads the next record from a
        sort/merge file -- it does not terminate the program, so it must NOT
        set exit_statement_kind, even though it is a common statement inside
        a SORT OUTPUT PROCEDURE paragraph."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RETFLAG.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT SORT-WRK ASSIGN TO 'SORTWRK'.
           SELECT IN-FILE  ASSIGN TO 'INPUT'.
       DATA DIVISION.
       FILE SECTION.
       SD SORT-WRK.
       01 SORT-REC PIC X(80).
       FD IN-FILE.
       01 IN-REC PIC X(80).
       WORKING-STORAGE SECTION.
       01 WS-EOF PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           SORT SORT-WRK ON ASCENDING KEY SORT-REC
               USING IN-FILE
               OUTPUT PROCEDURE OUTPUT-PROC.
           STOP RUN.
       OUTPUT-PROC.
           RETURN SORT-WRK
               AT END MOVE 'Y' TO WS-EOF
               NOT AT END PERFORM WRITE-RECORD
           END-RETURN.
       WRITE-RECORD.
           DISPLAY SORT-REC.
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        report = ProgramFlowAnalyzer().analyze(result.ast)
        node = next(n for n in report.nodes if n.name == "OUTPUT-PROC")
        assert node.has_return is True
        assert node.exit_statement_kind is None
        assert node.exit_statement_location is None
        assert "exit_statement_kind" not in node.to_dict()

    def test_first_exit_statement_wins_when_two_present(self) -> None:
        """A paragraph with two exit-eligible statements (STOP RUN inside one
        IF branch, GOBACK inside the ELSE branch of the same paragraph)
        records only whichever is scanned first."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-FLAG PIC X VALUE 'Y'.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           IF WS-FLAG = 'Y'
               STOP RUN
           ELSE
               GOBACK
           END-IF.
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        report = ProgramFlowAnalyzer().analyze(result.ast)
        node = next(n for n in report.nodes if n.name == "MAIN-LOGIC")
        # STOP RUN (THEN branch) is scanned before GOBACK (ELSE branch).
        assert node.exit_statement_kind == "STOP RUN"
        assert node.has_stop_run is True
        assert node.has_goback is True


class TestScannerDeepNestingRegression:
    """Regression coverage for the explicit work-stack rewrite of
    ``ProcedureScanner._scan_paragraph_statements`` (see .okf/analysis/flow.md,
    ProgramFlowAnalyzer / scanner.py section).

    Before the rewrite, the inner ``scan()`` closure recursed through the
    Python call stack once per nested IF/EVALUATE/PERFORM level, so deeply
    nested statement trees (e.g. machine-generated COBOL with long chains of
    nested inline ``PERFORM ... END-PERFORM``) could raise ``RecursionError``
    and abort ``analyze()`` outright. These tests nest well beyond Python's
    default recursion limit (1000) to guard against a regression back to
    recursion.

    They drive :class:`ProcedureScanner` directly rather than going through
    ``ProgramFlowAnalyzer.analyze()``: at these depths, ``analyze()`` also
    calls ``CobolProgram.get_all_statements()`` (a separate, still-recursive
    tree walker in ``src/lucille/cobol/models/program.py`` — a distinct, tracked
    issue, not covered by this fix) which would hit its own
    ``RecursionError`` first and mask whether *this* rewrite works.
    """

    @staticmethod
    def _scan(stmt: Any) -> tuple[list[Any], list[Any], dict[str, Any]]:
        """Run ``ProcedureScanner`` over a single MAIN-LOGIC paragraph
        containing ``stmt``, returning (branch_nodes, edges, nodes)."""
        para = CobolParagraph("MAIN-LOGIC", SourceLocation(10, 8))
        para.add_statement(stmt)
        proc_div = CobolDivision("PROCEDURE", SourceLocation(1, 1))
        proc_div.add_paragraph(para)

        nodes: dict[str, Any] = {}
        ordered_procedures: list[Any] = []
        edges: list[Any] = []
        branch_nodes: list[Any] = []
        collector = EdgeCollector(
            edges=edges,
            ordered_procedures=ordered_procedures,
            external_calls=[],
            program_cancellations=[],
        )
        scanner = ProcedureScanner(
            nodes=nodes,
            ordered_procedures=ordered_procedures,
            edges=edges,
            entry_points=[],
            exit_points=set(),
            branch_nodes=branch_nodes,
            collector=collector,
            terminating_paragraphs=set(),
        )
        scanner.collect_procedures(proc_div)
        scanner.scan_statements(proc_div)
        return branch_nodes, edges, nodes

    def test_deeply_nested_if_chain_does_not_raise_recursion_error(self) -> None:
        """A 5,000-deep nested IF/THEN chain scans without RecursionError."""
        depth = 5000
        assert depth > sys.getrecursionlimit()

        stmt: Any = _continue()
        for _ in range(depth):
            stmt = _if_stmt([stmt])

        branch_nodes, _edges, _nodes = self._scan(stmt)

        assert len(branch_nodes) == depth
        assert branch_nodes[0].node_id == "MAIN-LOGIC__IF_1"
        assert branch_nodes[-1].node_id == f"MAIN-LOGIC__IF_{depth}"

    def test_deeply_nested_inline_perform_does_not_raise_recursion_error(
        self,
    ) -> None:
        """5,000 nested inline PERFORM ... END-PERFORM blocks scan without error."""
        depth = 5000
        assert depth > sys.getrecursionlimit()

        stmt: Any = _continue()
        for _ in range(depth):
            outer = PerformStatement(LOC)
            outer.inline_statements = [stmt]
            stmt = outer

        _branch_nodes, _edges, nodes = self._scan(stmt)

        assert nodes["MAIN-LOGIC"].perform_count == depth

    def test_deep_nesting_preserves_branch_arm_nested_call_targets(self) -> None:
        """A PERFORM inside the innermost arm of a deep IF chain still
        populates that arm's nested_call_targets — the explicit-stack walk
        threads the correct arm through every nesting level, not just the
        outermost one."""
        depth = 2000
        stmt: Any = _if_stmt([_perform("DEEPEST-TARGET")])
        for _ in range(depth - 1):
            stmt = _if_stmt([stmt])

        branch_nodes, _edges, _nodes = self._scan(stmt)

        innermost_bn = branch_nodes[-1]
        then_arm = next(a for a in innermost_bn.arms if a.arm_type == "THEN")
        assert then_arm.nested_call_targets == ["DEEPEST-TARGET"]
        # No other arm in the chain accidentally picked up the target.
        outermost_bn = branch_nodes[0]
        outer_then_arm = next(a for a in outermost_bn.arms if a.arm_type == "THEN")
        assert outer_then_arm.nested_call_targets == []

    def test_evaluate_when_edges_interleave_with_nested_subtree_edges(self) -> None:
        """WHEN k+1's own EVALUATE_WHEN edge is appended only after WHEN k's
        nested subtree is fully scanned — pins the exact interleaving the old
        recursive version produced (arm/edge creation, then full recursion
        into that arm, before moving to the next WHEN), which the rewrite
        replicates by deferring each WHEN clause's own bookkeeping into a
        thunk queued alongside its statements rather than eagerly building
        all WHEN edges up front.
        """
        stmt = EvaluateStatement(LOC)
        stmt.add_subject("WS-VAR")

        wc1 = WhenClause([{"type": "Literal", "value": "1"}], LOC)
        wc1.add_statement(_if_stmt([_continue()]))  # nested branch inside WHEN_1
        stmt.add_when_clause(wc1)

        wc2 = WhenClause([{"type": "Literal", "value": "2"}], LOC)
        wc2.add_statement(_continue())
        stmt.add_when_clause(wc2)

        _branch_nodes, edges, _nodes = self._scan(stmt)

        nested_if_branch_idx = next(
            i for i, e in enumerate(edges) if e.edge_type == FlowEdgeType.IF_BRANCH
        )
        when_edges = [e for e in edges if e.edge_type == FlowEdgeType.EVALUATE_WHEN]
        when_2_edge_idx = edges.index(when_edges[1])

        assert when_2_edge_idx > nested_if_branch_idx


class TestProgramFlowExceptionBodies:
    """PERFORM / GO TO written in an XML/JSON or ACCEPT ``ON EXCEPTION`` /
    ``NOT ON EXCEPTION`` body is an edge like one in any other conditional
    clause. The scanner used to skip those bodies, so the target read as
    unreachable while dead-code (and GnuCOBOL at runtime) ran it."""

    SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. JSONEXC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-REC.
          05 WS-A PIC X(3) VALUE 'ABC'.
       01 WS-OUT PIC X(80).
       01 WS-X PIC X(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           JSON GENERATE WS-OUT FROM WS-REC
               ON EXCEPTION
                   PERFORM ERR-PARA
               NOT ON EXCEPTION
                   PERFORM OK-PARA
           END-JSON
           ACCEPT WS-X FROM CONSOLE
               ON EXCEPTION GO TO ACC-PARA
           END-ACCEPT
           STOP RUN.
       OK-PARA.
           DISPLAY 'OK-PARA RAN'.
       ERR-PARA.
           DISPLAY 'ERR-PARA RAN'.
       ACC-PARA.
           STOP RUN.
"""

    def test_exception_bodies_produce_edges(self) -> None:
        result = parse(self.SOURCE, recovery=FAIL_FAST, filename="<test>")
        assert result.ast is not None, result.errors
        report = ProgramFlowAnalyzer().analyze(result.ast)
        pairs = {(e.source, e.target, e.edge_type) for e in report.edges}
        assert ("MAIN-PARA", "OK-PARA", FlowEdgeType.PERFORM) in pairs
        assert ("MAIN-PARA", "ERR-PARA", FlowEdgeType.PERFORM) in pairs
        assert ("MAIN-PARA", "ACC-PARA", FlowEdgeType.GOTO) in pairs
        assert report.unreachable_nodes == []
