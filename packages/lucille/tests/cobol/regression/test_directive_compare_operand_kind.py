"""Regression (#440): >>IF / >>WHEN compare by operand kind.

A quoted literal is alphanumeric, an unquoted integer or decimal is
numeric. Two numeric operands compare exactly (``Decimal``); anything else
compares as text, the shorter padded with spaces. Every quoted value used to
be compared as a number when it looked like one, and through ``float``: so
``'1' = '01'`` and ``'10' > '9'`` were TRUE, and two 20-digit integers that
differ in the last digit were equal.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.cobol.preprocess import (
    expand_copybooks,
    preprocess_conditional_compilation,
)


def _kept(source: str, defined=None) -> tuple[list[str], list[str]]:
    warnings: list[str] = []
    out = preprocess_conditional_compilation(source, defined, warnings=warnings)
    return [line.strip() for line in out.splitlines() if line.strip()], warnings


def _guarded(define: str, condition: str) -> str:
    return f">>DEFINE X AS {define}\n>>IF {condition}\nYES\n>>ELSE\nNO\n>>END-IF\n"


@pytest.mark.parametrize(
    ("define", "condition", "expected"),
    [
        ("'1'", "X = '01'", "NO"),
        ("'1'", "X = '1'", "YES"),
        ("'1'", "X < '01'", "NO"),
        ("'A'", "X = 'A  '", "YES"),
        ("'A'", "X < 'AB'", "YES"),
        ("'9'", "'10' > X", "NO"),
        ("'9'", "'10' < X", "YES"),
        ("12345678901234567890", "X = 12345678901234567891", "NO"),
        ("12345678901234567890", "X < 12345678901234567891", "YES"),
        ("12345678901234567890", "X = 12345678901234567890", "YES"),
        ("1", "X = 01", "YES"),
        ("2.50", "X = 2.5", "YES"),
        ("2.50", "X = '2.5'", "NO"),
    ],
)
def test_comparison_follows_operand_kind(define, condition, expected):
    kept, warnings = _kept(_guarded(define, condition))
    assert kept == [expected]
    assert warnings == []


def test_issue_repro():
    kept, warnings = _kept(
        ">>DEFINE CODE AS '1'\n"
        ">>IF CODE = '01'\nEQUAL-BRANCH\n>>ELSE\nELSE-BRANCH\n>>END-IF\n"
        ">>IF '10' > '9'\nGT-BRANCH\n>>END-IF\n"
        ">>DEFINE BIG AS 12345678901234567890\n"
        ">>IF BIG = 12345678901234567891\nBIG-EQUAL\n>>END-IF\n"
    )
    assert kept == ["ELSE-BRANCH"]
    assert warnings == []


def test_when_literal_compares_as_text():
    kept, warnings = _kept(
        ">>DEFINE CODE AS '1'\n>>EVALUATE CODE\n>>WHEN '01'\nWHEN-01\n"
        ">>WHEN '1'\nWHEN-1\n>>END-EVALUATE\n"
    )
    assert kept == ["WHEN-1"]
    assert warnings == []


def test_when_number_compares_numerically():
    kept, _ = _kept(
        ">>DEFINE CODE AS 1\n>>EVALUATE CODE\n>>WHEN 01\nWHEN-01\n>>END-EVALUATE\n"
    )
    assert kept == ["WHEN-01"]


@pytest.mark.parametrize(
    ("subject", "low", "high", "expected"),
    [
        # As text '5' sorts between '10' and '90'; as a number 5 is below 10.
        ("'5'", "'10'", "'90'", "IN-RANGE"),
        ("5", "10", "90", "OTHER"),
        ("12345678901234567891", "1", "12345678901234567890", "OTHER"),
    ],
)
def test_when_thru_range_follows_operand_kind(subject, low, high, expected):
    kept, warnings = _kept(
        f">>EVALUATE {subject}\n>>WHEN {low} THRU {high}\nIN-RANGE\n"
        ">>WHEN OTHER\nOTHER\n>>END-EVALUATE\n"
    )
    assert kept == [expected]
    assert warnings == []


@pytest.mark.parametrize(
    ("value", "condition", "expected"),
    [
        ("'1'", "CODE = '01'", "NO"),
        ("1", "CODE = 01", "YES"),
        (1, "CODE = 01", "YES"),
    ],
)
def test_caller_symbols_keep_their_kind(value, condition, expected):
    kept, _ = _kept(f">>IF {condition}\nYES\n>>ELSE\nNO\n>>END-IF\n", {"CODE": value})
    assert kept == [expected]


def test_copybook_sees_the_quoted_value_unchanged(tmp_path: Path):
    # The symbols defined above a COPY reach the member through define_log
    # and the caller-symbol path, which upper-cased an unquoted 'abc'.
    (tmp_path / "MEM.cpy").write_text(
        "       >>IF X = 'abc'\n           DISPLAY 'LOWER'.\n       >>END-IF\n"
        "       >>IF Y = '01'\n           DISPLAY 'Y-01'.\n       >>END-IF\n"
    )
    source = (
        "       >>DEFINE X AS 'abc'\n       >>DEFINE Y AS '1'\n           COPY MEM.\n"
    )
    result = expand_copybooks(source, [str(tmp_path)], process_conditionals=True)
    kept = [line.strip() for line in result.expanded_source.splitlines()]
    assert "DISPLAY 'LOWER'." in kept
    assert "DISPLAY 'Y-01'." not in kept
    assert result.statistics.warnings == []


def test_alphanumeric_variable_is_not_an_arithmetic_operand():
    kept, warnings = _kept(">>DEFINE X AS '5'\n>>IF X + 1 = 6\nSIX\n>>END-IF\n")
    assert kept == []
    assert any("not an exact integer expression" in w for w in warnings)
