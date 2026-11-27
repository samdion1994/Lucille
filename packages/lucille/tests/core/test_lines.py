"""lucille.core.lines: records end at \n, \r\n or \r only."""

import pytest

from lucille.core.lines import blank_jcl_records, split_source_lines


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", []),
        ("a", ["a"]),
        ("a\n", ["a"]),
        ("a\r\nb\rc\nd", ["a", "b", "c", "d"]),
        ("a\n\nb\n", ["a", "", "b"]),
        ("\n", [""]),
        ("a\x0cb\x85c\u2028d\x1ce\x0bf", ["a\x0cb\x85c\u2028d\x1ce\x0bf"]),
    ],
)
def test_split(text: str, expected: list[str]) -> None:
    assert split_source_lines(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", []),
        ("a", ["a"]),
        ("a\r\nb\rc\nd", ["a\r\n", "b\r", "c\n", "d"]),
        ("a\n\n", ["a\n", "\n"]),
        ("a\x85b\n", ["a\x85b\n"]),
    ],
)
def test_split_keepends(text: str, expected: list[str]) -> None:
    assert split_source_lines(text, keepends=True) == expected


def test_agrees_with_splitlines_on_plain_breaks() -> None:
    text = "one\r\ntwo\rthree\n\nfour\n"
    assert split_source_lines(text) == text.splitlines()
    assert split_source_lines(text, keepends=True) == text.splitlines(keepends=True)


def test_blank_jcl_records_keeps_line_numbers() -> None:
    text = "//STEP EXEC PGM=X\n BUILD PSB=A\n/*\n//* note\n DELETE DBD=B\n"
    assert blank_jcl_records(text).split("\n") == [
        "",
        " BUILD PSB=A",
        "",
        "",
        " DELETE DBD=B",
    ]
