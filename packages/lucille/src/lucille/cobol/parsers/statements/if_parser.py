"""If statement parser implementing IStatementParser interface."""

from typing import Any

from lucille.cobol.parsers.statements._conditions import (
    COMPARISON_OPS,
    ConditionSymbols,
    build_condition_expression,
    condition_symbols,
    condition_token_text,
)
from lucille.cobol.parsers.statements._utils import (
    LITERAL_TOKEN_TYPES,
    STATEMENT_KEYWORDS,
    STATEMENT_TOKEN_TYPES,
    ends_at_paragraph_header,
    get_parse_context,
    is_bare_separator,
    is_parenthesized_name,
    keyword_upper,
    matches_keyword,
    paren_depth_after,
    report_parse_error,
    skip_statement_separators,
    skip_whitespace,
    token_column,
    try_parse_nested_statement,
)

from ...frontend.interfaces import IStatementParser, ITokenStream
from ...lexer import TokenType
from ...models.ast_base import SourceLocation
from ...models.statements import CobolExpression, IfStatement
from ...models.statements.base import ConditionalExpression, LogicalExpression

#: Resolved relational operators: a relation on one of them needs both
#: operands (class, sign and condition-name tests have only a subject).
_RELATIONAL_OPERATORS = frozenset(
    {
        "EQUAL",
        "NOT_EQUAL",
        "GREATER",
        "LESS",
        "GREATER_OR_EQUAL",
        "LESS_OR_EQUAL",
    }
)


def _has_incomplete_relation(expr: CobolExpression | None) -> bool:
    """True if *expr* holds a relation with an operand missing.

    The condition builder keeps ``IF X = THEN`` as a COMPARISON whose
    right operand is None rather than failing, so without this check an
    incomplete relation passed with no error (#38).
    """
    if isinstance(expr, LogicalExpression):
        return _has_incomplete_relation(
            expr.left_condition
        ) or _has_incomplete_relation(expr.right_condition)
    if isinstance(expr, ConditionalExpression):
        return expr.operator in _RELATIONAL_OPERATORS and (
            expr.left_operand in (None, "") or expr.right_operand in (None, "")
        )
    return False


def _copy_omitted_within(token_stream: ITokenStream, start: SourceLocation) -> bool:
    """True if an unexpanded COPY was stripped between *start* and the token
    the stream is at: the missing operand may be the copybook's text
    (NIST SM103A: ``IF WRK-DU-00001 =`` / ``COPY K3SML.``)."""
    omitted = getattr(token_stream, "omitted_source_lines", ())
    if not omitted:
        return False
    here = token_stream.peek()
    end_line = here.location.line if here is not None else None
    return any(
        first >= start.line and (end_line is None or first <= end_line)
        for first, _last in omitted
    )


class IfStatementParser(IStatementParser):
    """Parser for IF statements using IStatementParser interface."""

    def matches(self, token_stream: ITokenStream) -> bool:
        return matches_keyword(token_stream, TokenType.IF, "IF")

    def parse(
        self, token_stream: ITokenStream, context: Any | None = None
    ) -> IfStatement:
        """Parse an IF statement with nested statement support.

        Supports:
        - IF condition statement [ELSE statement] [END-IF]
        - IF condition THEN statement [ELSE statement] [END-IF]
        """
        start_token = token_stream.consume()
        stmt = IfStatement(
            start_token.location if start_token else SourceLocation(0, 0)
        )
        context = get_parse_context(token_stream)

        skip_whitespace(token_stream)

        # Parse condition tokens - stop at THEN or statement keyword
        condition_tokens: list[str] = []
        paren_depth = 0
        # The lexer's closing EOF token has an empty value, so the check
        # below ends the loop there and the stream never runs dry.
        while not token_stream.is_empty():  # pragma: no branch
            token = token_stream.peek()
            if not token or not token.value:
                break

            # Skip layout tokens (whitespace, end-of-line, continuation,
            # comments) so they never enter the condition token list. A
            # trailing "\n" would otherwise defeat the enclosing-paren strip in
            # _build_condition_expression (making tokens[-1] != ")"), and stray
            # tokens muddy operand strings for multi-line conditions.
            if token.type in (
                TokenType.WHITESPACE,
                TokenType.NEWLINE,
                TokenType.CONTINUATION,
                TokenType.COMMENT,
            ):
                token_stream.consume()
                continue
            # A separator comma/semicolon is a space (#386): ``IF X = 1,``
            # must not leave ``1 ,`` as the right operand.
            if is_bare_separator(token, paren_depth):
                token_stream.consume()
                continue

            token_upper = token.value.upper()
            # THEN / ELSE / END-IF only as words: IF X = "ELSE" compares
            # against a literal (the lexer strips its quotes).
            word = keyword_upper(token)

            # Stop at explicit THEN
            if word == "THEN":
                break

            # Stop at statement keywords (implicit THEN) -- but a literal
            # spelled like a verb (``IF X = "IF"``) is condition content.
            if (
                token.type not in LITERAL_TOKEN_TYPES
                and not is_parenthesized_name(token, paren_depth)
                and self._is_statement_keyword(token_upper)
            ):
                break
            # A legacy verb (EXHIBIT, EXAMINE, TRANSFORM, ...) is matched by
            # its token type, not its spelling (CORPUS-C15): the lexer keeps
            # that type only where the program does not declare the word as
            # a data name.
            if token.type in STATEMENT_TOKEN_TYPES:
                break

            # Stop at ELSE or END-IF
            if word in ("ELSE", "END-IF"):
                break

            # Stop at period
            if token.type == TokenType.PERIOD:
                break

            # The next paragraph's header after a missing period
            if ends_at_paragraph_header(token_stream, token_column(start_token)):
                break

            # Add token to condition
            paren_depth = paren_depth_after(token, paren_depth)
            condition_tokens.append(condition_token_text(token))
            token_stream.consume()

        # Create condition expression tree
        loc = start_token.location if start_token else SourceLocation(0, 0)
        if condition_tokens:
            condition_expr = self._build_condition_expression(
                condition_tokens, loc, symbols=condition_symbols(context)
            )
            if condition_expr:
                stmt.set_condition(condition_expr)
                if _has_incomplete_relation(
                    condition_expr
                ) and not _copy_omitted_within(token_stream, loc):
                    report_parse_error(
                        context,
                        "IF statement: relation condition is missing an operand",
                        loc,
                    )
            else:
                report_parse_error(
                    context,
                    "IF statement: could not parse condition expression",
                    loc,
                )
        else:
            report_parse_error(
                context,
                "IF statement requires a condition before the THEN branch",
                loc,
            )

        skip_whitespace(token_stream)

        # Skip explicit THEN keyword if present (EOF is always left)
        if not token_stream.is_empty():  # pragma: no branch
            token = token_stream.peek()
            if token and token.value and token.value.upper() == "THEN":
                token_stream.consume()
                skip_whitespace(token_stream)

        # Parse THEN branch statements until ELSE, END-IF, or period. The
        # lexer ends every stream with EOF, which no statement parser takes,
        # so the stream never runs dry inside these loops.
        while not token_stream.is_empty():
            skip_statement_separators(token_stream)

            if token_stream.is_empty():  # pragma: no cover - EOF is left
                break

            token = token_stream.peek()
            if not token:  # pragma: no cover - EOF is left
                break

            token_upper = token.value.upper() if token.value else ""

            # End of THEN branch at ELSE
            if token_upper == "ELSE":
                token_stream.consume()
                skip_whitespace(token_stream)
                break

            # End of IF statement at END-IF
            if token_upper == "END-IF":
                token_stream.consume()
                stmt.ended_by_end_if = True
                stmt.period_after_end_if = self._next_is_period(token_stream)
                self._try_consume_period(token_stream)
                return stmt

            # End of IF statement at period (when not in a multi-line block)
            if token.type == TokenType.PERIOD:
                token_stream.consume()
                return stmt

            # Try to parse nested statement
            nested_stmt = try_parse_nested_statement(token_stream)
            if nested_stmt:
                stmt.add_then_statement(nested_stmt)
                previous_token = self._previous_meaningful_token(token_stream)
                skip_whitespace(token_stream)
                if previous_token and previous_token.type == TokenType.PERIOD:
                    return stmt
            else:
                # Couldn't parse - stop trying to parse statements in this branch
                break

        # Parse ELSE branch statements until END-IF or period
        while not token_stream.is_empty():
            skip_statement_separators(token_stream)

            if token_stream.is_empty():  # pragma: no cover - EOF is left
                break

            token = token_stream.peek()
            if not token:  # pragma: no cover - EOF is left
                break

            token_upper = token.value.upper() if token.value else ""

            # End of IF statement at END-IF
            if token_upper == "END-IF":
                token_stream.consume()
                stmt.ended_by_end_if = True
                stmt.period_after_end_if = self._next_is_period(token_stream)
                self._try_consume_period(token_stream)
                return stmt

            # End of IF statement at period
            if token.type == TokenType.PERIOD:
                token_stream.consume()
                return stmt

            # Try to parse nested statement
            nested_stmt = try_parse_nested_statement(token_stream)
            if nested_stmt:
                stmt.add_else_statement(nested_stmt)
                previous_token = self._previous_meaningful_token(token_stream)
                skip_whitespace(token_stream)
                if previous_token and previous_token.type == TokenType.PERIOD:
                    return stmt
            else:
                # Couldn't parse - stop trying to parse statements in this branch
                break

        return stmt

    # Kept as a class attribute for backward compatibility; the canonical
    # table now lives in lucille.cobol.parsers.statements._conditions (M12).
    _COMPARISON_OPS = COMPARISON_OPS

    def _build_condition_expression(
        self,
        tokens: list[str],
        location: SourceLocation,
        *,
        symbols: ConditionSymbols | None = None,
    ) -> CobolExpression | None:
        """Convert a flat list of condition token strings into an expression tree.

        Delegates to the shared condition machinery in
        :mod:`lucille.cobol.parsers.statements._conditions`, which is also
        used by the PERFORM parser to decompose UNTIL conditions (M12).
        """
        return build_condition_expression(tokens, location, symbols=symbols)

    def _is_statement_keyword(self, token_upper: str) -> bool:
        """Check if token is a COBOL statement keyword."""
        return token_upper in STATEMENT_KEYWORDS

    def _try_consume_period(self, stream: ITokenStream) -> None:
        """Try to consume a period if present."""
        if not stream.is_empty():  # pragma: no branch - EOF is always left
            token = stream.peek()
            if token and token.type == TokenType.PERIOD:
                stream.consume()

    @staticmethod
    def _next_is_period(stream: ITokenStream) -> bool:
        """Whether the next non-whitespace token is the sentence's period."""
        offset = 0
        while True:
            token = stream.peek(offset)
            # EOF is not layout, so the scan stops there first.
            if token is None:  # pragma: no cover
                return False
            if token.type.name not in (
                "WHITESPACE",
                "COMMENT",
                "NEWLINE",
                "CONTINUATION",
            ):
                return bool(token.type == TokenType.PERIOD)
            offset += 1

    @staticmethod
    def _previous_meaningful_token(stream: ITokenStream) -> Any | None:
        """Return the last non-whitespace token consumed by the stream."""
        offset = -1
        while True:
            token = stream.peek(offset)
            if token is None:
                return None
            if token.type.name not in (
                "WHITESPACE",
                "COMMENT",
                "NEWLINE",
                "CONTINUATION",
            ):
                return token
            offset -= 1
