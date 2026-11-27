"""Contract tests for MOVE statement diagnostics.

Each malformed MOVE must produce exactly the diagnostic pinned here (line,
column and message), and each valid form must parse with no diagnostic."""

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
    "move_simple_valid": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  A PIC 9.
    01  B PIC 9.
    PROCEDURE DIVISION.
        MOVE A TO B.
""",
    "move_with_literal": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  A PIC 9.
    PROCEDURE DIVISION.
        MOVE 5 TO A.
""",
    "move_multiple_targets": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  A PIC 9.
    01  B PIC 9.
    01  C PIC 9.
    PROCEDURE DIVISION.
        MOVE A TO B C.
""",
    "move_corresponding_valid": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  REC1.
        05  FIELD1 PIC 9.
    01  REC2.
        05  FIELD1 PIC 9.
    PROCEDURE DIVISION.
        MOVE CORRESPONDING REC1 TO REC2.
""",
}

INVALID = {
    "move_without_operands": (
        """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  A PIC 9.
    PROCEDURE DIVISION.
        MOVE.
""",
        [(7, 9, "MOVE statement requires TO before its target(s)")],
    ),
    "move_with_no_operands_in_a_bare_program": (
        """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        MOVE.
""",
        [(4, 9, "MOVE statement requires TO before its target(s)")],
    ),
    "move_without_to_or_target": (
        """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  A PIC 9.
    PROCEDURE DIVISION.
        MOVE A.
""",
        [(7, 9, "MOVE statement requires TO before its target(s)")],
    ),
    "missing_source_reports_error": (
        """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  A PIC 9.
    PROCEDURE DIVISION.
        MOVE TO A.
""",
        [(7, 9, "MOVE statement requires a source before TO")],
    ),
    "move_corresponding_missing_source": (
        """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  REC1.
        05  FIELD1 PIC 9.
    PROCEDURE DIVISION.
        MOVE CORRESPONDING TO REC1.
""",
        [(8, 9, "MOVE statement requires a source before TO")],
    ),
}


@pytest.mark.parametrize("body", VALID.values(), ids=VALID.keys())
def test_valid_move_has_no_diagnostic(body: str) -> None:
    assert _diagnostics(body) == []


@pytest.mark.parametrize(("body", "expected"), INVALID.values(), ids=INVALID.keys())
def test_malformed_move_reports_the_pinned_diagnostic(
    body: str, expected: list[tuple[int, int, str]]
) -> None:
    assert _diagnostics(body) == expected
