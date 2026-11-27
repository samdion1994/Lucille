"""Flowchart generator: label fidelity, DOT keyword ids, hidden unreachable nodes and id collisions."""

from __future__ import annotations

import re

from lucille.cobol.analysis.program_flow import (
    BranchArm,
    BranchNode,
    FlowEdge,
    FlowEdgeType,
    ProgramFlowAnalyzer,
    ProgramFlowReport,
)
from lucille.cobol.generators.flowchart import (
    DotFlowchartGenerator,
    FlowchartOptions,
    MermaidFlowchartGenerator,
    _short_edge_label,
)
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.flowchart_generator._helpers import (
    _call_report,
    _eval_branch_report,
    _if_branch_report,
    _loc,
    _para,
    _simple_report,
)

# ---------------------------------------------------------------------------
# TestLabelFidelity -- ASCII-only output, </> escaping, arm summaries
# ---------------------------------------------------------------------------


def _exit_terminal_report() -> ProgramFlowReport:
    node = _para("MAIN-LOGIC", entry=True, exit_=True, stmt_count=2)
    node.exit_statement_kind = "GOBACK"
    node.exit_statement_location = _loc(line=118)
    return ProgramFlowReport(
        program_name="TERM-PROG",
        nodes=[node],
        entry_points=["MAIN-LOGIC"],
        edges=[
            FlowEdge(
                source="MAIN-LOGIC",
                target="MAIN-LOGIC",
                edge_type=FlowEdgeType.GOTO_DEPENDING,
                location=_loc(),
            )
        ],
    )


def _gt_condition_report(*, else_count: int = 1) -> ProgramFlowReport:
    """IF branch whose condition text carries comparison operators."""
    then_arm = BranchArm(
        arm_id="MAIN-LOGIC__IF_1__THEN",
        arm_type="THEN",
        label="THEN",
        statement_count=3,
        summary="MOVE 8 TO RETURN-CODE",
    )
    else_arm = BranchArm(
        arm_id="MAIN-LOGIC__IF_1__ELSE",
        arm_type="ELSE",
        label="ELSE",
        statement_count=else_count,
        summary="MOVE ZERO TO RETURN-CODE" if else_count else None,
    )
    bn = BranchNode(
        node_id="MAIN-LOGIC__IF_1",
        branch_type="IF",
        parent_proc="MAIN-LOGIC",
        location=_loc(),
        condition_text="WS-PURGE-ERRORS > ZERO",
        arms=[then_arm, else_arm],
    )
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
        program_name="GT-PROG",
        nodes=[_para("MAIN-LOGIC", entry=True, exit_=True, stmt_count=5)],
        edges=edges,
        entry_points=["MAIN-LOGIC"],
        exit_points=["MAIN-LOGIC"],
        branch_nodes=[bn],
    )


class TestMermaidLabelFidelity:
    def _gen(self, report: ProgramFlowReport) -> str:
        return MermaidFlowchartGenerator().generate(report)

    # -- ASCII-only output (Windows cp1252 stdout vs UTF-8 consumers) -----

    def test_output_is_ascii_only(self) -> None:
        out = self._gen(_exit_terminal_report())
        out.encode("ascii")  # raises UnicodeEncodeError on any stray char

    def test_exit_terminal_label_uses_ascii_separator(self) -> None:
        out = self._gen(_exit_terminal_report())
        assert '((("GOBACK @ 118")))' in out

    def test_goto_depending_label_uses_ascii_ellipsis(self) -> None:
        assert _short_edge_label("GOTO_DEPENDING") == "GO TO ... DEPENDING"

    # -- </> escaping (Mermaid v11 swallows bare ">" in labels) -----------

    def test_condition_gt_escaped_as_entity(self) -> None:
        out = self._gen(_gt_condition_report())
        assert '{"[IF] WS-PURGE-ERRORS #gt; ZERO"}' in out
        assert "> ZERO" not in out

    def test_condition_lt_and_not_equal_escaped(self) -> None:
        report = _gt_condition_report()
        report.branch_nodes[0].condition_text = "CUST-IO-STATUS <> WS-TARGET"
        out = self._gen(report)
        assert "#lt;#gt; WS-TARGET" in out

    def test_double_quotes_become_apostrophes(self) -> None:
        """Not #quot;: that entity is NOT decoded on Mermaid's SVG-text label
        path and renders as literal &quot; (unlike #lt;/#gt;, which are).
        These are display-only labels, and 'Y' is how the COBOL read anyway."""
        report = _gt_condition_report()
        report.branch_nodes[0].condition_text = 'WS-EOF-SW = "Y"'
        report.branch_nodes[0].arms[0].summary = 'MOVE "ACTIVE" TO WS-STATE'
        out = self._gen(report)
        assert "[IF] WS-EOF-SW = 'Y'" in out
        assert "MOVE 'ACTIVE' TO WS-STATE" in out
        assert "#quot;" not in out

    def test_edge_label_condition_escaped(self) -> None:
        report = _gt_condition_report()
        report.edges.append(
            FlowEdge(
                source="MAIN-LOGIC",
                target="MAIN-LOGIC",
                edge_type=FlowEdgeType.PERFORM,
                location=_loc(),
                condition="WS-COUNT > 10",
            )
        )
        out = self._gen(report)
        assert '|"PERFORM UNTIL WS-COUNT #gt; 10"|' in out

    # -- arm summaries ------------------------------------------------------

    def test_arm_box_shows_statement_summary(self) -> None:
        out = self._gen(_gt_condition_report())
        assert 'MAIN_LOGIC__IF_1__ELSE["MOVE ZERO TO RETURN-CODE"]' in out

    def test_arm_box_appends_more_marker(self) -> None:
        out = self._gen(_gt_condition_report())
        # "\\n" (a literal backslash-n in the emitted text) is Mermaid's
        # in-label line break, same convention _node_label already uses.
        assert 'MAIN_LOGIC__IF_1__THEN["MOVE 8 TO RETURN-CODE\\n+2 more"]' in out

    def test_arm_without_summary_keeps_keyword_label(self) -> None:
        out = self._gen(_if_branch_report())
        assert 'MAIN_LOGIC__IF_1__THEN["THEN"]' in out

    # -- empty IF arms dropped -------------------------------------------

    def test_empty_else_arm_and_edge_dropped(self) -> None:
        out = self._gen(_gt_condition_report(else_count=0))
        assert "MAIN_LOGIC__IF_1__ELSE" not in out
        assert '|"ELSE"|' not in out

    def test_empty_evaluate_when_arm_kept(self) -> None:
        report = _eval_branch_report()
        report.branch_nodes[0].arms[0].statement_count = 0
        out = self._gen(report)
        assert 'MAIN_LOGIC__EVAL_1__WHEN_1["WHEN 1"]' in out


class TestDotLabelFidelity:
    def _gen(self, report: ProgramFlowReport) -> str:
        return DotFlowchartGenerator().generate(report)

    def test_output_is_ascii_only(self) -> None:
        self._gen(_exit_terminal_report()).encode("ascii")

    def test_exit_terminal_label_uses_ascii_separator(self) -> None:
        assert "GOBACK @ 118" in self._gen(_exit_terminal_report())

    def test_arm_box_shows_summary_with_more_marker(self) -> None:
        out = self._gen(_gt_condition_report())
        assert 'label="MOVE 8 TO RETURN-CODE (+2 more)"' in out
        assert 'label="MOVE ZERO TO RETURN-CODE"' in out

    def test_empty_else_arm_and_edge_dropped(self) -> None:
        out = self._gen(_gt_condition_report(else_count=0))
        assert "MAIN_LOGIC__IF_1__ELSE" not in out

    def test_statement_count_line_break_is_a_dot_escape(self) -> None:
        """The node label's line break must reach the DOT source as ``\\n``
        (Graphviz's newline escape), not ``\\\\n``, which renders as a
        literal backslash followed by ``n``."""
        out = DotFlowchartGenerator().generate(
            _simple_report(), FlowchartOptions(show_statement_counts=True)
        )
        assert re.search(r'label="[A-Z0-9-]+\\n\(\d+ stmts\)"', out), out
        assert "\\\\n" not in out

    def test_edge_label_quote_and_backslash_are_escaped(self) -> None:
        """A PERFORM UNTIL condition holding a double quote (inside an
        apostrophe-delimited literal) used to be emitted raw into the edge's
        ``label="..."``, terminating the DOT string early."""
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. QPROG.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM READ-NEXT UNTIL WS-MSG = 'SAY "HI" \\'.
           STOP RUN.
       READ-NEXT.
           CONTINUE.
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        out = DotFlowchartGenerator().generate(
            ProgramFlowAnalyzer().analyze(result.ast)
        )
        edge = next(line for line in out.splitlines() if "UNTIL" in line)
        assert 'label="PERFORM UNTIL WS-MSG = \'SAY \\"HI\\" \\\\\' (loop)"' in edge
        # Every double quote inside the attribute list is either a delimiter
        # or escaped: an even number of unescaped quotes.
        assert len(re.findall(r'(?<!\\)"', edge)) % 2 == 0


class TestLabelFidelityEndToEnd:
    """Real parse -> analyze -> mermaid, pinning the ACCTPRG-style output the
    Program Flow webview renders."""

    _SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ACCTPRG.
       PROCEDURE DIVISION.
       3000-FINALIZE.
           IF WS-PURGE-ERRORS > ZERO
               MOVE 8 TO RETURN-CODE-X
           ELSE
               MOVE ZERO TO RETURN-CODE-X
           END-IF.
           GOBACK.
"""

    def _mermaid(self) -> str:
        result = parse(self._SOURCE, recovery=FAIL_FAST)
        report = ProgramFlowAnalyzer().analyze(result.ast)
        return MermaidFlowchartGenerator().generate(report)

    def test_condition_operator_survives_as_entity(self) -> None:
        assert "[IF] WS-PURGE-ERRORS #gt; ZERO" in self._mermaid()

    def test_arms_carry_statement_text(self) -> None:
        out = self._mermaid()
        assert '["MOVE 8 TO RETURN-CODE-X"]' in out
        assert '["MOVE ZERO TO RETURN-CODE-X"]' in out

    def test_output_ascii_only(self) -> None:
        self._mermaid().encode("ascii")


class TestDotKeywordIds:
    """A paragraph named after a DOT keyword (node/edge/graph/digraph/
    subgraph/strict, case-independent) must be emitted as a quoted ID: a
    bare ``NODE [label=...]`` is the default-node attribute statement and
    ``MAIN -> STRICT;`` does not parse at all."""

    _SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. KWPROG.
       PROCEDURE DIVISION.
       MAIN.
           PERFORM NODE
           PERFORM EDGE
           PERFORM GRAPH THRU STRICT
           STOP RUN.
       NODE.
           DISPLAY 'N'.
       EDGE.
           DISPLAY 'E'.
       GRAPH.
           DISPLAY 'G'.
       STRICT.
           DISPLAY 'S'
           GOBACK.
"""

    def _dot(self) -> str:
        result = parse(self._SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        report = ProgramFlowAnalyzer().analyze(result.ast)
        return DotFlowchartGenerator().generate(report)

    def test_keyword_node_statements_are_quoted(self) -> None:
        out = self._dot()
        for name in ("NODE", "EDGE", "GRAPH", "STRICT"):
            assert f'    "{name}" [label="{name}' in out
            assert not re.search(rf"^\s+{name} \[", out, re.MULTILINE)

    def test_keyword_edge_endpoints_are_quoted(self) -> None:
        out = self._dot()
        assert 'MAIN -> "NODE";' in out
        assert 'MAIN -> "EDGE";' in out
        assert 'MAIN -> "GRAPH" [label="[THRU 2]"];' in out
        assert '"STRICT" -> STRICT_EXIT;' in out

    def test_ordinary_ids_stay_bare(self) -> None:
        out = self._dot()
        assert "    MAIN [label=" in out
        assert "    STRICT_EXIT [label=" in out


class TestHiddenUnreachableStaysHidden:
    """``show_unreachable=False`` must drop an unreachable paragraph's
    outgoing edges, branch boxes and CALL-only external nodes too: an edge
    out of an undeclared node makes Mermaid and Graphviz re-create it as a
    bare, unstyled box."""

    _SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. HIDEPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 B PIC 9.
       PROCEDURE DIVISION.
       MAIN.
           PERFORM WORK
           STOP RUN.
       WORK.
           DISPLAY 'W'
           GOBACK.
       DEAD-ONE.
           IF B = 1 PERFORM WORK END-IF
           CALL 'DEADSUB'
           GO TO MAIN.
"""

    def _report(self) -> ProgramFlowReport:
        result = parse(self._SOURCE, recovery=FAIL_FAST)
        assert result.ast is not None
        report = ProgramFlowAnalyzer().analyze(result.ast)
        assert report.unreachable_nodes == ["DEAD-ONE"]
        return report

    def test_mermaid_hides_everything_owned_by_the_dead_paragraph(self) -> None:
        opts = FlowchartOptions(show_unreachable=False)
        out = MermaidFlowchartGenerator().generate(self._report(), opts)
        assert "DEAD_ONE" not in out
        assert "DEADSUB" not in out
        assert "MAIN --> WORK" in out
        # The dead GO TO link is gone, so no linkStyle points at it.
        assert "linkStyle" not in out

    def test_dot_hides_everything_owned_by_the_dead_paragraph(self) -> None:
        opts = FlowchartOptions(show_unreachable=False)
        out = DotFlowchartGenerator().generate(self._report(), opts)
        assert "DEAD_ONE" not in out
        assert "DEADSUB" not in out
        assert "MAIN -> WORK;" in out

    def test_shown_by_default(self) -> None:
        out = MermaidFlowchartGenerator().generate(self._report())
        assert "DEAD_ONE__IF_1" in out
        assert "EXT_DEADSUB" in out
        assert "DEAD_ONE ==>" in out


# ---------------------------------------------------------------------------
# #266: sanitized-id collisions must not merge distinct nodes
# ---------------------------------------------------------------------------

_COLLIDING_IDS_SRC = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. COLLIDE.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM A-B.
           PERFORM A_B.
           PERFORM EXT-SUBPGM.
           CALL 'SUBPGM'.
           CALL 'SUB-A'.
           CALL 'SUB_A'.
           GOBACK.
       A-B.
           DISPLAY 'DASH'.
       A_B.
           DISPLAY 'UNDERSCORE'.
       EXT-SUBPGM.
           DISPLAY 'PARA'.
"""


def _colliding_report() -> ProgramFlowReport:
    result = parse(_COLLIDING_IDS_SRC, recovery=FAIL_FAST, filename="COLLIDE.cbl")
    assert result.ast is not None
    return ProgramFlowAnalyzer().analyze(result.ast)


class TestIdCollisions:
    """Issue #266: ``A-B`` / ``A_B`` and paragraph ``EXT-SUBPGM`` / external
    ``SUBPGM`` used to share one sanitized id, silently merging the boxes."""

    @staticmethod
    def _mermaid_ids(out: str) -> dict[str, str]:
        """Declared node id -> its quoted label."""
        found: dict[str, str] = {}
        for m in re.finditer(r'^\s+(\w+)[\[\(]+"([^"]*)"', out, re.MULTILINE):
            found[m.group(1)] = m.group(2).split("\\n")[0]
        return found

    @staticmethod
    def _dot_ids(out: str) -> dict[str, str]:
        found: dict[str, str] = {}
        for m in re.finditer(r'^\s+(\w+) \[label="([^"]*)"', out, re.MULTILINE):
            found[m.group(1)] = m.group(2).split("\\n")[0]
        return found

    def _expected_labels(self, report: ProgramFlowReport) -> list[str]:
        externals = sorted({c["program"].upper() for c in report.external_calls})
        return sorted([n.key for n in report.nodes] + externals)

    def test_mermaid_declares_one_distinct_id_per_node(self) -> None:
        report = _colliding_report()
        out = MermaidFlowchartGenerator().generate(report)
        ids = {
            k: v for k, v in self._mermaid_ids(out).items() if not k.endswith("_EXIT")
        }
        assert sorted(ids.values()) == self._expected_labels(report)
        assert len(ids) == len(report.nodes) + 3

    def test_dot_declares_one_distinct_id_per_node(self) -> None:
        report = _colliding_report()
        out = DotFlowchartGenerator().generate(report)
        ids = {k: v for k, v in self._dot_ids(out).items() if not k.endswith("_EXIT")}
        assert sorted(ids.values()) == self._expected_labels(report)
        assert len(ids) == len(report.nodes) + 3

    def test_mermaid_perform_targets_paragraph_not_external(self) -> None:
        out = MermaidFlowchartGenerator().generate(_colliding_report())
        ids = {v: k for k, v in self._mermaid_ids(out).items()}
        para, ext = ids["EXT-SUBPGM"], ids["SUBPGM"]
        assert para != ext
        assert f"    MAIN_PARA --> {para}" in out.splitlines()
        assert f'    MAIN_PARA -->|"CALL"| {ext}' in out.splitlines()
        assert ids["A-B"] != ids["A_B"]
        assert f"    MAIN_PARA --> {ids['A-B']}" in out.splitlines()
        assert f"    MAIN_PARA --> {ids['A_B']}" in out.splitlines()
        assert ids["SUB-A"] != ids["SUB_A"]

    def test_dot_perform_targets_paragraph_not_external(self) -> None:
        out = DotFlowchartGenerator().generate(_colliding_report())
        ids = {v: k for k, v in self._dot_ids(out).items()}
        para, ext = ids["EXT-SUBPGM"], ids["SUBPGM"]
        assert para != ext
        assert f"    MAIN_PARA -> {para};" in out.splitlines()
        assert f'    MAIN_PARA -> {ext} [label="CALL"];' in out.splitlines()
        assert ids["A-B"] != ids["A_B"]
        assert ids["SUB-A"] != ids["SUB_A"]
        assert f'    MAIN_PARA -> {ids["SUB_A"]} [label="CALL"];' in out.splitlines()

    def test_non_colliding_program_keeps_plain_ids(self) -> None:
        out = MermaidFlowchartGenerator().generate(_call_report())
        assert "_2" not in out
