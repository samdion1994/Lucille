"""MOVE type checker: picture variants, literals, CORRESPONDING and registers."""

from lucille.cobol.analysis.move_type_checker import (
    DataCategory,
    MoveTypeChecker,
    _classify_picture,
)
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import CobolDataItem, PictureClause
from lucille.cobol.models.program import (
    CobolDivision,
    CobolProgram,
    CobolSection,
)
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.move_type_checker._helpers import (
    _check,
    _make_program_with_items,
    _pic,
)

# ---------------------------------------------------------------------------
# Additional edge cases
# ---------------------------------------------------------------------------


class TestPictureVariants:
    """Additional PIC patterns not covered by basic classification tests."""

    def test_repeated_nine_numeric(self):
        # 999 (no parens) → NUMERIC
        assert _classify_picture(_pic("999")) == DataCategory.NUMERIC

    def test_sv_decimal_numeric(self):
        assert _classify_picture(_pic("S9(3)V9(2)")) == DataCategory.NUMERIC

    def test_xbx_alphanumeric_edited(self):
        assert _classify_picture(_pic("XBX")) == DataCategory.ALPHANUMERIC_EDITED

    def test_dollar_z_numeric_edited(self):
        # $ZZZ.99 contains edit chars → NUMERIC_EDITED
        assert _classify_picture(_pic("$ZZZ.99")) == DataCategory.NUMERIC_EDITED

    def test_nine_slash_nine_numeric_edited(self):
        # Date patterns like 99/99/99
        assert _classify_picture(_pic("99/99/99")) == DataCategory.NUMERIC_EDITED

    def test_a_with_space_in_pattern_alphabetic(self):
        # A(5) → ALPHABETIC
        assert _classify_picture(_pic("A(5)")) == DataCategory.ALPHABETIC

    def test_repeated_a_alphabetic(self):
        # AAA / AAAAA must be ALPHABETIC, not ALPHANUMERIC (regression for
        # the original regex that only matched ^A(\(\d+\))?$)
        assert _classify_picture(_pic("AAA")) == DataCategory.ALPHABETIC
        assert _classify_picture(_pic("AAAAA")) == DataCategory.ALPHABETIC

    def test_nine_with_large_repetition_is_numeric(self):
        # 9(10) and S9(20) must be NUMERIC, not NUMERIC_EDITED.
        # The '0' in the repetition count must not trigger the edit-char check.
        assert _classify_picture(_pic("9(10)")) == DataCategory.NUMERIC
        assert _classify_picture(_pic("S9(20)")) == DataCategory.NUMERIC
        assert _classify_picture(_pic("9(10)V9(2)")) == DataCategory.NUMERIC

    def test_nine_in_repeat_count_is_not_a_digit_position(self):
        # Regression #336: the 9 in X(9) / A(9) is a repeat count, not a
        # digit, so these must classify like their X(10) / A(10) siblings.
        for pattern in ("X(9)BX(9)", "X(10)BX(10)", "A(9)B", "X(9)0", "X(19)/X"):
            assert (
                _classify_picture(_pic(pattern)) == DataCategory.ALPHANUMERIC_EDITED
            ), pattern

    def test_digit_positions_still_numeric_edited(self):
        assert _classify_picture(_pic("9(9)B9(9)")) == DataCategory.NUMERIC_EDITED
        assert _classify_picture(_pic("Z(9).99")) == DataCategory.NUMERIC_EDITED

    def test_repeat_count_nine_moves_match_x10_variant(self):
        # The four MOVEs from issue #336, through a real parse.
        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-ALPHA PIC A(5).
       01 WS-AN    PIC X(5).
       01 WS-DEC   PIC 9(3)V99.
       01 WS-XE    PIC X(9)BX(9).
       01 WS-XE2   PIC X(10)BX(10).
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           MOVE WS-ALPHA TO {t}
           MOVE WS-AN TO {t}
           MOVE WS-DEC TO {t}
           MOVE {t} TO WS-DEC
           STOP RUN.
"""

        def findings(target):
            result = parse(src.format(t=target), recovery=FAIL_FAST)
            assert result.ast is not None
            report = MoveTypeChecker().check(result.ast)
            return sorted(
                (
                    "T" if v.source_name == target else v.source_name,
                    "T" if v.target_name == target else v.target_name,
                    v.kind.name,
                    v.target_category.name,
                )
                for v in report.violations
            )

        xe = findings("WS-XE")
        assert xe == findings("WS-XE2")
        assert ("WS-DEC", "T", "ERROR", "ALPHANUMERIC_EDITED") in xe
        assert not any(t == "T" and k != "ERROR" for _, t, k, _ in xe)


class TestLiteralSourceMoves:
    """MOVE with a literal source (not a data item name)."""

    def test_numeric_literal_to_numeric_no_error(self):
        report = _check(
            [("TGT", "9(5)")],
            [("12345", ["TGT"])],
        )
        assert not report.violations

    def test_numeric_literal_to_alphabetic_is_error(self):
        report = _check(
            [("TGT", "A(10)")],
            [("42", ["TGT"])],
        )
        assert report.has_errors
        assert report.errors[0].source_category == DataCategory.NUMERIC
        assert report.errors[0].target_category == DataCategory.ALPHABETIC

    def test_string_literal_to_numeric_is_warning(self):
        report = _check(
            [("TGT", "9(5)")],
            [('"HELLO"', ["TGT"])],
        )
        assert report.warnings
        assert report.warnings[0].source_category == DataCategory.ALPHANUMERIC
        assert report.warnings[0].target_category == DataCategory.NUMERIC

    def test_string_literal_to_alphanumeric_no_error(self):
        report = _check(
            [("TGT", "X(10)")],
            [('"HELLO"', ["TGT"])],
        )
        assert not report.violations

    def test_string_literal_to_alphabetic_no_error(self):
        # Quoted string is ALPHANUMERIC; ALPHANUMERIC → ALPHABETIC not in the
        # illegal or warning sets, so no violation
        report = _check(
            [("TGT", "A(10)")],
            [('"ABCDE"', ["TGT"])],
        )
        assert not report.violations


class TestMoveCorresponding:
    """MOVE CORRESPONDING sets is_corresponding=True; with elementary operands
    there are no pairs to check, so the statement is unresolved, not clean."""

    def test_corresponding_move_of_elementary_items_is_unresolved(self):
        prog = _make_program_with_items(
            [("SRC", "9(5)"), ("TGT", "A(10)")],
            [],
        )
        # Manually build a CORRESPONDING MOVE that would normally be illegal
        from lucille.cobol.models.program import CobolParagraph
        from lucille.cobol.models.statements import MoveStatement

        loc = SourceLocation(1, 1)
        stmt = MoveStatement(loc)
        stmt.set_source("SRC")
        stmt.set_corresponding(True)
        stmt.add_target("TGT")
        # Inject into the procedure division
        para = CobolParagraph("EXTRA-PARA", loc)
        para.add_statement(stmt)
        prog.procedure_division.add_paragraph(para)

        report = MoveTypeChecker().check(prog)
        assert not report.has_errors
        assert report.unresolved_count == 1


class TestMoveEmptyOperands:
    """Moves with missing source or empty targets must not crash."""

    def test_empty_source_skipped(self):
        prog = _make_program_with_items([("TGT", "9(5)")], [])
        from lucille.cobol.models.program import CobolParagraph
        from lucille.cobol.models.statements import MoveStatement

        loc = SourceLocation(1, 1)
        stmt = MoveStatement(loc)
        stmt.set_source("")  # empty
        stmt.add_target("TGT")
        para = CobolParagraph("P", loc)
        para.add_statement(stmt)
        prog.procedure_division.add_paragraph(para)
        report = MoveTypeChecker().check(prog)
        assert not report.violations

    def test_no_targets_no_crash(self):
        prog = _make_program_with_items([("SRC", "9(5)")], [])
        from lucille.cobol.models.program import CobolParagraph
        from lucille.cobol.models.statements import MoveStatement

        loc = SourceLocation(1, 1)
        stmt = MoveStatement(loc)
        stmt.set_source("SRC")
        # deliberately add no targets
        para = CobolParagraph("P", loc)
        para.add_statement(stmt)
        prog.procedure_division.add_paragraph(para)
        report = MoveTypeChecker().check(prog)
        assert not report.violations


class TestCheckerStateReset:
    """check() must reset its internal catalog between calls."""

    def test_second_call_replaces_catalog(self):
        checker = MoveTypeChecker()
        prog1 = _make_program_with_items([("FIRST-FIELD", "9(5)")], [])
        checker.check(prog1)
        assert "FIRST-FIELD" in checker.get_catalog()

        prog2 = _make_program_with_items([("SECOND-FIELD", "X(10)")], [])
        checker.check(prog2)
        # Old catalog must be gone
        assert "FIRST-FIELD" not in checker.get_catalog()
        assert "SECOND-FIELD" in checker.get_catalog()

    def test_second_call_violations_are_independent(self):
        checker = MoveTypeChecker()
        # First call: no violations
        checker.check(
            _make_program_with_items([("N", "9(5)"), ("X", "X(5)")], [("N", ["X"])])
        )

        # Second call: illegal move
        report = checker.check(
            _make_program_with_items([("N", "9(5)"), ("A", "A(10)")], [("N", ["A"])])
        )
        assert report.has_errors
        # Only the second call's violation
        assert len(report.violations) == 1


class TestNestedDataItems:
    """Data items nested inside a group item must also be catalogued."""

    def test_elementary_child_catalogued(self):
        from lucille.cobol.models.program import CobolParagraph

        loc = SourceLocation(1, 1)
        prog = CobolProgram("TEST", loc)
        data_div = CobolDivision("DATA", loc)
        ws = CobolSection("WORKING-STORAGE", loc)

        # Build group: 01 GROUP → 05 CHILD PIC 9(5)
        group = CobolDataItem("GROUP-ITEM", 1, loc)
        child = CobolDataItem("CHILD-ITEM", 5, loc)
        child.set_picture_clause(PictureClause("9(5)", loc))
        group.add_child(child)
        ws.add_data_item(group)
        data_div.add_section(ws)
        prog.add_division(data_div)
        proc_div = CobolDivision("PROCEDURE", loc)
        proc_div.add_paragraph(CobolParagraph("MAIN", loc))
        prog.add_division(proc_div)

        checker = MoveTypeChecker()
        checker.check(prog)
        catalog = checker.get_catalog()
        assert "CHILD-ITEM" in catalog
        assert catalog["CHILD-ITEM"] == "NUMERIC"


# ---------------------------------------------------------------------------
# Special registers (RETURN-CODE, TALLY, LINAGE-COUNTER) -- fixed numeric
# category, never declared with a PICTURE clause of their own.
# ---------------------------------------------------------------------------


class TestSpecialRegisters:
    def test_return_code_target_resolves_numeric(self):
        report = _check([("SRC", "9(5)")], [("SRC", ["RETURN-CODE"])])
        assert report.unresolved_count == 0
        assert not report.violations

    def test_return_code_source_resolves_numeric(self):
        report = _check([("TGT", "9(5)")], [("RETURN-CODE", ["TGT"])])
        assert report.unresolved_count == 0
        assert not report.violations

    def test_figurative_zero_to_return_code_is_legal(self):
        # ZERO has a digit value, so it is a legal source for the numeric
        # RETURN-CODE special register -- genuinely checked, not skipped.
        report = _check([], [("ZERO", ["RETURN-CODE"])])
        assert report.unresolved_count == 0
        assert not report.violations

    def test_alphabetic_to_return_code_is_error(self):
        report = _check([("SRC", "A(5)")], [("SRC", ["RETURN-CODE"])])
        assert report.has_errors
        assert report.errors[0].source_category == DataCategory.ALPHABETIC
        assert report.errors[0].target_category == DataCategory.NUMERIC

    def test_tally_and_linage_counter_resolve_numeric(self):
        report = _check(
            [("SRC", "9(5)")],
            [("SRC", ["TALLY"]), ("SRC", ["LINAGE-COUNTER"])],
        )
        assert report.unresolved_count == 0
        assert not report.violations


# ---------------------------------------------------------------------------
# Intrinsic FUNCTION results with a category fixed by the COBOL standard.
# ---------------------------------------------------------------------------


class TestIntrinsicFunctionSources:
    def test_function_current_date_resolves_alphanumeric(self):
        report = _check([("TGT", "X(21)")], [("FUNCTION CURRENT-DATE", ["TGT"])])
        assert report.unresolved_count == 0
        assert not report.violations

    def test_function_when_compiled_resolves_alphanumeric(self):
        report = _check([("TGT", "X(21)")], [("FUNCTION WHEN-COMPILED", ["TGT"])])
        assert report.unresolved_count == 0
        assert not report.violations

    def test_function_current_date_to_numeric_is_warning(self):
        report = _check([("TGT", "9(5)")], [("FUNCTION CURRENT-DATE", ["TGT"])])
        assert report.warnings

    def test_unrecognized_function_still_unresolved(self):
        # Only the specific intrinsic functions this checker knows are
        # classified; anything else correctly stays unresolved rather than
        # guessing at its category.
        report = _check([("TGT", "9(5)")], [("FUNCTION SOME-OTHER-FUNC", ["TGT"])])
        assert report.unresolved_count == 1
