"""ACCEPT statement parser implementing IStatementParser interface."""

from typing import Any

from ...frontend.interfaces import IStatementParser, ITokenStream
from ...lexer import TokenType
from ...models.statements import IOAcceptStatement
from ._utils import (
    collect_clause_stmts,
    consume_end_keyword_and_period,
    consume_optional_qualifiers,
    is_statement_boundary,
    matches_keyword,
    peek_past_noise,
    peek_value_upper,
    skip_statement_separators,
    skip_whitespace,
    token_location,
)


class AcceptStatementParser(IStatementParser):
    """Parser for ACCEPT statements.

    Syntax:
        ACCEPT identifier [FROM source]
        ACCEPT identifier FROM DATE/TIME/DAY/DAY-OF-WEEK
    """

    def matches(self, token_stream: ITokenStream) -> bool:
        return matches_keyword(token_stream, TokenType.ACCEPT, "ACCEPT")

    _EXTENDED_FLAG_SETTERS: dict[str, str] = {
        "SECURE": "set_secure",
        "NO-ECHO": "set_no_echo",
        "AUTO-SKIP": "set_auto_skip",
        "UPPER": "set_upper",
    }

    @staticmethod
    def _parse_from_clause(token_stream: ITokenStream, stmt: IOAcceptStatement) -> None:
        """Parse optional ``FROM source [format-words...]`` clause."""
        token = token_stream.peek()
        if not (
            token
            and (
                token.type == TokenType.FROM
                or (token.value and token.value.upper() == "FROM")
            )
        ):
            return
        token_stream.consume()
        skip_whitespace(token_stream)

        src = token_stream.peek()
        if not (
            src and src.type != TokenType.PERIOD and not is_statement_boundary(src)
        ):
            return
        token_stream.consume()
        from_parts = [src.value or ""]
        skip_whitespace(token_stream)
        # FROM ENVIRONMENT names the environment variable with a
        # following literal or identifier; capture it as the
        # statement's environment_name (contract field) instead of
        # dropping it (string literal) or folding it into
        # from_source (identifier).
        if (src.value or "").upper() == "ENVIRONMENT":
            name_tok = token_stream.peek()
            if (
                name_tok
                and name_tok.value
                and name_tok.type in (TokenType.STRING_LITERAL, TokenType.IDENTIFIER)
                and not is_statement_boundary(name_tok)
            ):
                token_stream.consume()
                stmt.set_environment_name(name_tok.value.strip("\"'"))
                skip_whitespace(token_stream)
        # Capture a trailing format phrase (e.g. ACCEPT x FROM DATE
        # YYYYMMDD / FROM DAY YYYYDDD). Without this the format word
        # was left in the stream and re-parsed as a phantom paragraph.
        nxt = token_stream.peek()
        while (
            nxt and nxt.type == TokenType.IDENTIFIER and not is_statement_boundary(nxt)
        ):
            token_stream.consume()
            from_parts.append(nxt.value or "")
            skip_whitespace(token_stream)
            nxt = token_stream.peek()
        stmt.set_from(" ".join(p for p in from_parts if p))

    @classmethod
    def _parse_extended_clauses(
        cls, token_stream: ITokenStream, stmt: IOAcceptStatement
    ) -> None:
        """Parse extended ACCEPT clauses: AT, SECURE, NO-ECHO, AUTO-SKIP, UPPER, TIMEOUT."""
        # Extended ACCEPT clauses (M3b): AT positioning, SECURE, NO-ECHO,
        # TIMEOUT, AUTO-SKIP, UPPER, optionally introduced by WITH and in
        # any order/combination (grammar shapes taken from
        # examples/cobol/shamrice/accept.cbl and accept-secure.cbl -- only
        # the combined-numeric AT form is handled here since that's the
        # only form confirmed in real ACCEPT usage; DISPLAY additionally
        # supports the AT LINE/COLUMN keyword form since DISPLAY's own
        # corpus usage is also 100% numeric and that form is speculative
        # IBM-grammar coverage there, not corpus-driven).
        while not token_stream.is_empty():
            token = token_stream.peek()
            if not token or token.type == TokenType.PERIOD:
                break
            if token.type == TokenType.WITH:
                token_stream.consume()
                skip_whitespace(token_stream)
                continue
            if token.type == TokenType.AT:
                token_stream.consume()
                skip_whitespace(token_stream)
                num = token_stream.peek()
                if num and num.value and num.value.isdigit():
                    token_stream.consume()
                    line, column = divmod(int(num.value), 100)
                    stmt.set_position(line, column)
                skip_whitespace(token_stream)
                continue
            if token.type == TokenType.IDENTIFIER and token.value:
                upper_value = token.value.upper()
                setter_name = cls._EXTENDED_FLAG_SETTERS.get(upper_value)
                if setter_name is not None:
                    token_stream.consume()
                    getattr(stmt, setter_name)(True)
                    skip_whitespace(token_stream)
                    continue
                if upper_value == "TIMEOUT":
                    token_stream.consume()
                    skip_whitespace(token_stream)
                    num = token_stream.peek()
                    if num and num.value and num.value.isdigit():
                        token_stream.consume()
                        stmt.set_timeout(int(num.value))
                    skip_whitespace(token_stream)
                    continue
            # Unrecognized clause token: stop rather than silently
            # consuming (matches the rest of this file's convention).
            break

    def parse(
        self, token_stream: ITokenStream, context: Any | None = None
    ) -> IOAcceptStatement:
        start = token_stream.consume()
        loc = token_location(start)
        stmt = IOAcceptStatement(loc)
        skip_whitespace(token_stream)

        # Target identifier. Guard against a missing operand: if the next
        # token already starts a new statement (no operand was given), do not
        # consume it as the target — that silently destroyed the following
        # statement's verb.
        token = token_stream.peek()
        if (
            token
            and token.type not in (TokenType.PERIOD, None)
            and not is_statement_boundary(token)
        ):
            token_stream.consume()
            target = token.value or ""
            if token.type == TokenType.IDENTIFIER:
                # ``ACCEPT TAB-ACCEPT (2)`` / ``ACCEPT X OF Y`` -- fold the
                # subscript / qualifier chain into the target.
                target = consume_optional_qualifiers(token_stream, target)
            stmt.set_target(target)

        # ``ACCEPT X, FROM DATE``: a separator is a space (#569).
        skip_statement_separators(token_stream)

        # Communication Module form: ``ACCEPT cd-name [MESSAGE] COUNT``
        # (MESSAGE is optional: NIST CM101M has ``ACCEPT CM-INQUE-1 COUNT``).
        if peek_value_upper(token_stream) in ("MESSAGE", "COUNT"):
            if peek_value_upper(token_stream) == "MESSAGE":
                token_stream.consume()
                skip_whitespace(token_stream)
            if peek_value_upper(token_stream) == "COUNT":
                token_stream.consume()
                skip_whitespace(token_stream)
            stmt.set_from("MESSAGE COUNT")

        self._parse_from_clause(token_stream, stmt)
        skip_whitespace(token_stream)
        self._parse_extended_clauses(token_stream, stmt)

        # Optional [ON] EXCEPTION / NOT [ON] EXCEPTION handlers (screen /
        # COBOL 2002 form). Previously the handler bodies escaped to the
        # enclosing paragraph as free-standing statements.
        skip_whitespace(token_stream)
        self._parse_exception_clauses(token_stream, stmt)

        consume_end_keyword_and_period(token_stream, "END-ACCEPT")
        return stmt

    @staticmethod
    def _parse_exception_clauses(
        token_stream: ITokenStream, stmt: IOAcceptStatement
    ) -> None:
        """Parse ``[ON] EXCEPTION stmts [NOT [ON] EXCEPTION stmts]``."""
        for negated in (False, True):
            skip_whitespace(token_stream)
            if negated:
                token = token_stream.peek()
                if not (token and token.type == TokenType.NOT):
                    return
                lookahead, idx = peek_past_noise(token_stream, 1)
                if lookahead and peek_value_upper(token_stream, idx) == "ON":
                    lookahead, _ = peek_past_noise(token_stream, idx + 1)
                if not (lookahead and (lookahead.value or "").upper() == "EXCEPTION"):
                    return
                token_stream.consume()  # NOT
                skip_whitespace(token_stream)
            if peek_value_upper(token_stream) == "ON":
                lookahead, _ = peek_past_noise(token_stream, 1)
                if not (lookahead and (lookahead.value or "").upper() == "EXCEPTION"):
                    return
                token_stream.consume()  # ON
                skip_whitespace(token_stream)
            if peek_value_upper(token_stream) != "EXCEPTION":
                return
            token_stream.consume()  # EXCEPTION
            clause = collect_clause_stmts(token_stream, {"END-ACCEPT"})
            if negated:
                stmt.set_not_on_exception_clause(clause)
            else:
                stmt.set_on_exception_clause(clause)
