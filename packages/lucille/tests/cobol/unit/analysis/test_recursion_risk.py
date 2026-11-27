"""Tests for RecursionRiskAnalyzer (recursion_risk.py).

Covers:
- PERFORM_RECURSION cycles (mutual and self) always flagged HIGH severity
- GOTO_LOOP cycles: HIGH when no escape, MEDIUM when an escape route exists
- Self-recursive static CALL statements
- Self-recursive dynamic CALL statements (resolved via VALUE clause)
- Non-recursive programs produce no risks
- Report serialization shape
"""

from typing import Any

import pytest

from lucille.cobol.analysis import ProgramFlowAnalyzer, recursion_risk
from lucille.cobol.analysis.lint import LintAnalyzer
from lucille.cobol.analysis.recursion_risk import (
    RecursionRisk,
    RecursionRiskAnalyzer,
    RecursionRiskReport,
)
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.program import CobolDivision, CobolParagraph, CobolProgram
from lucille.cobol.models.statements.call import CallStatement
from lucille.cobol.models.statements.control import GoStatement, PerformStatement
from lucille.cobol.models.statements.misc import GobackStatement
from tests.cobol._builders import FAIL_FAST, parse, program

LOC = SourceLocation(1, 12)


def _make_program(
    paragraphs: list[tuple[str, list]], program_name: str = "TEST-PROG"
) -> CobolProgram:
    loc = SourceLocation(1, 1)
    prog = CobolProgram(program_name, loc)

    id_div = CobolDivision("IDENTIFICATION", loc)
    prog.add_division(id_div)

    proc_div = CobolDivision("PROCEDURE", loc)
    prog.add_division(proc_div)

    line = 10
    for pname, stmts in paragraphs:
        para = CobolParagraph(pname, SourceLocation(line, 8))
        for s in stmts:
            para.add_statement(s)
        proc_div.add_paragraph(para)
        line += 1

    return prog


def _perform(target: str) -> PerformStatement:
    stmt = PerformStatement(LOC)
    stmt.set_target_paragraph(target)
    return stmt


def _goto(target: str) -> GoStatement:
    stmt = GoStatement(LOC)
    stmt.set_target_paragraph(target)
    return stmt


def _call(program: str, is_dynamic: bool = False) -> CallStatement:
    stmt = CallStatement(LOC)
    stmt.set_called_program(program, is_dynamic)
    return stmt


def _goback() -> GobackStatement:
    return GobackStatement(LOC)


BOILERPLATE_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SELFCALL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
"""

BOILERPLATE_PROC = """\
       PROCEDURE DIVISION.
       MAIN-PARA.
"""


class TestPerformRecursionRisk:
    def test_mutual_perform_cycle_flagged_high(self) -> None:
        prog = _make_program(
            [
                ("PARA-A", [_perform("PARA-B")]),
                ("PARA-B", [_perform("PARA-A")]),
            ]
        )
        report = RecursionRiskAnalyzer().analyze(prog)
        perform_risks = [r for r in report.risks if r.mechanism == "PERFORM"]
        assert len(perform_risks) == 1
        risk = perform_risks[0]
        assert risk.severity == "HIGH"
        assert set(risk.procedures) == {"PARA-A", "PARA-B"}
        assert risk.has_escape is False

    def test_self_perform_flagged_high(self) -> None:
        prog = _make_program([("LOOP-PARA", [_perform("LOOP-PARA"), _goback()])])
        report = RecursionRiskAnalyzer().analyze(prog)
        perform_risks = [r for r in report.risks if r.mechanism == "PERFORM"]
        assert len(perform_risks) == 1
        assert perform_risks[0].procedures == ["LOOP-PARA"]
        assert perform_risks[0].severity == "HIGH"


class TestGotoLoopRisk:
    def test_goto_cycle_with_no_escape_is_high(self) -> None:
        prog = _make_program(
            [
                ("PARA-A", [_goto("PARA-B")]),
                ("PARA-B", [_goto("PARA-A")]),
            ]
        )
        report = RecursionRiskAnalyzer().analyze(prog)
        goto_risks = [r for r in report.risks if r.mechanism == "GOTO"]
        assert len(goto_risks) == 1
        assert goto_risks[0].severity == "HIGH"
        assert goto_risks[0].has_escape is False

    def test_goto_cycle_with_terminating_paragraph_has_escape(self) -> None:
        """PARA-A can also GOBACK, so the loop isn't unconditionally trapped."""
        prog = _make_program(
            [
                ("PARA-A", [_goto("PARA-B")]),
                ("PARA-B", [_goto("PARA-A"), _goback()]),
            ]
        )
        report = RecursionRiskAnalyzer().analyze(prog)
        goto_risks = [r for r in report.risks if r.mechanism == "GOTO"]
        assert len(goto_risks) == 1
        assert goto_risks[0].severity == "MEDIUM"
        assert goto_risks[0].has_escape is True

    def test_acyclic_program_has_no_goto_or_perform_risks(self) -> None:
        prog = _make_program(
            [
                ("MAIN-LOGIC", [_perform("WORK"), _goback()]),
                ("WORK", [_goback()]),
            ]
        )
        report = RecursionRiskAnalyzer().analyze(prog)
        assert report.risks == []


class TestCallRecursionRisk:
    def test_static_self_call_flagged_high(self) -> None:
        prog = _make_program(
            [("MAIN-PARA", [_call("TEST-PROG"), _goback()])],
            program_name="TEST-PROG",
        )
        report = RecursionRiskAnalyzer().analyze(prog)
        call_risks = [r for r in report.risks if r.mechanism == "CALL"]
        assert len(call_risks) == 1
        assert call_risks[0].severity == "HIGH"
        assert call_risks[0].program == "TEST-PROG"
        assert call_risks[0].is_dynamic is False

    def test_call_to_other_program_is_not_flagged(self) -> None:
        prog = _make_program(
            [("MAIN-PARA", [_call("OTHER-PROG"), _goback()])],
            program_name="TEST-PROG",
        )
        report = RecursionRiskAnalyzer().analyze(prog)
        assert [r for r in report.risks if r.mechanism == "CALL"] == []

    def test_dynamic_self_call_resolved_via_value_clause(self) -> None:
        source = (
            BOILERPLATE_HEADER
            + "       01 TARGET-PROG PIC X(8) VALUE 'SELFCALL'.\n"
            + BOILERPLATE_PROC
            + "           CALL TARGET-PROG.\n"
            + "           STOP RUN.\n"
        )
        ast = parse(source, recovery=FAIL_FAST).ast
        report = RecursionRiskAnalyzer().analyze(ast)
        call_risks = [r for r in report.risks if r.mechanism == "CALL"]
        assert len(call_risks) == 1
        assert call_risks[0].is_dynamic is True
        # program is the resolved target (the enclosing PROGRAM-ID), not the
        # raw dynamic-CALL variable name ("TARGET-PROG").
        assert call_risks[0].program == "SELFCALL"

    def test_dynamic_call_to_other_program_is_not_flagged(self) -> None:
        source = (
            BOILERPLATE_HEADER
            + "       01 TARGET-PROG PIC X(8) VALUE 'OTHERPROG'.\n"
            + BOILERPLATE_PROC
            + "           CALL TARGET-PROG.\n"
            + "           STOP RUN.\n"
        )
        ast = parse(source, recovery=FAIL_FAST).ast
        report = RecursionRiskAnalyzer().analyze(ast)
        assert [r for r in report.risks if r.mechanism == "CALL"] == []


NESTED_CALLS_CONTAINER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTR{recursive}.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'INR'
           GOBACK.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INR.
       PROCEDURE DIVISION.
       INR-PARA.
           CALL 'OUTR'
           GOBACK.
       END PROGRAM INR.
       END PROGRAM OUTR.
"""


class TestContainedProgramCalls:
    """Issue #274 item 4: the outer unit claimed a contained program's
    ``CALL 'OUTR'`` as its own self-call, and the inner unit showed nothing."""

    def _units(self, recursive: str = ""):
        ast = parse(
            NESTED_CALLS_CONTAINER.format(recursive=recursive), recovery=FAIL_FAST
        ).ast
        units = {u.program_name: u for u in ast.program_units()}
        return units["OUTR"], units["INR"]

    def test_outer_unit_does_not_claim_the_inner_call(self) -> None:
        outer, _ = self._units()
        report = RecursionRiskAnalyzer().analyze(outer)
        assert [r for r in report.risks if r.mechanism == "CALL"] == []

    def test_inner_call_to_its_container_is_reported_on_the_inner_unit(
        self,
    ) -> None:
        _, inner = self._units()
        report = RecursionRiskAnalyzer().analyze(inner)
        call_risks = [r for r in report.risks if r.mechanism == "CALL"]
        assert len(call_risks) == 1
        assert call_risks[0].severity == "HIGH"
        assert call_risks[0].program == "OUTR"
        assert "nested in" in call_risks[0].explanation

    def test_recursive_container_downgrades_to_low(self) -> None:
        _, inner = self._units(recursive=" IS RECURSIVE")
        report = RecursionRiskAnalyzer().analyze(inner)
        call_risks = [r for r in report.risks if r.mechanism == "CALL"]
        assert [(r.severity, r.program) for r in call_risks] == [("LOW", "OUTR")]


class TestRecursionRiskReport:
    def test_reuses_precomputed_flow_report(self) -> None:
        from lucille.cobol.analysis.program_flow import ProgramFlowAnalyzer

        prog = _make_program([("LOOP-PARA", [_perform("LOOP-PARA"), _goback()])])
        flow_report = ProgramFlowAnalyzer().analyze(prog)
        report = RecursionRiskAnalyzer().analyze(prog, flow_report=flow_report)
        assert any(r.mechanism == "PERFORM" for r in report.risks)

    def test_to_dict_shape_and_summary_counts(self) -> None:
        prog = _make_program(
            [
                ("PARA-A", [_perform("PARA-B")]),
                ("PARA-B", [_perform("PARA-A")]),
            ]
        )
        d = RecursionRiskAnalyzer().analyze(prog).to_dict()
        assert "risks" in d and "summary" in d
        assert d["summary"]["risk_count"] == len(d["risks"])
        assert d["summary"]["high_severity_count"] == 1
        risk_dict = d["risks"][0]
        assert risk_dict["mechanism"] == "PERFORM"
        assert risk_dict["severity"] == "HIGH"
        assert "explanation" in risk_dict
        assert "procedures" in risk_dict
        assert "program" not in risk_dict

    def test_call_risk_to_dict_omits_has_escape(self) -> None:
        prog = _make_program(
            [("MAIN-PARA", [_call("TEST-PROG"), _goback()])],
            program_name="TEST-PROG",
        )
        report = RecursionRiskAnalyzer().analyze(prog)
        risk_dict = report.risks[0].to_dict()
        assert risk_dict["mechanism"] == "CALL"
        assert "has_escape" not in risk_dict
        assert risk_dict["program"] == "TEST-PROG"
        assert risk_dict["is_dynamic"] is False

    def test_empty_report_defaults(self) -> None:
        report = RecursionRiskReport()
        assert report.risk_count == 0
        assert report.to_dict()["summary"]["risk_count"] == 0

    def test_recursion_risk_dataclass_defaults(self) -> None:
        risk = RecursionRisk(mechanism="CALL", severity="HIGH", explanation="x")
        assert risk.procedures == []
        assert risk.program is None
        assert risk.is_dynamic is False
        assert risk.has_escape is False


SECTION_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECREC.
       PROCEDURE DIVISION.
"""


class TestSectionPerformRecursion:
    """A SECTION PERFORMed from one of its own paragraphs (issue #350)."""

    def test_section_performing_itself_is_high(self) -> None:
        ast = parse(
            SECTION_HEADER
            + """\
       MAIN-SEC SECTION.
       M1.
           PERFORM S-ONE
           STOP RUN.
       S-ONE SECTION.
       S1-A.
           DISPLAY "A"
           PERFORM S-ONE.
       S-TWO SECTION.
       S2-A.
           STOP RUN.
""",
            recovery=FAIL_FAST,
        ).ast
        risks = RecursionRiskAnalyzer().analyze(ast).risks
        assert len(risks) == 1
        assert risks[0].mechanism == "PERFORM"
        assert risks[0].severity == "HIGH"
        assert set(risks[0].procedures) == {"S-ONE", "S1-A"}

    def test_section_performed_from_its_last_paragraph_is_high(self) -> None:
        ast = parse(
            SECTION_HEADER
            + """\
       MAIN-SEC SECTION.
       M1.
           PERFORM S-ONE
           STOP RUN.
       S-ONE SECTION.
       S1-A.
           DISPLAY "A".
       S1-B.
           PERFORM S-ONE.
       S-TWO SECTION.
       S2-A.
           STOP RUN.
""",
            recovery=FAIL_FAST,
        ).ast
        risks = RecursionRiskAnalyzer().analyze(ast).risks
        assert [(r.mechanism, r.severity) for r in risks] == [("PERFORM", "HIGH")]
        assert set(risks[0].procedures) == {"S-ONE", "S1-A", "S1-B"}

    def test_section_priming_read_idiom_is_clean(self) -> None:
        ast = parse(
            SECTION_HEADER
            + """\
       MAIN-SEC SECTION.
       M1.
           PERFORM S-READ
           PERFORM S-PROC
           STOP RUN.
       S-READ SECTION.
       R1.
           DISPLAY "READ".
       S-PROC SECTION.
       P1.
           DISPLAY "PROC"
           PERFORM S-READ.
       S-END SECTION.
       E1.
           STOP RUN.
""",
            recovery=FAIL_FAST,
        ).ast
        assert RecursionRiskAnalyzer().analyze(ast).risks == []


def _risks_for(procedure: str, extra_data: str = "", env: str = "") -> list:
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. LOOPS.\n"
        f"{env}"
        "       DATA DIVISION.\n"
        f"{extra_data}"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-X PIC 9 VALUE 0.\n"
        "       01 WS-EOF PIC X VALUE 'N'.\n"
        "       PROCEDURE DIVISION.\n"
        f"{procedure}"
    )
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None
    return RecursionRiskAnalyzer().analyze(result.ast).risks


class TestEscapeIsCheckedPerComponent:
    """Issue #393: escape is judged over the strongly connected component,
    and a SORT RETURN does not count as leaving the program."""

    def test_overlapping_goto_loops_with_no_exit_are_high(self) -> None:
        risks = _risks_for(
            "       P1. ADD 1 TO WS-X\n"
            "           IF WS-X = 1 GO TO P2 END-IF\n"
            "           GO TO P3.\n"
            "       P2. GO TO P1.\n"
            "       P3. GO TO P1.\n"
            "       P4. STOP RUN.\n"
        )
        assert sorted(r.procedures for r in risks) == [["P1", "P2"], ["P1", "P3"]]
        assert all(r.severity == "HIGH" and not r.has_escape for r in risks)

    def test_overlapping_goto_loops_with_an_exit_stay_medium(self) -> None:
        risks = _risks_for(
            "       P1. ADD 1 TO WS-X\n"
            "           IF WS-X = 1 GO TO P2 END-IF\n"
            "           GO TO P3.\n"
            "       P2. GO TO P1.\n"
            "       P3. IF WS-X = 9 GO TO P4 END-IF\n"
            "           GO TO P1.\n"
            "       P4. STOP RUN.\n"
        )
        assert len(risks) == 2
        assert all(r.severity == "MEDIUM" and r.has_escape for r in risks)

    def test_terminator_elsewhere_in_component_is_an_escape(self) -> None:
        risks = _risks_for(
            "       P1. ADD 1 TO WS-X\n"
            "           IF WS-X = 1 GO TO P2 END-IF\n"
            "           GO TO P3.\n"
            "       P2. GO TO P1.\n"
            "       P3. IF WS-X = 9 STOP RUN END-IF\n"
            "           GO TO P1.\n"
        )
        assert len(risks) == 2
        assert all(r.severity == "MEDIUM" for r in risks)

    def test_sort_return_is_not_a_program_exit(self) -> None:
        risks = _risks_for(
            "       M. SORT SW ON ASCENDING KEY SW-REC\n"
            "              INPUT PROCEDURE IS I1 OUTPUT PROCEDURE IS O1\n"
            "          STOP RUN.\n"
            "       I1. RELEASE SW-REC.\n"
            "       O1. RETURN SW AT END MOVE 'Y' TO WS-EOF END-RETURN\n"
            "           GO TO O2.\n"
            "       O2. DISPLAY SW-REC\n"
            "           GO TO O1.\n",
            extra_data="       FILE SECTION.\n       SD SW.\n       01 SW-REC PIC X(10).\n",
            env=(
                "       ENVIRONMENT DIVISION.\n"
                "       INPUT-OUTPUT SECTION.\n"
                "       FILE-CONTROL.\n"
                "           SELECT SW ASSIGN TO SORTWK.\n"
            ),
        )
        assert [r.procedures for r in risks] == [["O1", "O2"]]
        assert risks[0].severity == "HIGH"
        assert risks[0].has_escape is False

    def test_sort_return_loop_with_at_end_exit_stays_medium(self) -> None:
        risks = _risks_for(
            "       M. SORT SW ON ASCENDING KEY SW-REC\n"
            "              INPUT PROCEDURE IS I1 OUTPUT PROCEDURE IS O1 THRU O3\n"
            "          STOP RUN.\n"
            "       I1. RELEASE SW-REC.\n"
            "       O1. RETURN SW AT END GO TO O3 END-RETURN\n"
            "           GO TO O2.\n"
            "       O2. DISPLAY SW-REC\n"
            "           GO TO O1.\n"
            "       O3. EXIT.\n",
            extra_data="       FILE SECTION.\n       SD SW.\n       01 SW-REC PIC X(10).\n",
            env=(
                "       ENVIRONMENT DIVISION.\n"
                "       INPUT-OUTPUT SECTION.\n"
                "       FILE-CONTROL.\n"
                "           SELECT SW ASSIGN TO SORTWK.\n"
            ),
        )
        assert [r.procedures for r in risks] == [["O1", "O2"]]
        assert risks[0].severity == "MEDIUM"


FALL_THROUGH_P2 = "       P2.\n           DISPLAY 'P2'.\n"

GOTO_P2 = (
    "       P2.\n           IF WS-A = 1\n               GO TO P3\n           END-IF.\n"
)


def _program(p2_first: bool, p2: str) -> str:
    performs = ["           PERFORM P2.\n", "           PERFORM P3.\n"]
    if not p2_first:
        performs.reverse()
    return program(
        program_id="T",
        working_storage="       01 WS-A PIC 9 VALUE 0.\n",
        procedure="       MAIN-PARA.\n"
        "           DISPLAY 'START'.\n"
        "       P1.\n" + "".join(performs) + p2 + "       P3.\n"
        "           PERFORM P1.\n"
        "           STOP RUN.\n",
    )


CASES = [
    pytest.param(True, FALL_THROUGH_P2, id="perform-p2-first"),
    pytest.param(False, FALL_THROUGH_P2, id="perform-p3-first"),
    pytest.param(True, GOTO_P2, id="goto-perform-p2-first"),
    pytest.param(False, GOTO_P2, id="goto-perform-p3-first"),
]


@pytest.mark.parametrize(("p2_first", "p2"), CASES)
def test_recursion_check_reports_a_high_perform_risk_in_either_order_issue_203(
    p2_first: bool, p2: str
) -> None:
    ast = parse(_program(p2_first, p2), recovery=FAIL_FAST).ast
    risks = RecursionRiskAnalyzer().analyze(ast).risks
    assert any(
        r.mechanism == "PERFORM"
        and r.severity == "HIGH"
        and set(r.procedures) == {"P1", "P3"}
        for r in risks
    ), [(r.mechanism, r.severity, r.procedures) for r in risks]


def _restart_program(paragraphs: int) -> str:
    lines = [
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. R1.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 WS-A PIC 9(5).",
        "01 WS-ERR PIC X.",
        "PROCEDURE DIVISION.",
        "0000-START.",
        "    MOVE 0 TO WS-A.",
    ]
    for i in range(1, paragraphs):
        lines += [
            f"P{i:04d}.",
            "    ADD 1 TO WS-A",
            "    IF WS-ERR = 'Y' GO TO 0000-START END-IF.",
        ]
    lines += ["9999-END.", "    STOP RUN."]
    return "".join(f"       {line}\n" for line in lines)


def _counting(monkeypatch, owner, name):
    calls = [0]
    original = getattr(owner, name)

    def wrapper(*args, **kwargs):
        calls[0] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, wrapper)
    return calls


def test_restart_idiom_scans_the_edges_once_per_component_issue_373(monkeypatch):
    ast = parse(_restart_program(120), recovery=FAIL_FAST).ast
    built = _counting(monkeypatch, recursion_risk._FlowIndex, "__init__")
    escapes = _counting(monkeypatch, recursion_risk._FlowIndex, "_has_escape")
    report = RecursionRiskAnalyzer().analyze(ast)
    # One GO TO loop per paragraph, all in one component that can leave
    # (fall through to 9999-END's STOP RUN): unchanged output.
    assert len(report.risks) == 119
    assert {(r.mechanism, r.severity, r.has_escape) for r in report.risks} == {
        ("MIXED", "MEDIUM", True)
    }
    assert built[0] == 1
    assert escapes[0] == 1


def _source(exit_stmt: str) -> str:
    return f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 X PIC 9(4) VALUE 0.
       01 PGM PIC X(8) VALUE 'CEE3ABD'.
       PROCEDURE DIVISION.
       P1.
           ADD 1 TO X
           IF X > 5 {exit_stmt} END-IF
           GO TO P1.
"""


def _grades(exit_stmt: str) -> list[tuple[str, str]]:
    result = parse(_source(exit_stmt), recovery=FAIL_FAST, filename="lp.cbl")
    assert result.ast is not None
    report = RecursionRiskAnalyzer().analyze(result.ast)
    return [(r.mechanism, r.severity) for r in report.risks]


@pytest.mark.parametrize(
    "exit_stmt", ["CALL 'CEE3ABD'", 'CALL "ILBOABN0"', "STOP RUN", "GOBACK"]
)
def test_terminating_exit_grades_medium_issue_817(exit_stmt: str) -> None:
    assert _grades(exit_stmt) == [("GOTO", "MEDIUM")]


@pytest.mark.parametrize("exit_stmt", ["CALL PGM", "CALL 'SUBPGM'"])
def test_other_calls_are_no_exit_issue_817(exit_stmt: str) -> None:
    assert _grades(exit_stmt) == [("GOTO", "HIGH")]


# Regression tests for issue #515: a CALL to the program's own ENTRY name.
#
# ``RecursionRiskAnalyzer`` treated a CALL as self-recursive only when its
# target was the PROGRAM-ID. A CALL to one of the program's own ``ENTRY
# 'name'`` points re-enters the same load module just the same, and
# codebase-graph already resolves ENTRY names to their program.

_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RC1{recursive}.
       PROCEDURE DIVISION.
       P1.
           CALL 'RC1ALT'
           GOBACK.
       P2.
           ENTRY 'RC1ALT'.
           CALL 'RC1ALT'
           GOBACK.
"""

_NESTED = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTR.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'INR'
           GOBACK.
       ALT-PARA.
           ENTRY 'OUTRALT'.
           GOBACK.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INR.
       PROCEDURE DIVISION.
       INR-PARA.
           CALL 'OUTRALT'
           GOBACK.
       END PROGRAM INR.
       END PROGRAM OUTR.
"""


def _call_risks(source: str, unit: str | None = None):  # type: ignore[no-untyped-def]
    result = parse(source, recovery=FAIL_FAST, filename="rc.cbl")
    assert result.ast is not None
    ast = result.ast
    if unit is not None:
        ast = {u.program_name: u for u in ast.program_units()}[unit]
    report = RecursionRiskAnalyzer().analyze(ast)
    return [r for r in report.risks if r.mechanism == "CALL"]


def test_call_to_own_entry_is_self_recursive_issue_515() -> None:
    risks = _call_risks(_SOURCE.format(recursive=""))
    assert [(r.severity, r.program) for r in risks] == [
        ("HIGH", "RC1"),
        ("HIGH", "RC1"),
    ]
    assert "'RC1ALT', an ENTRY point of 'RC1'" in risks[0].explanation


def test_call_to_own_entry_of_recursive_program_is_low_issue_515() -> None:
    risks = _call_risks(_SOURCE.format(recursive=" IS RECURSIVE"))
    assert [r.severity for r in risks] == ["LOW", "LOW"]


def test_call_to_program_id_wording_unchanged_issue_515() -> None:
    source = _SOURCE.format(recursive="").replace("CALL 'RC1ALT'", "CALL 'RC1'")
    risks = _call_risks(source)
    assert len(risks) == 2
    assert "'RC1', the program's own PROGRAM-ID." in risks[0].explanation


def test_call_to_an_enclosing_programs_entry_issue_515() -> None:
    risks = _call_risks(_NESTED, unit="INR")
    assert [(r.severity, r.program) for r in risks] == [("HIGH", "OUTR")]
    # The container's own unit does not claim the inner CALL.
    assert _call_risks(_NESTED, unit="OUTR") == []


# ---------------------------------------------------------------------------
# 2. Abbreviated combined conditions nested under a further AND/OR are pinned
#    in tests/cobol/unit/parser/test_audit_findings.py
#    (TestFinding08ConditionTrees).
# ---------------------------------------------------------------------------


def _program_2(ws: str, proc: str, extra_header: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. REG1008.\n"
        + extra_header
        + "       DATA DIVISION.\n"
        + ws
        + "       PROCEDURE DIVISION.\n"
        + proc
    )


class TestRecursionRiskEscape:
    """3. A GO TO loop whose body holds an IF/EVALUATE was graded MEDIUM
    ("has another way out"): the synthetic IF_BRANCH / EVALUATE_BRANCH edges
    leave the cycle set (their target is a branch node), and counted as an
    escape. Only a transfer to a paragraph outside the cycle, or a
    program-terminating statement, is one."""

    def _risks(self, body: str):
        from lucille.cobol import RecursionRiskAnalyzer

        src = _program_2(
            "       WORKING-STORAGE SECTION.\n       01  WS-X PIC X.\n",
            "       MAIN.\n           GO TO L1.\n       L1.\n" + body,
        )
        result = parse(src, recovery=FAIL_FAST)
        assert result.errors == []
        return [r.to_dict() for r in RecursionRiskAnalyzer().analyze(result.ast).risks]

    def test_if_inside_the_loop_is_not_an_escape(self):
        risks = self._risks(
            "           IF WS-X = 'Y' DISPLAY 'HI' END-IF\n           GO TO L1.\n"
        )
        assert [r["severity"] for r in risks] == ["HIGH"]
        assert risks[0]["has_escape"] is False

    def test_evaluate_inside_the_loop_is_not_an_escape(self):
        risks = self._risks(
            "           EVALUATE WS-X\n              WHEN 'A' DISPLAY 'A'\n"
            "           END-EVALUATE\n           GO TO L1.\n"
        )
        assert [r["severity"] for r in risks] == ["HIGH"]

    def test_go_to_out_of_the_loop_is_an_escape(self):
        risks = self._risks(
            "           IF WS-X = 'Y' GO TO L2 END-IF\n           GO TO L1.\n"
            "       L2.\n           STOP RUN.\n"
        )
        assert [r["severity"] for r in risks] == ["MEDIUM"]
        assert risks[0]["has_escape"] is True


def _fixed(body: str) -> str:
    return "".join(f"       {line}\n" for line in body.strip("\n").splitlines())


def _parse(body: str):
    result = parse(_fixed(body), recovery=FAIL_FAST, filename="review.cbl")
    assert not result.errors, [str(e) for e in result.errors]
    assert result.ast is not None
    return result.ast


# ---------------------------------------------------------------------------
# 1. recursion-check: the priming-read idiom is not an infinite loop
# ---------------------------------------------------------------------------


class TestFinding1RecursionPrimingRead:
    PRIMING_READ = """
IDENTIFICATION DIVISION.
PROGRAM-ID. PRIME.
ENVIRONMENT DIVISION.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT IN-FILE ASSIGN TO INFILE.
DATA DIVISION.
FILE SECTION.
FD  IN-FILE.
01  IN-REC            PIC X(80).
WORKING-STORAGE SECTION.
01  WS-EOF            PIC X VALUE 'N'.
PROCEDURE DIVISION.
0000-MAIN.
    OPEN INPUT IN-FILE.
    PERFORM 1000-READ.
    PERFORM 2000-PROCESS UNTIL WS-EOF = 'Y'.
    CLOSE IN-FILE.
    STOP RUN.
1000-READ.
    READ IN-FILE AT END MOVE 'Y' TO WS-EOF.
2000-PROCESS.
    DISPLAY IN-REC.
    PERFORM 1000-READ.
"""

    def test_priming_read_is_not_a_cycle_risk(self):
        ast = _parse(self.PRIMING_READ)
        flow = ProgramFlowAnalyzer().analyze(ast)
        # 1000-READ is only ever PERFORMed, so its end returns to the
        # performer: no fall-through edge into 2000-PROCESS, and no MIXED
        # cycle through it (cobol-test run on PAYMAIN, 2026-11-06).
        assert not any(
            e.source == "1000-READ" and e.edge_type.value == "FALL_THROUGH"
            for e in flow.edges
        )
        assert flow.cycle_details == []
        # A PERFORM returns from the end of its range: not a runtime loop.
        report = RecursionRiskAnalyzer().analyze(ast, flow_report=flow)
        assert report.risks == []
        lint = LintAnalyzer(["recursion-check"]).analyze(ast)
        assert lint.findings == []

    def test_fall_through_into_performed_paragraph_still_reported(self):
        # A-PARA performs B-PARA, *and* falls into it; C-PARA jumps back.
        # B-PARA is entered by fall-through, so leaving it by fall-through is
        # real and the loop is real.
        ast = _parse("""
IDENTIFICATION DIVISION.
PROGRAM-ID. LOOPA.
PROCEDURE DIVISION.
A-PARA.
    PERFORM B-PARA.
    DISPLAY 'A'.
B-PARA.
    DISPLAY 'B'.
C-PARA.
    GO TO A-PARA.
""")
        report = RecursionRiskAnalyzer().analyze(ast)
        assert [r.mechanism for r in report.risks] == ["MIXED"]
        assert report.risks[0].severity == "HIGH"

    def test_goto_out_of_thru_range_still_reported(self):
        ast = _parse("""
IDENTIFICATION DIVISION.
PROGRAM-ID. LOOPB.
PROCEDURE DIVISION.
X-PARA.
    PERFORM A-PARA THRU C-PARA.
    STOP RUN.
A-PARA.
    DISPLAY 'A'.
B-PARA.
    DISPLAY 'B'.
C-PARA.
    GO TO X-PARA.
""")
        report = RecursionRiskAnalyzer().analyze(ast)
        assert [r.mechanism for r in report.risks] == ["MIXED"]


O2_HEAD = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. O2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-I PIC 9(3) VALUE 0.
       PROCEDURE DIVISION.
       0000-MAIN.
"""


def _risks(source: str) -> list[Any]:
    ast = parse(source, recovery=FAIL_FAST).ast
    flow = ProgramFlowAnalyzer().analyze(ast)
    return RecursionRiskAnalyzer().analyze(ast, flow).risks


class TestO2PerformOfTheNextParagraph:
    def test_fall_through_into_the_performing_paragraph(self) -> None:
        source = (
            O2_HEAD
            + """\
           CONTINUE.
       21500.
           ADD 1 TO WS-I
           PERFORM 21510.
       21510.
           ADD 1 TO WS-I.
       22203.
           IF WS-I < 5
              PERFORM 21500
           END-IF.
       22299.
           STOP RUN.
"""
        )
        assert _risks(source) == []

    def test_a_real_loop_through_the_same_hop_is_kept(self) -> None:
        source = (
            O2_HEAD
            + """\
           CONTINUE.
       21500.
           ADD 1 TO WS-I
           PERFORM 21510.
       21510.
           IF WS-I > 100
              STOP RUN
           END-IF
           GO TO 21500.
"""
        )
        assert [r.procedures for r in _risks(source)] == [["21500", "21510"]]
