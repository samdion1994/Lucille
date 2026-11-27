"""COBOL parse and lexer errors.

``ParseError`` is the one COBOL parse error class (:mod:`lucille.cobol._errors`),
re-exported here beside the lexer errors that subclass it.
"""

from lucille.cobol._errors import ParseError


class LexerError(ParseError):
    """Exception raised during lexical analysis."""


class UnterminatedStringError(LexerError):
    """Exception for unterminated string literals."""


class MemoryLimitExceededError(ParseError):
    """Exception when memory usage exceeds configured limits.

    Never raised by the parser, which has no memory limit. Kept as public
    API for callers that enforce their own.
    """

    def __init__(self, current_mb: float, limit_mb: int):
        message = f"Memory usage {current_mb:.1f}MB exceeds limit of {limit_mb}MB"
        super().__init__(message)
        self.current_mb = current_mb
        self.limit_mb = limit_mb


__all__ = [
    "ParseError",
    "LexerError",
    "UnterminatedStringError",
    "MemoryLimitExceededError",
]
