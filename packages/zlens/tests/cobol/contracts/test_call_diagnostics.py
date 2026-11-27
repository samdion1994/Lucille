"""Contract tests for CALL statement diagnostics.

Each malformed CALL must produce exactly the diagnostic pinned here (line,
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
    "call_with_using_valid": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  WS-PARAM PIC X(10).
    PROCEDURE DIVISION.
        CALL 'SUBPROG' USING WS-PARAM.
""",
    "call_without_using_valid": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        CALL 'SUBPROG'.
""",
    "call_identifier_program_name": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  WS-PROG-NAME PIC X(30).
    PROCEDURE DIVISION.
        CALL WS-PROG-NAME.
""",
    "call_with_returning_valid": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  WS-RESULT PIC 999.
    PROCEDURE DIVISION.
        CALL 'SUBPROG' RETURNING WS-RESULT.
""",
}

INVALID = {
    "call_without_a_program_name": (
        """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        CALL.
""",
        [(4, 13, "Expected program name (literal or identifier), found PERIOD")],
    ),
}


@pytest.mark.parametrize("body", VALID.values(), ids=VALID.keys())
def test_valid_call_has_no_diagnostic(body: str) -> None:
    assert _diagnostics(body) == []


@pytest.mark.parametrize(("body", "expected"), INVALID.values(), ids=INVALID.keys())
def test_malformed_call_reports_the_pinned_diagnostic(
    body: str, expected: list[tuple[int, int, str]]
) -> None:
    assert _diagnostics(body) == expected
