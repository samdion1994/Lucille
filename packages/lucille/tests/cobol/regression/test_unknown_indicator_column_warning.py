"""An unknown character in the fixed-format indicator column warns (#44).

``normalize_fixed_format`` knows blank, ``-``, ``*``, ``/``, ``D``/``d`` and
(opt-in) ``V``/``v`` in column 7. Any other character was read as code with
no word to the caller; IBM rejects such a line. It is still read as code (so
the parse is unchanged), and now a warning names the line and the character.
"""

from __future__ import annotations

from lucille.cobol._source_text.normalize import normalize_fixed_format
from tests.cobol._builders import FAIL_FAST, parse

_PROGRAM = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. IND7.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01  X PIC 9 VALUE 1.\n"
    "       PROCEDURE DIVISION.\n"
    '      QIF X = 1 DISPLAY "Q".\n'
    "           STOP RUN.\n"
)


def _indicator_warnings(warnings: list[str]) -> list[str]:
    return [w for w in warnings if "column 7 holds" in w]


class TestNormalize:
    def test_unknown_indicator_warns_and_stays_code(self) -> None:
        warnings: list[str] = []
        text = normalize_fixed_format(_PROGRAM, warnings=warnings)
        assert 'IF X = 1 DISPLAY "Q".' in text.split("\n")[6]
        assert _indicator_warnings(warnings) == [
            "Line 7: column 7 holds 'Q', which is not a fixed-format indicator "
            "(blank, -, *, /, D); the line was read as code"
        ]

    def test_one_warning_per_character_lists_the_other_lines(self) -> None:
        source = (
            "".join(f"      C    MOVE 1 TO X{n}.\n" for n in range(1, 9))
            + "      A    MOVE 1 TO Y.\n"
        )
        warnings: list[str] = []
        normalize_fixed_format(source, warnings=warnings)
        assert _indicator_warnings(warnings) == [
            "Line 1: column 7 holds 'C', which is not a fixed-format indicator "
            "(blank, -, *, /, D); the line was read as code "
            "(also lines 2, 3, 4, 5, 6 and 2 more)",
            "Line 9: column 7 holds 'A', which is not a fixed-format indicator "
            "(blank, -, *, /, D); the line was read as code",
        ]

    def test_known_indicators_do_not_warn(self) -> None:
        source = (
            "       01  A PIC X.\n"
            "      * comment\n"
            "      / eject\n"
            "      D    DISPLAY A\n"
            "      d    DISPLAY A\n"
            "      V97\n"
            "           MOVE 'ABC\n"
            "      -    'DEF' TO A.\n"
        )
        warnings: list[str] = []
        normalize_fixed_format(source, warnings=warnings)
        assert _indicator_warnings(warnings) == []

    def test_debug_and_version_lines_kept_as_code_do_not_warn(self) -> None:
        warnings: list[str] = []
        normalize_fixed_format(
            "      D    DISPLAY A\n      V    DISPLAY A\n",
            debug_lines_as_comments=False,
            version_tag_lines_as_comments=False,
            warnings=warnings,
        )
        assert _indicator_warnings(warnings) == []

    def test_short_and_blank_lines_do_not_warn(self) -> None:
        warnings: list[str] = []
        normalize_fixed_format("\n000100\n       \n", warnings=warnings)
        assert _indicator_warnings(warnings) == []


class TestParse:
    def test_parse_reports_the_warning_and_keeps_the_statements(self) -> None:
        result = parse(_PROGRAM, recovery=FAIL_FAST, filename="ind7.cbl")
        assert result.ast is not None
        assert result.ast.find_all_by_type("IfStatement")
        assert result.ast.find_all_by_type("DisplayStatement")
        assert any(
            "column 7 holds 'Q'" in w and w.startswith("Line 7")
            for w in result.warnings
        ), result.warnings
