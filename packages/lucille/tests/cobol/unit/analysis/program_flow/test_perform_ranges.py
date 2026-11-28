"""Program flow analysis: PERFORM THRU sections, empty sections and site abend routines."""

import textwrap
from pathlib import Path

from lucille.cobol.analysis import (
    LintAnalyzer,
    set_site_abend_programs,
    site_abend_programs,
    using_site_abend_programs,
)
from lucille.cobol.analysis.program_flow import (
    ProgramFlowAnalyzer,
)
from lucille.cobol.api import ProjectConfig
from lucille.workspace.agent import CobolTools, Workspace
from tests.cobol._builders import FAIL_FAST, parse

# Regression tests for issue #577: a SECTION as the end of a THRU range.
#
# ``range_members`` sliced the ordered procedures from the start key to the
# end key, and a section's key is its header, so ``PERFORM S1 THRU S2`` gave
# ``['S1', 'A1', 'S2']`` and left out S2's paragraphs. MCP ``callers_of``
# missed M1's PERFORM as a caller of B1 and B2.

_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. THRU1.
       PROCEDURE DIVISION.
       MAIN SECTION.
       M1.
           PERFORM S1 THRU S2
           PERFORM A1 THRU S2
           PERFORM S1 THRU A1
           STOP RUN.
       S1 SECTION.
       A1.
           DISPLAY 'A1'.
       S2 SECTION.
       B1.
           DISPLAY 'B1'.
       B2.
           DISPLAY 'B2'.
       S3 SECTION.
       C1.
           DISPLAY 'C1'.
"""


def _ranges() -> list[list[str]]:
    result = parse(_SOURCE, recovery=FAIL_FAST, filename="thru.cbl")
    assert result.ast is not None
    report = ProgramFlowAnalyzer().analyze(result.ast)
    return [e.range_members for e in report.edges if e.range_members]


def test_section_thru_section_includes_the_end_sections_paragraphs_issue_577() -> None:
    ranges = _ranges()
    assert ["S1", "A1", "S2", "B1", "B2"] in ranges
    assert ["A1", "S2", "B1", "B2"] in ranges


def test_paragraph_end_is_unchanged_issue_577() -> None:
    assert ["S1", "A1"] in _ranges()


def test_no_range_runs_into_the_next_section_issue_577() -> None:
    assert not any("S3" in r or "C1" in r for r in _ranges())


def test_mcp_callers_of_end_section_paragraphs_issue_577(tmp_path: Path) -> None:
    (tmp_path / "thru.cbl").write_text(_SOURCE)
    tools = CobolTools(Workspace(tmp_path, ProjectConfig()))
    for name in ("B1", "B2"):
        answer = tools.callers_of("thru.cbl", name)["answer"]
        callers = answer["procedures"][0]["callers"]
        assert any(c.get("from") == "M1" for c in callers), (name, callers)


def _ast_5(source: str, filename: str = "audit.cbl"):
    result = parse(source, recovery=FAIL_FAST, filename=filename)
    assert result.ast is not None, result.errors
    return result.ast


class TestC1EmptySectionScan:
    """A-C1: a bare SECTION header owns no statements; scanning a program
    containing one must neither crash nor misattribute statements."""

    def test_program_with_empty_section_scans_cleanly(self):
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EMPTYSEC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM WORK-PARA
           STOP RUN.
       EMPTY-SEC SECTION.
       WORK-SEC SECTION.
       WORK-PARA.
           DISPLAY 'WORK'.
"""
        report = ProgramFlowAnalyzer().analyze(_ast_5(source))
        names = {n.name for n in report.nodes}
        assert "WORK-PARA" in names
        work = next(n for n in report.nodes if n.name == "WORK-PARA")
        assert work.statement_count == 1


def _program_5(body: str, data: str = "", env: str = "") -> str:
    """A free-form program: each part dedented on its own, then joined."""
    parts = [
        "IDENTIFICATION DIVISION.\nPROGRAM-ID. LFP.\n",
        textwrap.dedent(env),
        "DATA DIVISION.\n",
        textwrap.dedent(data),
        "PROCEDURE DIVISION.\n",
        textwrap.dedent(body),
    ]
    return "".join(p if p.endswith("\n") or not p else p + "\n" for p in parts)


def _parse_2(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="lfp.cbl")
    assert result.success, result.errors
    return result


def _findings(source: str, rule: str) -> list[dict]:
    report = LintAnalyzer(rules=[rule]).analyze(_parse_2(source).ast).to_dict()
    return [f for f in report["findings"] if f["rule"] == rule]


_WS = """\
WORKING-STORAGE SECTION.
01 WS-A PIC 9 VALUE 0.
"""


def _abend_program(last: str) -> str:
    return _program_5(
        f"""\
        MAIN-PARA.
            PERFORM P1
        {last}
        P1.
            MOVE 1 TO WS-A.
        ABEND-PARA.
            CALL 'CEE3ABD'.
        """,
        data=_WS,
    )


class TestSiteAbendRoutines:
    def setup_method(self):
        set_site_abend_programs(None)

    def teardown_method(self):
        set_site_abend_programs(None)

    def test_unknown_routine_is_assumed_to_return(self):
        source = _abend_program("    CALL 'CBLTWRAP1'.")
        assert len(_findings(source, "perform-range")) == 1

    def test_declared_routine_ends_the_paragraph(self):
        source = _abend_program("    CALL 'CBLTWRAP1'.")
        with using_site_abend_programs(["cbltwrap1", "CSDABEND"]):
            assert site_abend_programs() == {"CBLTWRAP1", "CSDABEND"}
            assert _findings(source, "perform-range") == []
        assert site_abend_programs() == frozenset()

    def test_dynamic_call_is_never_an_abend(self):
        source = _abend_program("    CALL WS-A.")
        with using_site_abend_programs(["WS-A"]):
            assert len(_findings(source, "perform-range")) == 1

    def test_if_else_ending_in_perform_of_abend_paragraph(self):
        source = _abend_program("""\
            IF WS-A = 1
               GOBACK
            ELSE
               PERFORM ABEND-PARA
            END-IF.""")
        assert _findings(source, "perform-range") == []

    def test_if_without_else_still_falls_through(self):
        source = _abend_program("""\
            IF WS-A = 1
               PERFORM ABEND-PARA
            END-IF.""")
        assert len(_findings(source, "perform-range")) == 1


def _fall_through_2(source: str) -> set[tuple[str, str]]:
    flow = ProgramFlowAnalyzer().analyze(parse(source, recovery=FAIL_FAST).ast)
    return {
        (e.source, e.target) for e in flow.edges if e.edge_type.value == "FALL_THROUGH"
    }


PAYMAIN = """
IDENTIFICATION DIVISION.
PROGRAM-ID. PAYMAIN.
DATA DIVISION.
WORKING-STORAGE SECTION.
01  WS-EOF PIC X VALUE 'N'.
    88 END-OF-FILE VALUE 'Y'.
01  PAY-AREA PIC X(10).
PROCEDURE DIVISION.
0000-MAIN.
    PERFORM 1000-READ-EMP
    PERFORM 2000-PAY-EMP UNTIL END-OF-FILE
    GOBACK.
1000-READ-EMP.
    SET END-OF-FILE TO TRUE.
2000-PAY-EMP.
    CALL 'PAYCALC' USING PAY-AREA
    PERFORM 1000-READ-EMP.
"""


class TestPerformOnlyParagraphDoesNotFallThrough:
    def test_paymain_has_no_fall_through_and_no_cycle(self):
        flow = ProgramFlowAnalyzer().analyze(parse(PAYMAIN, recovery=FAIL_FAST).ast)
        assert _fall_through_2(PAYMAIN) == set()
        assert flow.cycles == []
        assert flow.unreachable_nodes == []

    def test_thru_range_interior_still_falls_through(self):
        source = """
IDENTIFICATION DIVISION.
PROGRAM-ID. THRU1.
PROCEDURE DIVISION.
0000-MAIN.
    PERFORM 1000-A THRU 1000-A-EXIT
    STOP RUN.
1000-A.
    DISPLAY 'A'.
1000-B.
    DISPLAY 'B'.
1000-A-EXIT.
    EXIT.
2000-NEXT.
    DISPLAY 'N'.
"""
        edges = _fall_through_2(source)
        assert ("1000-A", "1000-B") in edges
        assert ("1000-B", "1000-A-EXIT") in edges
        # The range ends at 1000-A-EXIT: control returns from there.
        assert ("1000-A-EXIT", "2000-NEXT") not in edges

    def test_main_line_falling_into_a_performed_paragraph_keeps_it(self):
        source = """
IDENTIFICATION DIVISION.
PROGRAM-ID. FALLS.
PROCEDURE DIVISION.
0000-MAIN.
    PERFORM 2000-B.
1000-A.
    DISPLAY 'A'.
2000-B.
    DISPLAY 'B'.
3000-C.
    STOP RUN.
"""
        edges = _fall_through_2(source)
        assert ("0000-MAIN", "1000-A") in edges
        assert ("1000-A", "2000-B") in edges
        assert ("2000-B", "3000-C") in edges

    def test_goto_target_keeps_its_fall_through(self):
        source = """
IDENTIFICATION DIVISION.
PROGRAM-ID. GOTO1.
PROCEDURE DIVISION.
0000-MAIN.
    PERFORM 1000-A
    GO TO 1000-A.
1000-A.
    DISPLAY 'A'.
2000-B.
    STOP RUN.
"""
        assert ("1000-A", "2000-B") in _fall_through_2(source)

    def test_performed_section_paragraphs_fall_through_inside_it(self):
        source = """
IDENTIFICATION DIVISION.
PROGRAM-ID. SECT1.
PROCEDURE DIVISION.
MAIN-SECTION SECTION.
0000-MAIN.
    PERFORM WORK-SECTION
    STOP RUN.
WORK-SECTION SECTION.
W-1.
    DISPLAY '1'.
W-2.
    DISPLAY '2'.
LAST-SECTION SECTION.
L-1.
    DISPLAY 'L'.
"""
        edges = _fall_through_2(source)
        assert ("W-1", "W-2") in edges
        assert ("W-2", "LAST-SECTION") not in edges

    def test_goto_to_thru_range_end_does_not_fall_through_to_dead_paragraphs(self):
        source = """
IDENTIFICATION DIVISION.
PROGRAM-ID. THRUEXIT.
DATA DIVISION.
WORKING-STORAGE SECTION.
01 WS-ERR PIC 9 VALUE 0.
PROCEDURE DIVISION.
0000-MAIN.
    PERFORM 1000-INIT THRU 1000-EXIT
    STOP RUN.
1000-INIT.
    IF WS-ERR = 1
        GO TO 1000-EXIT
    END-IF
    DISPLAY 'OK'.
1000-EXIT.
    EXIT.
2000-DEAD-1.
    DISPLAY 'D1'.
2100-DEAD-2.
    DISPLAY 'D2'.
"""
        flow = ProgramFlowAnalyzer().analyze(parse(source, recovery=FAIL_FAST).ast)
        edges = {
            (e.source, e.target)
            for e in flow.edges
            if e.edge_type.value == "FALL_THROUGH"
        }
        assert ("1000-EXIT", "2000-DEAD-1") not in edges
        assert flow.unreachable_nodes == ["2000-DEAD-1", "2100-DEAD-2"]
        assert flow.to_dict()["summary"]["unreachable_node_count"] == 2

    def test_goto_inside_thru_range_does_not_free_range_end(self):
        source = """
IDENTIFICATION DIVISION.
PROGRAM-ID. THRUMID.
DATA DIVISION.
WORKING-STORAGE SECTION.
01 WS-ERR PIC 9 VALUE 0.
PROCEDURE DIVISION.
0000-MAIN.
    PERFORM 1000-INIT THRU 1000-EXIT
    STOP RUN.
1000-INIT.
    IF WS-ERR = 1
        GO TO 1000-MID
    END-IF.
1000-MID.
    DISPLAY 'M'.
1000-EXIT.
    EXIT.
2000-DEAD.
    DISPLAY 'D'.
"""
        flow = ProgramFlowAnalyzer().analyze(parse(source, recovery=FAIL_FAST).ast)
        assert flow.unreachable_nodes == ["2000-DEAD"]

    def test_dead_paragraph_before_performed_paragraph_does_not_free_it(self):
        source = """
IDENTIFICATION DIVISION.
PROGRAM-ID. DEADBEF.
PROCEDURE DIVISION.
0000-MAIN.
    PERFORM 1000-LIVE
    STOP RUN.
0500-DEAD-BEFORE.
    DISPLAY 'DEAD1'.
1000-LIVE.
    DISPLAY 'LIVE'.
2000-DEAD-AFTER.
    DISPLAY 'DEAD2'.
"""
        flow = ProgramFlowAnalyzer().analyze(parse(source, recovery=FAIL_FAST).ast)
        assert flow.unreachable_nodes == ["0500-DEAD-BEFORE", "2000-DEAD-AFTER"]

    def test_goto_from_dead_paragraph_does_not_free_performed_target(self):
        source = """
IDENTIFICATION DIVISION.
PROGRAM-ID. DEADGOTO.
PROCEDURE DIVISION.
0000-MAIN.
    PERFORM 1000-LIVE
    STOP RUN.
0500-DEAD-BEFORE.
    GO TO 1000-LIVE.
1000-LIVE.
    DISPLAY 'LIVE'.
2000-DEAD-AFTER.
    DISPLAY 'DEAD2'.
"""
        flow = ProgramFlowAnalyzer().analyze(parse(source, recovery=FAIL_FAST).ast)
        assert flow.unreachable_nodes == ["0500-DEAD-BEFORE", "2000-DEAD-AFTER"]


class TestProgramFlowClauseBodyRecursion:
    SRC = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROBE.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT INF ASSIGN TO IN.
       DATA DIVISION.
       FILE SECTION.
       FD INF.
       01 IR PIC X(80).
       WORKING-STORAGE SECTION.
       01 WS-EOF PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           READ INF AT END PERFORM EOF-PARA
               NOT AT END PERFORM PROC-PARA END-READ.
           STOP RUN.
       PROC-PARA.
           DISPLAY IR.
       EOF-PARA.
           MOVE 'Y' TO WS-EOF.
"""

    def test_perform_edges_inside_read_clauses_are_emitted(self):
        result = parse(self.SRC, recovery=FAIL_FAST, filename="probe.cbl")
        report = ProgramFlowAnalyzer().analyze(result.ast)
        targets = {e.target for e in report.edges if "PERFORM" in str(e.edge_type)}
        assert "PROC-PARA" in targets
        assert "EOF-PARA" in targets

    def test_paragraphs_reached_via_clause_perform_not_unreachable(self):
        result = parse(self.SRC, recovery=FAIL_FAST, filename="probe.cbl")
        report = ProgramFlowAnalyzer().analyze(result.ast)
        assert "PROC-PARA" not in report.unreachable_nodes
        assert "EOF-PARA" not in report.unreachable_nodes
