"""AST and parse-error columns count the analyzed text, not the file (#45).

``normalize_fixed_format`` hands the lexer columns 8-72 of a fixed-format
line, so a statement at column 12 on disk is column 5 in the AST. These tests
pin the coordinates ``design/cobol/interface-contract.md`` documents, and
that ``fixed_format_column_offset`` (which lint and the MCP tools add to get
the column an editor shows) matches what the parser reports.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol import parse_cobol_with_expansion
from lucille.cobol.analysis.lint import fixed_format_column_offset
from tests.cobol._builders import FAIL_FAST, parse

_FIXED = (
    "000100 IDENTIFICATION DIVISION.\n"
    "000200 PROGRAM-ID. P45.\n"
    "000300 DATA DIVISION.\n"
    "000400 WORKING-STORAGE SECTION.\n"
    "000500 01  WS-A        PIC X.\n"
    "000600 PROCEDURE DIVISION.\n"
    "000700 MAIN-PARA.\n"
    "000800     MOVE 'X' TO WS-A\n"
    "000900     STOP RUN.\n"
)


def _column(text: str, word: str, line: int) -> int:
    """1-based on-disk column of *word* on 1-based *line* of *text*."""
    return text.split("\n")[line - 1].index(word) + 1


def _locations(result, node_type: str) -> list[tuple[int, int]]:  # type: ignore[no-untyped-def]
    return [
        (node.location.line, node.location.column)
        for node in result.ast.find_all_by_type(node_type)
    ]


def test_fixed_format_columns_are_seven_left_of_the_file() -> None:
    result = parse(_FIXED, recovery=FAIL_FAST, filename="p.cbl")
    offset = fixed_format_column_offset(parsed_fixed=True, file_fixed=True)
    assert offset == 7
    assert _locations(result, "MoveStatement") == [(8, _column(_FIXED, "MOVE", 8) - 7)]
    assert _locations(result, "StopStatement") == [(9, 5)]
    [item] = result.ast.find_all_by_type("CobolDataItem")
    assert item.location.column == _column(_FIXED, "01", 5) - offset == 1


def test_parse_errors_use_the_same_columns() -> None:
    source = _FIXED.replace("MOVE 'X' TO WS-A", "MOVE TO WS-A")
    result = parse(source, recovery=FAIL_FAST, filename="p.cbl")
    assert any("line 8, column 5" in str(error) for error in result.errors), [
        str(error) for error in result.errors
    ]


def test_free_format_columns_are_the_file_columns() -> None:
    source = (
        ">>SOURCE FORMAT FREE\n"
        "IDENTIFICATION DIVISION.\n"
        "PROGRAM-ID. P45.\n"
        "PROCEDURE DIVISION.\n"
        "MAIN-PARA.\n"
        "      MOVE 1 TO X\n"
        "   STOP RUN.\n"
    )
    result = parse(source, recovery=FAIL_FAST, filename="p.cbl")
    assert fixed_format_column_offset(parsed_fixed=False, file_fixed=False) == 0
    assert _locations(result, "MoveStatement") == [(6, 7)]
    assert _locations(result, "StopStatement") == [(7, 4)]


def test_a_tab_is_expanded_before_columns_are_counted() -> None:
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. P45.\n"
        "       PROCEDURE DIVISION.\n"
        "\tMOVE 1 TO X\n"
        "           STOP RUN.\n"
    )
    # The tab reaches column 9 (tab stops every 8), so MOVE is column 2.
    assert _locations(
        parse(source, recovery=FAIL_FAST, filename="t.cbl"), "MoveStatement"
    ) == [(4, 2)]


def _member_columns(tmp_path: Path, **members: str) -> dict[str, int]:
    for name, text in members.items():
        (tmp_path / f"{name}.cpy").write_text(text, newline="\n")
    copies = "\n".join(f"000500     COPY {name}." for name in members)
    source = _FIXED.replace("000500 01  WS-A        PIC X.", copies)
    result = parse_cobol_with_expansion(source, "p.cbl", [str(tmp_path)])
    return {
        node.name: node.location.column
        for node in result.ast.find_all_by_type("CobolDataItem")
    }


def test_copybook_lines_follow_their_own_format(tmp_path: Path) -> None:
    columns = _member_columns(
        tmp_path,
        FIX="       01  WS-F        PIC X.\n",
        FREE="01 WS-G PIC X.\n05 WS-H PIC X.\n",
    )
    # A fixed-format member in a fixed-format program: 7 left of its file.
    fixed_offset = fixed_format_column_offset(parsed_fixed=True, file_fixed=True)
    assert columns["WS-F"] == 8 - fixed_offset
    # A free-form member: re-padded by the 7 columns normalization strips.
    free_offset = fixed_format_column_offset(parsed_fixed=True, file_fixed=False)
    assert columns["WS-G"] == 1 - free_offset


@pytest.mark.xfail(
    strict=True,
    reason="known gap: a >>SOURCE FORMAT FREE inside a copybook leaves its "
    "expanded lines one column right of the file",
)
def test_a_free_directive_inside_a_copybook(tmp_path: Path) -> None:
    columns = _member_columns(tmp_path, DIR=">>SOURCE FORMAT FREE\n01 WS-G PIC X.\n")
    assert columns["WS-G"] == 1
