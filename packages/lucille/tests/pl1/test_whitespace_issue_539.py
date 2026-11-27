"""#539: a form feed or other non-blank whitespace between statements, or a
stray character on a line of its own, must not hide the next statement.

Every whitespace character but ``\n`` is a blank to the lexer (plus ``\x1a``,
the DOS end-of-file mark), and a stray character where a statement may begin
no longer stops the next token from opening one; a stray that ends its line
is reported."""

from __future__ import annotations

import pytest

from lucille.pl1 import parse_pl1
from lucille.pl1.lexer import TokenType, tokenize_pl1

BLANKS = {
    "form feed": "\f",
    "vertical tab": "\v",
    "no-break space": "\xa0",
    "NEL": "\x85",
    "DOS end of file": "\x1a",
    "line separator": "\u2028",
    "record separator": "\x1e",
}


def _calls(source: str) -> list[tuple[str, int, list[str]]]:
    result = parse_pl1(source)
    assert result.ast is not None
    return [
        (c.target, c.location.line, [n.type for n in c.nesting])
        for c in result.ast.calls
    ]


@pytest.mark.parametrize("blank", BLANKS.values(), ids=BLANKS.keys())
def test_blank_before_call(blank: str) -> None:
    source = f"P: PROC OPTIONS(MAIN);\n  CALL A;\n{blank}\n  CALL B;\n  END P;\n"
    result = parse_pl1(source)
    assert _calls(source) == [("A", 2, []), ("B", 4, [])]
    assert result.warnings == []


@pytest.mark.parametrize("blank", BLANKS.values(), ids=BLANKS.keys())
def test_blank_before_end(blank: str) -> None:
    # The END closes the DO group, so B is outside it; the line numbers do
    # not move (NEL, \v and U+2028 are line breaks to str.splitlines only).
    source = f"P: PROC;\n IF X THEN DO;\n  CALL A;\n{blank} END;\n CALL B;\n END P;\n"
    assert _calls(source) == [("A", 3, ["IF", "DO"]), ("B", 5, [])]


@pytest.mark.parametrize("stray", ["?", "."])
def test_stray_line_is_skipped_with_a_warning(stray: str) -> None:
    source = f"P: PROC OPTIONS(MAIN);\n  CALL A;\n{stray}\n  CALL B;\n  END P;\n"
    result = parse_pl1(source)
    assert _calls(source) == [("A", 2, []), ("B", 4, [])]
    assert result.warnings == [f"Stray '{stray}' between statements at line 3 ignored"]
    # A note: nothing was lost, unlike a lexer problem.
    assert result.notes == result.warnings


def test_a_lexer_problem_is_no_note() -> None:
    result = parse_pl1("P: PROC;\n?\n X = 'never closed;\nEND P;\n")
    assert len(result.warnings) == 2
    assert result.notes == ["Stray '?' between statements at line 2 ignored"]
    assert "Unterminated string" in result.warnings[0]


def test_stray_line_before_end_and_after_then() -> None:
    source = (
        "P: PROC;\n IF X THEN DO;\n  CALL A;\n?\n END;\n"
        " IF Y THEN\n ?\n  CALL B;\n CALL C;\n END P;\n"
    )
    result = parse_pl1(source)
    assert _calls(source) == [
        ("A", 3, ["IF", "DO"]),
        ("B", 8, ["IF"]),
        ("C", 9, []),
    ]
    assert result.warnings == [
        "Stray '?' between statements at line 4 ignored",
        "Stray '?' between statements at line 7 ignored",
    ]


def test_form_feed_in_a_literal_or_comment_is_kept() -> None:
    source = "P: PROC;\n X = 'A\fB\x85C';\n /* D\f CALL E */ CALL B;\nEND P;\n"
    literals = [
        t.value for t in tokenize_pl1(source) if t.type is TokenType.STRING_LITERAL
    ]
    assert literals == ["A\fB\x85C"]
    assert _calls(source) == [("B", 3, [])]


@pytest.mark.parametrize(
    "source",
    [
        "*PROCESS MARGINS(1,72);\nP: PROC;\n CALL A;\nEND P;\n",
        "P: PROC;\n DCL T(-5:-1) FIXED BIN;\n X = Y(-2:-\n1);\n CALL A;\nEND P;\n",
        "P: PROC;\n DO = -X;\n DO =\n  Y;\n CALL A;\nEND P;\n",
        "P: PROC;\n IF A ^= B THEN CALL A;\n Q->R.S = -T;\nEND P;\n",
        "P: PROC;\n X = ELSE +\n  1;\n Y = THEN ^\n= Z;\n CALL A;\nEND P;\n",
    ],
    ids=["*PROCESS", "bounds", "variable DO", "operators", "variables ELSE THEN"],
)
def test_operators_where_a_statement_may_begin_give_no_warning(source: str) -> None:
    result = parse_pl1(source)
    assert result.warnings == []
    assert [call[0] for call in _calls(source)] == ["A"]


def test_lines_parsed_counts_the_lexer_lines() -> None:
    # Only \n ends a line, as for the line numbers of the tokens.
    result = parse_pl1("P: PROC;\f CALL A;\x85\v\n CALL B;\u2028END P;")
    assert result.statistics.lines_parsed == 2
    assert _calls("P: PROC;\f CALL A;\x85\v\n CALL B;\u2028END P;")[-1][1] == 2


def test_a_long_stray_run_is_one_short_warning() -> None:
    source = "P: PROC;\n CALL A;\nEND P;\n" + "\0" * 5000
    result = parse_pl1(source)
    assert result.warnings == [
        "Stray " + " ".join(["U+0000"] * 8) + " ... (5000 characters) "
        "between statements at line 4 ignored"
    ]
