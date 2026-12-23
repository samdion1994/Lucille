"""Move statement parser implementing IStatementParser interface."""

from typing import Any

from lucille.cobol.parsers.statements._utils import (
    SCOPE_TERMINATORS,
    SEPARATOR_TOKEN_TYPES,
    STATEMENT_KEYWORDS,
    STATEMENT_TOKEN_TYPES,
    consume_optional_qualifiers,
    get_parse_context,
    is_scope_word,
    join_source_parts,
    looks_dedented_relative_to,
    looks_like_paragraph_boundary,
    matches_keyword,
    report_parse_error,
    skip_whitespace,
    token_column,
    try_consume_keyword,
    warn_paragraph_boundary_swallowed,
)

from ..._literals import quote_literal
from ...frontend.interfaces import IStatementParser, ITokenStream
from ...lexer import TokenType
from ...models.ast_base import SourceLocation
from ...models.statements import MoveStatement

# Union of the canonical statement-start sets (single source of truth in
# _utils.py — covers every registered statement verb, including EXEC/EXECUTE)
# with MOVE-specific clause/scope boundaries that aren't statement starts
# themselves (ELSE/WHEN/END-xxx, and the AT/INVALID/NOT clause-boundary
# keywords inside IO statement bodies). Without the canonical sets, a MOVE
# with no trailing period immediately followed by a statement type missing
# from a hand-rolled local list (e.g. EXEC SQL) would silently swallow that
# statement's leading tokens as bogus MOVE targets.
_STOP_TOKEN_TYPES: frozenset[TokenType] = STATEMENT_TOKEN_TYPES | frozenset(
    getattr(TokenType, name)
    for name in (
        "GO",
        "ELSE",
        "WHEN",
        "END_IF",
        "END_EVALUATE",
        "END_PERFORM",
        # Clause boundaries inside IO statements (AT END / INVALID KEY):
        # a MOVE in a clause body must not devour the next clause's keywords.
        "NOT",
        "INVALID",
        "AT",
    )
    if hasattr(TokenType, name)
)

_STOP_KEYWORDS: frozenset[str] = STATEMENT_KEYWORDS | frozenset(
    {
        "END-MOVE",
        "ON",
        "RETURNING",
        "GIVING",
        "END-IF",
        "ELSE",
        "THEN",
    }
)


def _is_stop_token(token: Any) -> bool:
    """True when *token* starts another statement or closes an enclosing clause/scope."""
    if token.type in _STOP_TOKEN_TYPES:
        return True
    if token.type == TokenType.IDENTIFIER and token.value:
        val_upper = token.value.upper()
        return (
            val_upper in _STOP_KEYWORDS
            or (val_upper in SCOPE_TERMINATORS and val_upper != "END-MOVE")
            or is_scope_word(val_upper)
        )
    return False


class MoveStatementParser(IStatementParser):
    """Parser for MOVE statements using IStatementParser interface.

    Supports:
    - MOVE source TO target [target]*
    - MOVE CORRESPONDING source TO target
    """

    def matches(self, token_stream: ITokenStream) -> bool:
        return matches_keyword(token_stream, TokenType.MOVE, "MOVE")

    @staticmethod
    def _is_target_stop(
        token_stream: ITokenStream, token: Any, start_column: int | None
    ) -> bool:
        """True when *token* terminates MOVE target collection without consumption."""
        # Stop at keywords - check by TokenType first
        if token.type in _STOP_TOKEN_TYPES:
            return True
        if token.type != TokenType.IDENTIFIER:
            return False
        # Also check for keywords by value for non-statement types
        if token.value:
            val_upper = token.value.upper()
            if (
                val_upper in _STOP_KEYWORDS
                or val_upper in SCOPE_TERMINATORS
                or is_scope_word(val_upper)
            ):
                return True
        # A missing period on this MOVE followed by what looks like the
        # next paragraph/section header (H9): stop instead of folding it
        # into the target list. That heuristic alone over-fires: COBOL's
        # MOVE grammar guarantees an operand immediately follows TO (and
        # any target after it may just as legitimately wrap onto its own
        # continuation line), so a perfectly ordinary line-wrapped target
        # (`MOVE A TO\n    B.` or `MOVE A TO B\n    C.`) was misread as a
        # new paragraph whenever the wrapped name wasn't in
        # known_data_names -- e.g. declared via an unexpanded COPY member
        # -- dropping that target instead of collecting it (or, for the
        # first target, leaving the MOVE with none at all and a spurious
        # "requires at least one target after TO" error). Disambiguated
        # by indentation, for every target position, not just the first:
        # a genuine paragraph/section header is dedented back to Area A
        # relative to the MOVE statement's own column, whereas a wrapped
        # continuation-line operand stays at or deeper than it (Area B).
        # A truly missing target immediately followed by a real, dedented
        # next paragraph is therefore still caught here instead of being
        # silently absorbed as the MOVE's target.
        if looks_like_paragraph_boundary(token_stream) and looks_dedented_relative_to(
            token_stream, start_column
        ):
            warn_paragraph_boundary_swallowed(token_stream)
            return True
        return False

    @classmethod
    def _collect_targets(
        cls,
        token_stream: ITokenStream,
        stmt: MoveStatement,
        start_column: int | None,
    ) -> int:
        """Collect all receiving fields after ``TO`` and return how many were found."""
        target_count = 0
        while not token_stream.is_empty():
            skip_whitespace(token_stream)
            token = token_stream.peek()

            if not token or token.type == TokenType.PERIOD:
                if token and token.type == TokenType.PERIOD:
                    token_stream.consume()
                break

            if cls._is_target_stop(token_stream, token, start_column):
                break

            # Parse target - only collect IDENTIFIERs. A trailing
            # ``(subscript[, subscript]...)`` group (e.g. a table reference
            # like ``TBL (3, 5, 2)``) and/or an ``OF``/``IN`` qualifier chain
            # (e.g. ``QUAL OF GROUP-A``) is folded into the target string via
            # consume_optional_qualifiers, matching how ADD/SUBTRACT/COMPUTE
            # targets and the arithmetic GIVING clause already do -- without
            # this, a qualified target's OF/IN keyword falls to the `else`
            # branch below and is silently skipped, and the qualifier name
            # then loops back around and is collected as a spurious
            # *separate* target instead of completing this one (the same
            # bug class the arithmetic verbs' addend list had).
            if token.type == TokenType.IDENTIFIER:
                value = token.value or ""
                token_stream.consume()
                target_name = consume_optional_qualifiers(token_stream, value)
                if target_name:
                    stmt.add_target(target_name)
                target_count += 1
            elif token.type in SEPARATOR_TOKEN_TYPES:
                # ``MOVE A TO B, C`` -- a separator between targets.
                token_stream.consume()
            else:
                # Anything else ends the target list. This used to consume
                # the token silently, which swallowed the enclosing clause's
                # own keywords (``RECEIVE ... NO DATA MOVE A TO B WITH DATA
                # ...`` lost ``WITH DATA`` and folded the next handler body
                # into this one) with no error and no warning. Leaving the
                # token in the stream lets the caller either claim it as its
                # clause or report it as unparsed content.
                break
        return target_count

    def parse(
        self, token_stream: ITokenStream, context: Any | None = None
    ) -> MoveStatement:
        """Parse a MOVE statement."""
        start_token = token_stream.consume()
        start_column = token_column(start_token)
        stmt = MoveStatement(
            start_token.location if start_token else SourceLocation(0, 0)
        )
        context = get_parse_context(token_stream)

        # Skip whitespace
        skip_whitespace(token_stream)

        # Check for CORRESPONDING or CORR
        token = token_stream.peek()
        if (
            token
            and token.type == TokenType.IDENTIFIER
            and token.value
            and token.value.upper() in ("CORRESPONDING", "CORR")
        ):
            stmt.set_corresponding(True)
            token_stream.consume()
            skip_whitespace(token_stream)

        # Parse source operand
        source = self._parse_source(token_stream)
        stmt.set_source(source)

        skip_whitespace(token_stream)

        # `MOVE TO A` / `MOVE CORRESPONDING TO REC`: TO with nothing before
        # it is a MOVE from nothing (#98). The targets are still collected.
        missing_source = False
        if not source:
            nxt = token_stream.peek()
            if nxt is not None and (
                nxt.type == TokenType.TO or (nxt.value or "").upper() == "TO"
            ):
                missing_source = True
                report_parse_error(
                    context,
                    "MOVE statement requires a source before TO",
                    stmt.location,
                )

        # Expect TO keyword. Its absence (e.g. `MOVE A` or `MOVE A B.`) is a
        # syntax error — COBOL requires TO between the source and its targets.
        if not try_consume_keyword(token_stream, TokenType.TO, "TO"):
            report_parse_error(
                context,
                "MOVE statement requires TO before its target(s)",
                stmt.location,
            )
            return stmt

        skip_whitespace(token_stream)

        # Parse targets - only collect one target unless we have more TO keywords
        target_count = self._collect_targets(token_stream, stmt, start_column)

        # A MOVE that reached TO but collected no receiving field (e.g.
        # `MOVE A TO.` or a stream truncated right after TO) is invalid;
        # `MOVE TO.` was already reported once, for its missing source.
        if target_count == 0 and not missing_source:
            report_parse_error(
                context,
                "MOVE statement requires at least one target after TO",
                stmt.location,
            )

        return stmt

    @staticmethod
    def _is_source_terminator(token: Any) -> bool:
        """True when *token* ends a MOVE source operand at paren depth 0."""
        if token.type in (TokenType.TO, TokenType.PERIOD):
            return True
        if (
            token.type == TokenType.IDENTIFIER
            and token.value
            and token.value.upper() == "TO"
        ):
            return True
        return _is_stop_token(token)

    def _parse_source(self, token_stream: ITokenStream) -> str:
        """Parse source operand until TO keyword is found."""
        source_parts = []
        paren_depth = 0

        while not token_stream.is_empty():
            skip_whitespace(token_stream)
            token = token_stream.peek()

            if not token:
                break

            if paren_depth == 0 and self._is_source_terminator(token):
                break

            # Handle parentheses
            if token.type == TokenType.LEFT_PAREN:
                paren_depth += 1
            elif token.type == TokenType.RIGHT_PAREN:
                paren_depth = max(0, paren_depth - 1)

            # ``MOVE 'ABC', TO X``: a separator comma / semicolon outside
            # parentheses is a space, not part of the source (#569). Inside
            # them it separates a function's arguments and is kept.
            if paren_depth == 0 and token.type in SEPARATOR_TOKEN_TYPES:
                token_stream.consume()
                continue

            # Get token value. A typed literal (X"41", Z"...", N"...")
            # keeps its original prefixed text in raw_value -- re-quoting
            # only the content would silently turn the one-byte hex literal
            # X"41" into the two-character text literal "41".
            if token.type == TokenType.STRING_LITERAL:
                if token.raw_value:
                    source_parts.append(token.raw_value)
                else:
                    source_parts.append(quote_literal(token.value))
            elif token.value:
                source_parts.append(token.value)

            token_stream.consume()

        return join_source_parts(source_parts)
