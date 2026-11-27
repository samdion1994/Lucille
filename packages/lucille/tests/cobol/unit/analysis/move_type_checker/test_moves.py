"""MOVE type checker: legal, illegal and warning moves and the report."""

import json

from lucille.cobol.analysis.move_type_checker import (
    DataCategory,
    MoveTypeChecker,
    MoveTypeReport,
    MoveTypeViolation,
    MoveViolationKind,
)
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.move_type_checker._helpers import (
    _check,
    _make_program_with_items,
)

# ---------------------------------------------------------------------------
# Legal MOVE combinations — no violations
# ---------------------------------------------------------------------------


class TestLegalMoves:
    def test_numeric_to_numeric(self):
        report = _check(
            [("SRC", "9(5)"), ("TGT", "9(3)")],
            [("SRC", ["TGT"])],
        )
        assert not report.violations

    def test_numeric_to_alphanumeric(self):
        report = _check(
            [("SRC", "9(5)"), ("TGT", "X(10)")],
            [("SRC", ["TGT"])],
        )
        assert not report.violations

    def test_alphanumeric_to_alphanumeric(self):
        report = _check(
            [("SRC", "X(10)"), ("TGT", "X(20)")],
            [("SRC", ["TGT"])],
        )
        assert not report.violations

    def test_alphabetic_to_alphabetic(self):
        report = _check(
            [("SRC", "A(10)"), ("TGT", "A(20)")],
            [("SRC", ["TGT"])],
        )
        assert not report.violations

    def test_alphabetic_to_alphanumeric(self):
        report = _check(
            [("SRC", "A(10)"), ("TGT", "X(20)")],
            [("SRC", ["TGT"])],
        )
        assert not report.violations

    def test_numeric_to_numeric_edited(self):
        report = _check(
            [("SRC", "9(5)"), ("TGT", "Z9")],
            [("SRC", ["TGT"])],
        )
        assert not report.violations

    def test_figurative_fill_constant_to_alphanumeric_is_legal(self):
        report = _check(
            [("TGT", "A(10)")],
            [("SPACES", ["TGT"])],
        )
        # SPACES has no digit value but fills an alphabetic receiver fine.
        assert not report.violations
        assert report.unresolved_count == 0

    def test_unknown_source_skipped(self):
        # Source not in catalog and not a recognizable literal → UNKNOWN → skip
        report = _check(
            [("TGT", "9(5)")],
            [("SOME-UNKNOWN-VAR", ["TGT"])],
        )
        assert not report.violations

    def test_unknown_target_skipped(self):
        report = _check(
            [("SRC", "9(5)")],
            [("SRC", ["UNKNOWN-TGT"])],
        )
        assert not report.violations


# ---------------------------------------------------------------------------
# Illegal MOVE combinations — ERROR
# ---------------------------------------------------------------------------


class TestIllegalMoves:
    def test_numeric_to_alphabetic_is_error(self):
        report = _check(
            [("SRC", "9(5)"), ("TGT", "A(10)")],
            [("SRC", ["TGT"])],
        )
        assert report.has_errors
        err = report.errors[0]
        assert err.kind == MoveViolationKind.ERROR
        assert err.source_category == DataCategory.NUMERIC
        assert err.target_category == DataCategory.ALPHABETIC

    def test_alphabetic_to_numeric_is_error(self):
        report = _check(
            [("SRC", "A(10)"), ("TGT", "9(5)")],
            [("SRC", ["TGT"])],
        )
        assert report.has_errors
        assert report.errors[0].source_category == DataCategory.ALPHABETIC
        assert report.errors[0].target_category == DataCategory.NUMERIC

    def test_numeric_edited_to_alphabetic_is_error(self):
        report = _check(
            [("SRC", "Z9"), ("TGT", "A(10)")],
            [("SRC", ["TGT"])],
        )
        assert report.has_errors

    def test_alphabetic_to_numeric_edited_is_error(self):
        report = _check(
            [("SRC", "A(10)"), ("TGT", "Z9")],
            [("SRC", ["TGT"])],
        )
        assert report.has_errors


# ---------------------------------------------------------------------------
# Warning-level MOVE combinations
# ---------------------------------------------------------------------------


class TestWarningMoves:
    def test_alphanumeric_to_numeric_is_warning(self):
        report = _check(
            [("SRC", "X(10)"), ("TGT", "9(5)")],
            [("SRC", ["TGT"])],
        )
        assert report.warnings
        w = report.warnings[0]
        assert w.kind == MoveViolationKind.WARNING
        assert w.source_category == DataCategory.ALPHANUMERIC
        assert w.target_category == DataCategory.NUMERIC

    def test_alphanumeric_to_numeric_edited_is_warning(self):
        report = _check(
            [("SRC", "X(10)"), ("TGT", "Z9")],
            [("SRC", ["TGT"])],
        )
        assert report.warnings

    def test_numeric_edited_to_numeric_is_warning(self):
        report = _check(
            [("SRC", "Z9"), ("TGT", "9(5)")],
            [("SRC", ["TGT"])],
        )
        assert report.warnings


# ---------------------------------------------------------------------------
# Multiple targets
# ---------------------------------------------------------------------------


class TestMultipleTargets:
    def test_one_good_one_bad_target(self):
        # SRC numeric → TGT-OK numeric (no violation) + TGT-BAD alphabetic (error)
        report = _check(
            [("SRC", "9(5)"), ("TGT-OK", "9(3)"), ("TGT-BAD", "A(10)")],
            [("SRC", ["TGT-OK", "TGT-BAD"])],
        )
        assert report.has_errors
        assert len(report.errors) == 1
        assert report.errors[0].target_name == "TGT-BAD"


# ---------------------------------------------------------------------------
# Report properties
# ---------------------------------------------------------------------------


class TestMoveTypeReport:
    def test_errors_property_filters_correctly(self):
        report = _check(
            [("SRC", "9(5)"), ("TGT", "A(10)")],
            [("SRC", ["TGT"])],
        )
        assert all(v.kind == MoveViolationKind.ERROR for v in report.errors)

    def test_warnings_property_filters_correctly(self):
        report = _check(
            [("SRC", "X(5)"), ("TGT", "9(5)")],
            [("SRC", ["TGT"])],
        )
        assert all(v.kind == MoveViolationKind.WARNING for v in report.warnings)

    def test_to_dict_is_json_serializable(self):
        report = _check(
            [("SRC", "9(5)"), ("TGT", "A(10)")],
            [("SRC", ["TGT"])],
        )
        json.dumps(report.to_dict())

    def test_to_dict_structure(self):
        report = _check([], [])
        d = report.to_dict()
        assert "error_count" in d
        assert "warning_count" in d
        assert "violations" in d

    def test_violation_to_dict_includes_location(self):
        report = _check(
            [("SRC", "9(5)"), ("TGT", "A(10)")],
            [("SRC", ["TGT"])],
        )
        v_dict = report.violations[0].to_dict()
        assert "source" in v_dict
        assert "target" in v_dict
        assert "source_category" in v_dict
        assert "target_category" in v_dict
        assert "message" in v_dict


# ---------------------------------------------------------------------------
# get_catalog()
# ---------------------------------------------------------------------------


class TestGetCatalog:
    def test_catalog_contains_known_items(self):
        prog = _make_program_with_items([("MY-FIELD", "9(5)")], [])
        checker = MoveTypeChecker()
        checker.check(prog)
        catalog = checker.get_catalog()
        assert "MY-FIELD" in catalog
        assert catalog["MY-FIELD"] == "NUMERIC"

    def test_catalog_empty_before_check(self):
        checker = MoveTypeChecker()
        assert checker.get_catalog() == {}


# ---------------------------------------------------------------------------
# Exports
# ---------------------------------------------------------------------------


class TestExports:
    def test_exported_from_package(self):
        from lucille.cobol import DataCategory as DC
        from lucille.cobol import MoveTypeChecker as C
        from lucille.cobol import MoveTypeReport as R
        from lucille.cobol import MoveTypeViolation as V
        from lucille.cobol import MoveViolationKind as K

        assert C is MoveTypeChecker
        assert R is MoveTypeReport
        assert V is MoveTypeViolation
        assert K is MoveViolationKind
        assert DC is DataCategory


# ---------------------------------------------------------------------------
# Round-trip through the parser
# ---------------------------------------------------------------------------


class TestMoveTypeCheckerRoundTrip:
    def test_valid_program_no_errors(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-NUM PIC 9(5).
       01 WS-ALPHA PIC X(10).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           MOVE 12345 TO WS-NUM
           MOVE 'HELLO' TO WS-ALPHA
           STOP RUN.
"""
        result = parse(src, recovery=FAIL_FAST)
        assert result.ast is not None
        report = MoveTypeChecker().check(result.ast)
        assert not report.has_errors

    def test_illegal_move_detected_in_parsed_program(self):
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-NUM PIC 9(5).
       01 WS-ALPHA PIC A(10).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           MOVE WS-NUM TO WS-ALPHA
           STOP RUN.
"""
        result = parse(src, recovery=FAIL_FAST)
        assert result.ast is not None
        report = MoveTypeChecker().check(result.ast)
        assert report.has_errors
