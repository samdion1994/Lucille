"""#543: a stray character right after a label (``L: ?``) must not hide the
statement after it.

Since #539 a statement may begin after stray characters that follow ``;``,
``THEN``, ``ELSE``, ``OTHERWISE`` or the start of the file. A colon counts
too when it ends a label, a name where a statement may begin; a colon
between bounds (``A(L:-1)``) does not, since an operator after it is code."""

from __future__ import annotations

import time

import pytest

from lucille.pl1 import parse_pl1


def _calls(source: str) -> list[tuple[str, int, list[str]]]:
    result = parse_pl1(source)
    assert result.ast is not None
    return [
        (c.target, c.location.line, [n.type for n in c.nesting])
        for c in result.ast.calls
    ]


@pytest.mark.parametrize(
    ("label", "stray"),
    [("L:\n ?\n", "'?'"), ("L:\n\0\n", "U+0000"), ("A: B: ?\n", "'?'")],
    ids=["? line", "NUL line", "two labels"],
)
def test_stray_after_a_label_before_call(label: str, stray: str) -> None:
    source = f"P: PROC;\n CALL X;\n {label} CALL A;\n CALL B;\nEND P;\n"
    result = parse_pl1(source)
    assert [c[0] for c in _calls(source)] == ["X", "A", "B"]
    line = 4 if label.count("\n") == 2 else 3
    note = f"Stray {stray} between statements at line {line} ignored"
    assert result.warnings == [note]
    assert result.notes == [note]


def test_stray_after_a_label_on_the_statement_line() -> None:
    # Followed on its line by more text: skipped, but not reported.
    source = "P: PROC;\n L: ? CALL A;\n CALL B;\nEND P;\n"
    assert _calls(source) == [("A", 2, []), ("B", 3, [])]
    assert parse_pl1(source).warnings == []


def test_stray_after_a_label_before_end() -> None:
    source = "P: PROC;\n DO;\n  CALL A;\n L: ?\n END;\n CALL B;\nEND P;\n"
    assert _calls(source) == [("A", 3, ["DO"]), ("B", 6, [])]


def test_label_after_then_with_a_stray() -> None:
    source = "P: PROC;\n IF X THEN L: ?\n CALL A;\n CALL B;\nEND P;\n"
    assert _calls(source) == [("A", 3, ["IF"]), ("B", 4, [])]


def test_the_label_reaches_the_group_after_the_stray() -> None:
    # END L closes the inner DO too, so B is outside both.
    source = (
        "P: PROC;\n L: ?\n DO;\n  CALL A;\n  DO;\n   CALL C;\n END L;\n"
        " CALL B;\nEND P;\n"
    )
    assert _calls(source) == [
        ("A", 4, ["DO"]),
        ("C", 6, ["DO", "DO"]),
        ("B", 8, []),
    ]


@pytest.mark.parametrize(
    "source",
    [
        "P: PROC;\n DCL T(-5:-1) FIXED BIN;\n CALL A;\nEND P;\n",
        "P: PROC;\n X = Y(L:-\nN);\n CALL A;\nEND P;\n",
        "P: PROC;\n X = Y(L:\n-N);\n CALL A;\nEND P;\n",
        "P: PROC;\n X = Y(1, L:-\nCALL);\n CALL A;\nEND P;\n",
        "P: PROC;\n DCL T(\nL:-\nM) FIXED BIN;\n CALL A;\nEND P;\n",
    ],
    ids=[
        "bounds",
        "name bound at a line end",
        "operator on the next line",
        "after a comma",
        "declared over lines",
    ],
)
def test_a_colon_between_bounds_is_no_label(source: str) -> None:
    result = parse_pl1(source)
    assert result.warnings == []
    assert [c[0] for c in _calls(source)] == ["A"]


def test_a_long_chain_of_labels_and_strays() -> None:
    # Each label's name must itself be where a statement may begin, back
    # through every "Ln: ?" before it: a loop with remembered answers, not
    # recursion (which ran out at ~500 pairs) or a scan per label.
    pairs = 2000
    body = "".join(f" L{n}:\n ?\n" for n in range(pairs))
    source = f"P: PROC;\n{body} CALL A;\n CALL B;\nEND P;\n"
    started = time.perf_counter()
    result = parse_pl1(source)
    elapsed = time.perf_counter() - started
    assert result.errors == []
    assert [c[0] for c in _calls(source)] == ["A", "B"]
    assert len(result.notes) == pairs
    assert elapsed < 2.0
