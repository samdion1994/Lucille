"""Flowchart generator end to end: SORT THRU, PERFORM UNTIL and external CALLs."""

from __future__ import annotations

from lucille.cobol.analysis.program_flow import (
    FlowEdge,
    FlowEdgeType,
    ProgramFlowAnalyzer,
    ProgramFlowReport,
)
from lucille.cobol.generators.flowchart import (
    DotFlowchartGenerator,
    FlowchartOptions,
    MermaidFlowchartGenerator,
)
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.flowchart_generator._helpers import _loc, _para

# ---------------------------------------------------------------------------
# Regression: end-to-end SORT ... OUTPUT PROCEDURE ... THRU ... through the
# REAL analyzer, not a hand-built FlowEdge. This is the actual user-visible
# claim of Fix 2 -- the earlier badge-only tests above construct their own
# FlowEdge with thru_target/range_members already populated, so they pass
# unchanged whether or not analysis/program_flow/edges.py carries that data
# on the base edge. This test fails on the pre-fix analyzer (base edge had
# thru_target=None, range_members=[]) and passes on the fixed one.
# ---------------------------------------------------------------------------


class TestSortThruEndToEnd:
    def _report(self) -> ProgramFlowReport:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SORTTHRU.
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
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           SORT SORT-WRK ON ASCENDING KEY SORT-REC
               USING IN-FILE
               OUTPUT PROCEDURE OUT-START THRU OUT-END.
           STOP RUN.
       OUT-START.
           DISPLAY 'START'.
       OUT-MID.
           DISPLAY 'MID'.
       OUT-END.
           DISPLAY 'END'.
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        return ProgramFlowAnalyzer().analyze(result.ast)

    def test_mermaid_renders_sort_output_thru_badge(self) -> None:
        out = MermaidFlowchartGenerator().generate(self._report())
        assert "[THRU 3]" in out
        assert 'MAIN_LOGIC -->|"SORT OUTPUT [THRU 3]"| OUT_START' in out

    def test_dot_renders_sort_output_thru_badge(self) -> None:
        out = DotFlowchartGenerator().generate(self._report())
        assert "[THRU 3]" in out
        assert "MAIN_LOGIC -> OUT_START" in out


class TestPerformUntilEndToEnd:
    def _report(self) -> ProgramFlowReport:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LOOPPROG.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           PERFORM READ-NEXT UNTIL WS-EOF-SW = 'Y'.
           STOP RUN.
       READ-NEXT.
           CONTINUE.
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        return ProgramFlowAnalyzer().analyze(result.ast)

    def test_mermaid_renders_perform_until_condition_label(self) -> None:
        out = MermaidFlowchartGenerator().generate(self._report())
        assert "PERFORM UNTIL WS-EOF-SW = 'Y'" in out

    def test_dot_renders_perform_until_condition_label(self) -> None:
        out = DotFlowchartGenerator().generate(self._report())
        assert "label=\"PERFORM UNTIL WS-EOF-SW = 'Y' (loop)\"" in out


class TestExternalCallEndToEnd:
    """Audit 2026-08-12 A-A2: external-call nodes must render from a REAL
    ProgramFlowAnalyzer report (whose external_calls entries use the
    "program" key, per EdgeCollector.process_call), not just from hand-built
    dicts using the legacy "target" key -- and the EXT_ node id must agree
    with the uppercased FlowEdge.target even when the CALL literal is
    lowercase in the source."""

    def _report(self) -> ProgramFlowReport:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLPROG.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           CALL 'subpgm1'.
           STOP RUN.
"""
        result = parse(source, recovery=FAIL_FAST, filename="test.cbl")
        assert result.success, result.errors
        return ProgramFlowAnalyzer().analyze(result.ast)

    def test_analyzer_report_uses_program_key(self) -> None:
        report = self._report()
        assert report.external_calls
        assert report.external_calls[0]["program"] == "subpgm1"
        assert "target" not in report.external_calls[0]

    def test_mermaid_renders_styled_ext_node_from_real_report(self) -> None:
        out = MermaidFlowchartGenerator().generate(
            self._report(), FlowchartOptions(show_external_calls=True)
        )
        assert '    EXT_SUBPGM1(["SUBPGM1"])' in out
        assert "    class EXT_SUBPGM1 external" in out
        # The CALL edge points at the same node id the declaration used.
        assert "EXT_SUBPGM1" in [
            line.split()[-1] for line in out.splitlines() if "-->" in line
        ]

    def test_dot_renders_styled_ext_node_from_real_report(self) -> None:
        out = DotFlowchartGenerator().generate(
            self._report(), FlowchartOptions(show_external_calls=True)
        )
        assert 'EXT_SUBPGM1 [label="SUBPGM1", shape=ellipse' in out
        assert "MAIN_LOGIC -> EXT_SUBPGM1" in out

    def test_legacy_hand_built_target_key_still_renders(self) -> None:
        report = ProgramFlowReport(
            program_name="LEGACY",
            nodes=[_para("MAIN", entry=True, stmt_count=1)],
            edges=[
                FlowEdge(
                    source="MAIN",
                    target="OLDPGM",
                    edge_type=FlowEdgeType.CALL,
                    location=_loc(),
                )
            ],
            entry_points=["MAIN"],
            exit_points=["MAIN"],
            external_calls=[{"target": "OLDPGM", "location": _loc().to_dict()}],
        )
        mermaid = MermaidFlowchartGenerator().generate(report)
        dot = DotFlowchartGenerator().generate(report)
        assert 'EXT_OLDPGM(["OLDPGM"])' in mermaid
        assert "class EXT_OLDPGM external" in mermaid
        assert 'EXT_OLDPGM [label="OLDPGM"' in dot
