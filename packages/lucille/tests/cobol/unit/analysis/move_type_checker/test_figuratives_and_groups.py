"""MOVE type checker: figuratives, group items, subscripts and functions."""

from lucille.cobol.analysis.move_type_checker import (
    DataCategory,
    MoveTypeChecker,
    MoveViolationKind,
)
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import CobolDataItem, PictureClause
from lucille.cobol.models.program import (
    CobolDivision,
    CobolProgram,
    CobolSection,
)
from lucille.cobol.models.statements import MoveStatement
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.move_type_checker._helpers import (
    _check,
    _check_source,
)

# ---------------------------------------------------------------------------
# Figurative constant MOVE sources -- ZERO has a digit value and is legal
# into any receiver; the "fill" constants (SPACES, HIGH-VALUE, LOW-VALUE,
# QUOTE) are legal everywhere except a numeric/numeric-edited receiver; NULL
# stays unresolved (legal only into a POINTER receiver, unmodeled here).
# ---------------------------------------------------------------------------


class TestFigurativeConstantMoves:
    def test_zero_to_numeric_is_legal(self):
        report = _check([("TGT", "9(5)")], [("ZERO", ["TGT"])])
        assert report.unresolved_count == 0
        assert not report.violations

    def test_zero_to_alphanumeric_is_legal(self):
        report = _check([("TGT", "X(5)")], [("ZERO", ["TGT"])])
        assert report.unresolved_count == 0
        assert not report.violations

    def test_zeros_to_numeric_edited_is_legal(self):
        report = _check([("TGT", "Z9")], [("ZEROS", ["TGT"])])
        assert report.unresolved_count == 0
        assert not report.violations

    def test_spaces_to_numeric_is_error(self):
        report = _check([("TGT", "9(5)")], [("SPACES", ["TGT"])])
        assert report.unresolved_count == 0
        assert report.has_errors
        assert report.errors[0].source_category == DataCategory.FIGURATIVE
        assert report.errors[0].target_category == DataCategory.NUMERIC

    def test_spaces_to_numeric_edited_is_error(self):
        report = _check([("TGT", "Z9")], [("SPACES", ["TGT"])])
        assert report.has_errors

    def test_high_value_to_numeric_is_error(self):
        report = _check([("TGT", "9(5)")], [("HIGH-VALUE", ["TGT"])])
        assert report.has_errors

    def test_low_values_to_numeric_is_error(self):
        report = _check([("TGT", "9(5)")], [("LOW-VALUES", ["TGT"])])
        assert report.has_errors

    def test_quote_to_numeric_is_error(self):
        report = _check([("TGT", "9(5)")], [("QUOTE", ["TGT"])])
        assert report.has_errors

    def test_spaces_to_alphabetic_is_legal(self):
        report = _check([("TGT", "A(5)")], [("SPACES", ["TGT"])])
        assert report.unresolved_count == 0
        assert not report.violations

    def test_null_source_still_unresolved(self):
        # NULL is only legal into a POINTER receiving item, a category this
        # checker does not model -- left unresolved rather than guessed at.
        report = _check([("TGT", "9(5)")], [("NULL", ["TGT"])])
        assert report.unresolved_count == 1
        assert not report.violations


# ---------------------------------------------------------------------------
# Group-item MOVE operands -- a group with no PICTURE of its own is always
# treated as alphanumeric, per COBOL's elementary-move rule.
# ---------------------------------------------------------------------------


class TestGroupItemMoveOperand:
    def _group_program(self):
        from lucille.cobol.models.program import CobolParagraph

        loc = SourceLocation(1, 1)
        prog = CobolProgram("TEST", loc)
        data_div = CobolDivision("DATA", loc)
        ws = CobolSection("WORKING-STORAGE", loc)

        # 01 WS-DATE-TIME → 05 WS-YEAR PIC 9(4) (a group with no PIC of its own)
        group = CobolDataItem("WS-DATE-TIME", 1, loc)
        child = CobolDataItem("WS-YEAR", 5, loc)
        child.set_picture_clause(PictureClause("9(4)", loc))
        group.add_child(child)
        ws.add_data_item(group)

        for name, pattern in [
            ("WS-ALPHA", "X(10)"),
            ("WS-NUM", "9(5)"),
            ("WS-ALPHABETIC", "A(5)"),
        ]:
            item = CobolDataItem(name, 1, loc)
            item.set_picture_clause(PictureClause(pattern, loc))
            ws.add_data_item(item)

        data_div.add_section(ws)
        prog.add_division(data_div)

        proc_div = CobolDivision("PROCEDURE", loc)
        para = CobolParagraph("MAIN", loc)
        proc_div.add_paragraph(para)
        prog.add_division(proc_div)
        return prog, para

    def test_group_item_catalogued_as_alphanumeric(self):
        prog, _ = self._group_program()
        checker = MoveTypeChecker()
        checker.check(prog)
        assert checker.get_catalog()["WS-DATE-TIME"] == "ALPHANUMERIC"

    def test_move_to_group_item_target_not_unresolved(self):
        prog, para = self._group_program()
        stmt = MoveStatement(SourceLocation(1, 1))
        stmt.set_source("WS-ALPHA")
        stmt.add_target("WS-DATE-TIME")
        para.add_statement(stmt)

        report = MoveTypeChecker().check(prog)
        assert report.unresolved_count == 0
        assert not report.violations

    def test_move_group_item_source_to_numeric_is_warning(self):
        prog, para = self._group_program()
        stmt = MoveStatement(SourceLocation(1, 1))
        stmt.set_source("WS-DATE-TIME")
        stmt.add_target("WS-NUM")
        para.add_statement(stmt)

        report = MoveTypeChecker().check(prog)
        assert report.unresolved_count == 0
        assert report.warnings

    def test_move_alphabetic_to_group_item_is_legal(self):
        prog, para = self._group_program()
        stmt = MoveStatement(SourceLocation(1, 1))
        stmt.set_source("WS-ALPHABETIC")
        stmt.add_target("WS-DATE-TIME")
        para.add_statement(stmt)

        report = MoveTypeChecker().check(prog)
        assert report.unresolved_count == 0
        assert not report.violations


class TestGroupReceiverAndZeroToAlphabetic:
    """Cross-checked against GnuCOBOL's own MOVE legality check."""

    _GROUP = (
        "       01 ND PIC 9(3)V99.\n"
        "       01 GR.\n"
        "          05 GR-A PIC X(2).\n"
        "          05 GR-B PIC 9(2).\n"
    )

    def test_non_integer_into_a_group_is_a_legal_group_move(self):
        assert not _check_source(self._GROUP, "MOVE ND TO GR").violations
        assert not _check_source(self._GROUP, "MOVE 12.5 TO GR").violations

    def test_non_integer_into_an_alphanumeric_item_is_still_illegal(self):
        report = _check_source(
            self._GROUP + "       01 AN PIC X(5).\n", "MOVE ND TO AN"
        )
        assert report.has_errors

    def test_zero_into_alphabetic_is_illegal(self):
        report = _check_source("       01 AB PIC A(5).\n", "MOVE ZERO TO AB")
        assert report.has_errors
        assert "ALPHABETIC" in report.errors[0].message

    def test_zero_into_alphanumeric_is_legal(self):
        assert not _check_source(
            "       01 AN PIC X(5).\n", "MOVE ZEROS TO AN"
        ).violations


class TestSubscriptedAndReferenceModifiedOperands:
    """The MOVE parser folds a source operand with its subscript /
    reference-modification glued on (``T-E(2)``, ``WS-A(1:3)``); those missed
    the catalog, so the MOVE went silently unchecked. A reference-modified
    operand is alphanumeric whatever its base item is."""

    SOURCE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. REFMOD.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X(10).
       01 WS-N PIC 9(5).
       01 WS-D PIC 9(3)V99.
       01 WS-AL PIC A(5).
       01 TBL.
          05 T-E PIC X(4) OCCURS 10 INDEXED BY IX.
       PROCEDURE DIVISION.
           MOVE WS-A(1:3) TO WS-N
           MOVE T-E(2) TO WS-N
           MOVE T-E(IX)(1:2) TO WS-N
           MOVE WS-A TO WS-N(2:3)
           MOVE WS-D(1:2) TO WS-A
           MOVE WS-N(1:2) TO WS-AL
           STOP RUN.
"""

    def test_verdicts(self):
        result = parse(self.SOURCE, recovery=FAIL_FAST)
        report = MoveTypeChecker().check(result.ast)
        found = [(v.location.line, v.kind, v.source_name) for v in report.violations]
        assert found == [
            (12, MoveViolationKind.WARNING, "WS-A(1:3)"),
            (13, MoveViolationKind.WARNING, "T-E(2)"),
            (14, MoveViolationKind.WARNING, "T-E(IX)(1:2)"),
        ]
        assert report.to_dict()["unresolved_count"] == 0


# ---------------------------------------------------------------------------
# Intrinsic FUNCTION sending operands with arguments (issue #291): the
# result category comes from the intrinsic catalog, or from the first
# argument for TRIM / ABS / MAX / MIN / USUBSTR, instead of being counted as
# an unresolved operand that the lint caveat blamed on a missing COPY.
# ---------------------------------------------------------------------------


class TestIntrinsicFunctionsWithArguments:
    SOURCE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. FUNCS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 GRP.
          05 WS-X PIC X(10).
       01 WS-Y PIC X(10).
       01 WS-N PIC 9(5).
       01 WS-AL PIC A(5).
       01 TBL.
          05 T-E PIC 9(3)V9 OCCURS 5.
       PROCEDURE DIVISION.
           MOVE FUNCTION TRIM(WS-X) TO WS-Y
           MOVE FUNCTION TRIM ( WS-X OF GRP LEADING ) TO WS-Y
           MOVE FUNCTION LENGTH(T-E(1)) TO WS-N
           MOVE FUNCTION UPPER-CASE(WS-X) TO WS-AL
           MOVE FUNCTION CURRENT-DATE(1:8) TO WS-Y
           MOVE FUNCTION UPPER-CASE(WS-X)(1:3) TO WS-Y
           MOVE FUNCTION TRIM("A B") TO WS-Y
           MOVE FUNCTION NUMVAL(WS-X) TO WS-AL
           MOVE FUNCTION MAX(T-E(1), T-E(2)) TO WS-Y
           MOVE FUNCTION INTEGER(T-E(1)) TO WS-Y
           STOP RUN.
"""

    def test_every_function_source_is_checked(self):
        report = MoveTypeChecker().check(parse(self.SOURCE, recovery=FAIL_FAST).ast)
        assert report.unresolved_count == 0
        assert report.unresolved_function_count == 0

    def test_verdicts_follow_the_return_category(self):
        report = MoveTypeChecker().check(parse(self.SOURCE, recovery=FAIL_FAST).ast)
        found = [(v.location.line, v.kind, v.source_name) for v in report.violations]
        assert found == [
            # NUMVAL is numeric: illegal into an alphabetic item.
            (20, MoveViolationKind.ERROR, "FUNCTION NUMVAL(WS-X)"),
            # MAX takes its arguments' class: a non-integer numeric here,
            # which may not go to an alphanumeric item.
            (21, MoveViolationKind.ERROR, "FUNCTION MAX(T-E(1), T-E(2))"),
        ]

    def test_argument_class_function_with_unresolved_argument(self):
        # The argument may come from a COPY that was not expanded, so this
        # one is an ordinary unresolved operand, not a function caveat.
        report = _check([("TGT", "X(5)")], [("FUNCTION TRIM(MISSING)", ["TGT"])])
        assert report.unresolved_count == 1
        assert report.unresolved_function_count == 0

    def test_national_and_uncatalogued_functions_count_as_function_gaps(self):
        report = _check(
            [("SRC", "X(5)"), ("TGT", "X(5)")],
            [
                ("FUNCTION NATIONAL-OF(SRC)", ["TGT"]),
                ("FUNCTION SOME-OTHER-FUNC(SRC)", ["TGT"]),
            ],
        )
        assert report.unresolved_count == 2
        assert report.unresolved_function_count == 2
        assert report.to_dict()["unresolved_function_count"] == 2


class TestNumericFunctionIntegerness:
    """A numeric intrinsic's integer-ness is known only when its arguments
    decide it, by one rule for SUM / REM / RANGE / MAX / MIN / ABS: any
    non-integer argument makes a non-integer result, all-integer arguments an
    integer one. Otherwise (NUMVAL, ...) a MOVE of it to an alphanumeric item
    is a function caveat, never a guessed ERROR."""

    SOURCE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. NUMFN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-I1 PIC 9(3).
       01 WS-I2 PIC 9(3).
       01 WS-D PIC 9(3)V99.
       01 WS-F COMP-2.
       01 WS-X PIC X(10).
       01 WS-Y PIC X(10).
       01 WS-N PIC 9(5).
       01 WS-AL PIC A(5).
       01 WS-NAT PIC N(5).
       PROCEDURE DIVISION.
           MOVE FUNCTION SUM(WS-I1 WS-I2) TO WS-Y
           MOVE FUNCTION REM(WS-I1 WS-I2) TO WS-Y
           MOVE FUNCTION RANGE(WS-I1, 7) TO WS-Y
           MOVE FUNCTION NUMVAL(WS-X) TO WS-Y
           MOVE FUNCTION SUM(WS-I1 WS-D) TO WS-Y
           MOVE FUNCTION SUM(WS-F WS-I1) TO WS-Y
           MOVE FUNCTION MAX(WS-I1 WS-D) TO WS-Y
           MOVE FUNCTION NUMVAL(WS-X) TO WS-N
           MOVE FUNCTION NUMVAL(WS-X) TO WS-AL
           MOVE FUNCTION MAX(WS-I1 FUNCTION NUMVAL(WS-X)) TO WS-Y
           MOVE FUNCTION UPPER-CASE(WS-NAT) TO WS-Y
           MOVE FUNCTION TRIM(WS-NAT) TO WS-Y
           STOP RUN.
"""

    def _report(self):
        return MoveTypeChecker().check(parse(self.SOURCE, recovery=FAIL_FAST).ast)

    def test_non_integer_arguments_and_alphabetic_receivers_are_errors(self):
        found = [(v.location.line, v.source_name) for v in self._report().violations]
        assert found == [
            (19, "FUNCTION SUM(WS-I1 WS-D)"),
            (20, "FUNCTION SUM(WS-F WS-I1)"),
            (21, "FUNCTION MAX(WS-I1 WS-D)"),
            (23, "FUNCTION NUMVAL(WS-X)"),
        ]
        assert all(v.kind == MoveViolationKind.ERROR for v in self._report().violations)

    def test_undecidable_results_are_function_caveats(self):
        report = self._report()
        # NUMVAL -> X and MAX over a NUMVAL -> X (integer-ness unknown), and
        # UPPER-CASE / TRIM of a national item (a national result): every
        # skipped MOVE here is the function's, none is a missing COPY's.
        assert report.unresolved_function_count == 4
        assert report.unresolved_count == 4
