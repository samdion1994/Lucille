"""Procedure boundary predicates on a token stream that ends without EOF.

``procedure_boundaries`` exposes its lookahead predicates on any
``ITokenStream``. The lexer always ends a stream with an EOF token, so the
parser never shows them a stream that runs out mid-lookahead. These tests
call the predicates directly on hand-built streams to pin what they answer
when it does: an empty stream, a period or a name as the last token, and a
paragraph name beyond the period lookahead window.
"""

from lucille.cobol.frontend.token_stream import TokenStream
from lucille.cobol.lexer import Token, TokenType
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.parsers.divisions.procedure_boundaries import (
    is_not_a_header,
    is_paragraph_or_section_start,
    is_section_marker,
)


def _stream(*specs: tuple[TokenType, str]) -> TokenStream:
    return TokenStream(
        [Token(ttype, value, SourceLocation(1, 8)) for ttype, value in specs]
    )


PERIOD = (TokenType.PERIOD, ".")
NEWLINE = (TokenType.NEWLINE, "\n")
P2 = (TokenType.IDENTIFIER, "P2")


def test_empty_stream_is_no_boundary():
    assert is_paragraph_or_section_start(_stream()) is False
    assert is_section_marker(_stream()) is False


def test_period_as_the_last_token():
    assert is_paragraph_or_section_start(_stream(PERIOD)) is False


def test_name_as_the_last_token_after_a_period():
    assert is_paragraph_or_section_start(_stream(PERIOD, P2)) is True


def test_name_as_the_last_token():
    assert is_paragraph_or_section_start(_stream(P2)) is False


def test_name_past_the_period_lookahead_window():
    # The period case looks at most 9 tokens ahead for the name and its
    # period; a name in the last slot has no room left for its period.
    stream = _stream(PERIOD, *[NEWLINE] * 8, P2, PERIOD)
    assert is_paragraph_or_section_start(stream) is False


def test_word_as_the_last_token_is_not_ruled_out_as_a_header():
    assert is_not_a_header(_stream(P2)) is False
