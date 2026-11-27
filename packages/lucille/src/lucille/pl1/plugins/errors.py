"""PL/I parse and lexer errors.

``ParseError`` is the one PL/I parse error class (:mod:`lucille.pl1._errors`),
re-exported here beside the lexer error that subclasses it.
"""

from lucille.pl1._errors import ParseError


class LexerError(ParseError):
    """Exception raised during lexical analysis."""


__all__ = [
    "ParseError",
    "LexerError",
]
