"""STRING and UNSTRING statement parsers implementing IStatementParser."""

from typing import Any

from ...frontend.interfaces import IStatementParser, ITokenStream
from ...lexer import TokenType
from ...models.statements import StringStatement, UnstringStatement
from ._utils import (
    SEPARATOR_TOKEN_TYPES,
    collect_clause_stmts,
    consume_optional_qualifiers,
    consume_period,
    is_statement_boundary,
    literal_operand_text,
    looks_dedented_relative_to,
    looks_like_paragraph_boundary,
    matches_keyword,
    peek_past_noise,
    previous_meaningful_token,
    skip_whitespace,
    token_column,
    token_location,
    warn_paragraph_boundary_swallowed,
)
from ._utils import (
    token_value_upper as _val,
)

#: Values that end an ON OVERFLOW / NOT ON OVERFLOW clause body, on top of
#: `collect_clause_stmts`'s own period/NOT/INVALID/scope-terminator stops.
_OVERFLOW_CLAUSE_STOP = {"END-STRING", "END-UNSTRING"}


def _parse_overflow_stmts(token_stream: ITokenStream) -> list[Any]:
    """Parse imperative statements in an ON OVERFLOW / NOT ON OVERFLOW clause.

    Delegates to the shared `collect_clause_stmts` helper (also used for
    READ/WRITE/DELETE/REWRITE's INVALID KEY / ON SIZE ERROR bodies) instead
    of a bespoke loop that gave up on the *entire* clause body at the first
    token no registered parser accepted -- `collect_clause_stmts` skips one
    token and retries, matching how every other conditional-clause body in
    this codebase recovers from an unrecognized token.
    """
    return collect_clause_stmts(token_stream, _OVERFLOW_CLAUSE_STOP)


def _handler_ended_sentence(token_stream: ITokenStream) -> bool:
    """Whether a nested handler statement just consumed the sentence's
    period (``ON OVERFLOW GO TO P3.``): the STRING/UNSTRING ends there too.
    Without this the loop ran on into the next paragraph header and
    reported it as a missing-period statement."""
    prev = previous_meaningful_token(token_stream)
    return prev is not None and prev.type == TokenType.PERIOD


def _starts_overflow_phrase(token_stream: ITokenStream) -> bool:
    """Whether the stream is at ``[NOT] [ON] OVERFLOW`` -- this statement's
    own handler phrase.

    Any other ``ON`` / ``NOT`` belongs to an enclosing statement: a STRING in
    a READ's ``AT END`` is followed by the READ's ``NOT AT END``, one in a
    CALL's ``ON EXCEPTION`` by ``NOT ON EXCEPTION``. Consuming that word here
    left ``AT END`` / ``EXCEPTION`` to be read as operands, and the enclosing
    handler's statements were folded into the wrong branch.
    """
    token, offset = peek_past_noise(token_stream, 0)
    if token is not None and _val(token) == "NOT":
        token, offset = peek_past_noise(token_stream, offset + 1)
    if token is not None and _val(token) == "ON":
        token, offset = peek_past_noise(token_stream, offset + 1)
    return token is not None and _val(token) == "OVERFLOW"


def _consume_operand(token_stream: ITokenStream) -> str | None:
    """Consume one STRING/UNSTRING operand: a literal, or an identifier with
    its subscript / reference modification / OF-IN qualifier chain folded in
    (``A(1:2)``, ``D(3:5)``, ``WS-T(I)``). Returns None -- consuming nothing
    -- at a period or end of stream. Reading a single token here silently
    truncated every subscripted or reference-modified operand and left the
    ``(I)`` tokens to be misread as further operands. A string literal keeps
    its quotes (``'A'``, ``X'00'``) so it never reads as the data item ``A``."""
    token = token_stream.peek()
    if not token or token.type == TokenType.PERIOD:
        return None
    token_stream.consume()
    value = literal_operand_text(token)
    if token.type == TokenType.IDENTIFIER:
        value = consume_optional_qualifiers(token_stream, value)
    return value


#: Token types a DELIMITED [BY] delimiter may take.
_DELIMITER_TOKEN_TYPES = frozenset(
    {
        TokenType.IDENTIFIER,
        TokenType.STRING_LITERAL,
        TokenType.NUMERIC_LITERAL,
        TokenType.FIGURATIVE_CONSTANT,
    }
)
#: Clause words that can never be a delimiter operand.
_DELIMITER_STOP_WORDS = frozenset(
    {
        "INTO",
        "WITH",
        "POINTER",
        "TALLYING",
        "ON",
        "NOT",
        "OVERFLOW",
        "DELIMITED",
        "END-STRING",
        "END-UNSTRING",
    }
)


def _next_is_delimiter(token_stream: ITokenStream) -> bool:
    """True when the next token can be a ``DELIMITED [BY]`` operand.

    ``BY`` is optional, so after ``DELIMITED`` (and after an optional
    ``BY``) the delimiter is only consumed when it really is an operand --
    a malformed ``DELIMITED INTO X`` must leave ``INTO`` for its own clause.
    """
    token = token_stream.peek()
    return bool(
        token
        and token.type in _DELIMITER_TOKEN_TYPES
        and _val(token) not in _DELIMITER_STOP_WORDS
        and not is_statement_boundary(token)
    )


def _consume_optional_keyword(token_stream: ITokenStream, keyword: str) -> bool:
    """Consume *keyword* if it is next on *token_stream*, skipping whitespace."""
    nxt = token_stream.peek()
    if nxt and _val(nxt) == keyword:
        token_stream.consume()
        skip_whitespace(token_stream)
        return True
    return False


def _at_clause_loop_end(
    token_stream: ITokenStream,
    token: Any,
    val: str,
    end_keyword: str,
    start_column: int | None,
) -> bool:
    """Consume a statement terminator or report a missing-period boundary."""
    if token.type == TokenType.PERIOD:
        token_stream.consume()
        return True
    if val == end_keyword:
        token_stream.consume()
        skip_whitespace(token_stream)
        consume_period(token_stream)
        return True
    if is_statement_boundary(token):
        # No period / END-* terminator before the next statement:
        # stop rather than swallow it (audit 2026-07-06 H2).
        return True
    if (
        token.type == TokenType.IDENTIFIER
        and looks_like_paragraph_boundary(token_stream)
        and looks_dedented_relative_to(token_stream, start_column)
    ):
        # A missing period followed by what looks like the next
        # paragraph/section header (H9): stop instead of folding or
        # discarding it. Disambiguated by indentation (Area A vs Area B) so
        # a wrapped continuation operand isn't misread as a boundary.
        warn_paragraph_boundary_swallowed(token_stream)
        return True
    return False


def _parse_pointer_clause(
    token_stream: ITokenStream, val: str, stmt: StringStatement | UnstringStatement
) -> None:
    """Parse ``[WITH] POINTER identifier``."""
    # ``WITH`` is optional: a bare ``POINTER I`` is the same clause.
    if val == "WITH":
        token_stream.consume()
        skip_whitespace(token_stream)
    if _consume_optional_keyword(token_stream, "POINTER"):
        pointer = _consume_operand(token_stream)
        if pointer is not None:
            stmt.set_pointer_variable(pointer)


def _parse_overflow_clause(
    token_stream: ITokenStream, val: str, stmt: StringStatement | UnstringStatement
) -> None:
    """Parse ``[ON] OVERFLOW`` or ``NOT [ON] OVERFLOW``."""
    token_stream.consume()
    skip_whitespace(token_stream)
    if val == "OVERFLOW":
        overflow_stmts = _parse_overflow_stmts(token_stream)
        if overflow_stmts:
            stmt.set_on_overflow_clause(overflow_stmts)
        return
    if val == "ON":
        if _consume_optional_keyword(token_stream, "OVERFLOW"):
            overflow_stmts = _parse_overflow_stmts(token_stream)
            if overflow_stmts:
                stmt.set_on_overflow_clause(overflow_stmts)
        return
    # NOT [ON] OVERFLOW
    _consume_optional_keyword(token_stream, "ON")
    if _consume_optional_keyword(token_stream, "OVERFLOW"):
        overflow_stmts = _parse_overflow_stmts(token_stream)
        if overflow_stmts:
            stmt.set_not_on_overflow_clause(overflow_stmts)


def _parse_string_delimited(token_stream: ITokenStream, stmt: StringStatement) -> None:
    """Parse ``DELIMITED [BY] delimiter`` for STRING."""
    token_stream.consume()
    skip_whitespace(token_stream)
    # ``BY`` is optional (``DELIMITED SIZE``, ``DELIMITED ","``).
    _consume_optional_keyword(token_stream, "BY")
    if _next_is_delimiter(token_stream):
        delimiter = _consume_operand(token_stream)
        if delimiter is not None:
            stmt.add_delimiter(delimiter)


def _parse_unstring_delimited(
    token_stream: ITokenStream, stmt: UnstringStatement
) -> None:
    """Parse ``DELIMITED [BY] [ALL] delim [OR [ALL] delim ...]``."""
    token_stream.consume()
    skip_whitespace(token_stream)
    # ``BY`` is optional (``DELIMITED "," OR ALL SPACE``).
    _consume_optional_keyword(token_stream, "BY")
    while True:
        is_all = _consume_optional_keyword(token_stream, "ALL")
        if not _next_is_delimiter(token_stream):
            break
        delimiter = _consume_operand(token_stream)
        if delimiter is None:
            break
        stmt.add_delimiter(delimiter, all_occurrences=is_all)
        skip_whitespace(token_stream)
        if not _consume_optional_keyword(token_stream, "OR"):
            break


def _parse_tallying_clause(token_stream: ITokenStream, stmt: UnstringStatement) -> None:
    """Parse ``TALLYING [IN] identifier``."""
    token_stream.consume()
    skip_whitespace(token_stream)
    # ``IN`` is optional: a bare ``TALLYING C`` is the same clause.
    _consume_optional_keyword(token_stream, "IN")
    tally = _consume_operand(token_stream)
    if tally is not None:
        stmt.set_tallying_variable(tally)


_STRING_OPERAND_TYPES = (
    TokenType.IDENTIFIER,
    TokenType.STRING_LITERAL,
    TokenType.NUMERIC_LITERAL,
    TokenType.FIGURATIVE_CONSTANT,
)

_UNSTRING_INTO_STOP_KEYWORDS = frozenset(
    {"WITH", "POINTER", "TALLYING", "ON", "OVERFLOW", "NOT", "END-UNSTRING"}
)


def _consume_optional_in_operand(token_stream: ITokenStream) -> str | None:
    """Consume the keyword, optional ``IN``, and operand for DELIMITER/COUNT."""
    token_stream.consume()
    skip_whitespace(token_stream)
    _consume_optional_keyword(token_stream, "IN")
    return _consume_operand(token_stream)


def _is_into_target_boundary(
    token_stream: ITokenStream, tgt: Any, reference_column: int | None
) -> bool:
    """True when *tgt* terminates an UNSTRING INTO target list."""
    if tgt.type == TokenType.PERIOD or _val(tgt) in _UNSTRING_INTO_STOP_KEYWORDS:
        return True
    if tgt.type == TokenType.IDENTIFIER and is_statement_boundary(tgt):
        # A following statement's verb that lexes as a plain IDENTIFIER
        # (e.g. PURGE/RAISE/RESUME) must not be folded into the INTO target list.
        return True
    return (
        tgt.type == TokenType.IDENTIFIER
        and looks_like_paragraph_boundary(token_stream)
        and looks_dedented_relative_to(token_stream, reference_column)
    )


class StringStatementParser(IStatementParser):
    """Parser for STRING statements.

    Syntax:
        STRING source-1 [DELIMITED BY delim-1] ...
            INTO target
            [WITH POINTER pointer-var]
            [ON OVERFLOW statements]
            [NOT ON OVERFLOW statements]
        [END-STRING]
    """

    def matches(self, token_stream: ITokenStream) -> bool:
        return matches_keyword(token_stream, TokenType.STRING, "STRING")

    def parse(
        self, token_stream: ITokenStream, context: Any | None = None
    ) -> StringStatement:
        start = token_stream.consume()
        stmt = StringStatement(token_location(start))
        start_column = token_column(start)
        skip_whitespace(token_stream)

        while not token_stream.is_empty():
            token = token_stream.peek()
            if not token:
                break
            val = _val(token)
            if _at_clause_loop_end(
                token_stream, token, val, "END-STRING", start_column
            ):
                break
            if not self._parse_clause(token_stream, token, val, stmt):
                break
            skip_whitespace(token_stream)
            if _handler_ended_sentence(token_stream):
                break

        return stmt

    @staticmethod
    def _parse_clause(
        token_stream: ITokenStream,
        token: Any,
        val: str,
        stmt: StringStatement,
    ) -> bool:
        """Consume one STRING clause or operand; False to stop the loop."""
        if val == "DELIMITED":
            _parse_string_delimited(token_stream, stmt)
        elif val == "INTO":
            token_stream.consume()
            skip_whitespace(token_stream)
            target = _consume_operand(token_stream)
            if target is not None:
                stmt.set_into_target(target)
        elif val in ("WITH", "POINTER"):
            _parse_pointer_clause(token_stream, val, stmt)
        elif val in ("ON", "NOT") and not _starts_overflow_phrase(token_stream):
            # An enclosing statement's phrase (``NOT AT END``, ``NOT ON
            # EXCEPTION``, ...): this statement ends here.
            return False
        elif val in ("ON", "NOT", "OVERFLOW"):
            _parse_overflow_clause(token_stream, val, stmt)
        elif token.type in _STRING_OPERAND_TYPES:
            operand = _consume_operand(token_stream)
            if operand is not None:
                stmt.add_operand(operand)
        else:
            token_stream.consume()
        return True


class UnstringStatementParser(IStatementParser):
    """Parser for UNSTRING statements.

    Syntax:
        UNSTRING source DELIMITED BY [ALL] delim [OR [ALL] delim] ...
            INTO target-1 [DELIMITER IN d1] [COUNT IN c1] ...
            [WITH POINTER pointer-var]
            [TALLYING IN tally-var]
            [ON OVERFLOW statements]
            [NOT ON OVERFLOW statements]
        [END-UNSTRING]
    """

    def matches(self, token_stream: ITokenStream) -> bool:
        return matches_keyword(token_stream, TokenType.UNSTRING, "UNSTRING")

    def parse(
        self, token_stream: ITokenStream, context: Any | None = None
    ) -> UnstringStatement:
        start = token_stream.consume()
        stmt = UnstringStatement(token_location(start))
        start_column = token_column(start)
        skip_whitespace(token_stream)

        # Source identifier (subscript / reference modification folded in)
        source = _consume_operand(token_stream)
        if source is not None:
            stmt.set_source(source)
        skip_whitespace(token_stream)

        while not token_stream.is_empty():
            token = token_stream.peek()
            if not token:
                break
            val = _val(token)
            if _at_clause_loop_end(
                token_stream, token, val, "END-UNSTRING", start_column
            ):
                break
            if not self._parse_clause(token_stream, val, stmt, start_column):
                break
            skip_whitespace(token_stream)
            if _handler_ended_sentence(token_stream):
                break

        return stmt

    def _parse_clause(
        self,
        token_stream: ITokenStream,
        val: str,
        stmt: UnstringStatement,
        start_column: int | None,
    ) -> bool:
        """Consume one UNSTRING clause; False to stop the loop."""
        if val == "DELIMITED":
            _parse_unstring_delimited(token_stream, stmt)
        elif val == "INTO":
            token_stream.consume()
            skip_whitespace(token_stream)
            self._parse_into_targets(token_stream, stmt, start_column)
        elif val in ("WITH", "POINTER"):
            _parse_pointer_clause(token_stream, val, stmt)
        elif val == "TALLYING":
            _parse_tallying_clause(token_stream, stmt)
        elif val in ("ON", "NOT") and not _starts_overflow_phrase(token_stream):
            # An enclosing statement's phrase (``NOT AT END``, ``NOT ON
            # EXCEPTION``, ...): this statement ends here.
            return False
        elif val in ("ON", "NOT", "OVERFLOW"):
            _parse_overflow_clause(token_stream, val, stmt)
        else:
            token_stream.consume()
        return True

    @staticmethod
    def _parse_into_targets(
        token_stream: ITokenStream,
        stmt: UnstringStatement,
        reference_column: int | None = None,
    ) -> None:
        """Parse INTO target-1 [DELIMITER IN d1] [COUNT IN c1] ..."""
        current_target: str | None = None
        current_delim_var: str | None = None
        current_count_var: str | None = None

        while not token_stream.is_empty():
            tgt = token_stream.peek()
            if not tgt or _is_into_target_boundary(token_stream, tgt, reference_column):
                break
            tval = _val(tgt)
            if tval == "DELIMITER":
                current_delim_var = _consume_optional_in_operand(token_stream)
            elif tval == "COUNT":
                current_count_var = _consume_optional_in_operand(token_stream)
            elif tgt.type in (TokenType.IDENTIFIER, TokenType.STRING_LITERAL):
                if current_target is not None:
                    stmt.add_into_target(
                        current_target, current_delim_var, current_count_var
                    )
                    current_delim_var = None
                    current_count_var = None
                current_target = _consume_operand(token_stream)
            elif tgt.type in SEPARATOR_TOKEN_TYPES:
                # A comma between INTO targets (normal COBOL style) is a
                # separator, not a terminator -- skip it and keep collecting
                # targets rather than ending the list here.
                token_stream.consume()
            else:
                break
            skip_whitespace(token_stream)

        # Flush last target
        if current_target is not None:
            stmt.add_into_target(current_target, current_delim_var, current_count_var)
