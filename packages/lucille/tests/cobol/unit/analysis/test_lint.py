"""Tests for LintAnalyzer (lint.py).

Covers:
- Rule selection: default is every rule, an explicit subset is honoured and
  normalized to RULES order, an unknown rule id is rejected rather than
  silently ignored
- Findings carry the rule, severity, message, symbol and location a consumer
  needs, and are ordered by source position with locationless ones last
- Severity grading: per-finding where the underlying analyzer grades itself
  (MOVE ERROR/WARNING), fixed per rule otherwise, and info for an unused item
  that came from a copybook
- Identical findings from one analyzer collapse to one
- A rule that raises is recorded in failed_rules without costing the others
- Coverage caveats (unchecked MOVE operands) reach the report
- filter_by_severity, worst_severity, counts and to_dict shape
"""

from __future__ import annotations

import copy
import textwrap
from typing import Any
from unittest.mock import patch

import pytest

from lucille.cobol.analysis.lint import (
    RULES,
    SEVERITIES,
    LintAnalyzer,
    LintFinding,
    LintReport,
    _deduplicate,
    filter_by_severity,
    line_length_findings,
)
from lucille.cobol.models.ast_base import SourceLocation
from lucille.workspace.agent import fit_budget, wire_size
from tests.cobol._builders import FAIL_FAST, parse

# A program with one of nearly everything lint reports: an unused item, a
# lossy MOVE (WARNING), an illegal MOVE (ERROR), and a paragraph nothing
# performs.
PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LINTME.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-COUNTER        PIC 9(4) VALUE ZERO.
       01  WS-NEVER-USED     PIC X(10).
       01  WS-NAME           PIC X(20).
       01  WS-ALPHA          PIC A(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE WS-NAME TO WS-COUNTER
           MOVE WS-COUNTER TO WS-ALPHA
           PERFORM USED-PARA
           STOP RUN.
       USED-PARA.
           ADD 1 TO WS-COUNTER.
       ORPHAN-PARA.
           DISPLAY 'NEVER PERFORMED'.
"""

# A paragraph that PERFORMs itself: RecursionRiskAnalyzer grades that HIGH
# (no escape route), which lint maps to error.
RECURSIVE_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. RECPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-N PIC 9(4) VALUE ZERO.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM LOOP-PARA
           STOP RUN.
       LOOP-PARA.
           ADD 1 TO WS-N
           PERFORM LOOP-PARA.
"""

# Twelve sequential IFs: cyclomatic complexity 13, over the default
# `moderate` threshold of 10 and under `high` (20) -- a MODERATE rating,
# which lint reports as info rather than a warning.
COMPLEX_PROGRAM = (
    """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CPLX.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-N PIC 9(4) VALUE ZERO.
       PROCEDURE DIVISION.
       MAIN-PARA.
"""
    + "".join(
        f"           IF WS-N = {i}\n               ADD {i} TO WS-N\n           END-IF\n"
        for i in range(1, 13)
    )
    + "           STOP RUN.\n"
)

CLEAN_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CLEANONE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-COUNTER        PIC 9(4) VALUE ZERO.
       PROCEDURE DIVISION.
       MAIN-PARA.
           ADD 1 TO WS-COUNTER
           STOP RUN.
"""


# Three program units in one file, each with its own LINKAGE SECTION and
# ENTRY -- enough units that an O(units^2) interface-collection pass (one
# full scope walk per unit's own linkage-check) is distinguishable from an
# O(units) one (one scope walk shared by all three) by a call count.
THREE_UNIT_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTERP.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-OUTER            PIC X(5).
       PROCEDURE DIVISION USING LK-OUTER.
       OUTER-MAIN.
           CALL 'MIDDLEP' USING LK-OUTER.
           GOBACK.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MIDDLEP.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-MIDDLE           PIC X(5).
       PROCEDURE DIVISION USING LK-MIDDLE.
       MIDDLE-MAIN.
           CALL 'INNERP' USING LK-MIDDLE.
           GOBACK.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNERP.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-INNER            PIC X(5).
       PROCEDURE DIVISION USING LK-INNER.
       INNER-MAIN.
           GOBACK.
       END PROGRAM INNERP.
       END PROGRAM MIDDLEP.
       END PROGRAM OUTERP.
"""


def _ast(source: str = PROGRAM):
    result = parse(source, recovery=FAIL_FAST, filename="lintme.cbl")
    assert result.ast is not None
    return result.ast


def _by_rule(report: LintReport, rule: str) -> list[LintFinding]:
    return [f for f in report.findings if f.rule == rule]


class TestRuleSelection:
    def test_default_runs_every_rule(self) -> None:
        report = LintAnalyzer().analyze(_ast())
        assert report.rules_run == list(RULES)

    def test_explicit_subset_runs_only_those_rules(self) -> None:
        report = LintAnalyzer(["dead-code"]).analyze(_ast())
        assert report.rules_run == ["dead-code"]
        assert {f.rule for f in report.findings} == {"dead-code"}

    def test_selection_is_normalized_to_rules_order(self) -> None:
        # Same set, opposite argument order -> same report, so a caller's
        # --rule ordering can never change the output.
        forward = LintAnalyzer(["dead-code", "complexity"])
        backward = LintAnalyzer(["complexity", "dead-code"])
        assert forward.rules == backward.rules == ("dead-code", "complexity")

    def test_duplicate_rule_ids_collapse(self) -> None:
        assert LintAnalyzer(["dead-code", "dead-code"]).rules == ("dead-code",)

    def test_unknown_rule_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="unknown lint rule"):
            LintAnalyzer(["not-a-rule"])


class TestFindings:
    def test_unused_variable_is_reported_with_its_name(self) -> None:
        report = LintAnalyzer(["unused-variables"]).analyze(_ast())
        assert [f.symbol for f in report.findings] == ["WS-NEVER-USED"]
        finding = report.findings[0]
        assert finding.severity == "warning"
        assert finding.kind == "WORKING-STORAGE"
        assert finding.location is not None
        assert finding.location.line == 6

    def test_dead_paragraph_is_reported(self) -> None:
        report = LintAnalyzer(["dead-code"]).analyze(_ast())
        assert [f.symbol for f in report.findings] == ["ORPHAN-PARA"]
        assert report.findings[0].kind == "PARAGRAPH"
        assert report.findings[0].severity == "warning"

    def test_move_violations_keep_the_checkers_own_grading(self) -> None:
        report = LintAnalyzer(["move-type-check"]).analyze(_ast())
        graded = {f.kind: f.severity for f in report.findings}
        assert graded == {"WARNING": "warning", "ERROR": "error"}

    def test_clean_program_reports_nothing(self) -> None:
        report = LintAnalyzer().analyze(_ast(CLEAN_PROGRAM))
        assert report.findings == []
        assert report.worst_severity() is None
        assert report.failed_rules == []

    def test_findings_are_ordered_by_source_position(self) -> None:
        report = LintAnalyzer().analyze(_ast())
        lines = [f.location.line for f in report.findings if f.location is not None]
        assert lines == sorted(lines)

    def test_locationless_findings_sort_last(self) -> None:
        # A recursion risk describes a cycle across procedures, so it has no
        # single line -- it must not sort ahead of everything at line 0.
        located = LintFinding(
            rule="dead-code",
            severity="warning",
            message="located",
            location=SourceLocation(9, 1),
        )
        floating = LintFinding(
            rule="recursion-check", severity="error", message="floating"
        )
        with (
            patch.object(LintAnalyzer, "_dead_code", return_value=[located]),
            patch.object(LintAnalyzer, "_recursion_check", return_value=[floating]),
        ):
            report = LintAnalyzer(["dead-code", "recursion-check"]).analyze(_ast())
        assert [f.message for f in report.findings] == ["located", "floating"]

    def test_copybook_sourced_unused_item_is_only_informational(self) -> None:
        # Same program, but the caller knows WS-NEVER-USED arrived through a
        # COPY -- a copybook describes a whole record and no one program uses
        # every field of it, so that is not the program's problem.
        report = LintAnalyzer(["unused-variables"]).analyze(
            _ast(), copybook_item_names={"WS-NEVER-USED"}
        )
        assert [f.severity for f in report.findings] == ["info"]


class TestFlowDependentRules:
    def test_a_self_performing_paragraph_is_an_error_on_its_header(self) -> None:
        report = LintAnalyzer(["recursion-check"]).analyze(_ast(RECURSIVE_PROGRAM))
        assert len(report.findings) == 1
        finding = report.findings[0]
        assert finding.severity == "error"
        assert finding.kind == "PERFORM"
        assert finding.symbol == "LOOP-PARA"
        # A cycle spans procedures; it is anchored on its first procedure's
        # header, so an annotation or an inline suppression has a line.
        assert finding.location is not None
        lines = RECURSIVE_PROGRAM.splitlines()
        assert lines[finding.location.line - 1].strip().startswith("LOOP-PARA.")

    def test_a_moderately_complex_paragraph_is_informational(self) -> None:
        report = LintAnalyzer(["complexity"]).analyze(_ast(COMPLEX_PROGRAM))
        assert len(report.findings) == 1
        finding = report.findings[0]
        assert finding.severity == "info"
        assert finding.kind == "MODERATE"
        assert finding.symbol == "MAIN-PARA"
        assert "cyclomatic complexity 13" in finding.message

    def test_a_simple_paragraph_produces_no_complexity_finding(self) -> None:
        # LOW is the common case and says nothing worth a line of output.
        report = LintAnalyzer(["complexity"]).analyze(_ast(CLEAN_PROGRAM))
        assert report.findings == []


class TestDeduplication:
    def test_identical_findings_collapse(self) -> None:
        def finding() -> LintFinding:
            return LintFinding(
                rule="io-sequence",
                severity="error",
                message="READ before OPEN",
                location=SourceLocation(100, 5),
                symbol="EMP-FILE",
                kind="READ_BEFORE_OPEN",
            )

        # Two separately-built objects, not the same one twice: dedup keys on
        # what a consumer can see, not on object identity.
        assert len(_deduplicate([finding(), finding()])) == 1

    def test_findings_differing_only_by_line_are_both_kept(self) -> None:
        first = LintFinding(
            rule="io-sequence",
            severity="error",
            message="READ before OPEN",
            location=SourceLocation(100, 5),
        )
        second = LintFinding(
            rule="io-sequence",
            severity="error",
            message="READ before OPEN",
            location=SourceLocation(120, 5),
        )
        assert len(_deduplicate([first, second])) == 2

    def test_deduplication_preserves_order(self) -> None:
        a = LintFinding(rule="dead-code", severity="warning", message="a")
        b = LintFinding(rule="dead-code", severity="warning", message="b")
        assert [f.message for f in _deduplicate([a, b, a])] == ["a", "b"]


class TestRuleFailureIsolation:
    def test_a_raising_rule_does_not_take_down_the_report(self) -> None:
        with patch.object(LintAnalyzer, "_dead_code", side_effect=RuntimeError("boom")):
            report = LintAnalyzer(["dead-code", "unused-variables"]).analyze(_ast())
        assert report.rules_run == ["unused-variables"]
        assert report.failed_rules == [
            {"rule": "dead-code", "error": "RuntimeError: boom"}
        ]
        # The rule that did run still contributed its findings.
        assert [f.symbol for f in report.findings] == ["WS-NEVER-USED"]


class TestCaveats:
    def test_unchecked_move_operands_are_surfaced(self) -> None:
        # MoveTypeChecker cannot categorize an operand it never saw declared,
        # so "no MOVE findings" here does NOT mean the MOVEs were checked.
        source = PROGRAM.replace(
            "           MOVE WS-NAME TO WS-COUNTER",
            "           MOVE UNDECLARED-FIELD TO WS-COUNTER",
        )
        report = LintAnalyzer(["move-type-check"]).analyze(_ast(source))
        assert any("move-type-check skipped" in c for c in report.caveats)

    def test_function_sources_do_not_blame_a_missing_copy(self) -> None:
        # Issue #291: MOVE FUNCTION TRIM(...) is checked, so no caveat at all.
        source = PROGRAM.replace(
            "           MOVE WS-NAME TO WS-COUNTER",
            "           MOVE FUNCTION TRIM(WS-NAME) TO WS-NAME",
        )
        report = LintAnalyzer(["move-type-check"]).analyze(_ast(source))
        assert report.caveats == []

    def test_uncheckable_function_source_names_the_real_reason(self) -> None:
        source = PROGRAM.replace(
            "           MOVE WS-NAME TO WS-COUNTER",
            "           MOVE FUNCTION NATIONAL-OF(WS-NAME) TO WS-NAME",
        )
        report = LintAnalyzer(["move-type-check"]).analyze(_ast(source))
        assert len(report.caveats) == 1
        assert "intrinsic FUNCTION" in report.caveats[0]
        assert "--copybook-path" not in report.caveats[0]

    def test_both_kinds_of_skipped_move_get_their_own_caveat(self) -> None:
        source = PROGRAM.replace(
            "           MOVE WS-NAME TO WS-COUNTER",
            "           MOVE UNDECLARED-FIELD TO WS-COUNTER\n"
            "           MOVE FUNCTION NUMVAL(WS-NAME) TO WS-NAME",
        )
        report = LintAnalyzer(["move-type-check"]).analyze(_ast(source))
        assert len(report.caveats) == 2
        copybook, function = report.caveats
        assert "skipped 1 MOVE operand(s)" in copybook
        assert "--copybook-path" in copybook
        assert "skipped 1 MOVE operand(s)" in function
        assert "intrinsic FUNCTION" in function
        assert "--copybook-path" not in function

    def test_no_caveats_when_everything_was_checkable(self) -> None:
        report = LintAnalyzer().analyze(_ast(CLEAN_PROGRAM))
        assert report.caveats == []


class TestSeverityHelpers:
    def test_severities_are_ordered_most_severe_first(self) -> None:
        assert SEVERITIES == ("error", "warning", "info")

    @pytest.mark.parametrize(
        ("minimum", "expected"),
        [
            ("error", ["error"]),
            ("warning", ["error", "warning"]),
            ("info", ["error", "warning", "info"]),
        ],
    )
    def test_filter_by_severity(self, minimum: str, expected: list[str]) -> None:
        findings = [
            LintFinding(rule="dead-code", severity=s, message=s) for s in SEVERITIES
        ]
        assert [f.severity for f in filter_by_severity(findings, minimum)] == expected

    def test_filter_rejects_an_unknown_severity(self) -> None:
        with pytest.raises(ValueError, match="unknown severity"):
            filter_by_severity([], "critical")

    def test_worst_severity_is_the_most_severe_present(self) -> None:
        report = LintReport(
            findings=[
                LintFinding(rule="dead-code", severity="warning", message="w"),
                LintFinding(rule="io-sequence", severity="error", message="e"),
            ]
        )
        assert report.worst_severity() == "error"


class TestReportShape:
    def test_to_dict(self) -> None:
        report = LintAnalyzer().analyze(_ast())
        data = report.to_dict()
        assert set(data) == {
            "findings",
            "rules_run",
            "failed_rules",
            "caveats",
            "summary",
        }
        assert data["summary"]["total"] == len(report.findings)
        assert data["summary"]["error"] == report.error_count
        assert data["summary"]["warning"] == report.warning_count
        assert data["summary"]["info"] == report.info_count
        assert data["summary"]["by_rule"] == report.counts_by_rule()
        finding = data["findings"][0]
        assert set(finding) == {
            "rule",
            "severity",
            "message",
            "location",
            "symbol",
            "kind",
        }

    def test_counts_by_rule_covers_every_finding(self) -> None:
        report = LintAnalyzer().analyze(_ast())
        assert sum(report.counts_by_rule().values()) == len(report.findings)


class TestFlowReportReuse:
    def test_a_provided_flow_report_is_not_rebuilt(self) -> None:
        from lucille.cobol.analysis.program_flow import ProgramFlowAnalyzer

        ast = _ast()
        flow_report = ProgramFlowAnalyzer().analyze(ast)
        with patch(
            "lucille.cobol.analysis.program_flow.ProgramFlowAnalyzer"
        ) as flow_analyzer_class:
            LintAnalyzer(["recursion-check", "complexity"]).analyze(
                ast, flow_report=flow_report
            )
        flow_analyzer_class.assert_not_called()

    def test_the_two_flow_rules_share_one_graph(self) -> None:
        from lucille.cobol.analysis.program_flow import ProgramFlowAnalyzer

        with patch(
            "lucille.cobol.analysis.program_flow.ProgramFlowAnalyzer",
            wraps=ProgramFlowAnalyzer,
        ) as flow_analyzer_class:
            LintAnalyzer(["recursion-check", "complexity"]).analyze(_ast())
        assert flow_analyzer_class.call_count == 1

    def test_linkage_check_collects_entry_interfaces_once_per_file(self) -> None:
        # Regression: every one of a file's N units' own linkage-check used
        # to redo LinkageChecker.check()'s whole-scope interface collection
        # from scratch (an O(N^2) cost in program units) instead of the
        # single scope-wide pass this now shares across all N. With three
        # units, the walk that visits each unit ONCE (_collect_interfaces)
        # must be called exactly 3 times in total -- not 3*3 = 9.
        from lucille.cobol.analysis.linkage_checker import LinkageChecker

        with patch.object(
            LinkageChecker,
            "_collect_interfaces",
            wraps=LinkageChecker._collect_interfaces,
            autospec=True,
        ) as collect:
            report = LintAnalyzer(["linkage-check"]).analyze(_ast(THREE_UNIT_PROGRAM))
        assert collect.call_count == 3
        # And the result is unaffected by sharing the collection: no false
        # linkage findings on a file where every CALL matches its callee's
        # declared interface exactly.
        assert _by_rule(report, "linkage-check") == []


_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. X2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  CUST-TOTAL  PIC 9(5).
       01  INIT        PIC X.
       01  1ST-NAME    PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 'A' TO 1ST-NAME
           PERFORM 1000-INIT THRU 1000-CUST-TOTAL
           PERFORM 2000-INIT
           GO TO 1000-CUST-TOTAL.
       1000-INIT.
           DISPLAY 'R'.
       1000-CUST-TOTAL.
           EXIT.
       2000-INIT.
           STOP RUN.
"""


def _ast_2(source: str = _SOURCE):
    result = parse(source, recovery=FAIL_FAST)
    assert result.errors == []
    return result.ast


def test_lint_reports_them_too_issue_487():
    report = LintAnalyzer(["unused-variables"]).analyze(_ast_2())
    assert {"CUST-TOTAL", "INIT"} <= {f.symbol for f in report.findings}


_CLASS_PROGRAM = """\
IDENTIFICATION DIVISION.
PROGRAM-ID. CLS.
ENVIRONMENT DIVISION.
CONFIGURATION SECTION.
SPECIAL-NAMES.
    CLASS VALID-CODE IS 'A' THRU 'F' 'X'.
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT IN-F ASSIGN TO INDD.
DATA DIVISION.
FILE SECTION.
FD IN-F.
01 IN-REC.
   05 IN-CODE PIC X(3).
   05 IN-AMT  PIC 9(5).
WORKING-STORAGE SECTION.
01 WS-ERR PIC 9(3) VALUE 0.
01 WS-C PIC X.
PROCEDURE DIVISION.
    OPEN INPUT IN-F
    READ IN-F
    IF IN-CODE IS NOT VALID-CODE
       ADD 1 TO WS-ERR
    END-IF
    EVALUATE TRUE
       WHEN WS-C IS VALID-CODE DISPLAY 'V'
    END-EVALUATE
    PERFORM UNTIL WS-C IS NOT VALID-CODE
       MOVE 'Z' TO WS-C
    END-PERFORM
    DISPLAY WS-ERR IN-AMT
    CLOSE IN-F
    GOBACK.
"""

_OMITTED_PROGRAM = """\
IDENTIFICATION DIVISION.
PROGRAM-ID. OMIT.
DATA DIVISION.
WORKING-STORAGE SECTION.
01 WS-X PIC X.
LINKAGE SECTION.
01 L-A PIC X.
01 L-OPT PIC X.
PROCEDURE DIVISION USING L-A L-OPT.
    IF L-OPT IS OMITTED
       MOVE 'D' TO WS-X
    ELSE
       MOVE 'P' TO WS-X
    END-IF
    DISPLAY WS-X L-A
    GOBACK.
"""


def _parse(source: str):
    result = parse(source)
    assert not result.errors
    return result.ast


def test_tested_field_is_referenced_not_unused_issue_539() -> None:
    for source in (_CLASS_PROGRAM, _OMITTED_PROGRAM):
        report = LintAnalyzer(["unused-variables"]).analyze(_parse(source))
        assert report.findings == []


@pytest.mark.parametrize("condition", ["WS-I EXCEEDS WS-J", "WS-I VALID-CODE"])
def test_undecomposed_until_guard_still_references_its_fields_issue_539(
    condition,
) -> None:
    # PERFORM UNTIL is now walked through its condition_tree; a node the
    # builder could not decompose keeps only metadata.raw_condition, which
    # must still yield the fields (main read them from the raw text).
    ast = _parse(
        "IDENTIFICATION DIVISION.\nPROGRAM-ID. T.\nDATA DIVISION.\n"
        "WORKING-STORAGE SECTION.\n01 WS-I PIC 9.\n01 WS-J PIC 9.\n"
        f"PROCEDURE DIVISION.\nMAIN-PARA.\n    PERFORM UNTIL {condition}\n"
        "       DISPLAY 'Z'\n    END-PERFORM\n    STOP RUN.\n"
    )
    report = LintAnalyzer(["unused-variables"]).analyze(ast)
    flagged = {f.symbol for f in report.findings}
    assert "WS-I" not in flagged


def _program(*body: str, selects: tuple[str, ...] = ()) -> str:
    lines = (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. IO2.",
        "ENVIRONMENT DIVISION.",
        "INPUT-OUTPUT SECTION.",
        "FILE-CONTROL.",
        *(selects or ("    SELECT F2 ASSIGN TO DD2 FILE STATUS FS.",)),
        "DATA DIVISION.",
        "FILE SECTION.",
        "FD F2.",
        "01 R2.",
        "   05 R2-KEY PIC X(4).",
        "   05 R2-DATA PIC X(6).",
        "WORKING-STORAGE SECTION.",
        "01 FS PIC XX.",
        "01 WS-X PIC 9 VALUE 0.",
        "PROCEDURE DIVISION.",
        "MAIN-PARA.",
        *body,
    )
    return "".join(f"       {line}\n" for line in lines)


ISSUE_REPRO = _program(
    "    OPEN OUTPUT F2",
    "    READ F2 END-READ",
    "    CLOSE F2",
    "    OPEN INPUT F2",
    "    WRITE R2",
    "    CLOSE F2",
    "    OPEN EXTEND F2",
    "    REWRITE R2",
    "    CLOSE F2 WITH LOCK",
    "    OPEN INPUT F2",
    "    STOP RUN.",
)


def test_mode_errors_are_lint_errors_issue_548():
    result = parse(ISSUE_REPRO, recovery=FAIL_FAST)
    findings = LintAnalyzer(["io-sequence"]).analyze(result.ast).findings
    assert {f.severity for f in findings} == {"error"}
    assert len(findings) == 4


SOURCE = "".join(
    f"       {line}\n"
    for line in (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. ALLOC2.",
        "DATA DIVISION.",
        "WORKING-STORAGE SECTION.",
        "01 WS-PTR USAGE POINTER.",
        "01 WS-N PIC 9(4) VALUE 10.",
        "LINKAGE SECTION.",
        "01 LK-BUF PIC X(100).",
        "01 LK-BUF2 PIC X(10).",
        "01 LK-UNUSED PIC X(10).",
        "PROCEDURE DIVISION.",
        "MAIN-PARA.",
        "    ALLOCATE LK-BUF INITIALIZED RETURNING WS-PTR",
        "    ALLOCATE LK-BUF2",
        "    ALLOCATE WS-N CHARACTERS RETURNING WS-PTR",
        "    DISPLAY LK-BUF",
        "    FREE WS-PTR",
        "    GOBACK.",
    )
)


def _ast_3():
    result = parse(SOURCE, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast


def test_lint_reports_only_the_unused_item_issue_570():
    findings = LintAnalyzer(["linkage-check"]).analyze(_ast_3()).findings
    assert [f.symbol for f in findings] == ["LK-UNUSED"]


SOURCE_2 = "".join(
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


def _ast_4():
    result = parse(SOURCE_2, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast


def test_lint_reports_both_unused_items_issue_588():
    findings = LintAnalyzer(["unused-variables"]).analyze(_ast_4()).findings
    assert sorted(f.symbol for f in findings) == ["CUSTFIL", "SUBPGM"]


def _source(*linkage: str, using: str) -> str:
    lines = (
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. LK.",
        "DATA DIVISION.",
        "LINKAGE SECTION.",
        *linkage,
        f"PROCEDURE DIVISION USING {using}.",
        "    GOBACK.",
    )
    return "".join(f"       {line}\n" for line in lines)


def test_lint_has_no_linkage_finding_for_the_overlay_issue_596():
    source = _source(
        "01 LK-A PIC X(10).",
        "01 LK-B REDEFINES LK-A PIC 9(10).",
        using="LK-A",
    )
    ast = parse(source, recovery=FAIL_FAST).ast
    assert LintAnalyzer(["linkage-check"]).analyze(ast).findings == []


_SOURCE_2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MV.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 W PIC X(8).
       01 N PIC 9(4).
       PROCEDURE DIVISION.
           MOVE LENGTH OF W TO N
           MOVE SORT-RETURN TO N
           MOVE WHEN-COMPILED TO W
           MOVE XML-CODE TO N
           MOVE JSON-CODE TO N
           MOVE SORT-CORE-SIZE TO N
           MOVE SORT-FILE-SIZE TO N
           MOVE SORT-MODE-SIZE TO N
           MOVE SORT-CONTROL TO W
           MOVE SORT-MESSAGE TO W
           MOVE N TO SORT-RETURN
           STOP RUN.
"""


def _ast_5(source: str = _SOURCE_2):  # type: ignore[no-untyped-def]
    result = parse(source, recovery=FAIL_FAST, filename="mv.cbl")
    assert result.ast is not None
    return result.ast


def test_lint_has_no_copybook_caveat_issue_520() -> None:
    report = LintAnalyzer().analyze(_ast_5())
    assert not any("COPY" in caveat for caveat in report.caveats)


_SOURCE_3 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. HV.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL DECLARE C1 CURSOR FOR
               SELECT A FROM T WHERE K = :WS-KEY
           END-EXEC.
       01 WS-KEY.
          05 WS-KEY-A PIC X(3).
       01 HV.
          49 HV-LEN PIC S9(4) COMP.
          49 HV-TXT PIC X(30).
       01 HV2.
          05 HV2-A PIC X(3).
          05 HV2-B PIC X(3).
       01 HV2-IND.
          05 HV2-IND-A PIC S9(4) COMP.
          05 HV2-IND-B PIC S9(4) COMP.
       01 WS-GRP.
          05 WS-GRP-A PIC X.
       01 WS-UNUSED PIC X.
       PROCEDURE DIVISION.
           EXEC SQL SELECT NAME INTO :HV FROM T END-EXEC
           EXEC SQL SELECT A, B INTO :HV2:HV2-IND FROM T END-EXEC
           MOVE SPACES TO WS-GRP
           GOBACK.
"""


def _ast_6():
    result = parse(_SOURCE_3, recovery=FAIL_FAST)
    assert result.errors == []
    return result.ast


# Issue #378 (same fix): a host variable named only in a WORKING-STORAGE
# DECLARE CURSOR -- the standard IBM layout -- is read when OPEN runs.
_CURSOR_ONLY = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CURS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-MIN-BAL PIC S9(9)V99 COMP-3.
           EXEC SQL DECLARE C1 CURSOR FOR SELECT ACCT_ID FROM ACCOUNT
               WHERE BALANCE > :WS-MIN-BAL END-EXEC.
       01 WS-UNUSED PIC X.
       PROCEDURE DIVISION.
           EXEC SQL OPEN C1 END-EXEC
           GOBACK.
"""


def test_lint_does_not_warn_on_the_varchar_pair_issue_531():
    report = LintAnalyzer(["unused-variables"]).analyze(_ast_6())
    symbols = {f.symbol for f in report.findings}
    assert "HV-LEN" not in symbols
    assert "HV-TXT" not in symbols
    assert "WS-UNUSED" in symbols


def test_issue_378_cursor_only_host_variable_is_used():
    result = parse(_CURSOR_ONLY, recovery=FAIL_FAST)
    assert result.errors == []
    report = LintAnalyzer(["unused-variables"]).analyze(result.ast)
    assert {f.symbol for f in report.findings} == {"WS-UNUSED"}


def test_lint_grades_it_a_warning_issue_736() -> None:
    lines = [
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. IO.",
        "ENVIRONMENT DIVISION.",
        "INPUT-OUTPUT SECTION.",
        "FILE-CONTROL.",
        "    SELECT F1 ASSIGN TO 'f1.dat'.",
        "DATA DIVISION.",
        "FILE SECTION.",
        "FD  F1.",
        "01  R1 PIC X(4).",
        "PROCEDURE DIVISION.",
        "MAIN.",
        "    OPEN I-O F1",
        "    REWRITE R1",
        "    CLOSE F1",
        "    STOP RUN.",
    ]
    source = "".join(f"       {line}\n" for line in lines)
    result = parse(source, recovery=FAIL_FAST, filename="io.cbl")
    assert result.ast is not None
    findings = LintAnalyzer(["io-sequence"]).analyze(result.ast).findings
    assert [(f.kind, f.severity) for f in findings] == [
        ("REWRITE_WITHOUT_READ", "warning")
    ]


def _program_2(body: str, data: str = "", env: str = "") -> str:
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


class TestListingDirectivesAreNotStatements:
    def test_eject_after_stop_run_is_not_a_fall_through(self):
        source = _program_2(
            """\
            MAIN-PARA.
                PERFORM P1
                STOP RUN.
            EJECT
            P1.
                MOVE 1 TO WS-A.
            SKIP1
            """,
            data=_WS,
        )
        assert _findings(source, "perform-range") == []
        main, p1 = _parse_2(source).ast.find_all_by_type("CobolParagraph")
        assert [type(s).__name__ for s in main.statements] == [
            "PerformStatement",
            "StopStatement",
        ]
        assert [type(s).__name__ for s in p1.statements] == ["MoveStatement"]

    def test_paragraph_holding_only_directives_is_empty(self):
        source = _program_2("""\
            MAIN-PARA.
                STOP RUN.
            P2.
                EJECT.
                SKIP2
                TITLE 'NEXT PAGE'.
            P3.
                STOP RUN.
            """)
        paras = _parse_2(source).ast.find_all_by_type("CobolParagraph")
        assert paras[1].statements == []

    @pytest.mark.parametrize("directive", ["EJECT", "EJECT.", "SKIP3", "TITLE 'X'"])
    def test_directive_inside_if_and_evaluate_bodies(self, directive):
        source = _program_2(
            f"""\
            MAIN-PARA.
                IF WS-A = 1
                   MOVE 2 TO WS-A
            {directive}
                ELSE
                   MOVE 3 TO WS-A
                END-IF
                EVALUATE WS-A
                  WHEN 1
            {directive}
                    DISPLAY 'A'
                  WHEN OTHER
                    DISPLAY 'B'
                END-EVALUATE
                STOP RUN.
            """,
            data=_WS,
        )
        result = _parse_2(source)
        assert result.warnings == []
        [para] = result.ast.find_all_by_type("CobolParagraph")
        if_stmt, evaluate, stop = para.statements
        assert [type(s).__name__ for s in if_stmt.then_statements] == ["MoveStatement"]
        assert [type(s).__name__ for s in if_stmt.else_statements] == ["MoveStatement"]
        when = evaluate.to_dict()["when_clauses"][0]
        assert when["selectors"] == [{"type": "Literal", "value": "1"}]
        assert type(stop).__name__ == "StopStatement"

    def test_directive_between_operands(self):
        source = _program_2(
            """\
            MAIN-PARA.
                MOVE 1
            EJECT
                  TO WS-A
                STOP RUN.
            """,
            data=_WS,
        )
        [para] = _parse_2(source).ast.find_all_by_type("CobolParagraph")
        move = para.statements[0]
        assert move.source == "1"
        assert move.targets == ["WS-A"]

    def test_directive_sharing_a_line_is_still_a_statement(self):
        source = _program_2("""\
            MAIN-PARA.
                CONTINUE EJECT
                STOP RUN.
            """)
        [para] = _parse_2(source).ast.find_all_by_type("CobolParagraph")
        assert [type(s).__name__ for s in para.statements] == [
            "ContinueStatement",
            "EjectStatement",
            "StopStatement",
        ]


class TestFillerRedefinesWrites:
    @pytest.mark.parametrize(
        "data",
        [
            """\
            WORKING-STORAGE SECTION.
            01 WS-REC.
               05 WS-DATE.
                  10 WS-YYYY PIC 9(4).
                  10 WS-MM   PIC 99.
               05 FILLER REDEFINES WS-DATE.
                  10 WS-DATE-X PIC X(6).
            """,
            """\
            WORKING-STORAGE SECTION.
            01 WS-DATE.
               05 WS-YYYY PIC 9(4).
               05 WS-MM   PIC 99.
            01 FILLER REDEFINES WS-DATE.
               05 WS-DATE-X PIC X(6).
            """,
        ],
        ids=["level-05", "level-01"],
    )
    def test_write_through_filler_redefines_initializes(self, data):
        source = _program_2(
            """\
            MAIN-PARA.
                MOVE '202611' TO WS-DATE-X
                DISPLAY WS-YYYY WS-MM
                STOP RUN.
            """,
            data=textwrap.dedent(data),
        )
        assert _findings(source, "uninitialized") == []

    def test_never_written_item_is_still_reported(self):
        source = _program_2(
            """\
            MAIN-PARA.
                DISPLAY WS-YYYY
                STOP RUN.
            """,
            data=textwrap.dedent("""\
                WORKING-STORAGE SECTION.
                01 WS-DATE.
                   05 WS-YYYY PIC 9(4).
                01 FILLER REDEFINES WS-DATE.
                   05 WS-DATE-X PIC X(4).
                """),
        )
        assert [f["symbol"] for f in _findings(source, "uninitialized")] == ["WS-YYYY"]


class TestO3StrayTextAfterPeriod:
    @staticmethod
    def _line(code: str, tail: str) -> str:
        return (code + " " * 72)[:71] + tail

    def _findings(self, *lines: str) -> list[Any]:
        source = "\n".join(
            [
                "       IDENTIFICATION DIVISION.",
                "       PROGRAM-ID. O3.",
                "       PROCEDURE DIVISION.",
                "       P1.",
                *lines,
                "           STOP RUN.",
            ]
        )
        return line_length_findings("O3.cbl", source + "\n")

    def test_period_in_column_72_is_info(self) -> None:
        (finding,) = self._findings(
            self._line("           MOVE 12345 TO RETURN-CODE", ".ATE")
        )
        assert finding.severity == "info"
        assert "nothing is cut" in finding.message

    def test_a_cut_word_is_still_a_warning(self) -> None:
        (finding,) = self._findings(self._line("           DISPLAY 'X'", "YHYCA"))
        assert finding.severity == "warning"
        assert "cut short" in finding.message

    def test_period_in_column_72_inside_a_literal_is_a_warning(self) -> None:
        # #908: the column-72 ``.`` is literal text, so ``50 USD'.`` is cut.
        (finding,) = self._findings(
            self._line("           DISPLAY 'AMOUNT IS 12." + "X" * 37, ".50 USD'.")
        )
        assert finding.severity == "warning"
        assert "cut short" in finding.message

    def test_closed_literal_before_period_in_column_72_is_info(self) -> None:
        (finding,) = self._findings(
            self._line("           DISPLAY 'IT''S' 'OK'", ".ATE")
        )
        assert finding.severity == "info"


class TestO2GoToLoopIsNotLinted:
    def test_a_read_loop_with_an_exit(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. G.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-I PIC 9(3) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM LOOP-PARA THRU LOOP-EXIT
           GOBACK.
       LOOP-PARA.
           ADD 1 TO WS-I
           IF WS-I > 10
              GO TO LOOP-EXIT
           END-IF
           GO TO LOOP-PARA.
       LOOP-EXIT.
           EXIT.
"""
        report = LintAnalyzer(["recursion-check"]).analyze(
            parse(source, recovery=FAIL_FAST).ast
        )
        assert report.findings == []


class TestO3CommentPastColumn80:
    def test_comment_line(self) -> None:
        # Reported again since 2026-11-16 (every line past column 80 is), but
        # only as a warning: nothing the compiler reads is lost.
        [finding] = line_length_findings(
            "P.cbl", "      * a note".ljust(90, "x") + "\n"
        )
        assert (finding.kind, finding.severity) == ("LINE_PAST_COLUMN_80", "warning")

    def test_code_past_80_is_still_an_error(self) -> None:
        line = "           DISPLAY 'X'.".ljust(72) + "ABCDEFGHIJKL"
        [finding] = line_length_findings("P.cbl", line + "\n")
        assert finding.severity == "error"


class TestO4UsingOnlyLinkage:
    def test_reworded_and_info(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. K.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-A PIC X(10).
       01  LK-B PIC X(10).
       PROCEDURE DIVISION USING LK-A LK-B.
           MOVE SPACES TO LK-A
           GOBACK.
"""
        report = LintAnalyzer(["unused-variables"]).analyze(
            parse(source, recovery=FAIL_FAST).ast
        )
        [finding] = report.findings
        assert finding.symbol == "LK-B"
        assert finding.severity == "info"
        assert "received in the USING list but never used" in finding.message

    def test_returning_operand_is_not_a_using_parameter(self) -> None:
        # The RETURNING operand is the value handed back, not a USING
        # operand: an unused RETURNING item stays a warning, while an
        # unused USING item is info.
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. K.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-IN PIC X(10).
       01  LK-OUT PIC X(10).
       01  LK-SPARE PIC X(10).
       PROCEDURE DIVISION USING LK-IN RETURNING LK-OUT.
           MOVE SPACES TO LK-IN
           GOBACK.
"""
        report = LintAnalyzer(["unused-variables"]).analyze(
            parse(source, recovery=FAIL_FAST).ast
        )
        by_symbol = {f.symbol: f for f in report.findings}
        assert by_symbol["LK-OUT"].severity == "warning"
        assert by_symbol["LK-SPARE"].severity == "warning"


class TestO5EnvelopeIsTrimmed:
    def _result(self) -> dict[str, Any]:
        return {
            "surface_version": "1",
            "answer": {
                "programs": [
                    {"program": f"PGM{n:03d}", "grade": "A"} for n in range(40)
                ],
                "copybooks": [f"MISS{n}" for n in range(20)],
            },
            "caveats": [
                {"kind": "unresolved-copybook", "message": f"MISS{n} not found " * 3}
                for n in range(12)
            ],
            "truncated": [],
            "next": ['program_brief(file="src/PGM000.cbl")'],
        }

    def test_a_small_budget_is_met(self) -> None:
        result = fit_budget(self._result(), 1500)
        assert wire_size(result) <= 1500
        assert "next" not in result
        assert len(result["caveats"]) >= 1

    def test_an_impossible_budget_keeps_one_item_per_list(self) -> None:
        result = fit_budget(self._result(), 10)
        assert len(result["answer"]["programs"]) == 1

    def test_a_roomy_budget_keeps_the_envelope(self) -> None:
        original = self._result()
        result = fit_budget(copy.deepcopy(original), 100_000)
        assert result == original
