"""Program flow analysis: section bodies, fall-through, GO TO and declaratives."""

from pathlib import Path

from lucille.cobol import (
    parse_cobol,
)
from lucille.cobol.analysis.program_flow import (
    FlowEdgeType,
    ProgramFlowAnalyzer,
)
from lucille.cobol.analysis.program_flow.condition_text import render_condition_text
from lucille.cobol.api import ProjectConfig
from lucille.workspace.agent import CobolTools, Workspace
from tests.cobol._builders import FAIL_FAST, parse


def _parse(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert not result.errors, result.errors
    return result.ast


def _program(procedure: str, working_storage: str = "", head: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. T1.\n"
        f"{head}"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        f"{working_storage}"
        "       PROCEDURE DIVISION.\n"
        f"{procedure}"
    )


# ---------------------------------------------------------------------------
# Sentences before the first paragraph header (the parser's unnamed paragraph)
# ---------------------------------------------------------------------------

_SECTION_BODY = _program(
    "       MAIN SECTION.\n"
    "           PERFORM WORK-SEC\n"
    "           STOP RUN.\n"
    "       M-DEAD.\n"
    "           DISPLAY 'DEAD'.\n"
    "       WORK-SEC SECTION.\n"
    "           DISPLAY 'W'.\n"
    "       UNUSED SECTION.\n"
    "       U1.\n"
    "           DISPLAY 'DEAD'.\n"
)


def test_program_flow_scans_a_section_body_as_the_section_node():
    report = ProgramFlowAnalyzer().analyze(_parse(_SECTION_BODY))
    edges = {(e.source, e.target, e.edge_type) for e in report.edges}
    assert ("MAIN", "WORK-SEC", FlowEdgeType.PERFORM) in edges
    # The section's STOP RUN suppresses its fall-through edge.
    assert ("MAIN", "M-DEAD", FlowEdgeType.FALL_THROUGH) not in edges
    assert "M-DEAD" in report.unreachable_nodes
    main = next(n for n in report.nodes if n.name == "MAIN")
    assert main.statement_count == 2


# Issue #842: entering a section by PERFORM of one of its paragraphs does
# not make every later paragraph of that section reachable by falling through.

HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. T842.
       PROCEDURE DIVISION.
"""


def _flow(body: str) -> tuple[set[tuple[str, str]], list[str]]:
    result = parse(HEADER + body, recovery=FAIL_FAST, filename="t842.cbl")
    assert result.ast is not None and not result.errors
    flow = ProgramFlowAnalyzer().analyze(result.ast)
    fall_through = {
        (e.source, e.target)
        for e in flow.edges
        if e.edge_type == FlowEdgeType.FALL_THROUGH
    }
    return fall_through, flow.unreachable_nodes


def test_performed_paragraphs_do_not_free_the_rest_of_their_section_issue_842():
    fall_through, unreachable = _flow("""\
       MAIN-SEC SECTION.
       M1.
           PERFORM 1000-READ
           PERFORM 2000-CALC
           GOBACK.
       IO-SEC SECTION.
       1000-READ.
           DISPLAY 'R'.
       2000-CALC.
           DISPLAY 'C'.
       3000-WRITE.
           DISPLAY 'W'.
""")
    assert fall_through == {("MAIN-SEC", "M1")}
    assert "3000-WRITE" in unreachable


def test_perform_thru_stops_at_its_last_paragraph_issue_842():
    fall_through, unreachable = _flow("""\
       M1.
           PERFORM P-A THRU P-C
           GOBACK.
       IO-SEC SECTION.
       P-A.
           DISPLAY 'A'.
       P-B.
           DISPLAY 'B'.
       P-C.
           DISPLAY 'C'.
       P-D.
           DISPLAY 'D'.
""")
    assert ("P-C", "P-D") not in fall_through
    assert {("P-A", "P-B"), ("P-B", "P-C")} <= fall_through
    assert "P-D" in unreachable


def test_go_to_still_falls_through_the_paragraphs_after_its_target_issue_842():
    fall_through, unreachable = _flow("""\
       MAIN-SEC SECTION.
       M1.
           DISPLAY 'M1'.
       M2.
           GO TO X1.
       OTHER-SEC SECTION.
       X1.
           DISPLAY 'X1'.
       X2.
           DISPLAY 'X2'.
       X3.
           GOBACK.
""")
    assert {("X1", "X2"), ("X2", "X3")} <= fall_through
    assert not {"X1", "X2", "X3"} & set(unreachable)


_FILE_HDR = """IDENTIFICATION DIVISION.
PROGRAM-ID. T.
ENVIRONMENT DIVISION.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT F ASSIGN TO "F" ORGANIZATION INDEXED RECORD KEY FK
        ACCESS DYNAMIC.
DATA DIVISION.
FILE SECTION.
FD F.
01 FR.
   05 FK PIC X(5).
WORKING-STORAGE SECTION.
01 G.
   05 A PIC X(5).
   05 B PIC X(5).
   05 N PIC 99.
PROCEDURE DIVISION.
P1.
"""


def _free(body: str):
    return parse_cobol(_FILE_HDR + body, free_form=True)


# -- 9. computed GO TO keeps repeated targets --------------------------------


def test_goto_depending_on_keeps_positional_duplicates():
    """``GO TO P1 P2 P1 DEPENDING ON N`` deduplicated to [P1, P2]: value 3
    of N then mapped to no target."""
    result = _free("    GO TO P1 P2 P1 DEPENDING ON N OF G.\nP2.\n    STOP RUN.\n")
    (goto,) = result.ast.find_all_by_type("GoStatement")
    assert goto.target_paragraphs == ["P1", "P2", "P1"]
    report = ProgramFlowAnalyzer().analyze(result.ast)
    targets = [
        e.target
        for e in report.edges
        if e.source == "P1" and e.edge_type.name == "GOTO_DEPENDING"
    ]
    assert targets == ["P1", "P2"]


def _ast(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None, result.errors
    return result.ast


# ---------------------------------------------------------------------------
# program_flow: sentences before the first paragraph are the entry
# ---------------------------------------------------------------------------

LEADING = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 X PIC 9.
       PROCEDURE DIVISION.
           IF X = 1 PERFORM P2 END-IF
           STOP RUN.
       P1.
           DISPLAY 'A'
           STOP RUN.
       P2.
           DISPLAY 'B'.
"""


def test_leading_sentences_are_the_flow_entry_and_keep_their_performs():
    report = ProgramFlowAnalyzer().analyze(_ast(LEADING))
    assert report.entry_points == ["PROCEDURE DIVISION"]
    assert report.nodes[0].name == "PROCEDURE DIVISION"
    assert report.nodes[0].is_entry_point
    assert any(
        e.source == "PROCEDURE DIVISION"
        and e.target == "P2"
        and e.edge_type is FlowEdgeType.PERFORM
        for e in report.edges
    )
    # P2 is PERFORMed from the leading sentences; P1 follows a STOP RUN.
    assert report.unreachable_nodes == ["P1"]
    assert not report.nodes[1].is_entry_point


_HDR = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 X PIC 9.
       PROCEDURE DIVISION.
       P0.
"""


# ---------------------------------------------------------------------------
# GO TO. (alterable GO) took the period as its target
# ---------------------------------------------------------------------------


_ALTER = _HDR.replace("       P0.\n", "") + (
    "       P0.\n"
    "           ALTER P1 TO PROCEED TO P2.\n"
    "       P1.\n"
    "           GO TO.\n"
    "       P2.\n"
    "           STOP RUN.\n"
)


def test_alterable_go_to_puts_no_phantom_node_in_the_flow_graph():
    """Pre-fix the flow graph had a GOTO edge ``P1 -> "."`` to a node that
    does not exist; the ALTER edge is what carries the destination."""
    report = ProgramFlowAnalyzer().analyze(parse(_ALTER, recovery=FAIL_FAST).ast)
    nodes = {n.name for n in report.nodes}
    for edge in report.edges:
        assert edge.source in nodes and edge.target in nodes, edge.to_dict()
    assert ("P1", "P2", "ALTER") in {
        (e.source, e.target, e.edge_type.value) for e in report.edges
    }


_HEAD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. P18.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F ASSIGN TO 'IN' FILE STATUS IS WS-FS.
           SELECT OUT-F ASSIGN TO 'OUT' FILE STATUS IS WS-FS.
       DATA DIVISION.
       FILE SECTION.
       FD IN-F.
       01 IN-R PIC X(10).
       FD OUT-F.
       01 OUT-R PIC X(10).
       WORKING-STORAGE SECTION.
       01 WS-FS PIC XX.
       PROCEDURE DIVISION.
       DECLARATIVES.
       ERR-SEC SECTION.
           USE AFTER STANDARD ERROR PROCEDURE ON IN-F.
       ERR-PARA.
           DISPLAY 'IO ERROR ' WS-FS
           PERFORM LOG-IT.
       LOG-IT.
           DISPLAY 'LOGGED'.
"""


_SECOND = """\
       OUT-ERR SECTION.
           USE AFTER STANDARD ERROR PROCEDURE ON OUT-F.
       OUT-PARA.
           DISPLAY 'OUT ERROR'.
"""


_TAIL = """\
       END DECLARATIVES.
       MAIN SECTION.
       MAIN-PARA.
           OPEN INPUT IN-F
           STOP RUN.
"""


_ONE = _HEAD + _TAIL


_TWO = _HEAD + _SECOND + _TAIL


def _fall_throughs(source: str) -> set[tuple[str, str]]:
    result = parse(source, recovery=FAIL_FAST, filename="p18.cbl")
    assert result.ast is not None
    report = ProgramFlowAnalyzer().analyze(result.ast)
    return {
        (e.source, e.target)
        for e in report.edges
        if e.edge_type.value == "FALL_THROUGH"
    }


def test_one_declarative_section_does_not_fall_into_main_issue_533() -> None:
    assert _fall_throughs(_ONE) == {
        ("ERR-SEC", "ERR-PARA"),
        ("ERR-PARA", "LOG-IT"),
        ("MAIN", "MAIN-PARA"),
    }


def test_two_declarative_sections_do_not_fall_into_each_other_issue_533() -> None:
    edges = _fall_throughs(_TWO)
    assert ("LOG-IT", "OUT-ERR") not in edges
    assert ("OUT-PARA", "MAIN") not in edges
    assert ("OUT-ERR", "OUT-PARA") in edges


def test_mcp_callers_of_main_is_empty_issue_533(tmp_path: Path) -> None:
    (tmp_path / "p18.cbl").write_text(_ONE)
    tools = CobolTools(Workspace(tmp_path, ProjectConfig()))
    answer = tools.callers_of("p18.cbl", "MAIN")["answer"]
    assert [p["caller_count"] for p in answer["procedures"]] == [0]


def _program_2(body: str) -> str:
    head = (
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. D.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
        "       01 A PIC 9.\n       01 B PIC 9.\n       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
    )
    return head + body + "           STOP RUN.\n"


def _chain(terms: list[str], joiner: str) -> str:
    lines, line = [], "           IF"
    for index, term in enumerate(terms):
        piece = f" {term}" if index == 0 else f" {joiner} {term}"
        if len(line) + len(piece) > 70:
            lines.append(line)
            line = "              "
        line += piece
    lines.append(line)
    return "\n".join(lines) + "\n               DISPLAY 'X'\n           END-IF\n"


def _if(result):
    (stmt,) = [s for s in result.ast.get_all_statements() if s.statement_type == "IF"]
    return stmt


def test_abbreviated_legs_still_expand_in_a_long_chain_issue_375() -> None:
    # ``A = 1 OR 2 OR 3 ...``: every bare literal repeats ``A =``.
    stmt = _if(
        parse(_program_2(_chain(["A = 1"] + ["2"] * 99, "OR")), recovery=FAIL_FAST)
    )
    text = render_condition_text(stmt.condition)
    assert text.count("A = 2") == 99
