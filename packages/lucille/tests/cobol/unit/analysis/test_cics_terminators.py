"""EXEC CICS RETURN / XCTL / ABEND end the flow of control (issue #392).

dead-code, program-flow and recursion-check all treat them as terminators.
A RETURN or XCTL carrying RESP, RESP2 or NOHANDLE is not one: when the
command fails, execution continues at the next statement.
"""

import pytest

from lucille.cobol.analysis._cics import (
    cics_exit_kind,
    cics_identifier_options,
    cics_terminator_kind,
)
from lucille.cobol.analysis.dead_code import DeadCodeAnalyzer
from lucille.cobol.analysis.lint import LintAnalyzer
from lucille.cobol.analysis.program_flow import FlowEdgeType, ProgramFlowAnalyzer
from lucille.cobol.analysis.recursion_risk import RecursionRiskAnalyzer
from tests.cobol._builders import FAIL_FAST, parse

_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CICSTERM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-COUNT PIC 9(4) VALUE 0.
       01 WS-RESP  PIC S9(8) COMP.
       01 WS-AREA  PIC X(80).
       PROCEDURE DIVISION.
"""


def _parse(body: str):
    result = parse(_HEADER + body, recovery=FAIL_FAST)
    assert result.ast is not None
    return result.ast


def _straight_line(command: str) -> str:
    return f"""\
       MAIN-PARA.
           ADD 1 TO WS-COUNT
           EXEC CICS {command} END-EXEC.
       NEXT-PARA.
           ADD 1 TO WS-COUNT
           GOBACK.
"""


def _first_cics(ast):
    return next(
        s
        for s in ast.get_all_statements()
        if getattr(s, "node_type", "") == "EXEC_CICS"
    )


TERMINATING = [
    ("RETURN", "EXEC CICS RETURN"),
    ("RETURN TRANSID('T001') COMMAREA(WS-AREA)", "EXEC CICS RETURN"),
    ("XCTL PROGRAM('OTHER')", "EXEC CICS XCTL"),
    ("ABEND ABCODE('XXXX')", "EXEC CICS ABEND"),
    ("ABEND ABCODE('XXXX') NOHANDLE", "EXEC CICS ABEND"),
]

CONTINUING = [
    "RETURN RESP(WS-RESP)",
    "RETURN TRANSID('T001') RESP(WS-RESP) RESP2(WS-RESP)",
    "XCTL PROGRAM('OTHER') RESP(WS-RESP)",
    "XCTL PROGRAM('OTHER') NOHANDLE",
    "LINK PROGRAM('OTHER')",
    "SEND MAP('M1') ERASE",
]


class TestCicsTerminatorKind:
    @pytest.mark.parametrize(("command", "kind"), TERMINATING)
    def test_terminating_commands(self, command: str, kind: str) -> None:
        ast = _parse(_straight_line(command))
        assert cics_terminator_kind(_first_cics(ast)) == kind

    @pytest.mark.parametrize("command", CONTINUING)
    def test_commands_that_can_continue(self, command: str) -> None:
        ast = _parse(_straight_line(command))
        assert cics_terminator_kind(_first_cics(ast)) is None

    @pytest.mark.parametrize("command", CONTINUING[:4])
    def test_resp_variants_are_still_exits(self, command: str) -> None:
        ast = _parse(_straight_line(command))
        kind = cics_exit_kind(_first_cics(ast))
        assert kind == "EXEC CICS " + command.split()[0]

    @pytest.mark.parametrize("command", CONTINUING[4:])
    def test_other_commands_are_not_exits(self, command: str) -> None:
        ast = _parse(_straight_line(command))
        assert cics_exit_kind(_first_cics(ast)) is None

    def test_non_cics_statement(self) -> None:
        ast = _parse(_straight_line("RETURN"))
        stmt = ast.get_all_statements()[0]
        assert cics_terminator_kind(stmt) is None
        assert cics_exit_kind(stmt) is None


class TestDeadCode:
    def test_paragraphs_after_return_and_xctl_are_dead(self) -> None:
        ast = _parse("""\
       MAIN-PARA.
           ADD 1 TO WS-COUNT
           EXEC CICS RETURN END-EXEC.
       NEVER-RUN-1.
           ADD 1 TO WS-COUNT
           EXEC CICS XCTL PROGRAM('OTHER') END-EXEC.
       NEVER-RUN-2.
           ADD 1 TO WS-COUNT
           GOBACK.
""")
        dead = {item.name for item in DeadCodeAnalyzer().analyze(ast).dead_items}
        assert dead == {"NEVER-RUN-1", "NEVER-RUN-2"}

    @pytest.mark.parametrize(("command", "_kind"), TERMINATING)
    def test_terminator_blocks_fall_through(self, command: str, _kind: str) -> None:
        dead = DeadCodeAnalyzer().analyze(_parse(_straight_line(command))).dead_items
        assert [item.name for item in dead] == ["NEXT-PARA"]

    @pytest.mark.parametrize("command", CONTINUING)
    def test_continuing_command_falls_through(self, command: str) -> None:
        dead = DeadCodeAnalyzer().analyze(_parse(_straight_line(command))).dead_items
        assert dead == []


class TestProgramFlow:
    def test_no_fall_through_after_return(self) -> None:
        report = ProgramFlowAnalyzer().analyze(_parse(_straight_line("RETURN")))
        assert not [e for e in report.edges if e.edge_type == FlowEdgeType.FALL_THROUGH]
        assert report.unreachable_nodes == ["NEXT-PARA"]
        main = next(n for n in report.nodes if n.name == "MAIN-PARA")
        assert main.has_cics_exit
        assert main.is_exit_point
        assert main.exit_statement_kind == "EXEC CICS RETURN"
        assert main.to_dict()["has_cics_exit"] is True
        assert "MAIN-PARA" in report.exit_points

    def test_return_with_resp_still_falls_through(self) -> None:
        report = ProgramFlowAnalyzer().analyze(
            _parse(_straight_line("RETURN RESP(WS-RESP)"))
        )
        fall = [
            (e.source, e.target)
            for e in report.edges
            if e.edge_type == FlowEdgeType.FALL_THROUGH
        ]
        assert fall == [("MAIN-PARA", "NEXT-PARA")]
        # Still an exit: on success the RETURN leaves the program.
        main = next(n for n in report.nodes if n.name == "MAIN-PARA")
        assert main.has_cics_exit
        assert main.is_exit_point


_RETRY_LOOP = """\
       P1. EXEC CICS RECEIVE INTO(WS-AREA) RESP(WS-RESP) END-EXEC
           IF WS-RESP NOT = DFHRESP(NORMAL) GO TO P2 END-IF
           EXEC CICS {command} END-EXEC.
       P2. ADD 1 TO WS-COUNT
           GO TO P1.
"""


class TestRecursionCheck:
    def test_pseudo_conversational_retry_loop_has_escape(self) -> None:
        ast = _parse(_RETRY_LOOP.format(command="RETURN TRANSID('T001')"))
        risks = RecursionRiskAnalyzer().analyze(ast).risks
        assert risks
        assert all(r.has_escape and r.severity == "MEDIUM" for r in risks)

    def test_retry_loop_is_not_a_lint_error(self) -> None:
        ast = _parse(_RETRY_LOOP.format(command="RETURN TRANSID('T001')"))
        report = LintAnalyzer(["recursion-check"]).analyze(ast)
        assert report.worst_severity() != "error"

    def test_retry_loop_with_resp_on_return_has_escape(self) -> None:
        # The usual shop form: RESP on the RETURN. A failed RETURN falls
        # through, but a successful one still leaves the loop.
        ast = _parse(_RETRY_LOOP.format(command="RETURN TRANSID('T001') RESP(WS-RESP)"))
        risks = RecursionRiskAnalyzer().analyze(ast).risks
        assert risks
        assert all(r.has_escape and r.severity == "MEDIUM" for r in risks)
        report = LintAnalyzer(["recursion-check"]).analyze(ast)
        assert report.worst_severity() != "error"

    def test_loop_without_any_exit_is_still_high(self) -> None:
        ast = _parse(_RETRY_LOOP.format(command="LINK PROGRAM('OTHER')"))
        risks = RecursionRiskAnalyzer().analyze(ast).risks
        assert any(r.severity == "HIGH" and not r.has_escape for r in risks)


SOURCE = "".join(
    f"       {line}\n"
    for line in (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. CI.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 CUSTFIL PIC X(8).",
        "01 SUBPGM  PIC X(8).",
        "01 WS-REC  PIC X(10).",
        "01 WS-RESP PIC S9(8) COMP.",
        "01 WS-FILE PIC X(8).",
        "PROCEDURE DIVISION.",
        "P1.",
        "    EXEC CICS READ FILE('CUSTFIL') INTO(WS-REC)",
        "         RIDFLD('KEY01') RESP(WS-RESP)",
        "    END-EXEC",
        "    EXEC CICS LINK PROGRAM('SUBPGM') RESP(WS-RESP)",
        "    END-EXEC",
        "    EXEC CICS READ FILE(WS-FILE) INTO(WS-REC) RIDFLD(WS-RESP)",
        "    END-EXEC",
        "    EXEC CICS RETURN END-EXEC.",
    )
)


def _ast():
    result = parse(SOURCE, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast


def test_identifier_options_skip_literals_issue_588():
    stmt = _ast().find_all_by_type("EXEC_CICS")[0]
    options = cics_identifier_options(stmt)
    assert "FILE" not in options and "RIDFLD" not in options
    assert options["INTO"] == "WS-REC"
