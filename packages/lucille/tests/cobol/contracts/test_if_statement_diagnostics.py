"""Contract tests for IF statement diagnostics.

Each malformed IF must produce exactly the diagnostic pinned here (line,
column and message), and each valid form must parse with no diagnostic.
"""

import pytest

from tests.cobol._builders import FAIL_FAST, parse


def _fixed_source(body: str) -> str:
    """Indent ``body`` into fixed-format COBOL (area A starts in column 8)."""
    lines = [line.rstrip() for line in body.strip().splitlines()]
    return "\n".join(f"       {line}" for line in lines) + "\n"


def _diagnostics(body: str) -> list[tuple[int | None, int | None, str]]:
    result = parse(_fixed_source(body), recovery=FAIL_FAST)
    return [(e.line_number, e.column, e.message) for e in result.errors]


VALID = {
    "if_with_valid_condition": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        IF A = B
            DISPLAY 'YES'
        END-IF.
""",
    "if_with_complex_condition": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  A PIC 9(5).
    01  B PIC 9(5).
    PROCEDURE DIVISION.
        IF A = B AND B > 10
            DISPLAY 'YES'
        END-IF.
""",
    "if_else_valid": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        IF 1 = 1
            DISPLAY 'YES'
        ELSE
            DISPLAY 'NO'
        END-IF.
""",
    "if_closed_by_a_period": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        IF 1 = 1
            DISPLAY 'YES'.
""",
    "nested_if_valid": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        IF 1 = 1
            IF 2 = 2
                DISPLAY 'YES'
            END-IF
        END-IF.
""",
    "inner_end_if_closes_the_inner_if": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        IF 1 = 1
            IF 2 = 2
                DISPLAY 'YES'
        END-IF.
""",
}

INVALID = {
    "if_without_a_condition": (
        """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        IF.
""",
        [(4, 9, "IF statement requires a condition before the THEN branch")],
    ),
}


@pytest.mark.parametrize("body", VALID.values(), ids=VALID.keys())
def test_valid_if_statement_has_no_diagnostic(body: str) -> None:
    assert _diagnostics(body) == []


@pytest.mark.parametrize(("body", "expected"), INVALID.values(), ids=INVALID.keys())
def test_malformed_if_statement_reports_the_pinned_diagnostic(
    body: str, expected: list[tuple[int, int, str]]
) -> None:
    assert _diagnostics(body) == expected
