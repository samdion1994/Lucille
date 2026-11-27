"""Program flow analysis: branch nodes, PERFORM THRU ranges, cycle classes and condition text."""

from lucille.cobol.analysis.program_flow import FlowEdgeType, ProgramFlowAnalyzer
from lucille.cobol.models.statements.control import WhenClause
from lucille.cobol.models.statements.misc import ContinueStatement
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.program_flow._helpers import (
    LOC,
    _continue,
    _evaluate,
    _goto,
    _if_stmt,
    _make_program,
    _perform,
    _stop_run,
)

# ---------------------------------------------------------------------------
# BranchNode / BranchArm population tests
# ---------------------------------------------------------------------------


class TestBranchNodes:
    """Tests for BranchNode and BranchArm population in ProgramFlowReport.

    Verifies that the analyzer correctly identifies IF/EVALUATE statements,
    creates the right node/arm IDs, populates condition text and labels, and
    registers all nodes in report.branch_nodes.
    """

    # ------------------------------------------------------------------
    # IF statement tests
    # ------------------------------------------------------------------

    def test_if_with_else_creates_one_branch_node(self) -> None:
        """IF+ELSE produces exactly one BranchNode of type 'IF'."""
        prog = _make_program(
            [
                (
                    "MAIN-LOGIC",
                    [_if_stmt([_continue()], else_stmts=[_continue()]), _stop_run()],
                )
            ]
        )
        report = ProgramFlowAnalyzer().analyze(prog)

        assert len(report.branch_nodes) == 1
        bn = report.branch_nodes[0]
        assert bn.branch_type == "IF"
        assert bn.parent_proc == "MAIN-LOGIC"
        assert bn.condition_text == "COMPARISON"
        assert len(bn.arms) == 2

    def test_if_arm_types_and_ids(self) -> None:
        """IF node and arm IDs follow the expected naming pattern."""
        prog = _make_program(
            [("MAIN-LOGIC", [_if_stmt([_continue()], else_stmts=[_continue()])])]
        )
        report = ProgramFlowAnalyzer().analyze(prog)
        bn = report.branch_nodes[0]

        assert bn.node_id == "MAIN-LOGIC__IF_1"
        assert bn.arms[0].arm_id == "MAIN-LOGIC__IF_1__THEN"
        assert bn.arms[0].arm_type == "THEN"
        assert bn.arms[0].label == "THEN"
        assert bn.arms[1].arm_id == "MAIN-LOGIC__IF_1__ELSE"
        assert bn.arms[1].arm_type == "ELSE"
        assert bn.arms[1].label == "ELSE"

    def test_if_without_else_creates_both_arms(self) -> None:
        """IF with no ELSE clause still creates both THEN and ELSE arms;
        the ELSE arm has statement_count == 0."""
        prog = _make_program([("MAIN-LOGIC", [_if_stmt([_continue()])])])
        report = ProgramFlowAnalyzer().analyze(prog)
        bn = report.branch_nodes[0]

        assert len(bn.arms) == 2
        assert bn.arms[0].arm_type == "THEN"
        assert bn.arms[0].statement_count == 1
        assert bn.arms[1].arm_type == "ELSE"
        assert bn.arms[1].statement_count == 0

    def test_nested_if_creates_two_branch_nodes(self) -> None:
        """Nested IFs each produce their own BranchNode."""
        prog = _make_program([("MAIN-LOGIC", [_if_stmt([_if_stmt([_continue()])])])])
        report = ProgramFlowAnalyzer().analyze(prog)
        assert len(report.branch_nodes) == 2

    def test_branch_node_parent_proc_matches_paragraph(self) -> None:
        """parent_proc matches the paragraph name containing the IF."""
        prog = _make_program([("CHECK-DATA", [_if_stmt([_continue()])])])
        report = ProgramFlowAnalyzer().analyze(prog)
        assert report.branch_nodes[0].parent_proc == "CHECK-DATA"

    # ------------------------------------------------------------------
    # EVALUATE statement tests
    # ------------------------------------------------------------------

    def test_evaluate_creates_branch_node(self) -> None:
        """EVALUATE produces exactly one BranchNode of type 'EVALUATE'."""
        prog = _make_program([("MAIN-LOGIC", [_evaluate(when_count=2)])])
        report = ProgramFlowAnalyzer().analyze(prog)

        assert len(report.branch_nodes) == 1
        bn = report.branch_nodes[0]
        assert bn.branch_type == "EVALUATE"
        assert bn.node_id == "MAIN-LOGIC__EVAL_1"
        assert bn.condition_text == "WS-VAR"
        assert len(bn.arms) == 2
        assert all(a.arm_type == "WHEN" for a in bn.arms)

    def test_evaluate_when_arm_ids_and_labels(self) -> None:
        """EVALUATE WHEN arm IDs are 1-based and labels are 'WHEN <value>'."""
        prog = _make_program([("MAIN-LOGIC", [_evaluate(when_count=3)])])
        report = ProgramFlowAnalyzer().analyze(prog)
        bn = report.branch_nodes[0]

        assert bn.arms[0].arm_id == "MAIN-LOGIC__EVAL_1__WHEN_1"
        assert bn.arms[1].arm_id == "MAIN-LOGIC__EVAL_1__WHEN_2"
        assert bn.arms[2].arm_id == "MAIN-LOGIC__EVAL_1__WHEN_3"
        assert bn.arms[0].label == "WHEN 1"
        assert bn.arms[1].label == "WHEN 1"

    def test_evaluate_when_other_arm(self) -> None:
        """WHEN OTHER clause produces a dedicated arm with arm_type 'WHEN_OTHER'."""
        ev = _evaluate(when_count=1)
        other_wc = WhenClause([], LOC)
        other_wc.add_statement(ContinueStatement(LOC))
        ev.set_default_when(other_wc)
        prog = _make_program([("MAIN-LOGIC", [ev])])
        report = ProgramFlowAnalyzer().analyze(prog)
        bn = report.branch_nodes[0]

        assert len(bn.arms) == 2  # 1 WHEN + 1 WHEN_OTHER
        other_arm = bn.arms[-1]
        assert other_arm.arm_type == "WHEN_OTHER"
        assert other_arm.arm_id == "MAIN-LOGIC__EVAL_1__WHEN_OTHER"
        assert other_arm.label == "WHEN OTHER"

    # ------------------------------------------------------------------
    # Global _branch_seq counter
    # ------------------------------------------------------------------

    def test_branch_seq_is_global_across_paragraphs(self) -> None:
        """_branch_seq increments globally — the second IF (in a different
        paragraph) gets seq=2, not seq=1."""
        prog = _make_program(
            [
                ("PARA-A", [_if_stmt([_continue()])]),
                ("PARA-B", [_if_stmt([_continue()])]),
            ]
        )
        report = ProgramFlowAnalyzer().analyze(prog)

        assert len(report.branch_nodes) == 2
        assert report.branch_nodes[0].node_id == "PARA-A__IF_1"
        assert report.branch_nodes[1].node_id == "PARA-B__IF_2"

    def test_branch_seq_increments_across_if_and_evaluate(self) -> None:
        """IF and EVALUATE share the same global counter."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_if_stmt([_continue()]), _evaluate(when_count=1)]),
            ]
        )
        report = ProgramFlowAnalyzer().analyze(prog)

        assert len(report.branch_nodes) == 2
        assert report.branch_nodes[0].node_id == "MAIN-LOGIC__IF_1"
        assert report.branch_nodes[1].node_id == "MAIN-LOGIC__EVAL_2"

    # ------------------------------------------------------------------
    # Regression guard: GOTO/PERFORM/CALL inside branch arms
    # ------------------------------------------------------------------

    def test_goto_inside_if_arm_source_is_proc_name(self) -> None:
        """GOTO inside an IF THEN arm generates an edge whose source is the
        containing procedure name, not the arm node ID."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_if_stmt([_goto("TARGET-PARA")])]),
                ("TARGET-PARA", [_stop_run()]),
            ]
        )
        report = ProgramFlowAnalyzer().analyze(prog)

        goto_edges = [e for e in report.edges if e.edge_type == FlowEdgeType.GOTO]
        assert len(goto_edges) == 1
        assert goto_edges[0].source == "MAIN-LOGIC"  # must NOT be arm node ID

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def test_report_to_dict_includes_branch_nodes(self) -> None:
        """report.to_dict() contains a 'branch_nodes' list."""
        prog = _make_program([("MAIN-LOGIC", [_if_stmt([_continue()])])])
        report = ProgramFlowAnalyzer().analyze(prog)
        d = report.to_dict()

        assert "branch_nodes" in d
        assert isinstance(d["branch_nodes"], list)
        assert len(d["branch_nodes"]) == 1

    def test_branch_node_to_dict_fields(self) -> None:
        """BranchNode.to_dict() exposes all expected keys."""
        prog = _make_program([("MAIN-LOGIC", [_if_stmt([_continue()])])])
        report = ProgramFlowAnalyzer().analyze(prog)
        d = report.branch_nodes[0].to_dict()

        assert set(d.keys()) == {
            "node_id",
            "branch_type",
            "parent_proc",
            "location",
            "condition_text",
            "arms",
        }

    def test_branch_arm_to_dict_fields(self) -> None:
        """BranchArm.to_dict() exposes all expected keys.

        "summary" follows the report-wide optional-field convention: present
        only when the arm has statements (the THEN arm here holds a
        CONTINUE), absent for an empty arm (the ELSE arm here).
        """
        prog = _make_program([("MAIN-LOGIC", [_if_stmt([_continue()])])])
        report = ProgramFlowAnalyzer().analyze(prog)
        then_d = report.branch_nodes[0].arms[0].to_dict()
        else_d = report.branch_nodes[0].arms[1].to_dict()

        assert set(then_d.keys()) == {
            "arm_id",
            "arm_type",
            "label",
            "statement_count",
            "nested_call_targets",
            "summary",
        }
        assert "summary" not in else_d

    def test_branch_arm_nested_call_targets_empty_when_no_perform(self) -> None:
        """nested_call_targets is empty when the arm contains no PERFORM or GO TO."""
        prog = _make_program([("MAIN-LOGIC", [_if_stmt([_continue()])])])
        report = ProgramFlowAnalyzer().analyze(prog)
        for arm in report.branch_nodes[0].arms:
            assert arm.nested_call_targets == []

    def test_branch_arm_nested_call_targets_populated_by_perform(self) -> None:
        """PERFORM inside a THEN arm populates nested_call_targets on that arm."""
        prog = _make_program(
            [
                (
                    "MAIN-LOGIC",
                    [
                        _if_stmt(
                            [_perform("PROCESS-A")], else_stmts=[_perform("PROCESS-B")]
                        )
                    ],
                ),
                ("PROCESS-A", [_continue()]),
                ("PROCESS-B", [_continue()]),
            ]
        )
        report = ProgramFlowAnalyzer().analyze(prog)
        bn = report.branch_nodes[0]
        then_arm = next(a for a in bn.arms if a.arm_type == "THEN")
        else_arm = next(a for a in bn.arms if a.arm_type == "ELSE")

        assert "PROCESS-A" in then_arm.nested_call_targets
        assert "PROCESS-B" in else_arm.nested_call_targets
        # Targets are exclusive — not shared between arms
        assert "PROCESS-B" not in then_arm.nested_call_targets
        assert "PROCESS-A" not in else_arm.nested_call_targets

    def test_branch_arm_nested_call_targets_populated_by_goto(self) -> None:
        """GO TO inside an arm populates nested_call_targets."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_if_stmt([_goto("ERROR-PARA")])]),
                ("ERROR-PARA", [_stop_run()]),
            ]
        )
        report = ProgramFlowAnalyzer().analyze(prog)
        then_arm = next(a for a in report.branch_nodes[0].arms if a.arm_type == "THEN")
        assert "ERROR-PARA" in then_arm.nested_call_targets

    def test_branch_arm_nested_call_targets_no_duplicates(self) -> None:
        """The same paragraph performed twice in an arm appears only once."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_if_stmt([_perform("WORK"), _perform("WORK")])]),
                ("WORK", [_continue()]),
            ]
        )
        report = ProgramFlowAnalyzer().analyze(prog)
        then_arm = next(a for a in report.branch_nodes[0].arms if a.arm_type == "THEN")
        assert then_arm.nested_call_targets.count("WORK") == 1

    def test_branch_arm_nested_call_targets_independent_across_analyze_calls(
        self,
    ) -> None:
        """Arm targets do not bleed between separate analyze() calls."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_if_stmt([_perform("PROCESS")])]),
                ("PROCESS", [_continue()]),
            ]
        )
        analyzer = ProgramFlowAnalyzer()
        r1 = analyzer.analyze(prog)
        r2 = analyzer.analyze(prog)
        t1 = r1.branch_nodes[0].arms[0].nested_call_targets
        t2 = r2.branch_nodes[0].arms[0].nested_call_targets
        assert t1 is not t2
        assert t1 == t2

    # ------------------------------------------------------------------
    # convergence_node
    # ------------------------------------------------------------------

    def test_convergence_node_set_to_next_paragraph(self) -> None:
        """convergence_node is the paragraph that follows parent_proc in source order."""
        prog = _make_program(
            [
                (
                    "MAIN-LOGIC",
                    [
                        _if_stmt(
                            [_perform("THEN-WORK")], else_stmts=[_perform("ELSE-WORK")]
                        )
                    ],
                ),
                ("THEN-WORK", [_continue()]),
                ("ELSE-WORK", [_continue()]),
                ("AFTER-IF", [_stop_run()]),
            ]
        )
        report = ProgramFlowAnalyzer().analyze(prog)
        bn = report.branch_nodes[0]
        assert bn.convergence_node == "THEN-WORK"

    def test_convergence_node_none_when_parent_is_terminal(self) -> None:
        """convergence_node is None when parent_proc ends with STOP RUN (no fall-through)."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_if_stmt([_continue()]), _stop_run()]),
            ]
        )
        report = ProgramFlowAnalyzer().analyze(prog)
        bn = report.branch_nodes[0]
        # MAIN-LOGIC ends with STOP RUN, so no FALL_THROUGH edge → convergence_node is None
        assert bn.convergence_node is None

    def test_convergence_node_in_to_dict_output(self) -> None:
        """convergence_node appears in to_dict() only when set."""
        prog_with = _make_program(
            [
                ("MAIN-LOGIC", [_if_stmt([_continue()])]),
                ("NEXT-PARA", [_stop_run()]),
            ]
        )
        prog_without = _make_program(
            [
                ("MAIN-LOGIC", [_if_stmt([_continue()]), _stop_run()]),
            ]
        )
        r_with = ProgramFlowAnalyzer().analyze(prog_with)
        r_without = ProgramFlowAnalyzer().analyze(prog_without)

        d_with = r_with.branch_nodes[0].to_dict()
        d_without = r_without.branch_nodes[0].to_dict()

        assert "convergence_node" in d_with
        assert d_with["convergence_node"] == "NEXT-PARA"
        assert "convergence_node" not in d_without

    def test_multiple_branches_each_get_convergence_node(self) -> None:
        """Each branch node in the same program gets its own convergence_node."""
        prog = _make_program(
            [
                ("FIRST-PARA", [_if_stmt([_continue()])]),
                ("SECOND-PARA", [_if_stmt([_continue()])]),
                ("THIRD-PARA", [_stop_run()]),
            ]
        )
        report = ProgramFlowAnalyzer().analyze(prog)
        assert len(report.branch_nodes) == 2
        first_bn = next(b for b in report.branch_nodes if b.parent_proc == "FIRST-PARA")
        second_bn = next(
            b for b in report.branch_nodes if b.parent_proc == "SECOND-PARA"
        )
        assert first_bn.convergence_node == "SECOND-PARA"
        assert second_bn.convergence_node == "THIRD-PARA"

    # ------------------------------------------------------------------
    # Isolation: multiple analyze() calls
    # ------------------------------------------------------------------

    def test_analyze_resets_branch_nodes_between_calls(self) -> None:
        """Two separate analyze() calls produce independent branch_nodes lists."""
        prog = _make_program([("MAIN-LOGIC", [_if_stmt([_continue()])])])
        analyzer = ProgramFlowAnalyzer()
        r1 = analyzer.analyze(prog)
        r2 = analyzer.analyze(prog)

        assert len(r1.branch_nodes) == 1
        assert len(r2.branch_nodes) == 1
        assert r1.branch_nodes is not r2.branch_nodes

    # ------------------------------------------------------------------
    # No branches
    # ------------------------------------------------------------------

    def test_no_branch_nodes_for_simple_program(self) -> None:
        """A program with no IF or EVALUATE has an empty branch_nodes list."""
        prog = _make_program([("MAIN-LOGIC", [_stop_run()])])
        report = ProgramFlowAnalyzer().analyze(prog)
        assert report.branch_nodes == []


class TestPerformThruRange:
    """Tests for PERFORM THRU range membership on flow edges."""

    def test_thru_edges_carry_range_members(self) -> None:
        """PERFORM A THRU C records every paragraph spanned by the range."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_perform("STEP-A", thru="STEP-C"), _stop_run()]),
                ("STEP-A", [_continue()]),
                ("STEP-B", [_continue()]),
                ("STEP-C", [_continue()]),
            ]
        )
        report = ProgramFlowAnalyzer().analyze(prog)

        perform_edge = next(
            e
            for e in report.edges
            if e.source == "MAIN-LOGIC" and e.edge_type == FlowEdgeType.PERFORM
        )
        assert perform_edge.thru_target == "STEP-C"
        assert perform_edge.range_members == ["STEP-A", "STEP-B", "STEP-C"]

        thru_edge = next(
            e
            for e in report.edges
            if e.source == "MAIN-LOGIC" and e.edge_type == FlowEdgeType.PERFORM_THRU
        )
        assert thru_edge.range_members == ["STEP-A", "STEP-B", "STEP-C"]

    def test_range_members_in_edge_to_dict(self) -> None:
        """range_members and thru_target are serialized in edge.to_dict()."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_perform("STEP-A", thru="STEP-B"), _stop_run()]),
                ("STEP-A", [_continue()]),
                ("STEP-B", [_continue()]),
            ]
        )
        report = ProgramFlowAnalyzer().analyze(prog)
        thru = next(
            e.to_dict()
            for e in report.edges
            if e.edge_type == FlowEdgeType.PERFORM_THRU
        )
        assert thru["thru_target"] == "STEP-B"
        assert thru["range_members"] == ["STEP-A", "STEP-B"]

    def test_plain_perform_has_no_range_members(self) -> None:
        """A PERFORM without THRU carries no range data."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_perform("STEP-A"), _stop_run()]),
                ("STEP-A", [_continue()]),
            ]
        )
        report = ProgramFlowAnalyzer().analyze(prog)
        edge = next(e for e in report.edges if e.edge_type == FlowEdgeType.PERFORM)
        assert edge.thru_target is None
        assert edge.range_members == []
        assert "range_members" not in edge.to_dict()


class TestCycleClassification:
    """Tests for classified cycle_details (kind of circular dependency)."""

    def test_perform_recursion_classified(self) -> None:
        """A → B → A via PERFORM is classified as PERFORM_RECURSION."""
        prog = _make_program(
            [
                ("PARA-A", [_perform("PARA-B")]),
                ("PARA-B", [_perform("PARA-A")]),
            ]
        )
        report = ProgramFlowAnalyzer().analyze(prog)
        kinds = {d["kind"] for d in report.cycle_details}
        assert "PERFORM_RECURSION" in kinds
        recur = next(
            d for d in report.cycle_details if d["kind"] == "PERFORM_RECURSION"
        )
        assert set(recur["nodes"]) == {"PARA-A", "PARA-B"}
        assert "PERFORM" in recur["edge_types"]

    def test_self_perform_is_self_recursive(self) -> None:
        """A paragraph that PERFORMs itself is flagged self_recursive."""
        prog = _make_program([("LOOP-PARA", [_perform("LOOP-PARA"), _stop_run()])])
        report = ProgramFlowAnalyzer().analyze(prog)
        detail = next(d for d in report.cycle_details if d["nodes"] == ["LOOP-PARA"])
        assert detail["kind"] == "PERFORM_RECURSION"
        assert detail["self_recursive"] is True
        assert detail["length"] == 1

    def test_goto_self_loop_is_not_self_recursive(self) -> None:
        """A 1-node GO TO self-loop is a GOTO_LOOP, not self-PERFORM recursion."""
        prog = _make_program([("SPIN", [_goto("SPIN")])])
        report = ProgramFlowAnalyzer().analyze(prog)
        detail = next(d for d in report.cycle_details if d["nodes"] == ["SPIN"])
        assert detail["kind"] == "GOTO_LOOP"
        assert detail["length"] == 1
        assert detail["self_recursive"] is False

    def test_goto_loop_classified(self) -> None:
        """A GO TO back-edge cycle is classified as GOTO_LOOP."""
        prog = _make_program(
            [
                ("PARA-A", [_goto("PARA-B")]),
                ("PARA-B", [_goto("PARA-A")]),
            ]
        )
        report = ProgramFlowAnalyzer().analyze(prog)
        kinds = {d["kind"] for d in report.cycle_details}
        assert "GOTO_LOOP" in kinds

    def test_cycle_details_in_to_dict(self) -> None:
        """cycle_details and recursion_cycle_count are serialized."""
        prog = _make_program(
            [
                ("PARA-A", [_perform("PARA-B")]),
                ("PARA-B", [_perform("PARA-A")]),
            ]
        )
        d = ProgramFlowAnalyzer().analyze(prog).to_dict()
        assert "cycle_details" in d
        assert d["summary"]["recursion_cycle_count"] >= 1

    def test_no_cycle_details_when_acyclic(self) -> None:
        """An acyclic program produces no cycle_details."""
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_perform("WORK"), _stop_run()]),
                ("WORK", [_continue()]),
            ]
        )
        report = ProgramFlowAnalyzer().analyze(prog)
        assert report.cycle_details == []
        assert report.to_dict()["summary"]["recursion_cycle_count"] == 0


# ---------------------------------------------------------------------------
# Tests: Real condition text wiring (render_condition_text integration)
# ---------------------------------------------------------------------------


class TestRealConditionText:
    """Condition text on real parsed COBOL, not synthetic AST doubles --
    verifies the render_condition_text() wiring in edges.py/scanner.py."""

    def test_perform_until_condition_is_real_text(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM READ-NEXT UNTIL WS-EOF-SW = 'Y'.
           STOP RUN.
       READ-NEXT.
           CONTINUE.
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        report = ProgramFlowAnalyzer().analyze(result.ast)
        perform_edges = [e for e in report.edges if e.edge_type == FlowEdgeType.PERFORM]
        assert len(perform_edges) == 1
        assert perform_edges[0].condition == "WS-EOF-SW = 'Y'"

    def test_if_condition_text_is_real_text(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           IF WS-QTY > 0
               DISPLAY "POSITIVE"
           END-IF.
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        report = ProgramFlowAnalyzer().analyze(result.ast)
        assert len(report.branch_nodes) == 1
        assert report.branch_nodes[0].condition_text == "WS-QTY > 0"

    def test_evaluate_subject_text_is_real_text(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           EVALUATE WS-STATUS
               WHEN 'A'
                   DISPLAY "ACTIVE"
               WHEN OTHER
                   DISPLAY "OTHER"
           END-EVALUATE.
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        report = ProgramFlowAnalyzer().analyze(result.ast)
        assert len(report.branch_nodes) == 1
        assert report.branch_nodes[0].condition_text == "WS-STATUS"

    def test_evaluate_literal_subject_text_preserves_quotes(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           EVALUATE 'X'
               WHEN 'A'
                   DISPLAY "ACTIVE"
           END-EVALUATE.
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        report = ProgramFlowAnalyzer().analyze(result.ast)
        assert len(report.branch_nodes) == 1
        assert report.branch_nodes[0].condition_text == "'X'"
        when_edges = [
            e for e in report.edges if e.edge_type == FlowEdgeType.EVALUATE_WHEN
        ]
        assert len(when_edges) == 1
        # Non-blank literal WHEN selectors keep their unquoted parser
        # representation (pinned by
        # tests/regression/test_evaluate_space_literal_when.py), so the
        # flow edge label reflects that same shape.
        assert when_edges[0].condition == "WHEN A"

    def test_if_condition_with_multi_char_literal_preserves_quotes(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           IF WS-STATUS = 'DONE'
               DISPLAY "FINISHED"
           END-IF.
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        report = ProgramFlowAnalyzer().analyze(result.ast)
        assert len(report.branch_nodes) == 1
        assert report.branch_nodes[0].condition_text == "WS-STATUS = 'DONE'"

    def test_two_single_letter_identifiers_not_quoted(self) -> None:
        """Regression guard: two single-letter data names like IF X = Y
        should render as X = Y, not 'X' = 'Y'."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 X PIC 9.
       01 Y PIC 9.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           IF X = Y
               DISPLAY "EQUAL"
           END-IF.
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        report = ProgramFlowAnalyzer().analyze(result.ast)
        assert len(report.branch_nodes) == 1
        assert report.branch_nodes[0].condition_text == "X = Y"
