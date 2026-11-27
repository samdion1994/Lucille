"""A ``*`` in column 1 of a free-format line is a comment, with a warning
(#51).

Micro Focus free format starts a comment with ``*`` in column 1; the free
format lucille follows (GnuCOBOL) only knows ``*>``. Such lines were read as
code, and the data division parser silently skipped every entry after the
first one: Coughlan's Listing16-8 lost 7 of its 9 data entries with no
warning. They are now read as comments (the maintainer's choice on #51), and
one warning per file names the first line, so a rare expression continuation
that starts with ``*`` in column 1 is not dropped silently either.
"""

from __future__ import annotations

from pathlib import Path

from lucille.cobol import parse_cobol_with_expansion
from tests.cobol._builders import FAIL_FAST, parse

_PROGRAM = (
    "IDENTIFICATION DIVISION.\n"
    "PROGRAM-ID. STAR1.\n"
    "DATA DIVISION.\n"
    "WORKING-STORAGE SECTION.\n"
    "01 REC.\n"
    "   02 A-FIELD PIC X(5).\n"
    "* changes the size of a data item\n"
    "   02 B-FIELD PIC 9(4).\n"
    '*"KEY" with its quotes is one text word.\n'
    "   02 C-FIELD PIC X(2).\n"
    "*\n"
    "PROCEDURE DIVISION.\n"
    "*> a standard free-format comment\n"
    "    MOVE 1 TO B-FIELD\n"
    "* a Micro Focus comment in the procedure division\n"
    "    DISPLAY A-FIELD C-FIELD\n"
    "    STOP RUN.\n"
)


def _names(result) -> list[str]:  # type: ignore[no-untyped-def]
    return [
        item.name
        for item in result.ast.find_all_by_type("CobolDataItem")
        if getattr(item, "name", None)
    ]


def _star_warnings(warnings: list[str]) -> list[str]:
    return [w for w in warnings if "Micro Focus" in w]


class TestFreeFormStarComments:
    def test_data_entries_after_a_star_line_are_kept(self) -> None:
        result = parse(_PROGRAM, recovery=FAIL_FAST, filename="star1.cbl")
        assert result.ast is not None
        assert _names(result) == ["REC", "A-FIELD", "B-FIELD", "C-FIELD"]

    def test_procedure_statements_are_kept(self) -> None:
        result = parse(_PROGRAM, recovery=FAIL_FAST, filename="star1.cbl")
        assert result.ast is not None
        assert len(result.ast.find_all_by_type("MoveStatement")) == 1
        assert len(result.ast.find_all_by_type("DisplayStatement")) == 1

    def test_one_warning_names_the_first_line_and_counts_the_rest(self) -> None:
        result = parse(_PROGRAM, recovery=FAIL_FAST, filename="star1.cbl")
        assert _star_warnings(result.warnings) == [
            "Line 7: '*' in column 1 starts a comment only in Micro Focus free "
            "format; it and 3 more such lines were read as comments (standard "
            "free format writes '*>')"
        ]
        assert not [w for w in result.warnings if "Unparsed" in w]

    def test_line_numbers_are_kept(self) -> None:
        result = parse(_PROGRAM, recovery=FAIL_FAST, filename="star1.cbl")
        assert result.ast is not None
        [move] = result.ast.find_all_by_type("MoveStatement")
        assert move.location.line == 14

    def test_no_warning_without_star_lines(self) -> None:
        source = _PROGRAM.replace("* ", "*> ").replace('*"', '*>"')
        source = source.replace("*\n", "*>\n")
        result = parse(source, recovery=FAIL_FAST, filename="star2.cbl")
        assert _star_warnings(result.warnings) == []
        assert _names(result) == ["REC", "A-FIELD", "B-FIELD", "C-FIELD"]

    def test_fixed_format_is_unchanged(self) -> None:
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. STAR3.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  X PIC 9.\n"
            "      * a column-7 comment\n"
            "       PROCEDURE DIVISION.\n"
            "           STOP RUN.\n"
        )
        result = parse(source, recovery=FAIL_FAST, filename="star3.cbl")
        assert _star_warnings(result.warnings) == []

    def test_star_lines_in_a_copied_member(self, tmp_path: Path) -> None:
        (tmp_path / "MEMB.cpy").write_text(
            "   02 M-ONE PIC X.\n* sets the size of a data item\n   02 M-TWO PIC X.\n",
            newline="\n",
        )
        source = (
            "IDENTIFICATION DIVISION.\n"
            "PROGRAM-ID. STAR4.\n"
            "DATA DIVISION.\n"
            "WORKING-STORAGE SECTION.\n"
            "01 REC.\n"
            "COPY MEMB.\n"
            "* the type of a data item\n"
            "01 REST-REC PIC X.\n"
            "PROCEDURE DIVISION.\n"
            "    STOP RUN.\n"
        )
        result = parse_cobol_with_expansion(
            source, "star4.cbl", copybook_paths=[str(tmp_path)]
        )
        assert result.ast is not None
        assert _names(result) == ["REC", "M-ONE", "M-TWO", "REST-REC"]
        assert len(_star_warnings(result.warnings)) == 1
