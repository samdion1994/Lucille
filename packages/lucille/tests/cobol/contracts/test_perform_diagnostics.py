"""Contract tests for PERFORM statement diagnostics.

Each malformed PERFORM must produce exactly the diagnostic pinned here (line,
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
    "thru_an_undeclared_paragraph_is_lint_not_a_parse_error": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        PERFORM PARA-1 THRU PARA-MISSING.
    PARA-1.
        DISPLAY 'PARA-1'.
""",
    "test_before_is_valid": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        PERFORM PARA-1 WITH TEST BEFORE UNTIL 1 = 2.
    PARA-1.
        DISPLAY 'PARA-1'.
""",
    "test_after_is_valid": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        PERFORM PARA-1 WITH TEST AFTER UNTIL 1 = 2.
    PARA-1.
        DISPLAY 'PARA-1'.
""",
    "varying_with_test_before": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  WS-IDX PIC 99 VALUE 1.
    PROCEDURE DIVISION.
        PERFORM PARA-1
            WITH TEST BEFORE
            VARYING WS-IDX FROM 1 BY 1 UNTIL WS-IDX > 5.
    PARA-1.
        DISPLAY WS-IDX.
""",
    "varying_with_test_after": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  WS-IDX PIC 99 VALUE 1.
    PROCEDURE DIVISION.
        PERFORM PARA-1
            WITH TEST AFTER
            VARYING WS-IDX FROM 1 BY 1 UNTIL WS-IDX > 5.
    PARA-1.
        DISPLAY WS-IDX.
""",
    "thru_to_declared_paragraphs": """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        PERFORM PARA-1 THRU PARA-2.
    PARA-1.
        DISPLAY 'PARA-1'.
    PARA-2.
        DISPLAY 'PARA-2'.
""",
}

INVALID = {
    "perform_without_a_target": (
        """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        PERFORM.
""",
        [(4, 9, "PERFORM statement requires a target paragraph or inline clause")],
    ),
    "thru_without_end_reports_error": (
        """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        PERFORM PARA-1 THRU.
    PARA-1.
        DISPLAY 'PARA-1'.
""",
        [(4, 9, "PERFORM THRU requires an ending paragraph name")],
    ),
    "inline_perform_without_end_reports_error": (
        """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        PERFORM UNTIL 1 = 2
            DISPLAY 'LOOP'
            STOP RUN.
""",
        [(4, 9, "inline PERFORM requires END-PERFORM; a period does not close it")],
    ),
    # GnuCOBOL's "PERFORM inline (2)" test: cobc takes it only with
    # -frelax-syntax-checks, and rejects it by default and as IBM.
    "inline_perform_with_no_statements_closed_by_a_period_reports_error": (
        """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  INDVAL PIC 9(4).
    PROCEDURE DIVISION.
        PERFORM VARYING INDVAL FROM 1
         BY 1 UNTIL INDVAL > 2.
        IF INDVAL NOT = 3
           DISPLAY INDVAL
        END-IF
        .
""",
        [(7, 9, "inline PERFORM requires END-PERFORM; a period does not close it")],
    ),
    "times_and_until_reports_error": (
        """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        PERFORM PARA-1 5 TIMES UNTIL 1 = 2.
    PARA-1.
        DISPLAY 'PARA-1'.
""",
        [(4, 9, "PERFORM cannot combine TIMES with UNTIL")],
    ),
    "times_and_varying_reports_error": (
        """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    DATA DIVISION.
    WORKING-STORAGE SECTION.
    01  WS-IDX PIC 99 VALUE 1.
    PROCEDURE DIVISION.
        PERFORM PARA-1
            5 TIMES
            VARYING WS-IDX FROM 1 BY 1 UNTIL WS-IDX > 5.
    PARA-1.
        DISPLAY 'PARA-1'.
""",
        [(7, 9, "PERFORM cannot combine TIMES with VARYING")],
    ),
}


@pytest.mark.parametrize("body", VALID.values(), ids=VALID.keys())
def test_valid_perform_has_no_diagnostic(body: str) -> None:
    assert _diagnostics(body) == []


@pytest.mark.parametrize(("body", "expected"), INVALID.values(), ids=INVALID.keys())
def test_malformed_perform_reports_the_pinned_diagnostic(
    body: str, expected: list[tuple[int, int, str]]
) -> None:
    assert _diagnostics(body) == expected


def test_thru_an_undeclared_paragraph_is_reported_by_lint() -> None:
    """The parser accepts THRU to a missing paragraph; lint's undefined-name
    rule is what reports it."""
    from lucille.cobol import LintAnalyzer

    body = VALID["thru_an_undeclared_paragraph_is_lint_not_a_parse_error"]
    ast = parse(_fixed_source(body), recovery=FAIL_FAST).ast
    findings = [
        (f.rule, f.message)
        for f in LintAnalyzer().analyze(ast).findings
        if f.rule == "undefined-name"
    ]
    assert findings == [
        (
            "undefined-name",
            "PARA-MISSING is not declared as a paragraph or section anywhere in"
            " the program; the compiler rejects the statement",
        )
    ]


REVIEW_CASES = {
    "times_comma_until": (
        """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        PERFORM PARA-1 3 TIMES, UNTIL 1 = 2.
    PARA-1.
        DISPLAY 'PARA-1'.
""",
        [(4, 9, "PERFORM cannot combine TIMES with UNTIL")],
    ),
    "times_with_test": (
        """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        PERFORM PARA-1 3 TIMES WITH TEST AFTER.
    PARA-1.
        DISPLAY 'PARA-1'.
""",
        [(4, 9, "PERFORM cannot combine TIMES with WITH TEST")],
    ),
    "inline_perform_at_end_of_source": (
        """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
        PERFORM UNTIL 1 = 2
            DISPLAY 'LOOP'
""",
        [(4, 9, "inline PERFORM requires END-PERFORM before the end of the source")],
    ),
}


@pytest.mark.parametrize(
    ("body", "expected"), REVIEW_CASES.values(), ids=REVIEW_CASES.keys()
)
def test_review_cases_report_the_pinned_diagnostic(
    body: str, expected: list[tuple[int, int, str]]
) -> None:
    assert _diagnostics(body) == expected


def test_a_period_in_an_inline_body_ends_the_perform_not_the_paragraphs() -> None:
    """An inline PERFORM (nested or not) wrongly ended by a period stops at
    that period: the sentences and paragraphs after it stay where they are
    (#99 review)."""
    body = """
    IDENTIFICATION DIVISION.
    PROGRAM-ID. TEST.
    PROCEDURE DIVISION.
    P0.
        PERFORM UNTIL 1 = 2
            PERFORM UNTIL 2 = 3
                DISPLAY 'X'.
        DISPLAY 'Y'.
    P1.
        DISPLAY 'Z'.
"""
    result = parse(_fixed_source(body), recovery=FAIL_FAST)
    message = "inline PERFORM requires END-PERFORM; a period does not close it"
    assert [e.message for e in result.errors] == [message, message]
    division = result.ast.procedure_division
    assert [p.paragraph_name for p in division.paragraphs] == ["P0", "P1"]
    outer, display = division.paragraphs[0].statements
    assert type(display).__name__ == "DisplayStatement"
    assert outer.get_metadata("missing_end_perform") is True
