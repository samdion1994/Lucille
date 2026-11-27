"""MOVE type checker: name resolution, special registers and classification fixes."""

import pytest

from lucille.cobol import LintAnalyzer
from lucille.cobol.analysis.move_type_checker import (
    DataCategory,
    MoveTypeChecker,
    MoveViolationKind,
    _classify_picture,
)
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import PictureClause
from tests.cobol._builders import FAIL_FAST, parse
from tests.cobol.unit.analysis.move_type_checker._helpers import (
    SOURCE,
)


def _program_2(*lines: str) -> str:
    return "".join(f"       {line}\n" for line in lines)


def _units(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast, result.ast.contained_programs[0]


class TestMoveTypeCheckIssue504:
    def test_move_to_a_global_field_is_checked_in_the_inner_unit(self):
        outer, inner = _units(
            _program_2(
                "IDENTIFICATION DIVISION.",
                "PROGRAM-ID. OUTERP.",
                "DATA DIVISION.",
                "WORKING-STORAGE SECTION.",
                "01  G GLOBAL.",
                "    05 G-SUB PIC 9(3).",
                "PROCEDURE DIVISION.",
                "    CALL 'INNER1'.",
                "    GOBACK.",
                "IDENTIFICATION DIVISION.",
                "PROGRAM-ID. INNER1.",
                "PROCEDURE DIVISION.",
                "    MOVE 'ABC' TO G-SUB.",
                "    GOBACK.",
                "END PROGRAM INNER1.",
                "END PROGRAM OUTERP.",
            )
        )
        inner_report = MoveTypeChecker().check(inner)
        assert [v.target_name for v in inner_report.violations] == ["G-SUB"]
        assert inner_report.unresolved_count == 0
        # The inner MOVE belongs to the inner unit, not the outer one.
        assert MoveTypeChecker().check(outer).violations == []

    def test_an_inner_namesake_does_not_poison_the_outer_item(self):
        outer, inner = _units(
            _program_2(
                "IDENTIFICATION DIVISION.",
                "PROGRAM-ID. OUTERP.",
                "DATA DIVISION.",
                "WORKING-STORAGE SECTION.",
                "01  WS-X PIC 9(3).",
                "PROCEDURE DIVISION.",
                "    MOVE 'ABC' TO WS-X.",
                "    GOBACK.",
                "IDENTIFICATION DIVISION.",
                "PROGRAM-ID. INNER1.",
                "DATA DIVISION.",
                "WORKING-STORAGE SECTION.",
                "01  WS-X PIC X(3).",
                "PROCEDURE DIVISION.",
                "    MOVE 'ABC' TO WS-X.",
                "    GOBACK.",
                "END PROGRAM INNER1.",
                "END PROGRAM OUTERP.",
            )
        )
        outer_report = MoveTypeChecker().check(outer)
        assert [(v.target_name, v.location.line) for v in outer_report.violations] == [
            ("WS-X", 7)
        ]
        assert outer_report.unresolved_count == 0
        assert MoveTypeChecker().check(inner).violations == []


def _ast():
    result = parse(SOURCE, recovery=FAIL_FAST)
    assert result.success, result.errors
    return result.ast


def test_move_type_check_resolves_dfhvalue_as_numeric_issue_594():
    report = MoveTypeChecker().check(_ast())
    assert report.unresolved_count == 0
    lint = LintAnalyzer(["move-type-check"]).analyze(_ast())
    assert lint.caveats == []


# Regression tests for issue #816: an edited picture mixing X/A and 9.
#
# ``PIC XXB99`` and ``PIC 99/XX`` are alphanumeric-edited (an edited picture
# holding an X, or an A with 9s), not numeric-edited. The checker used to call
# any edited picture holding a 9 numeric-edited, which gave false "Illegal
# MOVE" errors on legal moves and missed a decimal moved into such an item.

_SOURCE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MX.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  N-DEC     PIC 9(3)V99.
       01  N-INT     PIC 9(3).
       01  A-ALPHA   PIC A(5).
       01  X-MIX-ED  PIC XXB99.
       01  X-MIX2    PIC 99/XX.
       PROCEDURE DIVISION.
           MOVE A-ALPHA TO X-MIX-ED
           MOVE A-ALPHA TO X-MIX2
           MOVE X-MIX-ED TO A-ALPHA
           MOVE N-INT TO X-MIX2
           MOVE N-DEC TO X-MIX-ED
           STOP RUN.
"""


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("XXB99", DataCategory.ALPHANUMERIC_EDITED),
        ("99/XX", DataCategory.ALPHANUMERIC_EDITED),
        ("A9B9", DataCategory.ALPHANUMERIC_EDITED),
        ("X(9)BX(9)", DataCategory.ALPHANUMERIC_EDITED),
        ("ZZB99", DataCategory.NUMERIC_EDITED),
        ("99/99/99", DataCategory.NUMERIC_EDITED),
        ("ZZ9.99CR", DataCategory.NUMERIC_EDITED),
    ],
)
def test_classification_issue_816(pattern: str, expected: DataCategory) -> None:
    assert _classify_picture(PictureClause(pattern, SourceLocation(1, 1))) == expected


def test_moves_follow_alphanumeric_edited_rules_issue_816() -> None:
    result = parse(_SOURCE, recovery=FAIL_FAST, filename="mx.cbl")
    assert result.ast is not None
    report = MoveTypeChecker().check(result.ast)
    errors = [
        (v.source_name, v.target_name)
        for v in report.violations
        if v.kind == MoveViolationKind.ERROR
    ]
    assert errors == [("N-DEC", "X-MIX-ED")]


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


def _ast_2(source: str = _SOURCE_2):  # type: ignore[no-untyped-def]
    result = parse(source, recovery=FAIL_FAST, filename="mv.cbl")
    assert result.ast is not None
    return result.ast


def test_special_registers_resolve_and_are_checked_issue_520() -> None:
    report = MoveTypeChecker().check(_ast_2())
    assert report.unresolved_count == 0
    assert report.violations == []


@pytest.mark.parametrize(
    ("register", "category"),
    [
        ("LENGTH OF W", "NUMERIC"),
        ("length of w", "NUMERIC"),
        ("SORT-RETURN", "NUMERIC"),
        ("XML-CODE", "NUMERIC"),
        ("JSON-CODE", "NUMERIC"),
        ("WHEN-COMPILED", "ALPHANUMERIC"),
        ("SORT-CONTROL", "ALPHANUMERIC"),
        ("SORT-MESSAGE", "ALPHANUMERIC"),
    ],
)
def test_register_category_issue_520(register: str, category: str) -> None:
    checker = MoveTypeChecker()
    checker.check(_ast_2())
    assert checker._resolve_category(register).name == category


def test_alphanumeric_register_to_numeric_is_now_checked_issue_520() -> None:
    source = _SOURCE_2.replace(
        "           MOVE N TO SORT-RETURN\n",
        "           MOVE WHEN-COMPILED TO N\n",
    )
    report = MoveTypeChecker().check(_ast_2(source))
    assert [(v.source_name, v.target_name) for v in report.violations] == [
        ("WHEN-COMPILED", "N")
    ]


def _parse_2(source: str):
    result = parse(source, recovery=FAIL_FAST)
    assert result.ast is not None
    return result.ast


class TestA5A6MoveTypePictureClassification:
    SOURCE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. MTPIC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-NUM PIC 9(5).
       01 WS-AL5 PIC AA(3).
       01 WS-AMT-CR PIC 9(5)CR.
       01 WS-AMT-DB PIC 9(5)DB.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE WS-NUM TO WS-AL5.
           MOVE WS-AMT-CR TO WS-NUM.
           MOVE WS-AMT-DB TO WS-NUM.
           STOP RUN.
"""

    def test_multi_part_alphabetic_picture_is_alphabetic(self):
        from lucille.cobol.analysis.move_type_checker import MoveViolationKind

        report = MoveTypeChecker().check(_parse_2(self.SOURCE))
        errors = [v for v in report.violations if v.kind is MoveViolationKind.ERROR]
        assert any(
            v.target_name == "WS-AL5" and v.target_category.name == "ALPHABETIC"
            for v in errors
        )

    def test_cr_and_db_sign_symbols_classify_identically(self):
        from lucille.cobol.analysis.move_type_checker import MoveViolationKind

        report = MoveTypeChecker().check(_parse_2(self.SOURCE))
        warned_sources = {
            v.source_name
            for v in report.violations
            if v.kind is MoveViolationKind.WARNING
        }
        assert {"WS-AMT-CR", "WS-AMT-DB"} <= warned_sources
        # Neither PIC fell through to UNKNOWN.
        assert report.unresolved_count == 0


def _fixed(body: str) -> str:
    return "".join(f"       {line}\n" for line in body.strip("\n").splitlines())


def _parse_3(body: str):
    result = parse(_fixed(body), recovery=FAIL_FAST, filename="review.cbl")
    assert not result.errors, [str(e) for e in result.errors]
    assert result.ast is not None
    return result.ast


# ---------------------------------------------------------------------------
# 6. move-type-check: integer vs non-integer numeric, alphanumeric-edited
# ---------------------------------------------------------------------------


class TestFinding6MoveIntegerDistinction:
    PROGRAM = """
IDENTIFICATION DIVISION.
PROGRAM-ID. MOVX.
DATA DIVISION.
WORKING-STORAGE SECTION.
01  WS-AMT            PIC 9(5)V99 VALUE 123.45.
01  WS-INT            PIC 9(5).
01  WS-TXT            PIC X(7).
01  WS-AEDIT          PIC XXBXX.
01  WS-NUM            PIC 9(4).
01  WS-NEDIT          PIC ZZ9.99.
01  WS-FLOAT          COMP-1.
01  WS-NUM2           PIC S9(3) COMP-3.
01  WS-SCALED         PIC PPP9.
PROCEDURE DIVISION.
0000-MAIN.
    MOVE WS-AMT TO WS-TXT.
    MOVE WS-AMT TO WS-AEDIT.
    MOVE WS-AEDIT TO WS-NUM.
    MOVE WS-AEDIT TO WS-NEDIT.
    MOVE WS-INT TO WS-TXT.
    MOVE WS-FLOAT TO WS-TXT.
    MOVE WS-NUM2 TO WS-TXT.
    MOVE WS-NEDIT TO WS-TXT.
    MOVE WS-SCALED TO WS-TXT.
    MOVE 1.5 TO WS-TXT.
    MOVE 15 TO WS-TXT.
    MOVE WS-AMT TO WS-NUM.
    STOP RUN.
"""

    def _violations(self):
        report = MoveTypeChecker().check(_parse_3(self.PROGRAM))
        return {
            (v.source_name, v.target_name): v.kind for v in report.violations
        }, report

    def test_non_integer_numeric_to_alphanumeric_is_an_error(self):
        by_pair, _ = self._violations()
        assert by_pair[("WS-AMT", "WS-TXT")] == MoveViolationKind.ERROR
        assert by_pair[("WS-AMT", "WS-AEDIT")] == MoveViolationKind.ERROR
        assert by_pair[("WS-FLOAT", "WS-TXT")] == MoveViolationKind.ERROR
        assert by_pair[("WS-SCALED", "WS-TXT")] == MoveViolationKind.ERROR
        assert by_pair[("1.5", "WS-TXT")] == MoveViolationKind.ERROR

    def test_alphanumeric_edited_to_numeric_is_an_error(self):
        by_pair, _ = self._violations()
        assert by_pair[("WS-AEDIT", "WS-NUM")] == MoveViolationKind.ERROR
        assert by_pair[("WS-AEDIT", "WS-NEDIT")] == MoveViolationKind.ERROR

    def test_integer_numeric_to_alphanumeric_stays_legal(self):
        by_pair, report = self._violations()
        for pair in [
            ("WS-INT", "WS-TXT"),
            ("WS-NUM2", "WS-TXT"),
            ("WS-NEDIT", "WS-TXT"),
            ("15", "WS-TXT"),
            ("WS-AMT", "WS-NUM"),
        ]:
            assert pair not in by_pair, pair
        assert report.unresolved_count == 0
