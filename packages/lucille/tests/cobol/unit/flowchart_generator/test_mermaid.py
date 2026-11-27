"""Flowchart generator: ids, edge labels, options and the Mermaid generator."""

from __future__ import annotations

import re

from lucille.cobol.analysis.program_flow import (
    FlowEdge,
    FlowEdgeType,
    ProgramFlowReport,
)
from lucille.cobol.generators.flowchart import (
    FlowchartOptions,
    MermaidFlowchartGenerator,
    _sanitize_id,
    _short_edge_label,
)
from tests.cobol.unit.flowchart_generator._helpers import (
    _call_report,
    _goto_report,
    _loc,
    _loop_report,
    _para,
    _simple_report,
    _unreachable_report,
)

# ---------------------------------------------------------------------------
# _sanitize_id
# ---------------------------------------------------------------------------


class TestSanitizeId:
    def test_plain_name(self) -> None:
        assert _sanitize_id("MAIN_LOGIC") == "MAIN_LOGIC"

    def test_hyphens_replaced(self) -> None:
        result = _sanitize_id("MAIN-LOGIC")
        assert "-" not in result
        assert re.fullmatch(r"[A-Za-z0-9_]+", result)

    def test_digit_prefix(self) -> None:
        result = _sanitize_id("1ST-PARA")
        assert result.startswith("N_")

    def test_spaces_replaced(self) -> None:
        result = _sanitize_id("MY PARA")
        assert " " not in result

    def test_empty_string(self) -> None:
        result = _sanitize_id("")
        assert result == "N_UNKNOWN"


# ---------------------------------------------------------------------------
# _short_edge_label
# ---------------------------------------------------------------------------


class TestShortEdgeLabel:
    def test_goto_label(self) -> None:
        assert _short_edge_label("GOTO") == "GO TO"

    def test_perform_label(self) -> None:
        assert _short_edge_label("PERFORM") == "PERFORM"

    def test_call_label(self) -> None:
        assert _short_edge_label("CALL") == "CALL"

    def test_unknown_passthrough(self) -> None:
        assert _short_edge_label("WEIRD_TYPE") == "WEIRD_TYPE"


# ---------------------------------------------------------------------------
# FlowchartOptions
# ---------------------------------------------------------------------------


class TestFlowchartOptions:
    def test_defaults(self) -> None:
        opts = FlowchartOptions()
        assert opts.show_statement_counts is True
        assert opts.show_edge_labels is True
        assert opts.show_fall_through is False
        assert opts.show_unreachable is True
        assert opts.show_external_calls is True

    def test_custom(self) -> None:
        opts = FlowchartOptions(show_fall_through=True, show_unreachable=False)
        assert opts.show_fall_through is True
        assert opts.show_unreachable is False


# ---------------------------------------------------------------------------
# MermaidFlowchartGenerator
# ---------------------------------------------------------------------------


class TestMermaidFlowchartGenerator:
    def _gen(self, report: ProgramFlowReport, **kw: object) -> str:
        return MermaidFlowchartGenerator().generate(report, FlowchartOptions(**kw))  # type: ignore[arg-type]

    # -- basic structure -------------------------------------------------

    def test_starts_with_program_header_then_flowchart_td(self) -> None:
        out = self._gen(_simple_report())
        lines = out.splitlines()
        assert lines[0].startswith("%% Program: ")
        assert lines[1] == "flowchart TD"

    def test_classdef_entry_present(self) -> None:
        out = self._gen(_simple_report())
        assert "classDef entry" in out

    def test_classdef_exit_present(self) -> None:
        out = self._gen(_simple_report())
        assert "classDef exit" in out

    def test_classdef_unreachable_present(self) -> None:
        out = self._gen(_simple_report())
        assert "classDef unreachable" in out

    def test_classdef_external_present(self) -> None:
        out = self._gen(_simple_report())
        assert "classDef external" in out

    # -- nodes -----------------------------------------------------------

    def test_entry_node_present(self) -> None:
        out = self._gen(_simple_report())
        assert "MAIN_LOGIC" in out or "MAIN-LOGIC" in out.replace("-", "_")

    def test_node_id_sanitized(self) -> None:
        out = self._gen(_simple_report())
        # Hyphens must not appear as raw node IDs — they should be sanitized
        lines = [line for line in out.splitlines() if "MAIN_LOGIC" in line]
        assert lines, "Expected sanitized node ID MAIN_LOGIC"

    def test_entry_node_annotated(self) -> None:
        out = self._gen(_simple_report())
        assert "class MAIN_LOGIC entry" in out

    def test_exit_node_annotated(self) -> None:
        out = self._gen(_simple_report())
        assert "class PROCESS_RECORD exit" in out

    def test_statement_count_in_label(self) -> None:
        out = self._gen(_simple_report(), show_statement_counts=True)
        assert "stmts" in out

    def test_statement_count_hidden(self) -> None:
        out = self._gen(_simple_report(), show_statement_counts=False)
        assert "stmts" not in out

    # -- edges -----------------------------------------------------------

    def test_perform_edge_present(self) -> None:
        out = self._gen(_simple_report())
        # There should be an arrow between the two sanitized node IDs
        assert "MAIN_LOGIC" in out and "PROCESS_RECORD" in out

    def test_goto_uses_thick_arrow(self) -> None:
        out = self._gen(_goto_report())
        assert "==>" in out

    def test_fall_through_hidden_by_default(self) -> None:
        out = self._gen(_goto_report())
        assert "fall-through" not in out
        # The dashed arrow should not appear when show_fall_through=False
        assert "-..->" not in out and "-.->" not in out

    def test_fall_through_shown_when_enabled(self) -> None:
        out = self._gen(_goto_report(), show_fall_through=True)
        assert "-.->" in out or "-..->" in out

    def test_loop_annotation(self) -> None:
        out = self._gen(_loop_report())
        assert "loop" in out.lower()

    def test_perform_until_condition_label(self) -> None:
        out = self._gen(_loop_report())
        assert "PERFORM UNTIL WS-EOF-SW = 'Y'" in out

    def test_loop_label_with_parens_is_quoted(self) -> None:
        """Regression guard for a Mermaid parse error: an unquoted "(" inside
        a `|label|` is read by Mermaid's flowchart lexer as the start of a
        round-node shape, not literal text. The "(loop)" suffix must be
        wrapped in quotes so it survives as plain label text."""
        out = self._gen(_loop_report())
        assert "-->|\"PERFORM UNTIL WS-EOF-SW = 'Y' (loop)\"|" in out

    # -- external calls --------------------------------------------------

    def test_external_call_node_created(self) -> None:
        out = self._gen(_call_report())
        assert "EXT_EXTPGM" in out

    def test_call_dynamic_edge_label_with_parens_is_quoted(self) -> None:
        """Same class of bug as test_loop_label_with_parens_is_quoted, but
        via CALL_DYNAMIC's static "CALL (dynamic)" label instead of the
        loop-derived one -- covers the case with edge.is_loop=False."""
        nodes = [_para("CALL-PARA", entry=True, exit_=True, stmt_count=1)]
        edges = [
            FlowEdge(
                source="CALL-PARA",
                target="EXTPGM",
                edge_type=FlowEdgeType.CALL_DYNAMIC,
                location=_loc(),
            )
        ]
        report = ProgramFlowReport(
            program_name="CALL-DYNAMIC-PROG",
            nodes=nodes,
            edges=edges,
            entry_points=["CALL-PARA"],
            exit_points=["CALL-PARA"],
            external_calls=[{"target": "EXTPGM", "location": _loc().to_dict()}],
        )
        out = MermaidFlowchartGenerator().generate(report)
        assert '-->|"CALL (dynamic)"|' in out

    def test_external_call_class_annotated(self) -> None:
        out = self._gen(_call_report())
        assert "class EXT_EXTPGM external" in out

    def test_external_calls_hidden_when_disabled(self) -> None:
        out = self._gen(_call_report(), show_external_calls=False)
        assert "EXT_EXTPGM" not in out

    # -- unreachable nodes -----------------------------------------------

    def test_unreachable_annotated(self) -> None:
        out = self._gen(_unreachable_report())
        assert "class DEAD_CODE unreachable" in out

    def test_unreachable_hidden_when_disabled(self) -> None:
        out = self._gen(_unreachable_report(), show_unreachable=False)
        assert "DEAD_CODE" not in out

    # -- empty report ----------------------------------------------------

    def test_empty_report(self) -> None:
        report = ProgramFlowReport(program_name="EMPTY")
        out = self._gen(report)
        assert "flowchart TD" in out
        assert "No procedures found" in out

    # -- default options (no explicit options arg) -----------------------

    def test_no_options_arg(self) -> None:
        out = MermaidFlowchartGenerator().generate(_simple_report())
        assert "flowchart TD" in out

    # -- edge linkStyle (recursion / GO TO) -------------------------------

    def test_perform_recursion_edge_gets_linkstyle(self) -> None:
        nodes = [
            _para("A", entry=True, stmt_count=1),
            _para("B", stmt_count=1),
        ]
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
            cycles=[["A", "B"]],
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
        assert "linkStyle" in out

    def test_non_recursive_perform_edge_gets_no_linkstyle(self) -> None:
        out = self._gen(_simple_report())
        assert "linkStyle" not in out

    def test_goto_edge_gets_linkstyle(self) -> None:
        out = self._gen(_goto_report())
        assert "linkStyle" in out

    # -- exit-statement terminal nodes ------------------------------------

    def test_stop_run_renders_terminal_node(self) -> None:
        node = _para("MAIN-LOGIC", entry=True, exit_=True, stmt_count=2)
        node.exit_statement_kind = "STOP RUN"
        node.exit_statement_location = _loc(line=42)
        report = ProgramFlowReport(
            program_name="TERM-PROG",
            nodes=[node],
            entry_points=["MAIN-LOGIC"],
        )
        out = self._gen(report)
        assert "STOP RUN" in out
        assert "42" in out
        assert "MAIN_LOGIC_EXIT" in out
        assert "MAIN_LOGIC --> MAIN_LOGIC_EXIT" in out
        assert "classDef terminal" in out

    def test_no_exit_statement_no_terminal_node(self) -> None:
        out = self._gen(_simple_report())
        assert "_EXIT" not in out

    def test_terminal_node_hidden_when_unreachable_and_disabled(self) -> None:
        report = _unreachable_report()
        dead = next(n for n in report.nodes if n.name == "DEAD-CODE")
        dead.exit_statement_kind = "STOP RUN"
        dead.exit_statement_location = _loc(line=99)
        out = self._gen(report, show_unreachable=False)
        assert "_EXIT" not in out

    def test_terminal_id_does_not_collide_with_real_exit_paragraph(self) -> None:
        """Regression guard: a paragraph named '9000-TERM' with a GOBACK gets
        a synthetic '..._EXIT' terminal node, but a program can also contain
        a REAL paragraph literally named '9000-TERM-EXIT' (the common
        PERFORM X THRU X-EXIT idiom). Both must render as distinct nodes,
        not silently merge."""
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
        # The real paragraph keeps its own sanitized id.
        assert "N_9000_TERM_EXIT[" in out
        # The synthetic terminal node must use a DIFFERENT id.
        assert "N_9000_TERM_EXIT(((" not in out
        assert "N_9000_TERM_FLOWEXIT" in out
        assert "N_9000_TERM --> N_9000_TERM_FLOWEXIT" in out

    def test_linkstyle_index_skips_hidden_edges_correctly(self) -> None:
        """A skipped (hidden) edge before a styled edge must not consume a
        linkStyle index -- the first EMITTED, styled edge must be linkStyle 0,
        not linkStyle 1."""
        nodes = [
            _para("A", entry=True, stmt_count=1),
            _para("B", stmt_count=1),
        ]
        edges = [
            # Skipped since show_fall_through defaults to False; must NOT
            # consume a linkStyle index.
            FlowEdge(
                source="A",
                target="B",
                edge_type=FlowEdgeType.FALL_THROUGH,
                location=_loc(),
            ),
            # First (and only) EMITTED edge -- must get linkStyle 0.
            FlowEdge(
                source="A", target="B", edge_type=FlowEdgeType.PERFORM, location=_loc()
            ),
        ]
        report = ProgramFlowReport(
            program_name="SKIP-PROG",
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
        assert "linkStyle 0 " in out
        assert "linkStyle 1" not in out

    def test_linkstyle_index_accounts_for_terminal_node_links(self) -> None:
        """Regression guard for the critical composition bug: a report with
        BOTH a terminal-node link (emitted by the exit-statement loop, which
        runs BEFORE the edges loop) AND a PERFORM_RECURSION-cycle edge.
        Mermaid's `linkStyle N` addresses links by definition order across
        the WHOLE diagram, so the recursion edge's linkStyle index must be
        offset by the number of terminal-node links already emitted --
        not start counting from 0 as if the edges loop were the only
        link-emitting loop in the diagram."""
        nodes = [
            _para("A", entry=True, stmt_count=1),
            _para("B", stmt_count=1),
            _para("C", stmt_count=1),
            _para("TERM", exit_=True, stmt_count=1),
        ]
        nodes[3].exit_statement_kind = "STOP RUN"
        nodes[3].exit_statement_location = _loc(line=50)
        edges = [
            # Non-recursion edge -- edges-loop position 0. (A, C) is not part
            # of the (A, B) cycle below, so it must NOT get a linkStyle.
            FlowEdge(
                source="A", target="C", edge_type=FlowEdgeType.PERFORM, location=_loc()
            ),
            # Recursion edge -- edges-loop position 1. (A, B) closes the
            # cycle below and must get styled.
            FlowEdge(
                source="A", target="B", edge_type=FlowEdgeType.PERFORM, location=_loc()
            ),
        ]
        report = ProgramFlowReport(
            program_name="COMPOSITION-PROG",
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
        lines = out.splitlines()
        arrow_lines = [line for line in lines if "-->" in line]
        # Expected definition order: [0] TERM --> TERM_EXIT (terminal link,
        # emitted before the edges loop), [1] A --> C (edges-loop position
        # 0, unstyled), [2] A --> B (edges-loop position 1, the recursion
        # edge that must get styled).
        assert len(arrow_lines) == 3
        assert "TERM --> TERM_EXIT" in arrow_lines[0]
        assert "A --> C" in arrow_lines[1]
        assert "A --> B" in arrow_lines[2]
        # terminal_link_count (1) + edges-loop position of the recursion
        # edge (1) == 2 -- linkStyle 2 must reference arrow_lines[2].
        expected_index = 1 + 1
        assert f"linkStyle {expected_index} " in out
        # And no OTHER linkStyle line is emitted for this scenario (the
        # non-recursion A --> C edge must not be styled).
        linkstyle_lines = [
            line for line in lines if line.strip().startswith("linkStyle")
        ]
        assert len(linkstyle_lines) == 1

    def test_thru_range_renders_as_badge_not_second_arrow(self) -> None:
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
            program_name="THRU-PROG",
            nodes=nodes,
            edges=edges,
            entry_points=["A"],
        )
        out = self._gen(report)
        assert "[THRU 3]" in out
        # Exactly one arrow from A to D-range's entry (B), not a second
        # A -> D arrow duplicating the same span.
        # The PERFORM_THRU edge (A -> D) is skipped by the endswith("_THRU") filter.
        assert "A --> D" not in out
        # The badge should be on the A -> B edge
        assert 'A -->|"[THRU 3]"| B' in out

    def test_sort_input_procedure_thru_range_renders_as_badge(self) -> None:
        """Regression guard: SORT/MERGE THRU ranges must not vanish -- the
        base SORT_INPUT_PROCEDURE edge (not just the *_THRU edge) now carries
        thru_target/range_members, matching the PERFORM THRU pattern above."""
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
            program_name="SORT-THRU-PROG",
            nodes=nodes,
            edges=edges,
            entry_points=["A"],
        )
        out = self._gen(report)
        assert "[THRU 3]" in out
        assert "A --> D" not in out
        assert 'A -->|"SORT INPUT [THRU 3]"| B' in out
