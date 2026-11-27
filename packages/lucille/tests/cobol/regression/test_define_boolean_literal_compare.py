"""Regression (#398): a boolean literal compares equal to itself.

``>>DEFINE X AS B'1'`` stored the text ``B'1'`` while the same literal on an
``>>IF`` / ``>>WHEN`` line resolves to ``TRUE``, so ``>>IF X = B'1'`` and
``>>WHEN B'0'`` were always false and the other branch was compiled. IBM
documents ``>>DEFINE name AS B'1'`` with ``>>IF name = B'1'`` as the usual
feature switch.
"""

from __future__ import annotations

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.preprocess import preprocess_conditional_compilation

_IF_BODY = (
    "       DISPLAY 'Y'.",
    ">>ELSE",
    "       DISPLAY 'N'.",
    ">>END-IF",
)


def _branch(*directives: str, symbols: dict[str, str] | None = None) -> str:
    warnings: list[str] = []
    out = preprocess_conditional_compilation(
        "\n".join([*directives, *_IF_BODY]), symbols, warnings=warnings
    )
    assert warnings == []
    return out.strip()


@pytest.mark.parametrize(
    ("define", "condition"),
    [
        ("B'1'", "X = B'1'"),
        ("B'0'", "X = B'0'"),
        ("B'1'", "X = TRUE"),
        ("B'0'", "X = FALSE"),
        ("TRUE", "X = B'1'"),
        ("B'0'", "X <> B'1'"),
        ('B"1"', "X = B'1'"),
        ("b'1'", "X = B'1'"),
        ("B'1'", "B'1' = X"),
    ],
)
def test_if_compares_a_defined_boolean_literal(define: str, condition: str) -> None:
    assert _branch(f">>DEFINE X AS {define}", f">>IF {condition}") == "DISPLAY 'Y'."


@pytest.mark.parametrize(
    ("define", "condition"),
    [("B'1'", "X = B'0'"), ("B'0'", "X = TRUE"), ("B'1'", "X <> TRUE")],
)
def test_if_still_tells_the_two_values_apart(define: str, condition: str) -> None:
    assert _branch(f">>DEFINE X AS {define}", f">>IF {condition}") == "DISPLAY 'N'."


@pytest.mark.parametrize(
    ("define", "expected"), [("B'1'", "DISPLAY 'Y'."), ("B'0'", "DISPLAY 'N'.")]
)
def test_truthiness_is_unchanged(define: str, expected: str) -> None:
    assert _branch(f">>DEFINE X AS {define}", ">>IF X") == expected


@pytest.mark.parametrize("value", ["B'1'", "b'1'", 'B"1"'])
def test_a_caller_symbol_given_as_a_boolean_literal(value: str) -> None:
    assert _branch(">>IF X = B'1'", symbols={"X": value}) == "DISPLAY 'Y'."
    assert _branch(">>IF X = TRUE", symbols={"X": value}) == "DISPLAY 'Y'."


@pytest.mark.parametrize(
    ("define", "when"),
    [("B'0'", "B'0'"), ("B'1'", "B'1'"), ("B'1'", "TRUE"), ("B'0'", "FALSE")],
)
def test_evaluate_selects_the_boolean_literal(define: str, when: str) -> None:
    warnings: list[str] = []
    out = preprocess_conditional_compilation(
        "\n".join(
            [
                f">>DEFINE X AS {define}",
                ">>EVALUATE X",
                f">>WHEN {when}",
                "       DISPLAY 'Y'.",
                ">>WHEN OTHER",
                "       DISPLAY 'N'.",
                ">>END-EVALUATE",
            ]
        ),
        warnings=warnings,
    )
    assert out.strip() == "DISPLAY 'Y'."
    assert warnings == []


def test_parse_keeps_the_branch_the_compiler_compiles() -> None:
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. P398.\n"
        "       PROCEDURE DIVISION.\n"
        "       >>DEFINE PROD AS B'1'\n"
        "       >>IF PROD = B'1'\n"
        "           DISPLAY 'PRODUCTION'\n"
        "       >>ELSE\n"
        "           DISPLAY 'TEST'\n"
        "       >>END-IF\n"
        "           GOBACK.\n"
    )
    result = parse_cobol(source)
    if isinstance(result, tuple):
        result = result[0]
    assert result.ast is not None
    text = result.ast.to_json()
    assert "PRODUCTION" in text
    assert "'TEST'" not in text
