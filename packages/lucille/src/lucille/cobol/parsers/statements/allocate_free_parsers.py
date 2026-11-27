"""ALLOCATE and FREE statement parsers (IBM Enterprise dynamic storage).

Neither verb has a dedicated lexer ``TokenType`` -- both lex as plain
``IDENTIFIER`` tokens and are recognized only by value, the same mechanism
already used for other reserved-but-untyped verbs (PURGE, RESUME, ...). This
keeps them from ever being reserved globally: a data item legitimately named
``ALLOCATE`` or ``FREE`` is unaffected everywhere except a genuine
statement-start position, which is exactly where ``matches_keyword`` and the
``STATEMENT_KEYWORDS`` boundary set already look.
"""

from typing import Any

from ...frontend.interfaces import IStatementParser, ITokenStream
from ...lexer import TokenType
from ...models.statements import AllocateStatement, FreeStatement
from ._utils import (
    SEPARATOR_TOKEN_TYPES,
    consume_period,
    get_parse_context,
    is_statement_boundary,
    join_source_parts,
    literal_operand_text,
    peek_token,
    report_parse_error,
    skip_whitespace,
    token_location,
    token_value_upper,
)


def _matches_bare_verb(token_stream: ITokenStream, keyword: str) -> bool:
    """True when the next token is a plain IDENTIFIER equal to *keyword*.

    ALLOCATE/FREE have no dedicated ``TokenType`` (see module docstring), so
    unlike :func:`matches_keyword` -- which would need a real, distinct
    ``TokenType`` to fall back on -- this checks the token's *value* only.
    """
    token = peek_token(token_stream)
    return bool(
        token
        and token.type == TokenType.IDENTIFIER
        and token.value
        and token.value.upper() == keyword
    )


_ALLOCATE_PHRASES = frozenset({"CHARACTERS", "INITIALIZED", "RETURNING"})
_NOISE = (
    TokenType.WHITESPACE,
    TokenType.COMMENT,
    TokenType.NEWLINE,
    TokenType.CONTINUATION,
)


def _collect_first_operand(token_stream: ITokenStream) -> list[str]:
    """Consume ALLOCATE's first operand, up to CHARACTERS / INITIALIZED /
    RETURNING, the period or the next statement, as source text parts."""
    parts: list[str] = []
    depth = 0
    while not token_stream.is_empty():
        token = token_stream.peek()
        if token is None or token.type == TokenType.EOF:
            break
        if token.type in _NOISE:
            token_stream.consume()
            continue
        if depth == 0 and (
            token.type == TokenType.PERIOD
            or token_value_upper(token) in _ALLOCATE_PHRASES
            or (parts and is_statement_boundary(token))
        ):
            break
        if token.type == TokenType.LEFT_PAREN:
            depth += 1
        elif token.type == TokenType.RIGHT_PAREN:
            if depth == 0:
                break
            depth -= 1
        parts.append(literal_operand_text(token))
        token_stream.consume()
    return parts


class AllocateStatementParser(IStatementParser):
    """Parser for ALLOCATE statements (dynamic storage acquisition).

    Syntax:
        ALLOCATE {identifier-1 CHARACTERS | identifier-2}
            [INITIALIZED]
            [RETURNING identifier-3]
    """

    def matches(self, token_stream: ITokenStream) -> bool:
        return _matches_bare_verb(token_stream, "ALLOCATE")

    def parse(
        self, token_stream: ITokenStream, context: Any | None = None
    ) -> AllocateStatement:
        start = token_stream.consume()
        stmt = AllocateStatement(token_location(start))
        parse_ctx = get_parse_context(token_stream)
        skip_whitespace(token_stream)

        # First operand: either a byte-count (identifier or literal) followed
        # by CHARACTERS, or the name of a BASED data item. Its absence is a
        # syntax error, not a silently-empty ALLOCATE -- mirroring how
        # MoveStatementParser reports a missing TO rather than returning a
        # plausible-but-empty node (see move_parser.py / parser.md's "MOVE
        # silently accepted malformed/incomplete input" audit).
        # The size is an arithmetic expression (``LENGTH OF X``, ``FUNCTION
        # LENGTH (X)``, ``N * 2``), not one token: reading one token and
        # requiring CHARACTERS next dropped every such ALLOCATE (CORPUS-C3).
        parts = _collect_first_operand(token_stream)
        if not parts:
            report_parse_error(
                parse_ctx,
                "ALLOCATE statement requires a size expression or a BASED data item",
                stmt.location,
            )
            return stmt
        operand = join_source_parts(parts)
        nxt = token_stream.peek()
        if nxt and token_value_upper(nxt) == "CHARACTERS":
            token_stream.consume()
            skip_whitespace(token_stream)
            stmt.set_size_expr(operand)
        else:
            stmt.set_data_item(operand)

        # Optional INITIALIZED
        token = token_stream.peek()
        if token and token_value_upper(token) == "INITIALIZED":
            token_stream.consume()
            stmt.set_initialized(True)
            skip_whitespace(token_stream)

        # Optional RETURNING identifier-3
        token = token_stream.peek()
        if token and token_value_upper(token) == "RETURNING":
            token_stream.consume()
            skip_whitespace(token_stream)
            target = token_stream.peek()
            if target and target.type == TokenType.IDENTIFIER and target.value:
                stmt.set_returning_target(target.value)
                token_stream.consume()
                skip_whitespace(token_stream)

        consume_period(token_stream)
        return stmt


class FreeStatementParser(IStatementParser):
    """Parser for FREE statements (dynamic storage release).

    Syntax: FREE identifier-1 [identifier-2] ...
    """

    def matches(self, token_stream: ITokenStream) -> bool:
        return _matches_bare_verb(token_stream, "FREE")

    def parse(
        self, token_stream: ITokenStream, context: Any | None = None
    ) -> FreeStatement:
        start = token_stream.consume()
        stmt = FreeStatement(token_location(start))
        parse_ctx = get_parse_context(token_stream)
        skip_whitespace(token_stream)

        while not token_stream.is_empty():
            token = token_stream.peek()
            if not token or token.type == TokenType.PERIOD:
                break
            if token.type in SEPARATOR_TOKEN_TYPES:
                token_stream.consume()
                skip_whitespace(token_stream)
                continue
            if token.type != TokenType.IDENTIFIER or is_statement_boundary(token):
                break
            stmt.add_pointer_name(token.value or "")
            token_stream.consume()
            skip_whitespace(token_stream)

        # At least one pointer identifier is required by the grammar; a bare
        # `FREE.` is a syntax error, not a valid zero-operand statement --
        # same MOVE-precedent reasoning as AllocateStatementParser above.
        if not stmt.pointer_names:
            report_parse_error(
                parse_ctx,
                "FREE statement requires at least one pointer identifier",
                stmt.location,
            )

        consume_period(token_stream)
        return stmt
