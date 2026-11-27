"""Regression: a line break or a sequence number must not change the parse.

The parser-harness metamorphic checks (FINDINGS.md, META-C1 to META-C7)
rewrote corpus programs in ways the language reference says change nothing
-- a clause broken over two lines at a separator space, sequence numbers in
columns 1-6, columns 73-80 removed -- and found seven places where the
parser's output changed. Each test parses both spellings and asserts the
same reading, plus the right one.
"""

from __future__ import annotations

from typing import Any

from tests.cobol._builders import parse


def _parse(lines: list[str], sequence: bool = False) -> Any:
    """Parse *lines* (program text from column 8) as a fixed-format deck."""
    if sequence:
        text = "".join(
            f"{n * 10:06d} {line:<65}SEQ{n:05d}\n" for n, line in enumerate(lines, 1)
        )
    else:
        text = "".join(f"       {line}\n" for line in lines)
    return parse(text)


def _warnings(result: Any) -> list[str]:
    return [str(w) for w in result.warnings]


_HEAD = [
    "IDENTIFICATION DIVISION.",
    "PROGRAM-ID. T1.",
    "DATA DIVISION.",
    "WORKING-STORAGE SECTION.",
]


def _item(result: Any, name: str) -> Any:
    items = result.ast.find_all_by_type("CobolDataItem")
    return next(i for i in items if i.name == name)


# META-C1 -------------------------------------------------------------------


def test_occurs_count_on_the_next_line_is_the_count() -> None:
    one = _parse(_HEAD + ["01 G.", "   05 T PIC X OCCURS 60."])
    two = _parse(_HEAD + ["01 G.", "   05 T PIC X", "            OCCURS", "    60."])
    for result in (one, two):
        table = _item(result, "T")
        assert table.occurs_clause.max_times == 60
        assert _item(result, "G").calculate_size() == 60
        assert _warnings(result) == []


def test_missing_occurs_count_still_keeps_the_next_item() -> None:
    # The guard the count read keeps: ``05 NEXT-ITEM`` after a bare OCCURS
    # is the next entry, not the count.
    result = _parse(_HEAD + ["01 G.", "   05 T PIC X OCCURS", "   05 NEXT-ITEM PIC X."])
    assert _item(result, "NEXT-ITEM").level == 5


# META-C2 -------------------------------------------------------------------


def test_blank_when_zero_over_two_lines() -> None:
    one = _parse(_HEAD + ["01 M PICTURE IS $99,999.99 BLANK WHEN ZERO."])
    two = _parse(_HEAD + ["01 M PICTURE IS $99,999.99 BLANK", "    WHEN", "    ZERO."])
    for result in (one, two):
        assert _item(result, "M").blank_when_zero is True
        assert _warnings(result) == []


# META-C3 -------------------------------------------------------------------


def test_picture_string_ends_at_the_end_of_its_line() -> None:
    result = _parse(_HEAD + ["01 W.", "  05 F PICTURE X(3)", "      VALUE 'ABC'."])
    field = _item(result, "F")
    assert field.picture_clause.pattern == "X(3)"
    assert field.calculate_size() == 3


def test_word_after_picture_on_next_line_is_not_glued_on() -> None:
    one = _parse(_HEAD + ["01 W.", "  05 F PIC X(3) VALUES 'jan'."])
    two = _parse(_HEAD + ["01 W.", "  05 F PIC X(3)", "      VALUES", "    'jan'."])
    for result in (one, two):
        assert _item(result, "F").picture_clause.pattern == "X(3)"


# META-C4 -------------------------------------------------------------------

_REPLACE = [
    "REPLACE ==:BCOL:== BY ==BACKGROUND-COLOR==; ==:FCOL:== BY",
    "                                       ==FOREGROUND-COLOR==.",
    "IDENTIFICATION DIVISION.",
    "PROGRAM-ID. T1.",
    "PROCEDURE DIVISION.",
    "    DISPLAY 'X' :BCOL: 1 :FCOL: 2.",
]


def test_replace_before_the_header_works_with_sequence_numbers() -> None:
    for result in (_parse(_REPLACE), _parse(_REPLACE, sequence=True)):
        (display,) = result.ast.find_all_by_type("DisplayStatement")
        text = " ".join(str(item) for item in display.to_dict()["display_items"])
        assert ":BCOL:" not in text and ":FCOL:" not in text
        assert not any("REPLACE" in w and "ignored" in w for w in _warnings(result))


# META-C5 -------------------------------------------------------------------


def test_comment_entry_on_the_line_after_its_paragraph_name() -> None:
    one = _parse(
        ["IDENTIFICATION DIVISION.", " PROGRAM-ID. T1.", " INSTALLATION. 9.0.0.V2008."]
    )
    two = _parse(
        [
            "IDENTIFICATION DIVISION.",
            " PROGRAM-ID. T1.",
            " INSTALLATION.",
            "    9.0.0.V2008.",
        ]
    )
    for result in (one, two):
        ident = result.ast.to_dict()["divisions"]["IDENTIFICATION"]
        assert ident["metadata"]["installation"] == "9.0.0.V2008"


def test_loose_comment_entry_stops_at_the_next_paragraph() -> None:
    result = _parse(
        [
            "IDENTIFICATION DIVISION.",
            " PROGRAM-ID. T1.",
            " AUTHOR.",
            "    J. SMITH.",
            " INSTALLATION. HQ.",
        ]
    )
    meta = result.ast.to_dict()["divisions"]["IDENTIFICATION"]["metadata"]
    assert meta["author"] == "J. SMITH"
    assert meta["installation"] == "HQ"


# META-C6 -------------------------------------------------------------------


def _paragraph_names(result: Any) -> list[str]:
    return [p.paragraph_name for p in result.ast.procedure_division.paragraphs]


def test_word_followed_by_more_text_is_not_a_paragraph() -> None:
    head = ["IDENTIFICATION DIVISION.", "PROGRAM-ID. T1.", "PROCEDURE DIVISION."]
    one = _parse(head + ["    GOBACK GIVING 2."])
    two = _parse(head + ["    GOBACK", "    GIVING 2."])
    for result in (one, two):
        assert _paragraph_names(result) == [""]
        assert any("'GIVING'" in w for w in _warnings(result))


def test_unsupported_verb_before_any_paragraph_is_one_warning() -> None:
    result = _parse(
        [
            "IDENTIFICATION DIVISION.",
            "PROGRAM-ID. T1.",
            "PROCEDURE DIVISION.",
            "    FROBNICATE THE-THING",
            "    DISPLAY 'Y'.",
            "MAIN-PARA.",
            "    STOP RUN.",
        ]
    )
    assert _paragraph_names(result) == ["", "MAIN-PARA"]
    first = result.ast.procedure_division.paragraphs[0]
    assert [type(s).__name__ for s in first.statements] == ["DisplayStatement"]


def test_legacy_verb_before_any_paragraph_is_a_statement() -> None:
    result = _parse(
        [
            "IDENTIFICATION DIVISION.",
            "PROGRAM-ID. T1.",
            "DATA DIVISION.",
            "WORKING-STORAGE SECTION.",
            "01 X PIC X(8).",
            "PROCEDURE DIVISION.",
            "    EXAMINE X TALLYING ALL 'A'",
            "    STOP RUN.",
        ]
    )
    assert _paragraph_names(result) == [""]
    statements = result.ast.procedure_division.paragraphs[0].statements
    assert len(statements) == 2


def test_header_with_its_period_on_the_next_line_is_still_a_header() -> None:
    result = _parse(
        [
            "IDENTIFICATION DIVISION.",
            "PROGRAM-ID. T1.",
            "PROCEDURE DIVISION.",
            "P1",
            "    .",
            "    STOP RUN.",
        ]
    )
    assert _paragraph_names(result) == ["P1"]


# META-C7 -------------------------------------------------------------------


def test_sql_replace_function_is_not_a_replace_statement() -> None:
    lines = [
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. T1.",
        "PROCEDURE DIVISION.",
        "    EXEC SQL",
        "        SELECT REPLACE('sometext, ',', '.')",
        "    END-EXEC.",
    ]
    for result in (_parse(lines), _parse(lines, sequence=True)):
        assert not any("REPLACE statement" in w for w in _warnings(result))


def test_replace_after_an_exec_block_still_applies() -> None:
    result = _parse(
        [
            "IDENTIFICATION DIVISION.",
            "PROGRAM-ID. T1.",
            "PROCEDURE DIVISION.",
            "    EXEC SQL COMMIT END-EXEC.",
            "    REPLACE ==:A:== BY ==DISPLAY==.",
            "    :A: 'X'.",
        ]
    )
    assert len(result.ast.find_all_by_type("DisplayStatement")) == 1
