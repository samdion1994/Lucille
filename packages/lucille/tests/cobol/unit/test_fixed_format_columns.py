"""The fixed-format column helpers lucille.cobol.api exports.

Columns 1-6 are the sequence area, 7 the indicator, 8-72 the code area and
73-80 the identification area. A short line reads as empty in the areas it
does not reach, and never raises.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol import ErrorRecoveryMode
from lucille.cobol._source_text.source_format import detect_member_fixed_format
from lucille.cobol.api import (
    code_area,
    has_plain_sequence_area,
    indicator,
    indicator_and_code_area,
    is_fixed_comment_line,
    is_fixed_continuation_line,
    is_fixed_debug_line,
    sequence_area,
    without_identification_area,
)
from lucille.cobol.lexer import TokenType, tokenize_cobol
from lucille.cobol.parser import _detect_fixed_format, parse_cobol_with_expansion
from lucille.cobol.preprocess import expand_copybooks
from tests.cobol._builders import FAIL_FAST, parse

LINE = "000100 MOVE A TO B." + " " * 53 + "IDSTAMP1"


def test_a_full_line_splits_into_its_areas() -> None:
    assert len(LINE) == 80
    assert sequence_area(LINE) == "000100"
    assert indicator(LINE) == " "
    assert code_area(LINE) == LINE[7:72]
    assert code_area(LINE).startswith("MOVE A TO B.")
    assert indicator_and_code_area(LINE) == " " + code_area(LINE)
    assert without_identification_area(LINE) == LINE[:72]


@pytest.mark.parametrize("line", ["", "0001", "000100"])
def test_a_short_line_reads_empty_past_its_end(line: str) -> None:
    assert sequence_area(line) == line
    assert indicator(line) == ""
    assert code_area(line) == ""
    assert indicator_and_code_area(line) == ""
    assert not is_fixed_comment_line(line)
    assert not is_fixed_debug_line(line)
    assert not is_fixed_continuation_line(line)


@pytest.mark.parametrize(
    ("line", "comment", "debug", "continuation"),
    [
        ("      * a comment", True, False, False),
        ("      / page eject", True, False, False),
        ("      D    DISPLAY X", False, True, False),
        ("      d    DISPLAY X", False, True, False),
        ("      -    'TAIL'.", False, False, True),
        ("           MOVE A TO B.", False, False, False),
    ],
)
def test_the_indicator_column_classifies_a_line(
    line: str, comment: bool, debug: bool, continuation: bool
) -> None:
    assert is_fixed_comment_line(line) is comment
    assert is_fixed_debug_line(line) is debug
    assert is_fixed_continuation_line(line) is continuation


@pytest.mark.parametrize(
    ("line", "plain"),
    [
        ("000100 MOVE A.", True),
        ("       MOVE A.", True),
        ("  0010 MOVE A.", True),
        ("", True),
        ("CHG001 MOVE A.", False),
        ("MOVE A TO B.", False),
    ],
)
def test_a_plain_sequence_area_is_blank_or_a_number(line: str, plain: bool) -> None:
    assert has_plain_sequence_area(line) is plain


def test_blank_sequence_area_keeps_the_rest_of_the_line() -> None:
    from lucille.cobol._source_text.columns import blank_sequence_area

    assert blank_sequence_area("CHG001 MOVE A.") == "       MOVE A."
    assert blank_sequence_area("0001") == "    "


# -- tokenize: free-format lines have no indicator column ------------------------------


def test_tokenize_free_format_lines_have_no_indicator_column() -> None:
    src = (
        "000100 IDENTIFICATION DIVISION.\n"
        "000200 PROGRAM-ID. SF4.\n"
        "000300 DATA DIVISION.\n"
        "000400 WORKING-STORAGE SECTION.\n"
        "000500 01 WS-V PIC 9.\n"
        "000600 01 X PIC 9.\n"
        "000700 PROCEDURE DIVISION.\n"
        "000800*    A REAL COMMENT\n"
        "000900 >>SOURCE FORMAT IS FREE\n"
        "    ADD WS-V TO X\n"
        "      / 2\n"
        "STOP RUN.\n"
    )
    comments = [
        (t.location.line, t.value)
        for t in tokenize_cobol(src)
        if t.type is TokenType.COMMENT
    ]
    assert comments == [(8, "*    A REAL COMMENT")]


# -- 2. fixed-format detection after >>SOURCE FORMAT IS FREE -----------------


def test_detect_fixed_format_samples_only_fixed_region():
    """A sequence-numbered file that switches to free format early was
    classified free-form (the free lines filled the 10-line sample)."""
    src = (
        "000100 IDENTIFICATION DIVISION.\n"
        "000200 PROGRAM-ID. T.\n"
        "000300 >>SOURCE FORMAT IS FREE\n"
        "DATA DIVISION.\n"
        "WORKING-STORAGE SECTION.\n"
        "01 A PIC X(3).\n"
        "PROCEDURE DIVISION.\n"
        "MAIN.\n"
        '    MOVE "ABC" TO A\n'
        "    DISPLAY A\n"
        "    STOP RUN.\n"
    )
    assert _detect_fixed_format(src) is True
    result = parse(src, recovery=FAIL_FAST)
    assert result.errors == [] and result.warnings == []
    assert result.ast.program_name == "T"


def test_detect_fixed_format_free_file_opening_with_directive():
    src = (
        "       >>SOURCE FORMAT IS FREE\n"
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. T.\n"
        "PROCEDURE DIVISION.\n"
        "  STOP RUN.\n"
    )
    assert _detect_fixed_format(src) is False


def _rec(text: str, indicator: str = " ", seq: str = "      ") -> str:
    return (seq + indicator + text).ljust(72)[:72]


def _program(copy_line: str = "    COPY MEMBER.") -> str:
    lines = [
        _rec("IDENTIFICATION DIVISION."),
        _rec("PROGRAM-ID. FMTTEST."),
        _rec("DATA DIVISION."),
        _rec("WORKING-STORAGE SECTION."),
        _rec(copy_line),
        _rec("PROCEDURE DIVISION."),
        _rec("MAIN-PARA."),
        _rec("    GOBACK."),
    ]
    return "\n".join(lines) + "\n"


def _write(path: Path, records: list[str]) -> None:
    path.write_text("\n".join(records) + "\n", encoding="utf-8", newline="")


#: A member whose first ten lines are a banner with a ``"`` in column 3 and
#: data entries carrying the same mark: the old ten-line sampler judged it
#: free-form, and its comment lines became code.
_QUOTE_BANNER = [
    _rec("* MOVE THE TOTAL TO THE REPORT", "*", '  "   '),
    _rec("* COMPUTE THE NET AMOUNT", "*", '  "   '),
    _rec("01  SGP-REC.", " ", '  "   '),
    _rec("    05  SGP-A  PIC X(10).", " ", '  "   '),
    _rec("    05  SGP-B  PIC 9(5).", " ", '  "   '),
    _rec("    05  SGP-C  PIC X(3).", " ", '  "   '),
    _rec("    05  SGP-D  PIC X(3).", " ", '  "   '),
    _rec("    05  SGP-E  PIC X(3).", " ", '  "   '),
    _rec("    05  SGP-F  PIC X(3).", " ", '  "   '),
    _rec("    05  SGP-G  PIC X(3).", " ", '  "   '),
    _rec("* MULTIPLY THE RATE BY THE BASE"),
    _rec("    05  SGP-H  PIC X(3)."),
]

#: Change tags with blanks in them (``CR 12``), which neither the strict nor
#: the tagged sequence-area rule accepted.
_SPACED_TAGS = [
    _rec("01  CR-REC.", " ", "CR 12 "),
    _rec("    05  CR-A  PIC X(10).", " ", "CR 12 "),
    _rec("    05  CR-B  PIC 9(5).", " ", "CR 13 "),
    _rec("* MOVE IT", "*", "CR 13 "),
    _rec("    05  CR-C  PIC X(3).", " ", "CR 14 "),
]


class TestA1MemberDetector:
    @pytest.mark.parametrize("records", [_QUOTE_BANNER, _SPACED_TAGS])
    def test_member_with_odd_sequence_area_is_fixed(self, records: list[str]) -> None:
        assert detect_member_fixed_format("\n".join(records) + "\n")

    def test_free_form_member_stays_free(self) -> None:
        text = "01 FREE-REC.\n   05 FREE-A PIC X.\n   05 FREE-B PIC 9.\n"
        assert not detect_member_fixed_format(text)

    def test_level_in_column_one_over_indented_children_stays_free(self) -> None:
        text = (
            "01 REC.\n"
            "           05 A PIC X.\n"
            "           05 B PIC X.\n"
            "           05 C PIC X.\n"
        )
        assert not detect_member_fixed_format(text)

    def test_tie_follows_the_including_program(self) -> None:
        # One fixed vote, one free vote: no evidence either way.
        text = "       05  A  PIC X.\nMOVE-IT.\n"
        assert detect_member_fixed_format(text, default=True)
        assert not detect_member_fixed_format(text, default=False)

    @pytest.mark.parametrize("records", [_QUOTE_BANNER, _SPACED_TAGS])
    def test_program_parse_reads_member_comments_as_comments(
        self, tmp_path: Path, records: list[str]
    ) -> None:
        _write(tmp_path / "MEMBER.cpy", records)
        result = parse_cobol_with_expansion(
            _program(),
            "FMTTEST.cbl",
            copybook_paths=[str(tmp_path)],
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
        )
        assert result.errors == []
        names = {item.name for item in result.ast.find_all_by_type("DataItem")}
        assert {"SGP-H"} <= names or {"CR-C"} <= names
        assert not any("read as free-form" in w for w in result.warnings)

    def test_source_format_fixed_reaches_the_members(self, tmp_path: Path) -> None:
        # Every line's columns 1-6 hold a level number and the start of a
        # name: detected free-form, but the user said fixed.
        _write(
            tmp_path / "MEMBER.cpy",
            ["01 AB  01  FX-REC.", "01 AB      05  FX-A  PIC X."],
        )
        auto = expand_copybooks(_program(), [str(tmp_path)])
        assert any("read as free-form" in w for w in auto.statistics.warnings)
        forced = expand_copybooks(_program(), [str(tmp_path)], source_format="fixed")
        assert "FX-REC" in forced.expanded_source
        assert "01 AB" not in forced.expanded_source
        result = parse_cobol_with_expansion(
            _program(),
            "FMTTEST.cbl",
            copybook_paths=[str(tmp_path)],
            preprocess_fixed=True,
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
        )
        names = {item.name for item in result.ast.find_all_by_type("DataItem")}
        assert {"FX-REC", "FX-A"} <= names
