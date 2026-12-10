"""Token-based lexer for PL/1 source code.

Breaks PL/1 source into a stream of typed tokens that the parser
can walk to extract statements. This avoids regex-over-source pitfalls
like matching inside strings or comments.
"""

import warnings
from dataclasses import dataclass
from enum import Enum, auto

# Re-exported: lexer.SourceLocation is the same class as the AST's.
from lucille.core.location import SourceLocation


class TokenType(Enum):
    # Literals & identifiers
    IDENTIFIER = auto()
    STRING_LITERAL = auto()
    NUMBER = auto()

    # Keywords (dependency extraction + control flow)
    CALL = auto()
    FETCH = auto()
    PROCEDURE = auto()
    PROC = auto()
    ENTRY = auto()
    OPTIONS = auto()
    RETURNS = auto()
    RECURSIVE = auto()
    REORDER = auto()
    EXTERNAL = auto()
    END = auto()

    # Control-flow keywords (for nesting context tracking)
    IF = auto()
    THEN = auto()
    ELSE = auto()
    DO = auto()
    SELECT = auto()
    WHEN = auto()
    OTHERWISE = auto()

    # Preprocessor directives
    INCLUDE = auto()  # %INCLUDE
    COPY = auto()  # %COPY

    # Punctuation
    SEMICOLON = auto()
    COLON = auto()
    LPAREN = auto()
    RPAREN = auto()
    COMMA = auto()
    PERCENT = auto()

    # Special
    COMMENT = auto()
    WHITESPACE = auto()
    NEWLINE = auto()
    EOF = auto()
    UNKNOWN = auto()


# Keywords map -- only keywords relevant to dependency extraction
_KEYWORDS = {
    "CALL": TokenType.CALL,
    "FETCH": TokenType.FETCH,
    "PROCEDURE": TokenType.PROCEDURE,
    "PROC": TokenType.PROC,
    "ENTRY": TokenType.ENTRY,
    "OPTIONS": TokenType.OPTIONS,
    "RETURNS": TokenType.RETURNS,
    "RECURSIVE": TokenType.RECURSIVE,
    "REORDER": TokenType.REORDER,
    "EXTERNAL": TokenType.EXTERNAL,
    "END": TokenType.END,
    "IF": TokenType.IF,
    "THEN": TokenType.THEN,
    "ELSE": TokenType.ELSE,
    "DO": TokenType.DO,
    "SELECT": TokenType.SELECT,
    "WHEN": TokenType.WHEN,
    "OTHERWISE": TokenType.OTHERWISE,
}


@dataclass(slots=True)
class Token:
    type: TokenType
    value: str
    offset: int  # character offset in original source
    line: int  # 1-based line number
    column: int = 1  # 1-based column number
    location: SourceLocation | None = None

    def __post_init__(self) -> None:
        if self.location is None:
            self.location = SourceLocation(
                line=self.line,
                column=self.column,
                length=len(self.value) if self.value else 0,
            )


class LexerError(Exception):
    """Exception raised during lexical analysis."""

    def __init__(self, message: str, line: int = 0, column: int = 0):
        self.message = message
        self.line = line
        self.column = column
        self.location = SourceLocation(line, column) if line > 0 else None
        super().__init__(message)


class Lexer:
    """Tokenizes PL/1 source code into a stream of Token objects."""

    def __init__(self, source: str, *, warn: bool = True):
        """Prepare to tokenize *source*.

        Problems found while tokenizing (an unterminated string or comment)
        are always recorded for :meth:`get_errors`; with *warn* (the default)
        each is also issued as a Python warning. ``PL1Parser`` passes
        ``warn=False`` and reports them in ``ParseResult.warnings``.
        """
        self._src = source
        self._pos = 0
        self._line = 1
        self._col = 1
        self._length = len(source)
        self._warn = warn
        self._errors: list[LexerError] = []

    def tokenize(self) -> list[Token]:
        """Consume the full source and return a list of tokens.

        Comments and whitespace are skipped (not included in output).
        """
        tokens: list[Token] = []
        while self._pos < self._length:
            tok = self._next_token()
            if tok is None:
                continue
            if tok.type in (TokenType.WHITESPACE, TokenType.NEWLINE, TokenType.COMMENT):
                continue
            tokens.append(tok)
        tokens.append(Token(TokenType.EOF, "", self._pos, self._line, self._col))
        return tokens

    def has_errors(self) -> bool:
        """Check if any lexer errors occurred."""
        return bool(self._errors)

    def get_errors(self) -> list[LexerError]:
        """Get all lexer errors."""
        return list(self._errors)

    def _problem(self, message: str, line: int, column: int) -> None:
        self._errors.append(LexerError(message, line, column))
        if self._warn:
            warnings.warn(message, stacklevel=4)

    # ------------------------------------------------------------------
    # Character helpers
    # ------------------------------------------------------------------

    def _peek(self) -> str:
        if self._pos < self._length:
            return self._src[self._pos]
        return "\0"

    def _peek_at(self, offset: int) -> str:
        idx = self._pos + offset
        if idx < self._length:
            return self._src[idx]
        return "\0"

    def _advance(self) -> str:
        ch = self._src[self._pos]
        self._pos += 1
        if ch == "\n":
            self._line += 1
            self._col = 1
        else:
            self._col += 1
        return ch

    # ------------------------------------------------------------------
    # Token scanners
    # ------------------------------------------------------------------

    def _next_token(self) -> Token | None:
        ch = self._peek()

        # Newline
        if ch == "\n":
            return self._scan_newline()

        # Whitespace
        if _is_blank(ch):
            return self._scan_whitespace()

        # Block comment  /* ... */
        if ch == "/" and self._peek_at(1) == "*":
            return self._scan_block_comment()

        # String literal  '...' or "..."
        if ch in ("'", '"'):
            return self._scan_string()

        # Number; a ``.`` followed by a digit starts a decimal constant
        # (``.5``) unless it follows a name or a number, where it is a
        # structure qualifier or part of that number (#65).
        if ch.isdigit() or (
            ch == "."
            and self._peek_at(1).isdigit()
            and not (self._pos > 0 and self._is_ident_char(self._src[self._pos - 1]))
        ):
            return self._scan_number()

        # Percent (preprocessor)
        if ch == "%":
            return self._scan_percent_directive()

        # Punctuation
        if ch == ";":
            col = self._col
            return Token(
                TokenType.SEMICOLON, self._advance(), self._pos - 1, self._line, col
            )
        if ch == ":":
            col = self._col
            return Token(
                TokenType.COLON, self._advance(), self._pos - 1, self._line, col
            )
        if ch == "(":
            col = self._col
            return Token(
                TokenType.LPAREN, self._advance(), self._pos - 1, self._line, col
            )
        if ch == ")":
            col = self._col
            return Token(
                TokenType.RPAREN, self._advance(), self._pos - 1, self._line, col
            )
        if ch == ",":
            col = self._col
            return Token(
                TokenType.COMMA, self._advance(), self._pos - 1, self._line, col
            )

        # Identifier or keyword
        if self._is_ident_start(ch):
            return self._scan_identifier()

        # Unknown character -- skip it
        offset = self._pos
        col = self._col
        self._advance()
        return Token(TokenType.UNKNOWN, ch, offset, self._line, col)

    def _scan_newline(self) -> Token:
        offset = self._pos
        line = self._line
        col = self._col
        self._advance()
        return Token(TokenType.NEWLINE, "\n", offset, line, col)

    def _scan_whitespace(self) -> Token:
        offset = self._pos
        line = self._line
        col = self._col
        start = self._pos
        while self._pos < self._length and _is_blank(self._peek()):
            self._advance()
        return Token(
            TokenType.WHITESPACE, self._src[start : self._pos], offset, line, col
        )

    def _scan_block_comment(self) -> Token:
        offset = self._pos
        line = self._line
        col = self._col
        start = self._pos
        self._advance()  # /
        self._advance()  # *
        terminated = False
        while self._pos < self._length:
            if self._peek() == "*" and self._peek_at(1) == "/":
                self._advance()  # *
                self._advance()  # /
                terminated = True
                break
            self._advance()
        if not terminated:
            self._problem(
                f"Unterminated block comment starting at line {line}", line, col
            )
        return Token(TokenType.COMMENT, self._src[start : self._pos], offset, line, col)

    def _scan_string(self) -> Token:
        offset = self._pos
        line = self._line
        col = self._col
        quote = self._advance()
        value_chars: list[str] = []
        terminated = False
        while self._pos < self._length:
            ch = self._advance()
            if ch == quote:
                # PL/1 doubled-quote escape: '' inside a '-delimited string
                if self._peek() == quote:
                    value_chars.append(quote)
                    self._advance()
                else:
                    terminated = True
                    break
            else:
                value_chars.append(ch)
        if not terminated:
            self._problem(
                f"Unterminated string literal starting at line {line}", line, col
            )
        return Token(
            TokenType.STRING_LITERAL,
            "".join(value_chars),
            offset,
            line,
            col,
            location=SourceLocation(line=line, column=col, length=self._pos - offset),
        )

    def _scan_number(self) -> Token:
        offset = self._pos
        line = self._line
        col = self._col
        start = self._pos
        while self._pos < self._length and (
            self._peek().isdigit() or self._peek() == "."
        ):
            self._advance()
        return Token(TokenType.NUMBER, self._src[start : self._pos], offset, line, col)

    def _skip_percent_trivia(self) -> None:
        """Advance over whitespace, newlines, and ``/* ... */`` comments."""
        while self._pos < self._length:
            ch = self._peek()
            if ch == "\n" or _is_blank(ch):
                self._advance()
            elif ch == "/" and self._peek_at(1) == "*":
                self._scan_block_comment()
            else:
                break

    def _scan_percent_directive(self) -> Token:
        """Scan %INCLUDE or %COPY as a single keyword token."""
        offset = self._pos
        line = self._line
        col = self._col
        self._advance()  # consume %

        # Skip whitespace, newlines, and comments between % and directive name
        self._skip_percent_trivia()

        # Read the directive keyword
        start = self._pos
        while self._pos < self._length and self._is_ident_char(self._peek()):
            self._advance()
        word = self._src[start : self._pos].upper()

        if word in ("INCLUDE", "XINCLUDE"):
            # %XINCLUDE is %INCLUDE that includes a member only once.
            return Token(TokenType.INCLUDE, "%" + word, offset, line, col)
        elif word == "COPY":
            return Token(TokenType.COPY, "%COPY", offset, line, col)
        else:
            # Unknown preprocessor directive -- return as PERCENT + IDENTIFIER
            return Token(TokenType.PERCENT, "%" + word, offset, line, col)

    def _scan_identifier(self) -> Token:
        offset = self._pos
        line = self._line
        col = self._col
        start = self._pos
        while self._pos < self._length and self._is_ident_char(self._peek()):
            self._advance()
        word = self._src[start : self._pos]
        upper = word.upper()
        token_type = _KEYWORDS.get(upper, TokenType.IDENTIFIER)
        return Token(token_type, word, offset, line, col)

    # ------------------------------------------------------------------
    # Character classification
    # ------------------------------------------------------------------

    @staticmethod
    def _is_ident_start(ch: str) -> bool:
        return ch.isalpha() or ch in "@#$"

    @staticmethod
    def _is_ident_char(ch: str) -> bool:
        return ch.isalnum() or ch in "_@#$"


def _is_blank(ch: str) -> bool:
    """Whether *ch* separates tokens like a blank: every whitespace character
    but ``\n`` (the only line end, so line numbers do not move), such as a
    form feed (a page eject), a vertical tab, NEL or a no-break space, and
    ``\x1a`` (the DOS end-of-file mark). Any of them used to be an ``UNKNOWN``
    token that hid the statement after it (#539)."""
    return ch != "\n" and (ch.isspace() or ch == "\x1a")


def tokenize_pl1(source: str) -> list[Token]:
    """Convenience function to tokenize PL/1 source code."""
    return Lexer(source).tokenize()
