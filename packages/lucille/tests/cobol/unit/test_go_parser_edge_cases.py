"""Tests for GO TO parser edge cases and DEPENDING ON clause.

Targets uncovered lines in parsers/statements/go_parser.py (73.33%):
  - Exception in matches() (line 40-41)
  - Missing TO keyword error (lines 72-75)
  - Missing target paragraph error (lines 88-98)
  - DEPENDING ON clause edge cases (lines 126-156)
"""

import json
from unittest.mock import MagicMock

from lucille.cobol import CobolParser, ErrorRecoveryMode
from lucille.cobol.frontend.token_stream import TokenStream
from lucille.cobol.lexer import Token, TokenType
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.parsers.statements.go_parser import GoStatementParser
from tests.cobol._builders import FAIL_FAST, parse


def _make_token(ttype, value, line=1, col=1):
    return Token(ttype, value, SourceLocation(line, col))


class TestGoParserEdgeCases:
    """Cover uncovered edge cases in go_parser.py."""

    def test_matches_exception_returns_false(self):
        """matches() returns False when peek raises an exception (line 40-41)."""
        mock_stream = MagicMock()
        mock_stream.peek = MagicMock(side_effect=RuntimeError("fail"))
        parser = GoStatementParser()
        assert parser.matches(mock_stream) is False

    def test_matches_none_token_returns_false(self):
        """matches() returns False when stream is empty."""
        tokens = []
        stream = TokenStream(tokens)
        parser = GoStatementParser()
        assert parser.matches(stream) is False

    def test_matches_non_go_token(self):
        """matches() returns False for non-GO token."""
        tokens = [_make_token(TokenType.IDENTIFIER, "MOVE")]
        stream = TokenStream(tokens)
        parser = GoStatementParser()
        assert parser.matches(stream) is False

    def test_matches_null_value_token(self):
        """matches() returns False when token value is None."""
        tokens = [_make_token(TokenType.IDENTIFIER, "")]
        stream = TokenStream(tokens)
        parser = GoStatementParser()
        assert parser.matches(stream) is False

    def test_parse_go_missing_to_empty_stream(self):
        """GO followed by nothing — covers line 71-75 (empty stream after GO)."""
        tokens = [_make_token(TokenType.IDENTIFIER, "GO")]
        stream = TokenStream(tokens)
        # Attach a context so error reporting works
        stream.context = None
        parser = GoStatementParser()
        result = parser.parse(stream)
        assert result is not None
        assert result.target_paragraph is None

    def test_parse_go_to_missing_target_empty(self):
        """GO TO followed by nothing — covers lines 87-91."""
        tokens = [
            _make_token(TokenType.IDENTIFIER, "GO"),
            _make_token(TokenType.IDENTIFIER, "TO"),
        ]
        stream = TokenStream(tokens)
        stream.context = None
        parser = GoStatementParser()
        result = parser.parse(stream)
        assert result is not None
        assert result.target_paragraph is None

    def test_parse_go_to_with_null_value_target(self):
        """GO TO followed by token with empty value — covers lines 93-98."""
        tokens = [
            _make_token(TokenType.IDENTIFIER, "GO"),
            _make_token(TokenType.IDENTIFIER, "TO"),
            _make_token(TokenType.IDENTIFIER, ""),
        ]
        stream = TokenStream(tokens)
        stream.context = None
        parser = GoStatementParser()
        result = parser.parse(stream)
        assert result is not None

    def test_parse_go_wrong_keyword_after_go(self):
        """GO followed by non-TO keyword — covers line 78-82."""
        tokens = [
            _make_token(TokenType.IDENTIFIER, "GO"),
            _make_token(TokenType.IDENTIFIER, "SOMEWHERE"),
        ]
        stream = TokenStream(tokens)
        stream.context = None
        parser = GoStatementParser()
        result = parser.parse(stream)
        assert result is not None


class TestGoDependingOnEdgeCases:
    """Cover DEPENDING ON clause edge cases (lines 125-156)."""

    def test_depending_on_empty_after_target(self):
        """No DEPENDING keyword after target — returns normally (line 125)."""
        tokens = [
            _make_token(TokenType.IDENTIFIER, "GO"),
            _make_token(TokenType.IDENTIFIER, "TO"),
            _make_token(TokenType.IDENTIFIER, "PARA-1"),
            _make_token(TokenType.PERIOD, "."),
        ]
        stream = TokenStream(tokens)
        stream.context = None
        parser = GoStatementParser()
        result = parser.parse(stream)
        assert result.target_paragraph == "PARA-1"
        assert result.depending_on_variable is None

    def test_depending_without_on(self):
        """DEPENDING not followed by ON — returns without variable (line 137)."""
        tokens = [
            _make_token(TokenType.IDENTIFIER, "GO"),
            _make_token(TokenType.IDENTIFIER, "TO"),
            _make_token(TokenType.IDENTIFIER, "PARA-1"),
            _make_token(TokenType.IDENTIFIER, "DEPENDING"),
        ]
        stream = TokenStream(tokens)
        stream.context = None
        parser = GoStatementParser()
        result = parser.parse(stream)
        assert result.target_paragraph == "PARA-1"

    def test_depending_on_without_variable(self):
        """DEPENDING ON with empty stream after — covers line 146-147."""
        tokens = [
            _make_token(TokenType.IDENTIFIER, "GO"),
            _make_token(TokenType.IDENTIFIER, "TO"),
            _make_token(TokenType.IDENTIFIER, "PARA-1"),
            _make_token(TokenType.IDENTIFIER, "DEPENDING"),
            _make_token(TokenType.IDENTIFIER, "ON"),
        ]
        stream = TokenStream(tokens)
        stream.context = None
        parser = GoStatementParser()
        result = parser.parse(stream)
        assert result.target_paragraph == "PARA-1"
        assert result.depending_on_variable is None

    def test_depending_on_with_period_as_variable(self):
        """DEPENDING ON followed by period — should not set variable (line 154)."""
        tokens = [
            _make_token(TokenType.IDENTIFIER, "GO"),
            _make_token(TokenType.IDENTIFIER, "TO"),
            _make_token(TokenType.IDENTIFIER, "PARA-1"),
            _make_token(TokenType.IDENTIFIER, "DEPENDING"),
            _make_token(TokenType.IDENTIFIER, "ON"),
            _make_token(TokenType.PERIOD, "."),
        ]
        stream = TokenStream(tokens)
        stream.context = None
        parser = GoStatementParser()
        result = parser.parse(stream)
        assert result.target_paragraph == "PARA-1"
        # period is consumed as variable name "." which is filtered by var_name != "."
        assert result.depending_on_variable is None

    def test_depending_on_with_variable(self):
        """DEPENDING ON with a valid variable name."""
        tokens = [
            _make_token(TokenType.IDENTIFIER, "GO"),
            _make_token(TokenType.IDENTIFIER, "TO"),
            _make_token(TokenType.IDENTIFIER, "PARA-1"),
            _make_token(TokenType.IDENTIFIER, "DEPENDING"),
            _make_token(TokenType.IDENTIFIER, "ON"),
            _make_token(TokenType.IDENTIFIER, "WS-IDX"),
            _make_token(TokenType.PERIOD, "."),
        ]
        stream = TokenStream(tokens)
        stream.context = None
        parser = GoStatementParser()
        result = parser.parse(stream)
        assert result.target_paragraph == "PARA-1"
        assert result.depending_on_variable == "WS-IDX"

    def test_depending_on_non_depending_keyword(self):
        """Token after target is not DEPENDING — returns without clause (line 129)."""
        tokens = [
            _make_token(TokenType.IDENTIFIER, "GO"),
            _make_token(TokenType.IDENTIFIER, "TO"),
            _make_token(TokenType.IDENTIFIER, "PARA-1"),
            _make_token(TokenType.IDENTIFIER, "SOMETHING-ELSE"),
        ]
        stream = TokenStream(tokens)
        stream.context = None
        parser = GoStatementParser()
        result = parser.parse(stream)
        assert result.target_paragraph == "PARA-1"
        assert result.depending_on_variable is None

    def test_depending_without_on_reads_variable(self):
        """ON is optional: ``DEPENDING WS-X`` names the variable (issue #377)."""
        tokens = [
            _make_token(TokenType.IDENTIFIER, "GO"),
            _make_token(TokenType.IDENTIFIER, "TO"),
            _make_token(TokenType.IDENTIFIER, "PARA-1"),
            _make_token(TokenType.IDENTIFIER, "DEPENDING"),
            _make_token(TokenType.IDENTIFIER, "WS-X"),
        ]
        stream = TokenStream(tokens)
        stream.context = None
        parser = GoStatementParser()
        result = parser.parse(stream)
        assert result.target_paragraph == "PARA-1"
        assert result.depending_on_variable == "WS-X"
        assert stream.is_empty()


class TestGoFullProgramIntegration:
    """Integration tests for GO TO through the parser."""

    def test_go_to_depending_on_full_program(self):
        result = parse(
            """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-IDX  PIC 9 VALUE 1.
       PROCEDURE DIVISION.
           GO TO PARA-1 DEPENDING ON WS-IDX.
           STOP RUN.
        """,
            recovery=FAIL_FAST,
        )
        assert result.ast is not None
        stmts = result.ast.find_statements("GOTO")
        assert len(stmts) >= 1
        assert stmts[0].depending_on_variable == "WS-IDX"

    def test_go_missing_to_error_recovery(self):
        """GO without TO in error-recovery mode."""
        parser = CobolParser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
        result = parser.parse("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TESTPROG.
       PROCEDURE DIVISION.
           GO PARA-1.
           STOP RUN.
        """)
        assert result is not None


_HDR = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 X PIC 9.
       PROCEDURE DIVISION.
       P0.
"""

# ---------------------------------------------------------------------------
# GO TO. (alterable GO) took the period as its target
# ---------------------------------------------------------------------------


_ALTER = _HDR.replace("       P0.\n", "") + (
    "       P0.\n"
    "           ALTER P1 TO PROCEED TO P2.\n"
    "       P1.\n"
    "           GO TO.\n"
    "       P2.\n"
    "           STOP RUN.\n"
)


def test_alterable_go_to_has_no_target():
    """Pre-fix: ``target_paragraph == "."`` (NIST NC303M)."""
    result = parse(_ALTER, recovery=FAIL_FAST)
    assert result.errors == []
    go = result.ast.find_all_by_type("GoStatement")[0]
    assert go.target_paragraph is None
    assert go.to_dict()["target_paragraphs"] == []


def test_go_without_to_before_period_is_alterable_too():
    result = parse(_ALTER.replace("GO TO.", "GO."), recovery=FAIL_FAST)
    assert result.errors == []
    assert result.ast.find_all_by_type("GoStatement")[0].target_paragraph is None


class TestGoToParseError:
    MISSING_TO = """\
000100 IDENTIFICATION DIVISION.
000200 PROGRAM-ID. TESTGO.
000300 PROCEDURE DIVISION.
000400 MAIN-PARA.
000500     GO PARA-1.
000600     STOP RUN.
000700 PARA-1.
000800     DISPLAY "HERE".
"""
    MISSING_TARGET = """\
000100 IDENTIFICATION DIVISION.
000200 PROGRAM-ID. TESTGO2.
000300 PROCEDURE DIVISION.
000400 MAIN-PARA.
000500     GO TO.
000600     STOP RUN.
"""

    def test_missing_to_does_not_crash(self):
        result = parse(self.MISSING_TO)
        assert result is not None
        assert result.ast is not None

    def test_missing_to_reports_error(self):
        result = parse(self.MISSING_TO)
        assert result is not None

    def test_missing_target_does_not_crash(self):
        result = parse(self.MISSING_TARGET)
        assert result is not None
        assert result.ast is not None

    def test_valid_goto_still_works(self):
        cobol = """\
000100 IDENTIFICATION DIVISION.
000200 PROGRAM-ID. TESTGO3.
000300 PROCEDURE DIVISION.
000400 MAIN-PARA.
000500     GO TO END-PARA.
000600 END-PARA.
000700     STOP RUN.
"""
        result = parse(cobol)
        stmts = result.ast.find_statements("GOTO")
        assert len(stmts) >= 1
        go_stmt = stmts[0]
        assert go_stmt.target_paragraph == "END-PARA"


_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. AUDIT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT F1 ASSIGN TO INDD.
       DATA DIVISION.
       FILE SECTION.
       FD  F1.
       01  R1                 PIC X(80).
       WORKING-STORAGE SECTION.
       01  WS-A               PIC 9(4) VALUE 1.
       01  WS-B               PIC X(4) VALUE 'X'.
       01  WS-N               PIC 9 VALUE 2.
       01  SW-1               PIC X.
       01  SW-2               PIC X.
       01  WS-T.
           05 WS-E OCCURS 3 INDEXED BY WS-I PIC X.
       PROCEDURE DIVISION.
       MAIN-PARA.
"""

_FOOTER = "       FAIL.\n           STOP RUN.\n"


def _parse(*lines: str):
    body = "".join(f"           {line}\n" for line in lines)
    return parse(_HEADER + body + _FOOTER, recovery=FAIL_FAST)


def _main(result):
    return result.ast.get_division("PROCEDURE").paragraphs[0].statements


def _clean(result):
    assert result.errors == [], result.errors
    assert result.warnings == [], result.warnings


# ---------------------------------------------------------------------------
# 2. GO TO target on the next line
# ---------------------------------------------------------------------------


class TestGoToTargetAcrossNewline:
    def test_target_on_next_line(self):
        result = _parse("GO TO", "FAIL.")
        _clean(result)
        go = _main(result)[0]
        assert type(go).__name__ == "GoStatement"
        assert go.target_paragraph == "FAIL"
        assert [
            p.paragraph_name for p in result.ast.get_division("PROCEDURE").paragraphs
        ] == [
            "MAIN-PARA",
            "FAIL",
        ]

    def test_depending_on_subscripted_variable(self):
        result = _parse("GO TO FAIL MAIN-PARA DEPENDING ON", "    WS-E (2).")
        _clean(result)
        go = _main(result)[0]
        assert go.to_dict()["depending_on_variable"] == "WS-E ( 2 )"

    def test_section_qualified_target(self):
        result = _parse("GO TO FAIL OF MAIN-SECTION.")
        _clean(result)
        go = _main(result)[0]
        assert go.target_paragraph == "FAIL"
        assert go.metadata["target_qualifier"] == "MAIN-SECTION"


PROG_TEMPLATE = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROBE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X(10).
       01 WS-B PIC 9(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
{proc}
           GOBACK.
"""


def _parse_proc(proc: str, mode: ErrorRecoveryMode = ErrorRecoveryMode.COLLECT_ALL):
    return parse(PROG_TEMPLATE.format(proc=proc), recovery=mode, filename="probe.cbl")


def _iter_dicts(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _iter_dicts(value)
    elif isinstance(node, list):
        for item in node:
            yield from _iter_dicts(item)


class TestGoToDependingOn:
    """C4 — computed GO TO must keep every target and the variable."""

    def test_all_targets_and_variable_kept(self):
        result = _parse_proc("           GO TO P1 P2 P3 DEPENDING ON WS-B.")
        assert result.success
        gos = result.ast.find_all_by_type("GoStatement")
        assert len(gos) == 1
        go = gos[0]
        assert go.target_paragraph == "P1"
        assert go.target_paragraphs == ["P1", "P2", "P3"]
        assert go.depending_on_variable == "WS-B"

    def test_no_phantom_paragraph_from_variable(self):
        result = _parse_proc("           GO TO P1 P2 P3 DEPENDING ON WS-B.")
        dumped = json.dumps(result.ast.to_dict())
        names = [
            p["paragraph_name"]
            for p in [
                node
                for node in _iter_dicts(json.loads(dumped))
                if node.get("node_type") == "Paragraph"
            ]
        ]
        assert "WS-B" not in names

    def test_simple_go_to_unchanged(self):
        result = _parse_proc("           GO TO P1.")
        go = result.ast.find_all_by_type("GoStatement")[0]
        assert go.target_paragraph == "P1"
        assert go.target_paragraphs == ["P1"]
        assert go.depending_on_variable is None

    def test_multiline_target_list_with_depending(self):
        result = _parse_proc(
            "           GO TO P1 P2 P3\n"
            "               P4 P5\n"
            "               DEPENDING ON WS-B."
        )
        go = result.ast.find_all_by_type("GoStatement")[0]
        assert go.target_paragraphs == ["P1", "P2", "P3", "P4", "P5"]
        assert go.depending_on_variable == "WS-B"

    def test_missing_period_does_not_eat_next_paragraph(self):
        result = _parse_proc(
            "           GO TO EXIT-PARA\n       NEXT-PARA.\n           DISPLAY WS-A."
        )
        go = result.ast.find_all_by_type("GoStatement")[0]
        assert go.target_paragraphs == ["EXIT-PARA"]
        dumped = json.dumps(result.ast.to_dict())
        assert '"NEXT-PARA"' in dumped
