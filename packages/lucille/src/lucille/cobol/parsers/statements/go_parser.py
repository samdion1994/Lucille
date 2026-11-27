"""Go statement parser implementing IStatementParser interface."""

from typing import Any

from lucille.cobol.parsers.statements._utils import (
    SEPARATOR_TOKEN_TYPES,
    STATEMENT_KEYWORDS,
    consume_optional_qualifiers,
    consume_procedure_qualifier,
    get_parse_context,
    is_procedure_name_token,
    matches_keyword,
    report_parse_error,
    skip_whitespace,
)

from ...frontend.interfaces import IStatementParser, ITokenStream
from ...lexer import TokenType
from ...models.ast_base import SourceLocation
from ...models.statements import GoStatement


class GoStatementParser(IStatementParser):
    """Parser for GO (GO TO) statements using IStatementParser interface.

    GO statements transfer control to labeled paragraphs or sections.
    Syntax:
        GO TO paragraph-name
        GO TO paragraph-name ... DEPENDING [ON] variable

    Example:
        GO TO PARA-1.
        GO TO PARA-1 DEPENDING ON idx.
    """

    def matches(self, token_stream: ITokenStream) -> bool:
        """Check if next token is GO keyword.

        Args:
            token_stream: Token stream to check

        Returns:
            True if next token is GO, False otherwise
        """
        return matches_keyword(token_stream, TokenType.GO, "GO")

    def parse(
        self, token_stream: ITokenStream, context: Any | None = None
    ) -> GoStatement:
        """Parse a GO statement.

        Handles:
        - GO TO paragraph-name
        - GO TO paragraph-name DEPENDING ON variable

        Args:
            token_stream: Token stream positioned at GO keyword

        Returns:
            GoStatement with target paragraph and optional DEPENDING ON variable

        Raises:
            ValueError: If TO or target paragraph is missing
        """
        start_token = token_stream.consume()  # consume GO keyword
        context = get_parse_context(token_stream)
        # ``GO TO`` at the end of a line with the target on the next one is
        # ordinary fixed-format layout; without skipping layout tokens here
        # (and after TO below) the NEWLINE itself became the target name and
        # the real target was re-parsed as a phantom paragraph -- silently.
        skip_whitespace(token_stream)

        stmt = GoStatement(
            start_token.location
            if hasattr(start_token, "location")
            else SourceLocation(0, 0)
        )

        # Consume optional TO keyword — `GO label.` is valid IBM COBOL
        if token_stream.is_empty():
            report_parse_error(
                context, "GO statement requires a target paragraph", stmt.location
            )
            return stmt

        next_token = token_stream.peek()
        if not next_token or not next_token.value:
            report_parse_error(
                context, "GO statement requires a target paragraph", stmt.location
            )
            return stmt

        if next_token.value.upper() == "TO":
            token_stream.consume()  # consume optional TO
            skip_whitespace(token_stream)

        # Parse target paragraph name
        if token_stream.is_empty():
            report_parse_error(
                context, "GO statement requires a target paragraph", stmt.location
            )
            return stmt

        next_token = token_stream.peek()
        if not next_token or not next_token.value:
            report_parse_error(
                context, "GO statement requires a target paragraph", stmt.location
            )
            return stmt

        if next_token.type == TokenType.PERIOD:
            # ``GO TO.`` -- the COBOL-85 alterable GO, whose destination
            # is set at run time by an ALTER (NIST NC303M). It names no
            # procedure: taking the period as the target put a GOTO edge
            # to a node called "." in the flow graph.
            token_stream.consume()
            return stmt

        target_name = next_token.value

        stmt.set_target_paragraph(target_name)
        token_stream.consume()  # consume target name
        # ``GO TO PAR-3B IN QUAL-SECTION-1`` (NIST NC208A) -- see PERFORM.
        qualifier = consume_procedure_qualifier(token_stream)
        if qualifier:
            stmt.set_metadata("target_qualifier", qualifier)

        # Computed GO TO: several targets before DEPENDING ON. Historically
        # only the first target was kept and the rest — including the
        # DEPENDING ON variable — were silently skipped, turning a jump
        # table into an unconditional branch to the first label.
        #
        # Scan ahead WITHOUT consuming: additional identifiers are only
        # targets if a DEPENDING follows; otherwise they belong to the next
        # sentence (e.g. a paragraph name after a missing period) and must
        # be left in the stream.
        extra_targets: list[str] = []
        found_depending = False
        idx = 0
        while True:
            look = token_stream.peek(idx)
            if look is None:
                break
            if look.type.name in ("NEWLINE", "WHITESPACE", "COMMENT"):
                idx += 1
                continue
            if look.type in SEPARATOR_TOKEN_TYPES:
                # A comma between targets (`GO TO A, B DEPENDING ON X`) is a
                # separator, not a terminator -- keep scanning for DEPENDING,
                # mirroring the MOVE/SET parsers' comma handling.
                idx += 1
                continue
            look_upper = (look.value or "").upper()
            if look_upper == "DEPENDING":
                found_depending = True
                break
            if (
                not look.value
                or look_upper == "."
                or look_upper in STATEMENT_KEYWORDS
                or not is_procedure_name_token(look)
            ):
                break
            extra_targets.append(look.value)
            idx += 1

        if found_depending:
            consumed_targets = 0
            while consumed_targets < len(extra_targets):
                next_token = token_stream.peek()
                if next_token is None:
                    break
                if next_token.type.name in ("NEWLINE", "WHITESPACE", "COMMENT"):
                    token_stream.consume()
                    continue
                if next_token.type in SEPARATOR_TOKEN_TYPES:
                    # Separator between targets -- consume without counting
                    # it as (or recording it as) a target.
                    token_stream.consume()
                    continue
                stmt.add_target_paragraph(next_token.value)
                token_stream.consume()
                consumed_targets += 1
            # Position at the DEPENDING keyword (skip layout tokens and any
            # trailing separator comma)
            while not token_stream.is_empty():
                next_token = token_stream.peek()
                if next_token and (
                    next_token.type.name in ("NEWLINE", "WHITESPACE", "COMMENT")
                    or next_token.type in SEPARATOR_TOKEN_TYPES
                ):
                    token_stream.consume()
                    continue
                break

        # Check for DEPENDING ON clause
        self._parse_depending_on_clause(token_stream, stmt)

        # Consume period if present
        _t = token_stream.peek()
        if not token_stream.is_empty() and _t and _t.value == ".":
            token_stream.consume()

        return stmt

    def _parse_depending_on_clause(
        self, token_stream: ITokenStream, stmt: GoStatement
    ) -> None:
        """Parse the optional DEPENDING ON clause of a GO statement.

        Args:
            token_stream: Token stream positioned after target paragraph
            stmt: GoStatement to populate with DEPENDING ON variable
        """

        def _skip_layout() -> None:
            while not token_stream.is_empty():
                tok = token_stream.peek()
                if tok and tok.type.name in ("NEWLINE", "WHITESPACE", "COMMENT"):
                    token_stream.consume()
                    continue
                break

        # Check for DEPENDING keyword
        _skip_layout()
        if token_stream.is_empty():
            return

        next_token = token_stream.peek()
        if not next_token or not next_token.value:
            return
        if next_token.value.upper() != "DEPENDING":
            return

        # Consume DEPENDING keyword
        token_stream.consume()

        # ON is optional (``GO TO A B DEPENDING WS-X``, NIST NC102A). Returning
        # here when it was absent left the variable in the stream, where it
        # was re-parsed as a phantom paragraph and the jump table read as an
        # unconditional GO TO its first target.
        _skip_layout()
        if token_stream.is_empty():
            return

        next_token = token_stream.peek()
        if next_token and next_token.value and next_token.value.upper() == "ON":
            token_stream.consume()  # consume optional ON

        # Parse variable name
        _skip_layout()
        if token_stream.is_empty():
            return

        next_token = token_stream.peek()
        if not next_token:
            return

        var_name = next_token.value
        if var_name and var_name != ".":
            token_stream.consume()
            if next_token.type == TokenType.IDENTIFIER:
                # ``DEPENDING ON TBL-IDX (7)`` / ``... ON X OF Y``: fold the
                # subscript / qualifier chain in rather than stranding it.
                var_name = consume_optional_qualifiers(token_stream, var_name)
            stmt.set_depending_on_variable(var_name)
