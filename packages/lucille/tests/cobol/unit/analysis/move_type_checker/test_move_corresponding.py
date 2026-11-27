"""MOVE type checker: CORRESPONDING pairs, ALL literals and qualified names."""

from lucille.cobol.analysis.move_type_checker import (
    DataCategory,
    MoveTypeChecker,
    MoveViolationKind,
    _classify_literal,
)
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.move_type_checker._helpers import (
    _check_source,
)


class TestMoveCorrespondingPairs:
    """Issue #383: MOVE CORRESPONDING is checked pair by pair, and a pairing
    that cannot be worked out counts as unresolved rather than clean."""

    _GROUPS = (
        "       01 GRP-A.\n"
        "          05 AMT  PIC S9(5)V99 COMP-3.\n"
        "          05 NAME PIC X(10).\n"
        "          05 ONLY-A PIC X(3).\n"
        "       01 GRP-B.\n"
        "          05 AMT  PIC X(9).\n"
        "          05 NAME PIC 9(10).\n"
        "          05 ONLY-B PIC A(3).\n"
    )

    def test_mismatched_pairs_are_reported(self):
        report = _check_source(self._GROUPS, "MOVE CORRESPONDING GRP-A TO GRP-B")
        found = [(v.kind, v.source_name, v.target_name) for v in report.violations]
        assert found == [
            (MoveViolationKind.ERROR, "AMT OF GRP-A", "AMT OF GRP-B"),
            (MoveViolationKind.WARNING, "NAME OF GRP-A", "NAME OF GRP-B"),
        ]
        assert report.unresolved_count == 0

    def test_corr_abbreviation_and_matching_pairs_are_clean(self):
        data = (
            "       01 GRP-A.\n"
            "          05 AMT  PIC S9(5)V99.\n"
            "          05 NAME PIC X(10).\n"
            "       01 GRP-B.\n"
            "          05 AMT  PIC S9(7)V99 COMP-3.\n"
            "          05 NAME PIC X(20).\n"
        )
        report = _check_source(data, "MOVE CORR GRP-A TO GRP-B")
        assert not report.violations
        assert report.unresolved_count == 0

    def test_nested_pairs_match_by_name_path(self):
        data = (
            "       01 GRP-A.\n"
            "          05 DTL.\n"
            "             10 QTY PIC 9(3)V9.\n"
            "          05 QTY PIC X(4).\n"
            "       01 GRP-B.\n"
            "          05 DTL.\n"
            "             10 QTY PIC 9(3)V9.\n"
            "          05 QTY PIC X(4).\n"
        )
        # Pairing by bare name would cross DTL's QTY (non-integer) with the
        # top-level QTY (alphanumeric) -- an illegal move that is not there.
        report = _check_source(data, "MOVE CORRESPONDING GRP-A TO GRP-B")
        assert not report.violations
        report = _check_source(
            data + "       01 GRP-C.\n"
            "          05 DTL.\n"
            "             10 QTY PIC A(4).\n",
            "MOVE CORRESPONDING GRP-A TO GRP-C",
        )
        found = [(v.source_name, v.target_name) for v in report.violations]
        assert found == [("QTY OF DTL OF GRP-A", "QTY OF DTL OF GRP-C")]

    def test_unknown_category_pair_counts_as_unresolved(self):
        # PIC N has no category rule here: the pair goes unchecked, so it must
        # count as unresolved (as the equivalent plain MOVE does), not pass.
        data = (
            "       01 GRP-A.\n"
            "          05 NM   PIC N(5).\n"
            "          05 AMT  PIC S9(5)V99 COMP-3.\n"
            "       01 GRP-B.\n"
            "          05 NM   PIC 9(5)V99.\n"
            "          05 AMT  PIC X(9).\n"
        )
        report = _check_source(data, "MOVE CORRESPONDING GRP-A TO GRP-B")
        found = [(v.source_name, v.target_name) for v in report.violations]
        assert found == [("AMT OF GRP-A", "AMT OF GRP-B")]
        assert report.unresolved_count == 1
        plain = _check_source(
            "       01 WS-N PIC N(5).\n       01 WS-D PIC 9(5)V99.\n",
            "MOVE WS-N TO WS-D",
        )
        assert plain.unresolved_count == 1

    def test_excluded_subordinates_do_not_pair(self):
        data = (
            "       01 GRP-A.\n"
            "          05 AMT  PIC 9(5)V99.\n"
            "          05 TBL  PIC X(2) OCCURS 3.\n"
            "          05 ALT  REDEFINES AMT PIC X(7).\n"
            "          05 FILLER PIC X(4).\n"
            "       01 GRP-B.\n"
            "          05 AMT  PIC 9(5)V99.\n"
            "          05 TBL  PIC 9(2) OCCURS 3.\n"
            "          05 ALT  PIC 9(7).\n"
            "          05 FILLER PIC 9(4).\n"
        )
        report = _check_source(data, "MOVE CORRESPONDING GRP-A TO GRP-B")
        assert not report.violations
        assert report.unresolved_count == 0

    def test_group_receiver_pair_is_a_legal_group_move(self):
        data = (
            "       01 GRP-A.\n"
            "          05 DTL PIC 9(5)V99.\n"
            "       01 GRP-B.\n"
            "          05 DTL.\n"
            "             10 X PIC X(7).\n"
        )
        report = _check_source(data, "MOVE CORRESPONDING GRP-A TO GRP-B")
        assert not report.violations
        assert report.unresolved_count == 0

    def test_qualified_groups_resolve(self):
        data = (
            "       01 OUTER-1.\n"
            "          05 REC.\n"
            "             10 AMT PIC 9(3)V9.\n"
            "       01 OUTER-2.\n"
            "          05 REC.\n"
            "             10 AMT PIC X(4).\n"
        )
        report = _check_source(
            data, "MOVE CORRESPONDING REC OF OUTER-1 TO REC OF OUTER-2"
        )
        found = [(v.source_name, v.target_name) for v in report.violations]
        assert found == [("AMT OF REC OF OUTER-1", "AMT OF REC OF OUTER-2")]

    def test_unresolvable_group_counts_as_unresolved(self):
        data = (
            "       01 OUTER-1.\n"
            "          05 REC.\n"
            "             10 AMT PIC 9(3)V9.\n"
            "       01 OUTER-2.\n"
            "          05 REC.\n"
            "             10 AMT PIC X(4).\n"
        )
        # REC alone is ambiguous; NOWHERE is undeclared.
        report = _check_source(data, "MOVE CORRESPONDING REC TO REC OF OUTER-2")
        assert not report.violations
        assert report.unresolved_count == 1
        report = _check_source(data, "MOVE CORRESPONDING NOWHERE TO REC OF OUTER-2")
        assert report.unresolved_count == 1

    def test_each_receiving_group_is_checked(self):
        data = self._GROUPS + ("       01 GRP-C.\n          05 NAME PIC A(10).\n")
        report = _check_source(data, "MOVE CORRESPONDING GRP-A TO GRP-B GRP-C")
        found = [(v.source_name, v.target_name) for v in report.violations]
        assert found == [
            ("AMT OF GRP-A", "AMT OF GRP-B"),
            ("NAME OF GRP-A", "NAME OF GRP-B"),
        ]


# ---------------------------------------------------------------------------
# ALL literal and prefixed literals: classified, not counted as unresolved
# (lint blamed "an unresolved COPY" for MOVE ALL '-' / MOVE X'00' in a
# program with no COPY at all, and left the MOVE unchecked).
# ---------------------------------------------------------------------------


class TestAllAndPrefixedLiterals:
    _DATA = "       01 WS-LINE PIC X(80).\n       01 WS-NUM PIC 9(4).\n"

    def test_classify(self):
        assert _classify_literal('ALL "-"') == DataCategory.ALPHANUMERIC
        assert _classify_literal("ALL SPACES") == DataCategory.FIGURATIVE
        assert _classify_literal("X'00'") == DataCategory.ALPHANUMERIC
        assert _classify_literal("Z'ABC'") == DataCategory.ALPHANUMERIC
        # National literals are not modelled, like PIC N items.
        assert _classify_literal("N'AB'") == DataCategory.UNKNOWN

    def test_alphanumeric_receivers_are_clean_and_resolved(self):
        for move in (
            "MOVE ALL '-' TO WS-LINE",
            "MOVE X'00' TO WS-LINE",
            "MOVE Z'AB' TO WS-LINE",
            "MOVE ALL SPACES TO WS-LINE",
        ):
            report = _check_source(self._DATA, move)
            assert not report.violations, move
            assert report.unresolved_count == 0, move

    def test_numeric_receiver_is_checked(self):
        report = _check_source(self._DATA, "MOVE ALL 'A' TO WS-NUM")
        assert [v.kind for v in report.violations] == [MoveViolationKind.WARNING]
        report = _check_source(self._DATA, "MOVE ALL SPACES TO WS-NUM")
        assert [v.kind for v in report.violations] == [MoveViolationKind.ERROR]
        # ALL '9' / ALL ZEROS have a digit value.
        for move in ("MOVE ALL '9' TO WS-NUM", "MOVE ALL ZEROS TO WS-NUM"):
            report = _check_source(self._DATA, move)
            assert not report.violations, move
            assert report.unresolved_count == 0, move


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
# MoveTypeChecker
# ---------------------------------------------------------------------------

_DUPLICATE_NAMES = (
    "       01 GRP1.\n"
    "          05 WS-A PIC X(5).\n"
    "       01 GRP2.\n"
    "          05 WS-A PIC 9(5).\n"
    "       01 WS-AL PIC A(5).\n"
)


def _moves(statement: str):
    ast = _parse(
        _program(f"       P1.\n{statement}           STOP RUN.\n", _DUPLICATE_NAMES)
    )
    return MoveTypeChecker().check(ast)


def test_move_type_check_resolves_qualified_duplicate_names():
    assert _moves("           MOVE 'ABCDE' TO WS-A OF GRP1\n").violations == []
    assert _moves("           MOVE WS-A OF GRP1 TO WS-AL\n").violations == []
    # The other declaration is still checked as what it is.
    report = _moves("           MOVE 'ABCDE' TO WS-A OF GRP2\n")
    assert [v.target_category.name for v in report.violations] == ["NUMERIC"]


def test_move_type_check_unqualified_ambiguous_name_is_unresolved():
    report = _moves("           MOVE WS-A TO WS-AL\n")
    assert report.violations == []
    assert report.unresolved_count == 1
