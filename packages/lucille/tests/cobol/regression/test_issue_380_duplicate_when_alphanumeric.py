"""Issue #380: an unquoted numeric WHEN literal is compared as a number only
when the EVALUATE subject is numeric. Against an alphanumeric subject
``WHEN 1`` and ``WHEN 01`` are different values ("1 " and "01"), so the
``duplicate-branch`` rule must not call them duplicates."""

from __future__ import annotations

import pytest

from lucille.cobol import parse_cobol
from lucille.cobol.analysis.code_patterns import CodePatternAnalyzer

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X(2).
       01 WS-N PIC 9(2).
       01 WS-G.
          05 WS-G1 PIC X(2).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EVALUATE {subject}
             WHEN {first} DISPLAY 'ONE'
             WHEN {second} DISPLAY 'TWO'
           END-EVALUATE
           STOP RUN.
"""


def _kinds(subject: str, first: str, second: str) -> list[str]:
    source = PROGRAM.format(subject=subject, first=first, second=second)
    report = CodePatternAnalyzer(rules=["duplicate-branch"]).analyze(
        parse_cobol(source).ast
    )
    return [f.kind for f in report.findings]


@pytest.mark.parametrize(
    ("subject", "first", "second"),
    [
        pytest.param("WS-A", "1", "01", id="alphanumeric"),
        pytest.param("WS-A(1:2)", "1", "01", id="reference-modified"),
        pytest.param("WS-UNKNOWN", "1", "01", id="unresolved"),
    ],
)
def test_not_a_duplicate(subject: str, first: str, second: str) -> None:
    assert _kinds(subject, first, second) == []


@pytest.mark.parametrize(
    ("subject", "first", "second"),
    [
        pytest.param("WS-N", "1", "01", id="numeric"),
        pytest.param("WS-A", "1", "1", id="alphanumeric-same-digits"),
        pytest.param("WS-A", "1", "'1'", id="alphanumeric-quoted-same"),
        pytest.param("WS-A", "'AB'", "'AB'", id="alphanumeric-quoted"),
    ],
)
def test_still_a_duplicate(subject: str, first: str, second: str) -> None:
    assert _kinds(subject, first, second) == ["DUPLICATE_WHEN"]
