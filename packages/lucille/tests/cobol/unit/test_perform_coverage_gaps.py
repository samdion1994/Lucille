"""Tests targeting uncovered lines in perform_parser.py.

Covers:
- PERFORM VARYING FROM/BY/UNTIL (lines 290-367)
- PERFORM WITH TEST BEFORE/AFTER (lines 96-112)
- PERFORM paragraph UNTIL condition (lines 262-267)
- PERFORM paragraph WITH TEST UNTIL (lines 243-257)
- PERFORM n TIMES inline (lines 119-149)
- PERFORM paragraph n TIMES (lines 193-238)
- END-PERFORM handling (lines 274-282)
"""

import pytest

from lucille.cobol.frontend.token_stream import TokenStream
from lucille.cobol.lexer import Token, TokenType
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.statements import PerformStatement
from lucille.cobol.parsers.statements.perform_parser import PerformStatementParser
from tests.cobol._builders import FAIL_FAST, parse


def parse_procedure(code):
    """Parse COBOL and return procedure division statements."""
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. TEST-PERFORM.\n"
        "       PROCEDURE DIVISION.\n"
        f"{code}\n"
    )
    result = parse(src, recovery=FAIL_FAST)
    proc = result.ast.procedure_division
    if proc.paragraphs:
        return proc.paragraphs[0].statements, result
    if proc.sections and proc.sections[0].paragraphs:
        return proc.sections[0].paragraphs[0].statements, result
    return [], result


def _find_perform(stmts):
    for s in stmts:
        if isinstance(s, PerformStatement):
            return s
    pytest.fail(f"No PerformStatement found in {stmts}")


def _summary(stmt):
    """The fields a PERFORM form sets, for one-line comparisons."""
    d = stmt.to_dict()
    varying = d["varying_clause"]
    return {
        "type": d["perform_type"],
        "target": d["target_paragraph"],
        "times": d["times_count"],
        "test": d["test_timing"],
        "varying": varying
        and (varying["variable"], varying["from_value"], varying["by_value"]),
        "until": d["until_condition"] and d["until_condition"]["operands"],
        "inline": [i["statement_type"] for i in d["inline_statements"]],
    }


class TestPerformVarying:
    """PERFORM VARYING ... FROM ... BY ... UNTIL (lines 286-367)."""

    def test_perform_varying_basic(self):
        stmts, _ = parse_procedure(
            "           PERFORM VARYING WS-IDX FROM 1 BY 1\n"
            "               UNTIL WS-IDX > 10\n"
            "               DISPLAY WS-IDX\n"
            "           END-PERFORM."
        )
        stmt = _find_perform(stmts)
        assert _summary(stmt) == {
            "type": "VARYING",
            "target": None,
            "times": None,
            "test": "BEFORE",
            "varying": ("WS-IDX", "1", "1"),
            "until": ["WS-IDX > 10"],
            "inline": ["DISPLAY"],
        }

    @pytest.mark.parametrize("timing", ["BEFORE", "AFTER"])
    def test_perform_varying_with_test(self, timing):
        stmts, _ = parse_procedure(
            f"           PERFORM VARYING WS-I FROM 1 BY 1\n"
            f"               WITH TEST {timing}\n"
            f"               UNTIL WS-I > 5\n"
            f"               DISPLAY WS-I\n"
            f"           END-PERFORM."
        )
        stmt = _find_perform(stmts)
        assert _summary(stmt) == {
            "type": "VARYING",
            "target": None,
            "times": None,
            "test": timing,
            "varying": ("WS-I", "1", "1"),
            "until": ["WS-I > 5"],
            "inline": ["DISPLAY"],
        }


class TestPerformWithTestTiming:
    """PERFORM WITH TEST BEFORE/AFTER UNTIL (lines 96-112)."""

    @pytest.mark.parametrize("timing", ["BEFORE", "AFTER"])
    def test_perform_with_test_until(self, timing):
        stmts, _ = parse_procedure(
            f"           PERFORM WITH TEST {timing}\n"
            f"               UNTIL WS-FLAG = 'Y'\n"
            f'               DISPLAY "LOOP"\n'
            f"           END-PERFORM."
        )
        stmt = _find_perform(stmts)
        assert _summary(stmt) == {
            "type": "UNTIL",
            "target": None,
            "times": None,
            "test": timing,
            "varying": None,
            "until": ["WS-FLAG = 'Y'"],
            "inline": ["DISPLAY"],
        }


class TestPerformParagraphUntil:
    """PERFORM paragraph UNTIL condition (lines 262-267)."""

    def test_perform_paragraph_until(self):
        stmts, _ = parse_procedure(
            "           PERFORM PROCESS-RECORDS UNTIL EOF-FLAG = 'Y'."
        )
        stmt = _find_perform(stmts)
        assert _summary(stmt) == {
            "type": "UNTIL",
            "target": "PROCESS-RECORDS",
            "times": None,
            "test": "BEFORE",
            "varying": None,
            "until": ["EOF-FLAG = 'Y'"],
            "inline": [],
        }

    def test_perform_paragraph_until_end_perform(self):
        stmts, _ = parse_procedure(
            "           PERFORM PROCESS-RECORDS\n"
            "               UNTIL WS-EOF = 'Y'\n"
            "           END-PERFORM."
        )
        stmt = _find_perform(stmts)
        assert _summary(stmt) == {
            "type": "UNTIL",
            "target": "PROCESS-RECORDS",
            "times": None,
            "test": "BEFORE",
            "varying": None,
            "until": ["WS-EOF = 'Y'"],
            "inline": [],
        }


class TestPerformParagraphWithTestUntil:
    """PERFORM paragraph WITH TEST ... UNTIL ... (lines 243-267)."""

    @pytest.mark.parametrize("timing", ["BEFORE", "AFTER"])
    def test_perform_paragraph_with_test_until(self, timing):
        stmts, _ = parse_procedure(
            f"           PERFORM PROCESS-PARA\n"
            f"               WITH TEST {timing}\n"
            f"               UNTIL DONE-FLAG = 'Y'."
        )
        stmt = _find_perform(stmts)
        assert _summary(stmt) == {
            "type": "UNTIL",
            "target": "PROCESS-PARA",
            "times": None,
            "test": timing,
            "varying": None,
            "until": ["DONE-FLAG = 'Y'"],
            "inline": [],
        }


class TestPerformNTimes:
    """PERFORM n TIMES inline (lines 119-149)."""

    def test_perform_n_times_inline(self):
        stmts, _ = parse_procedure(
            "           PERFORM 5 TIMES\n"
            '               DISPLAY "HELLO"\n'
            "           END-PERFORM."
        )
        stmt = _find_perform(stmts)
        assert _summary(stmt) == {
            "type": "TIMES",
            "target": None,
            "times": 5,
            "test": "BEFORE",
            "varying": None,
            "until": None,
            "inline": ["DISPLAY"],
        }

    def test_perform_1_time(self):
        stmts, _ = parse_procedure(
            "           PERFORM 1 TIME\n"
            '               DISPLAY "ONCE"\n'
            "           END-PERFORM."
        )
        stmt = _find_perform(stmts)
        assert _summary(stmt) == {
            "type": "TIMES",
            "target": None,
            "times": 1,
            "test": "BEFORE",
            "varying": None,
            "until": None,
            "inline": ["DISPLAY"],
        }


class TestPerformParagraphNTimes:
    """PERFORM paragraph n TIMES (lines 193-238)."""

    def test_perform_paragraph_n_times_numeric(self):
        stmts, _ = parse_procedure("           PERFORM PROCESS-PARA 5 TIMES.")
        stmt = _find_perform(stmts)
        assert _summary(stmt) == {
            "type": "TIMES",
            "target": "PROCESS-PARA",
            "times": 5,
            "test": "BEFORE",
            "varying": None,
            "until": None,
            "inline": [],
        }

    def test_perform_paragraph_variable_times(self):
        stmts, _ = parse_procedure("           PERFORM PROCESS-PARA WS-COUNT TIMES.")
        stmt = _find_perform(stmts)
        assert _summary(stmt) == {
            "type": "TIMES",
            "target": "PROCESS-PARA",
            "times": "WS-COUNT",
            "test": "BEFORE",
            "varying": None,
            "until": None,
            "inline": [],
        }


class TestPerformEndPerform:
    """END-PERFORM handling (lines 274-282)."""

    def test_perform_until_end_perform(self):
        stmts, _ = parse_procedure(
            "           PERFORM UNTIL WS-EOF = 'Y'\n"
            '               DISPLAY "PROCESSING"\n'
            "           END-PERFORM."
        )
        stmt = _find_perform(stmts)
        assert _summary(stmt) == {
            "type": "UNTIL",
            "target": None,
            "times": None,
            "test": "BEFORE",
            "varying": None,
            "until": ["WS-EOF = 'Y'"],
            "inline": ["DISPLAY"],
        }

    def test_perform_paragraph_end_perform(self):
        stmts, _ = parse_procedure(
            "           PERFORM PROCESS-PARA\n           END-PERFORM."
        )
        stmt = _find_perform(stmts)
        assert _summary(stmt) == {
            "type": "SIMPLE",
            "target": "PROCESS-PARA",
            "times": None,
            "test": "BEFORE",
            "varying": None,
            "until": None,
            "inline": [],
        }


class TestPerformMatchesFalse:
    """matches() returns False on empty stream or wrong token."""

    def test_matches_empty_stream(self):
        assert PerformStatementParser().matches(TokenStream([])) is False

    def test_matches_wrong_token(self):
        tok = Token(TokenType.IDENTIFIER, "FOO", SourceLocation(1, 1))
        assert PerformStatementParser().matches(TokenStream([tok])) is False
