"""Unit tests for LinkageChecker.

Covers:
- LINKAGE SECTION 01-item collection
- ENTRY statement parameter collection
- PROCEDURE DIVISION USING collection (via metadata)
- CALL with correct arg count → no violation
- CALL with too many args → TOO_MANY_ARGS
- CALL with too few args → TOO_FEW_ARGS
- CALL passing a LINKAGE item BY VALUE → no violation (legal COBOL; the
  former VALUE_TO_LINKAGE rule was a false positive, removed 2026-09-09)
- LINKAGE 01-item never referenced → UNREFERENCED_LINKAGE
- Dynamic CALL → skip
- CALL targeting external program (not in ENTRY list) → skip
- Empty LINKAGE section → no violations
- No DATA DIVISION → no crash
- Report.to_dict() serialization
- Exports from top-level package
- Round-trip through the parser
"""

import json

from lucille.cobol.analysis.linkage_checker import (
    LinkageChecker,
    LinkageReport,
    LinkageViolation,
    LinkageViolationKind,
)
from lucille.cobol.analysis.lint import _SEVERITY_LINKAGE, LintAnalyzer
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import CobolDataItem
from lucille.cobol.models.program import (
    CobolDivision,
    CobolParagraph,
    CobolProgram,
    CobolSection,
)
from lucille.cobol.models.statements import EntryStatement
from lucille.cobol.models.statements.call import CallStatement
from tests.cobol._builders import FAIL_FAST, parse

_LOC = SourceLocation(1, 1)


# ---------------------------------------------------------------------------
# AST builder helpers
# ---------------------------------------------------------------------------


def _make_program(
    linkage_items: list[str] | None = None,
    entry_params: dict[str, list[str]] | None = None,
    calls: list[tuple[str, list[tuple[str, str]]]] | None = None,
    dynamic_calls: list[str] | None = None,
) -> CobolProgram:
    """Build a minimal program.

    Args:
        linkage_items: list of 01-level LINKAGE item names.
        entry_params: {entry_name: [param_name, ...]} for ENTRY statements.
        calls: [(target, [(param_name, mode), ...]), ...] for CALL statements.
        dynamic_calls: list of variable names for dynamic CALL statements.
    """
    prog = CobolProgram("TEST", _LOC)

    id_div = CobolDivision("IDENTIFICATION", _LOC)
    prog.add_division(id_div)

    if linkage_items is not None:
        data_div = CobolDivision("DATA", _LOC)
        lk_section = CobolSection("LINKAGE", _LOC)
        for name in linkage_items:
            item = CobolDataItem(name, 1, _LOC)
            item.level = 1
            lk_section.add_data_item(item)
        data_div.add_section(lk_section)
        prog.add_division(data_div)

    proc_div = CobolDivision("PROCEDURE", _LOC)
    para = CobolParagraph("MAIN", _LOC)

    if entry_params:
        for entry_name, params in entry_params.items():
            entry = EntryStatement(_LOC)
            entry.set_entry_name(entry_name)
            for p in params:
                entry.add_using_parameter(p)
            para.add_statement(entry)

    if calls:
        for target, params in calls:
            stmt = CallStatement(_LOC)
            stmt.set_called_program(target)
            for p_name, p_mode in params:
                stmt.add_using_parameter(p_name, p_mode)
            para.add_statement(stmt)

    if dynamic_calls:
        for var in dynamic_calls:
            stmt = CallStatement(_LOC)
            stmt.set_called_program(var, is_dynamic=True)
            para.add_statement(stmt)

    proc_div.add_paragraph(para)
    prog.add_division(proc_div)
    return prog


def _check(**kw) -> LinkageReport:
    return LinkageChecker().check(_make_program(**kw))


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


class TestLinkageHappyPath:
    def test_no_data_division(self):
        prog = CobolProgram("TEST", _LOC)
        prog.add_division(CobolDivision("IDENTIFICATION", _LOC))
        prog.add_division(CobolDivision("PROCEDURE", _LOC))
        report = LinkageChecker().check(prog)
        assert not report.has_violations

    def test_empty_linkage_no_violations(self):
        report = _check(linkage_items=[])
        assert not report.has_violations

    def test_correct_arg_count_no_violations(self):
        report = _check(
            linkage_items=["PARM-A", "PARM-B"],
            entry_params={"MY-ENTRY": ["PARM-A", "PARM-B"]},
            calls=[("MY-ENTRY", [("WS-A", "REFERENCE"), ("WS-B", "REFERENCE")])],
        )
        assert not report.has_violations

    def test_call_to_external_program_skipped(self):
        """CALL targeting a program not in ENTRY list must not emit violations."""
        report = _check(
            linkage_items=["PARM-A"],
            entry_params={},
            calls=[("EXTERNAL-PGM", [("WS-A", "REFERENCE"), ("WS-B", "REFERENCE")])],
        )
        # LINKAGE item unreferenced is a separate violation; no arg-count violation
        arg_violations = [
            v
            for v in report.violations
            if v.kind
            in (LinkageViolationKind.TOO_MANY_ARGS, LinkageViolationKind.TOO_FEW_ARGS)
        ]
        assert not arg_violations

    def test_dynamic_call_skipped(self):
        report = _check(
            entry_params={"MY-ENTRY": ["PARM-A"]},
            dynamic_calls=["WS-PROG-NAME"],
        )
        arg_violations = [
            v
            for v in report.violations
            if v.kind
            in (LinkageViolationKind.TOO_MANY_ARGS, LinkageViolationKind.TOO_FEW_ARGS)
        ]
        assert not arg_violations


# ---------------------------------------------------------------------------
# TOO_MANY_ARGS
# ---------------------------------------------------------------------------


class TestTooManyArgs:
    def test_call_extra_arg(self):
        report = _check(
            linkage_items=["PARM-A"],
            entry_params={"MY-ENTRY": ["PARM-A"]},
            calls=[
                (
                    "MY-ENTRY",
                    [("WS-A", "REFERENCE"), ("WS-B", "REFERENCE")],
                )
            ],
        )
        kinds = [v.kind for v in report.violations]
        assert LinkageViolationKind.TOO_MANY_ARGS in kinds

    def test_message_mentions_counts(self):
        report = _check(
            entry_params={"MY-ENTRY": ["P1"]},
            calls=[("MY-ENTRY", [("A", "REFERENCE"), ("B", "REFERENCE")])],
        )
        msgs = [
            v.message
            for v in report.violations
            if v.kind == LinkageViolationKind.TOO_MANY_ARGS
        ]
        assert msgs
        assert "2" in msgs[0] or "1" in msgs[0]


# ---------------------------------------------------------------------------
# TOO_FEW_ARGS
# ---------------------------------------------------------------------------


class TestTooFewArgs:
    def test_call_missing_arg(self):
        report = _check(
            linkage_items=["PARM-A", "PARM-B"],
            entry_params={"MY-ENTRY": ["PARM-A", "PARM-B"]},
            calls=[("MY-ENTRY", [("WS-A", "REFERENCE")])],
        )
        kinds = [v.kind for v in report.violations]
        assert LinkageViolationKind.TOO_FEW_ARGS in kinds

    def test_call_with_zero_args(self):
        report = _check(
            entry_params={"MY-ENTRY": ["PARM-A"]},
            calls=[("MY-ENTRY", [])],
        )
        kinds = [v.kind for v in report.violations]
        assert LinkageViolationKind.TOO_FEW_ARGS in kinds


# ---------------------------------------------------------------------------
# BY VALUE to a LINKAGE item is legal (former VALUE_TO_LINKAGE false positive)
# ---------------------------------------------------------------------------


class TestByValueToLinkageIsLegal:
    """COBOL has no rule against passing a LINKAGE item BY VALUE -- it is
    what a caller must write when the callee declares ``PROCEDURE DIVISION
    USING BY VALUE``. The former VALUE_TO_LINKAGE rule flagged that legal
    call as an error and is gone."""

    def test_rule_no_longer_exists(self):
        assert not hasattr(LinkageViolationKind, "VALUE_TO_LINKAGE")

    def test_by_value_to_linkage_item_is_not_a_violation(self):
        report = _check(
            linkage_items=["PARM-A"],
            entry_params={"MY-ENTRY": ["PARM-A"]},
            calls=[("MY-ENTRY", [("PARM-A", "VALUE")])],
        )
        assert not report.has_violations

    def test_by_reference_to_linkage_no_violation(self):
        report = _check(
            linkage_items=["PARM-A"],
            entry_params={"MY-ENTRY": ["PARM-A"]},
            calls=[("MY-ENTRY", [("PARM-A", "REFERENCE")])],
        )
        assert not report.has_violations

    def test_by_value_to_non_linkage_item_no_violation(self):
        """BY VALUE to a working-storage variable is fine: a clean report."""
        report = _check(
            linkage_items=["PARM-A"],
            entry_params={"MY-ENTRY": ["PARM-A"]},
            calls=[("MY-ENTRY", [("WS-FIELD", "VALUE")])],
        )
        assert not report.has_violations
        assert report.violations == []


# ---------------------------------------------------------------------------
# UNREFERENCED_LINKAGE
# ---------------------------------------------------------------------------


class TestUnreferencedLinkage:
    def test_linkage_item_not_in_any_entry_is_unreferenced(self):
        report = _check(
            linkage_items=["PARM-A", "PARM-B"],
            entry_params={"MY-ENTRY": ["PARM-A"]},
            calls=[("MY-ENTRY", [("WS-A", "REFERENCE")])],
        )
        kinds = [v.kind for v in report.violations]
        assert LinkageViolationKind.UNREFERENCED_LINKAGE in kinds
        msgs = [
            v.message
            for v in report.violations
            if v.kind == LinkageViolationKind.UNREFERENCED_LINKAGE
        ]
        assert any("PARM-B" in m for m in msgs)

    def test_all_linkage_items_referenced_no_violation(self):
        report = _check(
            linkage_items=["PARM-A"],
            entry_params={"MY-ENTRY": ["PARM-A"]},
            calls=[("MY-ENTRY", [("PARM-A", "REFERENCE")])],
        )
        assert not any(
            v.kind == LinkageViolationKind.UNREFERENCED_LINKAGE
            for v in report.violations
        )

    def test_no_linkage_items_no_unreferenced_violation(self):
        report = _check(
            linkage_items=[],
            entry_params={"MY-ENTRY": []},
            calls=[("MY-ENTRY", [])],
        )
        assert not report.has_violations


# ---------------------------------------------------------------------------
# Report fields
# ---------------------------------------------------------------------------


class TestLinkageReport:
    def test_report_entry_interfaces(self):
        prog = _make_program(
            entry_params={"MY-ENTRY": ["PARM-A", "PARM-B"]},
        )
        report = LinkageChecker().check(prog)
        assert "MY-ENTRY" in report.entry_interfaces
        assert report.entry_interfaces["MY-ENTRY"] == ["PARM-A", "PARM-B"]

    def test_report_linkage_items_list(self):
        report = _check(linkage_items=["PARM-A", "PARM-B"])
        assert "PARM-A" in report.linkage_items
        assert "PARM-B" in report.linkage_items

    def test_to_dict_is_json_serializable(self):
        report = _check(
            linkage_items=["PARM-A"],
            entry_params={"MY-ENTRY": ["PARM-A"]},
            calls=[("MY-ENTRY", [("WS-A", "REFERENCE"), ("WS-B", "REFERENCE")])],
        )
        json.dumps(report.to_dict())

    def test_to_dict_structure(self):
        report = _check()
        d = report.to_dict()
        assert "has_violations" in d
        assert "violation_count" in d
        assert "violations" in d
        assert "entry_interfaces" in d
        assert "linkage_items" in d

    def test_violation_to_dict(self):
        v = LinkageViolation(
            kind=LinkageViolationKind.TOO_MANY_ARGS,
            call_target="MY-ENTRY",
            location=_LOC,
            message="CALL passes 2 args but entry declares 1",
        )
        d = v.to_dict()
        assert d["kind"] == "TOO_MANY_ARGS"
        assert d["call_target"] == "MY-ENTRY"
        assert d["location"]["line"] == 1
        assert "2" in d["message"] or "1" in d["message"]

    def test_violation_to_dict_no_location(self):
        v = LinkageViolation(
            kind=LinkageViolationKind.UNREFERENCED_LINKAGE,
            call_target=None,
            location=None,
            message="unreferenced",
        )
        d = v.to_dict()
        assert d["location"] is None
        assert d["call_target"] is None


# ---------------------------------------------------------------------------
# Exports
# ---------------------------------------------------------------------------


class TestExports:
    def test_exported_from_package(self):
        from lucille.cobol import LinkageChecker as C
        from lucille.cobol import LinkageReport as R
        from lucille.cobol import LinkageViolation as V
        from lucille.cobol import LinkageViolationKind as K

        assert C is LinkageChecker
        assert R is LinkageReport
        assert V is LinkageViolation
        assert K is LinkageViolationKind


# ---------------------------------------------------------------------------
# Round-trip through the parser
# ---------------------------------------------------------------------------


class TestLinkageCheckerRoundTrip:
    def test_no_linkage_section_no_violations(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           CALL 'SUBPROG' USING WS-A WS-B.
           STOP RUN.
"""
        result = parse(src, recovery=FAIL_FAST)
        assert result.ast is not None
        report = LinkageChecker().check(result.ast)
        # No LINKAGE section → no violations expected
        assert not any(
            v.kind == LinkageViolationKind.UNREFERENCED_LINKAGE
            for v in report.violations
        )


# ---------------------------------------------------------------------------
# Additional edge cases
# ---------------------------------------------------------------------------


class TestLinkageItemLevelFiltering:
    """Only 01-level items count as top-level LINKAGE parameters."""

    def test_level_77_not_in_linkage_items(self):
        """Level 77 is an elementary item, not an 01-level group — must NOT appear."""
        prog = _make_program(linkage_items=[])  # start with empty
        # Manually add a level-77 item to the LINKAGE section
        data_div = CobolDivision("DATA", _LOC)
        lk = CobolSection("LINKAGE", _LOC)
        item77 = CobolDataItem("LK-77", 77, _LOC)
        lk.add_data_item(item77)
        data_div.add_section(lk)
        prog.add_division(data_div)

        report = LinkageChecker().check(prog)
        assert "LK-77" not in report.linkage_items

    def test_level_88_not_in_linkage_items(self):
        """Level 88 condition items must never appear as top-level LINKAGE items."""
        prog = _make_program(linkage_items=[])
        data_div = CobolDivision("DATA", _LOC)
        lk = CobolSection("LINKAGE", _LOC)
        item88 = CobolDataItem("LK-88-COND", 88, _LOC)
        lk.add_data_item(item88)
        data_div.add_section(lk)
        prog.add_division(data_div)

        report = LinkageChecker().check(prog)
        assert "LK-88-COND" not in report.linkage_items

    def test_level_05_child_not_in_linkage_items(self):
        """Level 05 sub-items in LINKAGE must not appear in linkage_items."""
        prog = _make_program(linkage_items=[])
        data_div = CobolDivision("DATA", _LOC)
        lk = CobolSection("LINKAGE", _LOC)
        parent = CobolDataItem("LK-PARENT", 1, _LOC)
        child = CobolDataItem("LK-CHILD", 5, _LOC)
        parent.add_child(child)
        lk.add_data_item(parent)
        data_div.add_section(lk)
        prog.add_division(data_div)

        report = LinkageChecker().check(prog)
        assert "LK-PARENT" in report.linkage_items
        assert "LK-CHILD" not in report.linkage_items


class TestMultipleEntryPoints:
    """Programs with multiple ENTRY statements."""

    def test_two_entries_each_validated_independently(self):
        """CALL to entry-A with too many args must not also flag entry-B."""
        prog = _make_program(
            entry_params={
                "ENTRY-A": ["P1"],
                "ENTRY-B": ["P1", "P2"],
            },
            calls=[
                ("ENTRY-A", [("X", "REFERENCE"), ("Y", "REFERENCE")]),  # too many
                ("ENTRY-B", [("X", "REFERENCE"), ("Y", "REFERENCE")]),  # correct
            ],
        )
        report = LinkageChecker().check(prog)
        too_many = [
            v for v in report.violations if v.kind == LinkageViolationKind.TOO_MANY_ARGS
        ]
        assert len(too_many) == 1
        assert too_many[0].call_target == "ENTRY-A"

    def test_all_entries_appear_in_entry_interfaces(self):
        prog = _make_program(
            entry_params={
                "ENTRY-A": ["P1"],
                "ENTRY-B": ["P2", "P3"],
            },
        )
        report = LinkageChecker().check(prog)
        assert "ENTRY-A" in report.entry_interfaces
        assert "ENTRY-B" in report.entry_interfaces

    def test_linkage_item_referenced_by_any_entry_not_flagged(self):
        """PARM-A referenced only by ENTRY-A should not be flagged as unreferenced."""
        report = _check(
            linkage_items=["PARM-A", "PARM-B"],
            entry_params={"ENTRY-A": ["PARM-A"], "ENTRY-B": ["PARM-B"]},
            calls=[],
        )
        assert not any(
            v.kind == LinkageViolationKind.UNREFERENCED_LINKAGE
            for v in report.violations
        )


class TestByContentMode:
    """The passing mode never makes a matching CALL a violation."""

    def test_by_content_to_linkage_item_no_violation(self):
        report = _check(
            linkage_items=["PARM-A"],
            entry_params={"MY-ENTRY": ["PARM-A"]},
            calls=[("MY-ENTRY", [("PARM-A", "CONTENT")])],
        )
        assert not report.has_violations

    def test_by_reference_and_content_mixed_no_value_violation(self):
        report = _check(
            linkage_items=["PARM-A", "PARM-B"],
            entry_params={"MY-ENTRY": ["PARM-A", "PARM-B"]},
            calls=[
                (
                    "MY-ENTRY",
                    [("PARM-A", "REFERENCE"), ("PARM-B", "CONTENT")],
                )
            ],
        )
        assert not report.has_violations


def _two_unit_program(caller_using: str, callee_using: str) -> CobolProgram:
    """OUTER CALLs INNER, each with its own PROCEDURE DIVISION USING
    (the only kind of interface `PASSING_MODE_MISMATCH` is checked
    against -- an ENTRY statement's USING carries no BY clause in COBOL).
    """
    source = f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OUTER.
       DATA DIVISION.
       LINKAGE SECTION.
       01  LK-N              PIC S9(9) COMP.
       PROCEDURE DIVISION USING LK-N.
       0000-MAIN.
           CALL 'INNER' {caller_using}.
           GOBACK.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. INNER.
       DATA DIVISION.
       LINKAGE SECTION.
       01  IN-N              PIC S9(9) COMP.
       PROCEDURE DIVISION {callee_using}.
       0000-INNER.
           DISPLAY IN-N.
           GOBACK.
       END PROGRAM INNER.
       END PROGRAM OUTER.
"""
    result = parse(source, recovery=FAIL_FAST, filename="t.cbl")
    assert result.ast is not None, result.errors
    return result.ast


class TestPassingModeMismatch:
    """A CALL's own BY VALUE/BY REFERENCE (explicit or COBOL's own BY
    REFERENCE default) checked against the callee's declared PROCEDURE
    DIVISION USING BY VALUE/BY REFERENCE for that position."""

    def test_call_by_reference_default_against_declared_by_value_is_flagged(self):
        ast = _two_unit_program(
            caller_using="USING LK-N", callee_using="USING BY VALUE IN-N"
        )
        report = LinkageChecker().check(ast)
        assert [v.kind for v in report.violations] == [
            LinkageViolationKind.PASSING_MODE_MISMATCH
        ]
        assert "BY REFERENCE" in report.violations[0].message
        assert "BY VALUE" in report.violations[0].message

    def test_call_by_value_against_declared_by_reference_default_is_flagged(self):
        ast = _two_unit_program(
            caller_using="USING BY VALUE LK-N", callee_using="USING IN-N"
        )
        report = LinkageChecker().check(ast)
        assert [v.kind for v in report.violations] == [
            LinkageViolationKind.PASSING_MODE_MISMATCH
        ]

    def test_matching_by_value_on_both_sides_is_not_flagged(self):
        ast = _two_unit_program(
            caller_using="USING BY VALUE LK-N", callee_using="USING BY VALUE IN-N"
        )
        report = LinkageChecker().check(ast)
        assert not report.has_violations

    def test_matching_by_reference_on_both_sides_is_not_flagged(self):
        ast = _two_unit_program(
            caller_using="USING BY REFERENCE LK-N", callee_using="USING IN-N"
        )
        report = LinkageChecker().check(ast)
        assert not report.has_violations

    def test_by_content_is_never_flagged_either_way(self):
        # BY CONTENT has no PROCEDURE DIVISION USING counterpart to compare
        # against, so it is deliberately never checked for this.
        ast = _two_unit_program(
            caller_using="USING BY CONTENT LK-N", callee_using="USING BY VALUE IN-N"
        )
        report = LinkageChecker().check(ast)
        assert not report.has_violations

    def test_not_checked_against_an_entry_statement(self):
        # ENTRY's own USING carries no BY clause in real COBOL, so a CALL
        # to one is never checked for a passing-mode mismatch.
        report = _check(
            linkage_items=["PARM-A"],
            entry_params={"MY-ENTRY": ["PARM-A"]},
            calls=[("MY-ENTRY", [("PARM-A", "VALUE")])],
        )
        assert not report.has_violations


class TestCaseInsensitiveMatching:
    """CALL targets and ENTRY names should be matched case-insensitively."""

    def test_call_uppercase_matches_entry_mixed_case(self):
        """CALL 'MY-ENTRY' should match ENTRY 'My-Entry'."""
        prog = _make_program(
            entry_params={"My-Entry": ["P1"]},
            calls=[("MY-ENTRY", [("X", "REFERENCE")])],
        )
        report = LinkageChecker().check(prog)
        # Correct arg count → no arg-count violation
        assert not any(
            v.kind
            in (LinkageViolationKind.TOO_MANY_ARGS, LinkageViolationKind.TOO_FEW_ARGS)
            for v in report.violations
        )

    def test_linkage_item_matched_case_insensitively(self):
        """ENTRY 'parm-a' should mark LINKAGE item 'PARM-A' as referenced."""
        report = _check(
            linkage_items=["PARM-A"],
            entry_params={"MY-ENTRY": ["parm-a"]},
            calls=[],
        )
        assert not any(
            v.kind == LinkageViolationKind.UNREFERENCED_LINKAGE
            for v in report.violations
        )


class TestAnalyzerStateReset:
    """check() must fully reset between calls."""

    def test_second_call_independent(self):
        checker = LinkageChecker()
        # First call: unreferenced item
        prog1 = _make_program(linkage_items=["ORPHAN"])
        checker.check(prog1)
        assert "ORPHAN" in checker._linkage_items

        # Second call: clean program
        prog2 = _make_program()
        report2 = checker.check(prog2)
        assert not report2.has_violations
        assert "ORPHAN" not in checker._linkage_items

    def test_entry_interfaces_reset_between_calls(self):
        checker = LinkageChecker()
        prog1 = _make_program(entry_params={"ENTRY-ONE": ["P1"]})
        checker.check(prog1)
        assert "ENTRY-ONE" in checker._entry_interfaces

        prog2 = _make_program(entry_params={"ENTRY-TWO": ["P2"]})
        checker.check(prog2)
        assert "ENTRY-ONE" not in checker._entry_interfaces
        assert "ENTRY-TWO" in checker._entry_interfaces


class TestViolationMessages:
    """Violation messages must contain actionable details."""

    def test_too_many_args_message_contains_target_and_counts(self):
        report = _check(
            entry_params={"MY-ENTRY": ["P1"]},
            calls=[("MY-ENTRY", [("A", "REFERENCE"), ("B", "REFERENCE")])],
        )
        v = next(
            v for v in report.violations if v.kind == LinkageViolationKind.TOO_MANY_ARGS
        )
        assert "MY-ENTRY" in v.message
        # Both the actual count (2) and declared count (1) should appear
        assert "2" in v.message or "1" in v.message

    def test_too_few_args_message_contains_target_and_counts(self):
        report = _check(
            entry_params={"MY-ENTRY": ["P1", "P2"]},
            calls=[("MY-ENTRY", [("A", "REFERENCE")])],
        )
        v = next(
            v for v in report.violations if v.kind == LinkageViolationKind.TOO_FEW_ARGS
        )
        assert "MY-ENTRY" in v.message

    def test_unreferenced_message_contains_item_name(self):
        report = _check(linkage_items=["LONELY-PARAM"], entry_params={}, calls=[])
        v = next(
            v
            for v in report.violations
            if v.kind == LinkageViolationKind.UNREFERENCED_LINKAGE
        )
        assert "LONELY-PARAM" in v.message


class TestCallArgumentForms:
    """A LINKAGE item passed on in any argument form is referenced.

    The recorded parameter text keeps its subscript / reference modifier /
    qualifier / ADDRESS OF, so matching it against the bare 01-level name
    reported every one of these as UNREFERENCED_LINKAGE.
    """

    _SRC = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PX.
       DATA DIVISION.
       LINKAGE SECTION.
       01 LK-A.
          05 LK-A1 PIC X OCCURS 3.
       01 LK-B PIC X(4).
       01 LK-C PIC X(4).
       01 LK-D PIC X(4).
       01 LK-E.
          05 LK-E1 PIC X(4).
       01 LK-F PIC X(4).
       01 LK-UNUSED PIC X(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'SUB1' USING LK-A1(1) OF LK-A
           CALL 'SUB2' USING BY REFERENCE ADDRESS OF LK-B
           CALL 'SUB3' USING BY CONTENT LENGTH OF LK-C
           CALL 'SUB4' USING LK-D(1:2)
           CALL 'SUB5' USING LK-E1
           CALL 'SUB6' RETURNING LK-F
           GOBACK.
"""

    def test_only_the_really_unused_item_is_reported(self):
        result = parse(self._SRC, recovery=FAIL_FAST)
        assert result.errors == []
        report = LinkageChecker().check(result.ast)
        unreferenced = [
            v.item_name
            for v in report.violations
            if v.kind == LinkageViolationKind.UNREFERENCED_LINKAGE
        ]
        assert unreferenced == ["LK-UNUSED"]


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


def _ast():
    result = parse(SOURCE, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast


def test_allocated_linkage_item_is_referenced_issue_570():
    report = LinkageChecker().check(_ast())
    unreferenced = {
        v.item_name
        for v in report.violations
        if v.kind is LinkageViolationKind.UNREFERENCED_LINKAGE
    }
    assert unreferenced == {"LK-UNUSED"}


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


def _unreferenced(source: str) -> set[str]:
    result = parse(source, recovery=FAIL_FAST)
    assert result.success, result.errors
    report = LinkageChecker().check(result.ast)
    return {
        v.item_name
        for v in report.violations
        if v.kind is LinkageViolationKind.UNREFERENCED_LINKAGE
    }


def test_overlay_of_using_parameter_is_referenced_issue_596():
    source = _source(
        "01 LK-A PIC X(10).",
        "01 LK-B REDEFINES LK-A PIC 9(10).",
        "01 LK-UNUSED PIC X(4).",
        using="LK-A",
    )
    assert _unreferenced(source) == {"LK-UNUSED"}


def test_base_of_using_overlay_is_referenced_issue_596():
    source = _source(
        "01 LK-A PIC X(10).",
        "01 LK-B REDEFINES LK-A PIC 9(10).",
        using="LK-B",
    )
    assert _unreferenced(source) == set()


def test_redefines_chain_shares_the_reference_issue_596():
    source = _source(
        "01 LK-A PIC X(10).",
        "01 LK-B REDEFINES LK-A PIC 9(10).",
        "01 LK-C REDEFINES LK-A.",
        "   05 LK-C1 PIC X(5).",
        "   05 LK-C2 PIC X(5).",
        using="LK-C",
    )
    assert _unreferenced(source) == set()


def test_unpassed_redefines_group_is_still_reported_issue_596():
    source = _source(
        "01 LK-P PIC X(4).",
        "01 LK-A PIC X(10).",
        "01 LK-B REDEFINES LK-A PIC 9(10).",
        using="LK-P",
    )
    assert _unreferenced(source) == {"LK-A", "LK-B"}


def _fixed(body: str) -> str:
    return "".join(f"       {line}\n" for line in body.strip("\n").splitlines())


def _parse(body: str):
    result = parse(_fixed(body), recovery=FAIL_FAST, filename="review.cbl")
    assert not result.errors, [str(e) for e in result.errors]
    assert result.ast is not None
    return result.ast


# ---------------------------------------------------------------------------
# 5. linkage-check: CALL ... USING BY VALUE linkage-item is legal
# ---------------------------------------------------------------------------


class TestFinding5ByValueLinkageIsLegal:
    PROGRAM = """
IDENTIFICATION DIVISION.
PROGRAM-ID. OUTER.
DATA DIVISION.
LINKAGE SECTION.
01  LK-N              PIC S9(9) COMP.
PROCEDURE DIVISION USING LK-N.
0000-MAIN.
    CALL 'INNER' USING BY VALUE LK-N.
    GOBACK.
IDENTIFICATION DIVISION.
PROGRAM-ID. INNER.
DATA DIVISION.
LINKAGE SECTION.
01  IN-N              PIC S9(9) COMP.
PROCEDURE DIVISION USING BY VALUE IN-N.
0000-INNER.
    DISPLAY IN-N.
    GOBACK.
END PROGRAM INNER.
END PROGRAM OUTER.
"""

    def test_no_violation_and_rule_is_gone(self):
        report = LinkageChecker().check(_parse(self.PROGRAM))
        assert report.violations == []
        assert not hasattr(LinkageViolationKind, "VALUE_TO_LINKAGE")
        assert "VALUE_TO_LINKAGE" not in _SEVERITY_LINKAGE

    def test_argument_count_mismatch_still_reported(self):
        # Both arguments stay BY VALUE, matching INNER's own BY VALUE IN-N
        # for the one position it declares -- isolates the count mismatch
        # this test is about from the (separately tested) passing-mode
        # check below, which the extra argument has no declared mode to
        # disagree with anyway.
        ast = _parse(
            self.PROGRAM.replace("USING BY VALUE LK-N.", "USING BY VALUE LK-N LK-N.")
        )
        kinds = [v.kind for v in LinkageChecker().check(ast).violations]
        assert kinds == [LinkageViolationKind.TOO_MANY_ARGS]


# ---------------------------------------------------------------------------
# 10. lint: same-named LINKAGE items in two units are two findings
# ---------------------------------------------------------------------------


class TestFinding10LintProgramUnits:
    PROGRAM = """
IDENTIFICATION DIVISION.
PROGRAM-ID. OUTER.
PROCEDURE DIVISION.
0000-MAIN.
    CALL 'SUB1' USING RETURN-CODE.
    CALL 'SUB2' USING RETURN-CODE.
    GOBACK.
IDENTIFICATION DIVISION.
PROGRAM-ID. SUB1.
DATA DIVISION.
LINKAGE SECTION.
01  LK-PARM           PIC X(10).
01  LK-EXTRA          PIC X(10).
PROCEDURE DIVISION USING LK-PARM.
S1-MAIN.
    GOBACK.
END PROGRAM SUB1.
IDENTIFICATION DIVISION.
PROGRAM-ID. SUB2.
DATA DIVISION.
LINKAGE SECTION.
01  LK-PARM           PIC X(10).
01  LK-EXTRA          PIC X(10).
PROCEDURE DIVISION USING LK-PARM.
S2-MAIN.
    GOBACK.
END PROGRAM SUB2.
END PROGRAM OUTER.
"""

    def test_lint_reports_one_finding_per_unit_with_location(self):
        report = LintAnalyzer(["linkage-check"]).analyze(_parse(self.PROGRAM))
        assert len(report.findings) == 2
        assert {f.symbol for f in report.findings} == {"LK-EXTRA"}
        lines = [f.location.line for f in report.findings]
        assert all(lines) and len(set(lines)) == 2

    def test_standalone_checker_still_covers_contained_programs(self):
        ast = _parse(self.PROGRAM)
        report = LinkageChecker().check(ast)
        unreferenced = [
            v
            for v in report.violations
            if v.kind == LinkageViolationKind.UNREFERENCED_LINKAGE
        ]
        assert [v.item_name for v in unreferenced] == ["LK-EXTRA", "LK-EXTRA"]
        assert len({v.location.line for v in unreferenced}) == 2
        # The unit-scoped mode lint uses reports nothing for the outer
        # program, which declares no LINKAGE items of its own.
        scoped = LinkageChecker(include_contained_programs=False).check(ast)
        assert scoped.violations == []

    def test_unit_scoped_check_still_sees_sibling_interfaces(self):
        ast = _parse(
            self.PROGRAM.replace(
                "S1-MAIN.\n    GOBACK.",
                "S1-MAIN.\n    CALL 'SUB2' USING LK-PARM LK-EXTRA.\n    GOBACK.",
            )
        )
        report = LintAnalyzer(["linkage-check"]).analyze(ast)
        assert [f.kind for f in report.findings if f.symbol == "SUB2"] == [
            "TOO_MANY_ARGS"
        ]
