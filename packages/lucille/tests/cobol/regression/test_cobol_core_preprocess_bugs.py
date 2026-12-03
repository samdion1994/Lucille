"""Targeted regression tests for 5 COBOL core & preprocessor bugs:

1. Word-boundary check in ``CobolLexer.check_division_header``.
2. ``FileDescriptionClauseParser._level_starts_record`` with FD integer
   operands followed by ``REPORT`` / ``REPORTS``.
3. Leading-decimal numeric literals (``.5``) in ``REPLACE`` tokenization.
4. ``EXEC ... END-EXEC`` preserved inside ``==...==`` pseudo-text in
   ``REPLACE`` statements while still masking ``EXEC`` blocks outside.
5. Single ``=`` characters inside ``==...==`` pseudo-text in
   ``parse_replacing_clause`` (while preserving empty ``====`` replacements).
"""

from __future__ import annotations

import pytest

from lucille.cobol.lexer import CobolLexer, TokenType
from lucille.cobol.preprocess.copy_statement_parser import parse_replacing_clause
from lucille.cobol.preprocess.replace_statement import (
    _tokenize_text_words,
    apply_replace_statements,
)
from tests.cobol._builders import FAIL_FAST, parse, program

# ---------------------------------------------------------------------------
# 1. CobolLexer.check_division_header word-boundary check
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "stmt",
    [
        "           DISPLAY ID DIVISION-CODE.\n",
        "           DISPLAY DATA DIVISION-NUM.\n",
        "           DISPLAY PROCEDURE DIVISION_NAME.\n",
        "           DISPLAY ENVIRONMENT DIVISION2.\n",
        "           DISPLAY IDENTIFICATION DIVISION-ID.\n",
    ],
)
def test_division_header_requires_word_boundary(stmt: str) -> None:
    tokens = CobolLexer(stmt).tokenize()
    division_types = {
        TokenType.IDENTIFICATION_DIVISION,
        TokenType.ENVIRONMENT_DIVISION,
        TokenType.DATA_DIVISION,
        TokenType.PROCEDURE_DIVISION,
    }
    assert all(tok.type not in division_types for tok in tokens)


def test_real_division_headers_still_lex_as_division_tokens() -> None:
    src = (
        "       IDENTIFICATION DIVISION.\n"
        "       ID DIVISION.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       DATA DIVISION.\n"
        "       PROCEDURE DIVISION USING WS-ARG.\n"
    )
    tokens = CobolLexer(src).tokenize()
    found = [
        tok.type
        for tok in tokens
        if tok.type
        in {
            TokenType.IDENTIFICATION_DIVISION,
            TokenType.ENVIRONMENT_DIVISION,
            TokenType.DATA_DIVISION,
            TokenType.PROCEDURE_DIVISION,
        }
    ]
    assert found == [
        TokenType.IDENTIFICATION_DIVISION,
        TokenType.IDENTIFICATION_DIVISION,
        TokenType.ENVIRONMENT_DIVISION,
        TokenType.DATA_DIVISION,
        TokenType.PROCEDURE_DIVISION,
    ]


def test_program_with_id_division_code_parses_cleanly() -> None:
    src = program(
        program_id="DIVBND",
        working_storage=(
            "       01  ID            PIC X(4) VALUE 'ABCD'.\n"
            "       01  DIVISION-CODE PIC X(4) VALUE '0001'.\n"
        ),
        procedure=("           DISPLAY ID DIVISION-CODE.\n           STOP RUN.\n"),
    )
    result = parse(src, recovery=FAIL_FAST)
    assert result.ast is not None
    assert not result.errors


# ---------------------------------------------------------------------------
# 2. FD integer operand followed by REPORT / REPORTS
# ---------------------------------------------------------------------------


def test_fd_record_contains_followed_by_report_clause() -> None:
    src = program(
        program_id="FDRPT1",
        environment=(
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT RPT-FILE ASSIGN TO RPTDD.\n"
        ),
        file_section=(
            "       FD  RPT-FILE\n"
            "           RECORD CONTAINS 80\n"
            "           REPORT IS SALES-REPORT.\n"
            "       01  RPT-REC PIC X(80).\n"
        ),
        procedure="           STOP RUN.\n",
    )
    result = parse(src, recovery=FAIL_FAST)
    assert result.ast is not None
    assert not result.errors
    record = result.ast.get_division("DATA").sections[0].data_items[0]
    clauses = record.get_metadata("fd_clauses")
    assert clauses["record"] == {"varying": False, "min": None, "max": 80}
    assert clauses["report_names"] == ["SALES-REPORT"]


def test_fd_block_contains_1_followed_by_reports_clause() -> None:
    src = program(
        program_id="FDRPT2",
        environment=(
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT RPT-FILE ASSIGN TO RPTDD.\n"
        ),
        file_section=(
            "       FD  RPT-FILE\n"
            "           BLOCK CONTAINS 1\n"
            "           REPORTS ARE RPT-A RPT-B.\n"
            "       01  RPT-REC PIC X(80).\n"
        ),
        procedure="           STOP RUN.\n",
    )
    result = parse(src, recovery=FAIL_FAST)
    assert result.ast is not None
    assert not result.errors
    record = result.ast.get_division("DATA").sections[0].data_items[0]
    clauses = record.get_metadata("fd_clauses")
    assert clauses["report_names"] == ["RPT-A", "RPT-B"]


# ---------------------------------------------------------------------------
# 3. REPLACE tokenizer leading-decimal numeric literals (.5)
# ---------------------------------------------------------------------------


def test_replace_tokenizer_preserves_leading_decimal_literal() -> None:
    assert [w[0] for w in _tokenize_text_words("MOVE .5 TO WS-A.")] == [
        "MOVE",
        ".5",
        "TO",
        "WS-A",
        ".",
    ]
    assert [w[0] for w in _tokenize_text_words("COMPUTE X = (.5) + .25.")] == [
        "COMPUTE",
        "X",
        "=",
        "(",
        ".5",
        ")",
        "+",
        ".25",
        ".",
    ]


def test_replace_statement_preserves_leading_decimal_literal() -> None:
    src = (
        "       REPLACE ==:RATE:== BY ==.5==.\n"
        "       MOVE :RATE: TO WS-RATE.\n"
        "       REPLACE OFF.\n"
    )
    out = apply_replace_statements(src)
    assert "MOVE .5 TO WS-RATE." in out
    assert "MOVE. 5" not in out


def test_replace_statement_matches_leading_decimal_literal() -> None:
    src = (
        "       REPLACE ==.5== BY ==.75==.\n"
        "       MOVE .5 TO WS-RATE.\n"
        "       REPLACE OFF.\n"
    )
    out = apply_replace_statements(src)
    assert "MOVE .75 TO WS-RATE." in out


# ---------------------------------------------------------------------------
# 4. _ReplaceScanner preserves EXEC ... END-EXEC inside ==...== pseudo-text
# ---------------------------------------------------------------------------


def test_replace_preserves_exec_block_inside_pseudo_text() -> None:
    src = (
        "       REPLACE ==:SQL:== BY ==EXEC SQL SELECT 1 END-EXEC==.\n"
        "       :SQL:.\n"
        "       REPLACE OFF.\n"
    )
    warnings: list[str] = []
    out = apply_replace_statements(src, warnings=warnings)
    assert not warnings
    assert "EXEC SQL SELECT 1 END-EXEC." in out


def test_replace_preserves_partial_exec_inside_pseudo_text() -> None:
    src = (
        "       REPLACE ==:BEGIN:== BY ==EXEC SQL==\n"
        "               ==:END:==   BY ==END-EXEC==.\n"
        "       :BEGIN: SELECT 1 :END:.\n"
        "       REPLACE OFF.\n"
    )
    warnings: list[str] = []
    out = apply_replace_statements(src, warnings=warnings)
    assert not warnings
    assert "EXEC SQL SELECT 1 END-EXEC." in out


def test_exec_block_outside_replace_still_masked() -> None:
    src = (
        "       EXEC SQL\n"
        "           SELECT REPLACE(COL1, 'A', 'B') FROM MYTAB\n"
        "       END-EXEC.\n"
    )
    warnings: list[str] = []
    out = apply_replace_statements(src, warnings=warnings)
    assert not warnings
    assert "REPLACE(COL1, 'A', 'B')" in out


# ---------------------------------------------------------------------------
# 5. parse_replacing_clause allows single '=' inside ==...== pseudo-text
# ---------------------------------------------------------------------------


def test_parse_replacing_clause_allows_single_equals() -> None:
    clauses = parse_replacing_clause("==IF A = B== BY ==IF C = D==")
    assert len(clauses) == 1
    assert clauses[0].find_text == "IF A = B"
    assert clauses[0].replace_text == "IF C = D"
    assert clauses[0].mode == "ALL"


def test_parse_replacing_clause_still_allows_empty_replacement() -> None:
    clauses = parse_replacing_clause("==A== BY ====")
    assert len(clauses) == 1
    assert clauses[0].find_text == "A"
    assert clauses[0].replace_text == ""
    assert clauses[0].mode == "ALL"


def test_parse_replacing_clause_single_equals_with_empty_and_multiple_pairs() -> None:
    clauses = parse_replacing_clause("==A = B== BY ==== ==X = 1== BY ==Y = 2==")
    assert len(clauses) == 2
    assert (clauses[0].find_text, clauses[0].replace_text) == ("A = B", "")
    assert (clauses[1].find_text, clauses[1].replace_text) == ("X = 1", "Y = 2")
