"""Flowchart generator: DOT output, branch nodes and Mermaid/DOT parity."""

from __future__ import annotations

from typing import Any

from lucille.cobol.analysis.program_flow import (
    FlowEdge,
    FlowEdgeType,
    ProgramFlowReport,
)
from lucille.cobol.generators.flowchart import (
    DotFlowchartGenerator,
    FlowchartOptions,
    MermaidFlowchartGenerator,
)
from tests.cobol.unit.flowchart_generator._helpers import (
    _call_report,
    _eval_branch_report,
    _goto_report,
    _if_branch_report,
    _loc,
    _loop_report,
    _para,
    _simple_report,
    _unreachable_report,
)

# ---------------------------------------------------------------------------
# DotFlowchartGenerator
# ---------------------------------------------------------------------------


class TestDotFlowchartGenerator:
    def _gen(self, report: ProgramFlowReport, **kw: object) -> str:
        return DotFlowchartGenerator().generate(report, FlowchartOptions(**kw))  # type: ignore[arg-type]

    # -- basic structure -------------------------------------------------

    def test_starts_with_digraph(self) -> None:
        out = self._gen(_simple_report())
        assert out.startswith("digraph")

    def test_program_name_in_header(self) -> None:
        out = self._gen(_simple_report())
        assert "TEST-PROG" in out or "TEST_PROG" in out

    def test_rankdir_tb(self) -> None:
        out = self._gen(_simple_report())
        assert "rankdir" in out and "TB" in out

    def test_closing_brace(self) -> None:
        out = self._gen(_simple_report())
        assert out.strip().endswith("}")

    # -- nodes -----------------------------------------------------------

    def test_entry_node_color(self) -> None:
        out = self._gen(_simple_report())
        # Entry nodes get the entry colour
        assert "#2d6a4f" in out or "entry" in out.lower()

    def test_exit_node_color(self) -> None:
        out = self._gen(_simple_report())
        assert "#c1121f" in out or "exit" in out.lower()

    def test_node_shape_box(self) -> None:
        out = self._gen(_simple_report())
        assert "box" in out

    def test_statement_count_in_label(self) -> None:
        out = self._gen(_simple_report(), show_statement_counts=True)
        assert "stmts" in out

    # -- edges -----------------------------------------------------------

    def test_goto_edge_penwidth(self) -> None:
        out = self._gen(_goto_report())
        assert "penwidth" in out

    def test_fall_through_hidden_by_default(self) -> None:
        out = self._gen(_goto_report())
        assert "fall-through" not in out
        # The FALL_THROUGH edge itself (SECTION_B -> END_PARA) must not be
        # rendered when hidden. Note "dashed" alone is no longer a reliable
        # signal here: the GOTO edge (SECTION_A -> SECTION_B) legitimately
        # gets style="dashed" from the Task 7 GOTO color/style treatment.
        assert "SECTION_B -> END_PARA" not in out

    def test_fall_through_shown_when_enabled(self) -> None:
        out = self._gen(_goto_report(), show_fall_through=True)
        assert "SECTION_B -> END_PARA" in out
        assert "dashed" in out

    def test_loop_edge_color(self) -> None:
        out = self._gen(_loop_report())
        assert "darkorange" in out

    def test_perform_until_condition_label(self) -> None:
        out = self._gen(_loop_report())
        assert "label=\"PERFORM UNTIL WS-EOF-SW = 'Y' (loop)\"" in out

    # -- external calls --------------------------------------------------

    def test_external_call_node_created(self) -> None:
        out = self._gen(_call_report())
        assert "EXT_EXTPGM" in out or "EXTPGM" in out

    def test_external_calls_hidden_when_disabled(self) -> None:
        out = self._gen(_call_report(), show_external_calls=False)
        assert "EXT_EXTPGM" not in out

    # -- unreachable nodes -----------------------------------------------

    def test_unreachable_color(self) -> None:
        out = self._gen(_unreachable_report())
        assert "#adb5bd" in out or "unreachable" in out.lower()

    def test_unreachable_hidden_when_disabled(self) -> None:
        out = self._gen(_unreachable_report(), show_unreachable=False)
        assert "DEAD_CODE" not in out

    # -- empty report ----------------------------------------------------

    def test_empty_report(self) -> None:
        report = ProgramFlowReport(program_name="EMPTY")
        out = self._gen(report)
        assert "digraph" in out

    # -- default options -------------------------------------------------

    def test_no_options_arg(self) -> None:
        out = DotFlowchartGenerator().generate(_simple_report())
        assert "digraph" in out


# ---------------------------------------------------------------------------
# TestMermaidBranchNodes
# ---------------------------------------------------------------------------


class TestMermaidBranchNodes:
    """Branch-node rendering in MermaidFlowchartGenerator."""

    def _gen(self, report: ProgramFlowReport, **kw: object) -> str:
        return MermaidFlowchartGenerator().generate(report, FlowchartOptions(**kw))  # type: ignore[arg-type]

    # -- classDef emission -----------------------------------------------

    def test_classdef_branch_always_present(self) -> None:
        """The branch classDef is always emitted, even without branch nodes."""
        out = self._gen(_simple_report())
        assert "classDef branch" in out

    def test_classdef_arm_always_present(self) -> None:
        """The arm classDef is always emitted, even without branch nodes."""
        out = self._gen(_simple_report())
        assert "classDef arm" in out

    def test_classdef_branch_colors(self) -> None:
        out = self._gen(_simple_report())
        assert "classDef branch fill:#ffd60a" in out

    def test_classdef_arm_colors(self) -> None:
        out = self._gen(_simple_report())
        assert "classDef arm fill:#caf0f8" in out

    # -- IF branch node (diamond) ----------------------------------------

    def test_branch_node_rendered_as_diamond(self) -> None:
        out = self._gen(_if_branch_report())
        assert 'MAIN_LOGIC__IF_1{"[IF] COMPARISON"}' in out

    def test_branch_node_css_class(self) -> None:
        out = self._gen(_if_branch_report())
        assert "class MAIN_LOGIC__IF_1 branch" in out

    # -- arm nodes (rectangle) -------------------------------------------

    def test_arm_nodes_rendered(self) -> None:
        out = self._gen(_if_branch_report())
        assert 'MAIN_LOGIC__IF_1__THEN["THEN"]' in out
        assert 'MAIN_LOGIC__IF_1__ELSE["ELSE"]' in out

    def test_arm_nodes_css_class(self) -> None:
        out = self._gen(_if_branch_report())
        assert "class MAIN_LOGIC__IF_1__THEN arm" in out
        assert "class MAIN_LOGIC__IF_1__ELSE arm" in out

    # -- edge labels for IF branches ------------------------------------

    def test_if_then_edge_label(self) -> None:
        out = self._gen(_if_branch_report())
        assert '-->|"THEN"|' in out

    def test_if_else_edge_label(self) -> None:
        out = self._gen(_if_branch_report())
        assert '-->|"ELSE"|' in out

    # -- EVALUATE branch -------------------------------------------------

    def test_evaluate_diamond_label(self) -> None:
        out = self._gen(_eval_branch_report())
        assert 'MAIN_LOGIC__EVAL_1{"[EVALUATE] WS-VAR"}' in out

    def test_evaluate_when_edge_label_from_condition(self) -> None:
        """EVALUATE_WHEN edge uses edge.condition when set."""
        out = self._gen(_eval_branch_report())
        assert '-->|"WHEN 1"|' in out

    def test_evaluate_when_other_edge_label_fallback(self) -> None:
        """EVALUATE_WHEN_OTHER falls back to _short_edge_label when condition is None."""
        out = self._gen(_eval_branch_report())
        assert '-->|"WHEN OTHER"|' in out

    # -- absence guard ----------------------------------------------------

    def test_no_branch_nodes_no_diamond(self) -> None:
        """Without branch nodes, no diamond syntax appears."""
        out = self._gen(_simple_report())
        assert '{"' not in out


# ---------------------------------------------------------------------------
# TestDotBranchNodes
# ---------------------------------------------------------------------------


class TestDotBranchNodes:
    """Branch-node rendering in DotFlowchartGenerator."""

    def _gen(self, report: ProgramFlowReport, **kw: object) -> str:
        return DotFlowchartGenerator().generate(report, FlowchartOptions(**kw))  # type: ignore[arg-type]

    # -- IF branch node (diamond) ----------------------------------------

    def test_branch_node_diamond_shape(self) -> None:
        out = self._gen(_if_branch_report())
        assert "shape=diamond" in out

    def test_branch_node_fill_color(self) -> None:
        out = self._gen(_if_branch_report())
        assert 'fillcolor="#ffd60a"' in out

    def test_branch_node_label(self) -> None:
        out = self._gen(_if_branch_report())
        assert 'label="[IF] COMPARISON"' in out

    # -- arm nodes (box) --------------------------------------------------

    def test_arm_node_box_shape(self) -> None:
        out = self._gen(_if_branch_report())
        assert "shape=box" in out

    def test_arm_node_fill_color(self) -> None:
        out = self._gen(_if_branch_report())
        assert 'fillcolor="#caf0f8"' in out

    def test_arm_node_label(self) -> None:
        out = self._gen(_if_branch_report())
        assert 'label="THEN"' in out
        assert 'label="ELSE"' in out

    # -- edge labels for IF branches ------------------------------------

    def test_if_then_edge_label(self) -> None:
        out = self._gen(_if_branch_report())
        assert "MAIN_LOGIC__IF_1 -> MAIN_LOGIC__IF_1__THEN" in out
        assert 'label="THEN"' in out

    def test_if_else_edge_label(self) -> None:
        out = self._gen(_if_branch_report())
        assert "MAIN_LOGIC__IF_1 -> MAIN_LOGIC__IF_1__ELSE" in out
        assert 'label="ELSE"' in out

    # -- EVALUATE branch -------------------------------------------------

    def test_evaluate_branch_node_label(self) -> None:
        out = self._gen(_eval_branch_report())
        assert 'label="[EVALUATE] WS-VAR"' in out

    def test_evaluate_when_edge_label_from_condition(self) -> None:
        """EVALUATE_WHEN edge uses edge.condition when set."""
        out = self._gen(_eval_branch_report())
        assert 'label="WHEN 1"' in out

    def test_evaluate_when_other_edge_label_fallback(self) -> None:
        """EVALUATE_WHEN_OTHER falls back to _short_edge_label when condition is None."""
        out = self._gen(_eval_branch_report())
        assert 'label="WHEN OTHER"' in out

    # -- absence guard ----------------------------------------------------

    def test_no_branch_nodes_no_diamond_shape(self) -> None:
        """Without branch nodes, no diamond shapes appear."""
        out = self._gen(_simple_report())
        assert "shape=diamond" not in out


# ---------------------------------------------------------------------------
# TestDotFlowchartParity
# ---------------------------------------------------------------------------


class TestDotFlowchartParity:
    """DotFlowchartGenerator parity with the Mermaid recursion/GOTO/exit/THRU
    styling added in Tasks 4-6."""

    def _gen(self, report: ProgramFlowReport, **opts: Any) -> str:
        return DotFlowchartGenerator().generate(report, FlowchartOptions(**opts))

    def test_perform_recursion_edge_gets_orange_color(self) -> None:
        nodes = [_para("A", entry=True, stmt_count=1), _para("B", stmt_count=1)]
        edges = [
            FlowEdge(
                source="A", target="B", edge_type=FlowEdgeType.PERFORM, location=_loc()
            ),
            FlowEdge(
                source="B", target="A", edge_type=FlowEdgeType.PERFORM, location=_loc()
            ),
        ]
        report = ProgramFlowReport(
            program_name="RECUR-PROG",
            nodes=nodes,
            edges=edges,
            entry_points=["A"],
            cycle_details=[
                {
                    "nodes": ["A", "B"],
                    "kind": "PERFORM_RECURSION",
                    "length": 2,
                    "self_recursive": False,
                    "edge_types": ["PERFORM"],
                }
            ],
        )
        out = self._gen(report)
        assert "#e0a800" in out

    def test_goto_edge_gets_magenta_color(self) -> None:
        out = self._gen(_goto_report())
        assert "#d6336c" in out

    def test_stop_run_renders_doublecircle_terminal_node(self) -> None:
        node = _para("MAIN-LOGIC", entry=True, exit_=True, stmt_count=2)
        node.exit_statement_kind = "STOP RUN"
        node.exit_statement_location = _loc(line=42)
        report = ProgramFlowReport(
            program_name="TERM-PROG",
            nodes=[node],
            entry_points=["MAIN-LOGIC"],
        )
        out = self._gen(report)
        assert "shape=doublecircle" in out
        assert "STOP RUN" in out and "42" in out

    def test_thru_range_renders_as_dot_label_badge(self) -> None:
        nodes = [
            _para("A", entry=True, stmt_count=1),
            _para("B", stmt_count=1),
            _para("C", stmt_count=1),
            _para("D", exit_=True, stmt_count=1),
        ]
        edges = [
            FlowEdge(
                source="A",
                target="B",
                edge_type=FlowEdgeType.PERFORM,
                location=_loc(),
                thru_target="D",
                range_members=["B", "C", "D"],
            ),
            FlowEdge(
                source="A",
                target="D",
                edge_type=FlowEdgeType.PERFORM_THRU,
                location=_loc(),
                thru_target="D",
                range_members=["B", "C", "D"],
            ),
        ]
        report = ProgramFlowReport(
            program_name="THRU-PROG", nodes=nodes, edges=edges, entry_points=["A"]
        )
        out = self._gen(report)
        assert "[THRU 3]" in out
        assert "A -> D" not in out

    def test_sort_input_procedure_thru_range_renders_as_dot_badge(self) -> None:
        """Same regression guard as the Mermaid test above, for DOT output."""
        nodes = [
            _para("A", entry=True, stmt_count=1),
            _para("B", stmt_count=1),
            _para("C", stmt_count=1),
            _para("D", exit_=True, stmt_count=1),
        ]
        edges = [
            FlowEdge(
                source="A",
                target="B",
                edge_type=FlowEdgeType.SORT_INPUT_PROCEDURE,
                location=_loc(),
                thru_target="D",
                range_members=["B", "C", "D"],
            ),
            FlowEdge(
                source="A",
                target="D",
                edge_type=FlowEdgeType.SORT_INPUT_PROCEDURE_THRU,
                location=_loc(),
                thru_target="D",
                range_members=["B", "C", "D"],
            ),
        ]
        report = ProgramFlowReport(
            program_name="SORT-THRU-PROG", nodes=nodes, edges=edges, entry_points=["A"]
        )
        out = self._gen(report)
        assert "[THRU 3]" in out
        assert "A -> D" not in out

    # -- negative cases (mirroring TestMermaidFlowchartGenerator) --------

    def test_no_exit_statement_no_terminal_node(self) -> None:
        out = self._gen(_simple_report())
        assert "shape=doublecircle" not in out

    def test_terminal_node_hidden_when_unreachable_and_disabled(self) -> None:
        report = _unreachable_report()
        dead = next(n for n in report.nodes if n.name == "DEAD-CODE")
        dead.exit_statement_kind = "STOP RUN"
        dead.exit_statement_location = _loc(line=99)
        out = self._gen(report, show_unreachable=False)
        assert "shape=doublecircle" not in out

    def test_terminal_id_does_not_collide_with_real_exit_paragraph(self) -> None:
        """DOT parity with the Mermaid collision-disambiguation test above."""
        term = _para("9000-TERM", entry=True, exit_=True, stmt_count=1)
        term.exit_statement_kind = "GOBACK"
        term.exit_statement_location = _loc(line=20)
        real_exit_para = _para("9000-TERM-EXIT", stmt_count=1)
        report = ProgramFlowReport(
            program_name="COLLIDE-PROG",
            nodes=[term, real_exit_para],
            entry_points=["9000-TERM"],
        )
        out = self._gen(report)
        # The real paragraph keeps its own sanitized id and box shape.
        assert 'N_9000_TERM_EXIT [label="9000-TERM-EXIT' in out
        # The synthetic terminal node must use a DIFFERENT id.
        assert "N_9000_TERM_FLOWEXIT" in out
        assert "shape=doublecircle" in out
        assert "N_9000_TERM -> N_9000_TERM_FLOWEXIT;" in out

    def test_non_recursive_perform_edge_gets_no_color(self) -> None:
        out = self._gen(_simple_report())
        assert "#e0a800" not in out
        assert "#d6336c" not in out
