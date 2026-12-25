"""XML/JSON GENERATE and PARSE statement parser (IBM Enterprise COBOL).

Before this parser existed, the leading ``XML``/``JSON`` keyword was silently
consumed by the unknown-statement skip and the remaining ``GENERATE dest FROM
src`` mis-parsed as a Report Writer :class:`GenerateStatement` — a wrong node
with ``errors=0``. This parser captures the construct faithfully: verb,
action, primary operands, the raw text of any trailing clauses, and --
since 2026-09-02 -- structured ``PROCESSING PROCEDURE`` fields plus real
``[ON] EXCEPTION`` / ``NOT [ON] EXCEPTION`` handler bodies (previously
flattened into the clause text, which hid every statement inside them from
``get_all_statements()`` and from any nested-body walk).
"""

from typing import Any

from lucille.cobol.parsers.statements._utils import (
    collect_clause_stmts,
    consume_end_keyword_and_period,
    consume_optional_qualifiers,
    consume_procedure_qualifier,
    get_parse_context,
    is_statement_boundary,
    is_top_level_statement,
    peek_past_noise,
    peek_token,
    peek_value_upper,
    report_parse_error,
    skip_whitespace,
    starts_negative_handler_phrase,
)

from ...frontend.interfaces import IStatementParser, ITokenStream
from ...lexer import Token, TokenType
from ...models.ast_base import SourceLocation
from ...models.statements import XmlJsonStatement

#: Clause words of XML/JSON GENERATE/PARSE that also happen to be statement
#: or control-flow keywords elsewhere (``SUPPRESS`` is the Report Writer verb,
#: ``WHEN`` closes an EVALUATE arm) -- inside this construct they continue
#: the clause region and must not end it. ``WHEN`` is only a continuation
#: after ``SUPPRESS`` (``SUPPRESS WHEN SPACES`` / ``EVERY NUMERIC ... WHEN
#: ZERO``); elsewhere it still closes an enclosing EVALUATE arm.
_CLAUSE_CONTINUATION_WORDS = frozenset({"SUPPRESS", "NOT", "ON"})
_SUPPRESS_CONTINUATION_WORDS = frozenset({"WHEN"})

#: The words that may follow ``JSON`` in a CONVERTING phrase
#: (``CONVERTING item [TO|FROM] JSON BOOLEAN|DECIMAL``); a new JSON
#: statement has ``GENERATE`` / ``PARSE`` there instead.
_JSON_CONVERSION_TYPES = frozenset({"BOOLEAN", "DECIMAL"})

#: The fixed vocabulary of the XML/JSON GENERATE/PARSE clauses. Any other
#: identifier in the clause region is a data name the statement references
#: (see :meth:`XmlJsonStatementParser._record_clause_items`).
_CLAUSE_VOCABULARY = frozenset(
    {
        "ALSO",
        "AND",
        "ARE",
        "ATTRIBUTE",
        "ATTRIBUTES",
        "BOOLEAN",
        "CONTENT",
        "CONVERTING",
        "COUNT",
        "DECIMAL",
        "DETAIL",
        "ELEMENT",
        "ENCODING",
        "EVERY",
        "EXCEPTION",
        "FILE",
        "HIGH-VALUE",
        "HIGH-VALUES",
        "IN",
        "INTO",
        "IS",
        "JSON",
        "LOW-VALUE",
        "LOW-VALUES",
        "NAME",
        "NAMESPACE",
        "NAMESPACE-PREFIX",
        "NATIONAL",
        "NONNUMERIC",
        "NOT",
        "NUMERIC",
        "OF",
        "OMITTED",
        "ON",
        "OR",
        "RETURNING",
        "SPACE",
        "SPACES",
        "SUPPRESS",
        "TO",
        "TYPE",
        "USING",
        "VALIDATING",
        "WHEN",
        "WITH",
        "XML-DECLARATION",
        "ZERO",
        "ZEROES",
        "ZEROS",
    }
)


class XmlJsonStatementParser(IStatementParser):
    """Parser for XML GENERATE / XML PARSE / JSON GENERATE / JSON PARSE.

    Syntax (simplified):
        XML GENERATE receiving FROM source [COUNT IN c] [WITH ENCODING ...]
            [ON EXCEPTION ...] [END-XML]
        XML PARSE source [PROCESSING PROCEDURE proc] [ON EXCEPTION ...]
            [END-XML]
        JSON GENERATE receiving FROM source [COUNT IN c] [NAME OF ...]
            [ON EXCEPTION ...] [END-JSON]
        JSON PARSE source INTO receiving [ON EXCEPTION ...] [END-JSON]

    The primary operands are modeled; trailing clauses are preserved
    verbatim in ``clause_text`` so no source content is silently dropped.
    ``PROCESSING PROCEDURE [IS] name [THRU name]`` is additionally captured
    as ``processing_procedure`` / ``processing_procedure_thru`` (it stays in
    ``clause_text`` too), and the ``[ON] EXCEPTION`` / ``NOT [ON] EXCEPTION``
    handler bodies are parsed into ``on_exception`` / ``not_on_exception``
    statement lists exactly like CALL and ACCEPT do.
    """

    _VERBS = ("XML", "JSON")
    _ACTIONS = ("GENERATE", "PARSE")

    def matches(self, token_stream: ITokenStream) -> bool:
        """True when the stream is at ``XML``/``JSON`` followed by an action."""
        token = peek_token(token_stream)
        if not token or not token.value or token.value.upper() not in self._VERBS:
            return False
        # Any number of layout tokens (a block of floating comment lines)
        # may sit between the verb and its action: a fixed lookahead lost
        # the statement past 5 of them (#32).
        nxt, _ = peek_past_noise(token_stream, 1)
        return nxt is not None and (nxt.value or "").upper() in self._ACTIONS

    @staticmethod
    def _parse_from_operand(
        token_stream: ITokenStream,
        stmt: XmlJsonStatement,
        context: Any,
        verb: str,
        location: SourceLocation,
    ) -> None:
        """Consume optional ``FROM source`` for XML/JSON GENERATE."""
        skip_whitespace(token_stream)
        nxt = peek_token(token_stream)
        if not (nxt and nxt.value and nxt.value.upper() == "FROM"):
            return
        token_stream.consume()  # FROM
        skip_whitespace(token_stream)
        src = peek_token(token_stream)
        if _is_operand(src):
            assert src is not None
            token_stream.consume()
            stmt.set_from_item(consume_optional_qualifiers(token_stream, src.value))
        else:
            report_parse_error(
                context,
                f"{verb} GENERATE requires a source item after FROM",
                location,
            )

    def _collect_clause_tokens(
        self,
        token_stream: ITokenStream,
        stmt: XmlJsonStatement,
        terminator: str,
        context: Any,
        location: SourceLocation,
    ) -> tuple[list[str], list[Token]]:
        """Collect non-handler clause tokens up to terminator, period, or handler."""
        # Preserve every non-handler clause up to the sentence period, the
        # END-XML/END-JSON scope terminator, or the first exception handler
        # (which is parsed structurally below, not kept as text).
        clause_parts: list[str] = []
        clause_tokens: list[Token] = []
        seen_suppress = False
        while not token_stream.is_empty():
            token = peek_token(token_stream)
            if token is None:
                break
            value = token.value or ""
            upper = value.upper()
            if upper == terminator or value == ".":
                # Both are consumed by consume_end_keyword_and_period below.
                break
            if token.type.name in ("NEWLINE", "WHITESPACE", "COMMENT"):
                token_stream.consume()
                continue
            if self._at_exception_handler(
                token_stream
            ) or starts_negative_handler_phrase(token_stream):
                break
            if upper in (
                "PROCESSING",
                "PROCEDURE",
            ) and self._consume_processing_procedure(
                token_stream, stmt, clause_parts, context, location
            ):
                continue
            # A new statement keyword ends the clause region -- unless it is
            # one of this construct's own clause words (SUPPRESS ..., NOT ON
            # EXCEPTION is handled above).
            is_clause_word = (
                upper in _CLAUSE_CONTINUATION_WORDS
                or (seen_suppress and upper in _SUPPRESS_CONTINUATION_WORDS)
                # CONVERTING item [TO] JSON BOOLEAN|DECIMAL (JSON GENERATE)
                # and CONVERTING item [FROM] JSON BOOLEAN (JSON PARSE),
                # Enterprise COBOL 6.3+: that JSON is the conversion type,
                # not the start of a new JSON statement.
                or (upper == "JSON" and self._is_json_type_word(token_stream))
            )
            if is_statement_boundary(token) and not is_clause_word:
                break
            if upper == "SUPPRESS":
                seen_suppress = True
            clause_parts.append(value)
            clause_tokens.append(token)
            token_stream.consume()
        return clause_parts, clause_tokens

    def parse(
        self, token_stream: ITokenStream, context: Any | None = None
    ) -> XmlJsonStatement:
        """Parse an XML/JSON GENERATE or PARSE statement."""
        start_pos = getattr(token_stream, "position", -1)
        start_token = token_stream.consume()  # XML | JSON
        context = get_parse_context(token_stream)
        verb = (start_token.value or "").upper()
        location = (
            start_token.location
            if hasattr(start_token, "location")
            else SourceLocation(0, 0)
        )

        skip_whitespace(token_stream)
        action_token = token_stream.consume()  # GENERATE | PARSE
        action = (action_token.value or "").upper() if action_token else ""

        stmt = XmlJsonStatement(verb, action, location)

        # Primary operand (receiving item for GENERATE, source for PARSE)
        skip_whitespace(token_stream)
        primary = peek_token(token_stream)
        if _is_operand(primary):
            assert primary is not None
            token_stream.consume()
            stmt.set_primary_operand(
                consume_optional_qualifiers(token_stream, primary.value)
            )
        else:
            report_parse_error(
                context,
                f"{verb} {action} requires an operand",
                location,
            )
            consume_end_keyword_and_period(token_stream, f"END-{verb}")
            return stmt

        # GENERATE: FROM source
        if action == "GENERATE":
            self._parse_from_operand(token_stream, stmt, context, verb, location)

        terminator = f"END-{verb}"
        clause_parts, clause_tokens = self._collect_clause_tokens(
            token_stream, stmt, terminator, context, location
        )

        if clause_parts:
            stmt.set_clause_text(" ".join(clause_parts))
        self._record_clause_items(clause_tokens, stmt)

        self._parse_exception_clauses(
            token_stream,
            stmt,
            terminator,
            top_level=is_top_level_statement(token_stream, start_pos),
        )
        consume_end_keyword_and_period(token_stream, terminator)
        return stmt

    @staticmethod
    def _is_json_type_word(token_stream: ITokenStream) -> bool:
        """True when the ``JSON`` at the head of the stream is CONVERTING's
        ``JSON BOOLEAN`` / ``JSON DECIMAL`` type, not a new JSON statement.

        Decided by the word after it rather than the one before: the
        ``TO`` / ``FROM`` in front is optional, and keying on ``TO`` alone
        (JSON GENERATE's form) cut JSON PARSE's ``FROM JSON BOOLEAN`` and
        both bare forms at ``JSON`` -- the rest, ``ON EXCEPTION`` included,
        was dropped and the handler's statements were hoisted into the
        paragraph as unconditional ones (#574)."""
        nxt, _ = peek_past_noise(token_stream, 1)
        return nxt is not None and (nxt.value or "").upper() in _JSON_CONVERSION_TYPES

    @staticmethod
    def _consume_clause_paren_group(
        tokens: list[Token], words: list[str], start: int
    ) -> tuple[list[str], int]:
        """Collect one balanced ``(...)`` group from *tokens* starting at *start*."""
        parts: list[str] = []
        depth = 0
        j = start
        while j < len(tokens):
            if tokens[j].type == TokenType.LEFT_PAREN:
                depth += 1
            elif tokens[j].type == TokenType.RIGHT_PAREN:
                depth -= 1
            parts.append(words[j])
            j += 1
            if depth == 0:
                break
        return parts, j

    @classmethod
    def _consume_clause_item_name(
        cls,
        tokens: list[Token],
        words: list[str],
        uppers: list[str],
        start: int,
    ) -> tuple[str, int]:
        """Collect an identifier plus any ``OF``/``IN`` qualifiers and subscripts."""
        parts = [words[start]]
        j = start + 1
        while j < len(tokens):
            if (
                uppers[j] in ("OF", "IN")
                and j + 1 < len(tokens)
                and tokens[j + 1].type == TokenType.IDENTIFIER
                and uppers[j + 1] not in _CLAUSE_VOCABULARY
            ):
                parts += [words[j], words[j + 1]]
                j += 2
                continue
            if tokens[j].type == TokenType.LEFT_PAREN:
                group, j = cls._consume_clause_paren_group(tokens, words, j)
                parts.extend(group)
                continue
            break
        return " ".join(parts), j

    @classmethod
    def _record_clause_items(cls, tokens: list[Token], stmt: XmlJsonStatement) -> None:
        """Record every data name the clause region references.

        ``COUNT [IN] x`` and JSON PARSE's ``INTO x`` are the items written;
        every other identifier outside :data:`_CLAUSE_VOCABULARY` -- a
        ``NAME OF`` / ``TYPE OF`` / ``SUPPRESS`` / ``CONVERTING`` subject, a
        ``NAMESPACE [IS] x`` -- is read. ``VALIDATING WITH FILE schema``
        names an XML-SCHEMA from SPECIAL-NAMES, not a data item, and is
        skipped. A trailing ``OF``/``IN`` qualifier chain or subscript folds
        into the name before it (``NAME OF CUST-ID OF ORDER-CUSTOMER``).
        Before 2026-09-28 none of these names left ``clause_text``, so
        unused-variables reported each of them as never referenced."""
        words = [(t.value or "") for t in tokens]
        uppers = [w.upper() for w in words]
        i = 0
        while i < len(tokens):
            if (
                tokens[i].type != TokenType.IDENTIFIER
                or uppers[i] in _CLAUSE_VOCABULARY
            ):
                i += 1
                continue
            prev = uppers[i - 1] if i >= 1 else ""
            prev2 = uppers[i - 2] if i >= 2 else ""
            name, i = cls._consume_clause_item_name(tokens, words, uppers, i)
            if prev == "FILE" and prev2 == "WITH":
                continue  # VALIDATING WITH FILE xml-schema-name: not a data item
            if prev == "COUNT" or (prev == "IN" and prev2 == "COUNT"):
                stmt.set_count_in(name)
            elif prev == "INTO":
                stmt.set_into_item(name)
            else:
                stmt.add_clause_item(name)

    @staticmethod
    def _at_exception_handler(token_stream: ITokenStream) -> bool:
        """True at ``[ON] EXCEPTION`` or ``NOT [ON] EXCEPTION`` (nothing
        consumed)."""
        token, idx = peek_past_noise(token_stream, 0)
        if token is None:
            return False
        if token.type == TokenType.NOT:
            token, idx = peek_past_noise(token_stream, idx + 1)
        if token is not None and (token.value or "").upper() == "ON":
            token, idx = peek_past_noise(token_stream, idx + 1)
        return token is not None and (token.value or "").upper() == "EXCEPTION"

    @staticmethod
    def _consume_processing_procedure(
        token_stream: ITokenStream,
        stmt: XmlJsonStatement,
        clause_parts: list[str],
        context: Any | None = None,
        location: SourceLocation | None = None,
    ) -> bool:
        """Consume ``[PROCESSING] PROCEDURE [IS] name [THRU|THROUGH name]``.

        Records the names on *stmt* and echoes the consumed words into
        *clause_parts* so ``clause_text`` keeps its historical content.
        A bare ``PROCEDURE IS name`` (PROCESSING left out) is accepted too:
        before 2026-10-14 it left the name in the operands and dead-code
        reported the procedure as never referenced. ``PROCESSING name``
        with the required PROCEDURE left out is an error, and the name is
        still taken as the procedure (#34). A missing procedure or THRU
        name is an error too; the sentence period is never taken as one
        (#33). Returns False (consuming nothing) when the stream is not
        actually at that clause."""
        first = peek_value_upper(token_stream)
        where = location or SourceLocation(0, 0)
        prefix = f"{stmt.verb} {stmt.action}"
        procedure_missing = False
        if first == "PROCESSING":
            nxt, _ = peek_past_noise(token_stream, 1)
            if nxt is None or (nxt.value or "").upper() != "PROCEDURE":
                if (stmt.verb, stmt.action) != ("XML", "PARSE"):
                    return False
                procedure_missing = True
                report_parse_error(
                    context,
                    f"{prefix}: PROCESSING must be followed by PROCEDURE",
                    where,
                )

        def take() -> str:
            skip_whitespace(token_stream)
            token = token_stream.consume()
            word = (token.value or "") if token else ""
            clause_parts.append(word)
            return word

        def next_word_upper() -> str:
            # The next word may sit on the following line, behind a NEWLINE
            # token, so look past layout noise rather than at peek(0).
            token, _ = peek_past_noise(token_stream, 0)
            return (token.value or "").upper() if token else ""

        if first == "PROCESSING":
            take()  # PROCESSING
        if not procedure_missing:
            take()  # PROCEDURE
        if next_word_upper() == "IS":
            take()
        skip_whitespace(token_stream)
        if not _is_operand(peek_token(token_stream)):
            report_parse_error(
                context, f"{prefix} requires a procedure name after PROCEDURE", where
            )
            return True

        name = take()
        _record_qualifier(token_stream, stmt, clause_parts, "processing_qualifier")
        thru: str | None = None
        if next_word_upper() in ("THRU", "THROUGH"):
            take()
            skip_whitespace(token_stream)
            if _is_operand(peek_token(token_stream)):
                thru = take()
                _record_qualifier(
                    token_stream, stmt, clause_parts, "processing_thru_qualifier"
                )
            else:
                report_parse_error(
                    context, f"{prefix} requires a procedure name after THRU", where
                )
        stmt.set_processing_procedure(name, thru)
        return True

    @staticmethod
    def _parse_exception_clauses(
        token_stream: ITokenStream,
        stmt: XmlJsonStatement,
        terminator: str,
        top_level: bool = False,
    ) -> None:
        """Parse ``[[ON] EXCEPTION stmts] [NOT [ON] EXCEPTION stmts]`` -- the
        same shape ``AcceptStatementParser._parse_exception_clauses``
        handles, stopping at this construct's own END-XML/END-JSON.

        Either handler may be written without the other: a ``NOT ON
        EXCEPTION`` with no ``ON EXCEPTION`` before it (IBM's JSON PARSE
        sample) used to be left unparsed, and its body became unconditional
        top-level statements."""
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
                if negated:
                    return
                if not top_level and not _closed_before_period(
                    token_stream, terminator
                ):
                    # Nested in another statement's body without its own
                    # END-XML/END-JSON: a lone NOT ON EXCEPTION may be the
                    # enclosing statement's (CALL ... ON EXCEPTION JSON
                    # GENERATE ... NOT ON EXCEPTION ... END-CALL), where this
                    # one may only be imperative.
                    return
                continue  # no ON EXCEPTION: a NOT ON EXCEPTION may follow alone
            token_stream.consume()  # EXCEPTION
            clause = collect_clause_stmts(token_stream, {terminator})
            if negated:
                stmt.set_not_on_exception_clause(clause)
            else:
                stmt.set_on_exception_clause(clause)


def _is_operand(token: Token | None) -> bool:
    """True when *token* can be an operand: not a statement boundary and not
    the separator period (``is_statement_boundary('.')`` is False)."""
    return (
        token is not None
        and bool(token.value)
        and token.type != TokenType.PERIOD
        and not is_statement_boundary(token)
    )


def _closed_before_period(token_stream: ITokenStream, terminator: str) -> bool:
    """True if *terminator* (END-XML / END-JSON) comes before the next period."""
    offset = 0
    while True:
        token = token_stream.peek(offset)
        if token is None or token.type == TokenType.PERIOD:
            return False
        if (token.value or "").upper() == terminator:
            return True
        offset += 1


__all__ = ["XmlJsonStatementParser"]


def _record_qualifier(
    token_stream: ITokenStream,
    stmt: XmlJsonStatement,
    clause_parts: list[str],
    key: str,
) -> None:
    """`name OF section` after a PROCESSING PROCEDURE name: the section is
    kept in `stmt.metadata[key]`, like PERFORM's `target_qualifier`."""
    section = consume_procedure_qualifier(token_stream)
    if section:
        clause_parts.extend(("OF", section))
        stmt.set_metadata(key, section)
