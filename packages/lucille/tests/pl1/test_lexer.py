"""Tests for the PL/1 token-based lexer."""

import pytest

from lucille.pl1.lexer import Lexer, Token, TokenType


@pytest.fixture
def lex():
    """Helper that tokenizes source and returns the token list."""

    def _lex(source: str) -> list[Token]:
        return Lexer(source).tokenize()

    return _lex


class TestBasicTokens:
    def test_identifier(self, lex):
        tokens = lex("MYVAR")
        assert tokens[0].type == TokenType.IDENTIFIER
        assert tokens[0].value == "MYVAR"

    def test_keyword_call(self, lex):
        tokens = lex("CALL")
        assert tokens[0].type == TokenType.CALL

    def test_keyword_fetch(self, lex):
        tokens = lex("FETCH")
        assert tokens[0].type == TokenType.FETCH

    def test_keyword_procedure(self, lex):
        tokens = lex("PROCEDURE")
        assert tokens[0].type == TokenType.PROCEDURE

    def test_keyword_proc(self, lex):
        tokens = lex("PROC")
        assert tokens[0].type == TokenType.PROC

    def test_keyword_entry(self, lex):
        tokens = lex("ENTRY")
        assert tokens[0].type == TokenType.ENTRY

    def test_keyword_case_insensitive(self, lex):
        tokens = lex("call")
        assert tokens[0].type == TokenType.CALL

    def test_semicolon(self, lex):
        tokens = lex(";")
        assert tokens[0].type == TokenType.SEMICOLON

    def test_colon(self, lex):
        tokens = lex(":")
        assert tokens[0].type == TokenType.COLON

    def test_parens(self, lex):
        tokens = lex("()")
        assert tokens[0].type == TokenType.LPAREN
        assert tokens[1].type == TokenType.RPAREN

    def test_comma(self, lex):
        tokens = lex(",")
        assert tokens[0].type == TokenType.COMMA

    def test_number(self, lex):
        tokens = lex("42")
        assert tokens[0].type == TokenType.NUMBER
        assert tokens[0].value == "42"

    def test_eof(self, lex):
        tokens = lex("")
        assert len(tokens) == 1
        assert tokens[0].type == TokenType.EOF


class TestStringLiterals:
    def test_single_quoted(self, lex):
        tokens = lex("'hello'")
        assert tokens[0].type == TokenType.STRING_LITERAL
        assert tokens[0].value == "hello"

    def test_double_quoted(self, lex):
        tokens = lex('"hello"')
        assert tokens[0].type == TokenType.STRING_LITERAL
        assert tokens[0].value == "hello"

    def test_escaped_quote(self, lex):
        tokens = lex("'it''s'")
        assert tokens[0].type == TokenType.STRING_LITERAL
        assert tokens[0].value == "it's"


class TestComments:
    def test_block_comment_skipped(self, lex):
        tokens = lex("A /* comment */ B")
        types = [t.type for t in tokens if t.type != TokenType.EOF]
        assert types == [TokenType.IDENTIFIER, TokenType.IDENTIFIER]

    def test_multiline_block_comment(self, lex):
        tokens = lex("A /* line1\nline2\nline3 */ B")
        types = [t.type for t in tokens if t.type != TokenType.EOF]
        assert types == [TokenType.IDENTIFIER, TokenType.IDENTIFIER]

    def test_double_minus_is_not_a_comment(self, lex):
        # IBM PL/I has only /* */ comments: Y--1 is Y - (-1) (issue #11).
        tokens = lex("A = Y--1; B")
        values = [t.value for t in tokens if t.type != TokenType.EOF]
        assert values == ["A", "=", "Y", "-", "-", "1", ";", "B"]

    def test_call_inside_comment_not_tokenized(self, lex):
        tokens = lex("/* CALL FAKE; */")
        types = [t.type for t in tokens if t.type != TokenType.EOF]
        assert types == []


class TestPreprocessorDirectives:
    def test_include(self, lex):
        tokens = lex("%INCLUDE MYCOPY;")
        assert tokens[0].type == TokenType.INCLUDE
        assert tokens[0].value == "%INCLUDE"

    def test_include_with_space(self, lex):
        tokens = lex("% INCLUDE MYCOPY;")
        assert tokens[0].type == TokenType.INCLUDE

    def test_copy(self, lex):
        tokens = lex("%COPY ERRHDLR;")
        assert tokens[0].type == TokenType.COPY
        assert tokens[0].value == "%COPY"


class TestWhitespaceHandling:
    def test_whitespace_skipped(self, lex):
        tokens = lex("  CALL   FOO  ;  ")
        types = [t.type for t in tokens if t.type != TokenType.EOF]
        assert types == [TokenType.CALL, TokenType.IDENTIFIER, TokenType.SEMICOLON]

    def test_newlines_skipped(self, lex):
        tokens = lex("CALL\n  FOO\n;")
        types = [t.type for t in tokens if t.type != TokenType.EOF]
        assert types == [TokenType.CALL, TokenType.IDENTIFIER, TokenType.SEMICOLON]


class TestLineNumbers:
    def test_line_tracking(self, lex):
        tokens = lex("A\nB\nC")
        non_eof = [t for t in tokens if t.type != TokenType.EOF]
        assert non_eof[0].line == 1
        assert non_eof[1].line == 2
        assert non_eof[2].line == 3

    def test_line_after_block_comment(self, lex):
        tokens = lex("A\n/* comment\nspanning lines */\nB")
        non_eof = [t for t in tokens if t.type != TokenType.EOF]
        assert non_eof[0].line == 1  # A
        assert non_eof[1].line == 4  # B


class TestSpecialIdentifiers:
    def test_at_sign_identifier(self, lex):
        tokens = lex("@TEMP")
        assert tokens[0].type == TokenType.IDENTIFIER
        assert tokens[0].value == "@TEMP"

    def test_hash_identifier(self, lex):
        tokens = lex("#COUNT")
        assert tokens[0].type == TokenType.IDENTIFIER

    def test_dollar_identifier(self, lex):
        tokens = lex("$FIELD")
        assert tokens[0].type == TokenType.IDENTIFIER

    def test_underscore_in_identifier(self, lex):
        tokens = lex("MY_VAR")
        assert tokens[0].type == TokenType.IDENTIFIER
        assert tokens[0].value == "MY_VAR"


class TestFullStatementTokenization:
    def test_call_statement(self, lex):
        tokens = lex("CALL MYPROG(A, B);")
        types = [t.type for t in tokens if t.type != TokenType.EOF]
        assert types == [
            TokenType.CALL,
            TokenType.IDENTIFIER,
            TokenType.LPAREN,
            TokenType.IDENTIFIER,
            TokenType.COMMA,
            TokenType.IDENTIFIER,
            TokenType.RPAREN,
            TokenType.SEMICOLON,
        ]

    def test_procedure_declaration(self, lex):
        tokens = lex("MAIN: PROC OPTIONS(MAIN);")
        types = [t.type for t in tokens if t.type != TokenType.EOF]
        assert types == [
            TokenType.IDENTIFIER,
            TokenType.COLON,
            TokenType.PROC,
            TokenType.OPTIONS,
            TokenType.LPAREN,
            TokenType.IDENTIFIER,
            TokenType.RPAREN,
            TokenType.SEMICOLON,
        ]

    def test_include_with_library(self, lex):
        tokens = lex("%INCLUDE SYSLIB(MYCOPY);")
        types = [t.type for t in tokens if t.type != TokenType.EOF]
        assert types == [
            TokenType.INCLUDE,
            TokenType.IDENTIFIER,
            TokenType.LPAREN,
            TokenType.IDENTIFIER,
            TokenType.RPAREN,
            TokenType.SEMICOLON,
        ]


def test_leading_point_lexes_as_a_number_issue_65() -> None:
    from lucille.pl1 import tokenize_pl1
    from lucille.pl1.lexer import TokenType

    toks = [t for t in tokenize_pl1("X = .5; Y = S.T;") if t.value.strip()]
    assert (toks[2].type, toks[2].value) == (TokenType.NUMBER, ".5")
    assert [t.value for t in toks[6:9]] == ["S", ".", "T"]
    assert toks[7].type == TokenType.UNKNOWN
