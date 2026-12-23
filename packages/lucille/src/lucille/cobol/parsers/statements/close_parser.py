"""Close statement parser implementing IStatementParser interface."""

from typing import Any

from lucille.cobol.parsers.statements._utils import (
    SEPARATOR_TOKEN_TYPES,
    create_statement,
    is_statement_boundary,
    looks_dedented_relative_to,
    looks_like_paragraph_boundary,
    matches_keyword,
    peek_past_noise,
    skip_whitespace,
    token_column,
    warn_paragraph_boundary_swallowed,
)

from ...frontend.interfaces import IStatementParser, ITokenStream
from ...lexer import TokenType
from ...models.statements import IOCloseStatement


def _removal_follows(token_stream: ITokenStream) -> bool:
    """True when the token after the current ``FOR`` is ``REMOVAL``."""
    nxt, _ = peek_past_noise(token_stream, 1)
    return bool(nxt and nxt.value and nxt.value.upper() == "REMOVAL")


class CloseStatementParser(IStatementParser):
    """Parser for CLOSE statements.

    Supports:
    - CLOSE file-name [REEL|UNIT|WITH NO REWIND|WITH LOCK]...
    """

    def matches(self, token_stream: ITokenStream) -> bool:
        return matches_keyword(token_stream, TokenType.CLOSE, "CLOSE")

    @staticmethod
    def _matches_option_word(token: Any, token_type: TokenType, word: str) -> bool:
        """True when *token* matches *token_type* or an IDENTIFIER spelling *word*."""
        return bool(
            token
            and (
                token.type == token_type
                or (
                    token.type == TokenType.IDENTIFIER
                    and token.value
                    and token.value.upper() == word
                )
            )
        )

    @classmethod
    def _parse_file_options(
        cls, token_stream: ITokenStream
    ) -> tuple[bool, bool, bool, bool, bool]:
        """Parse repeatable CLOSE per-file options: REEL, UNIT, NO REWIND, LOCK, FOR REMOVAL."""
        reel = False
        unit = False
        no_rewind = False
        with_lock = False
        for_removal = False

        # Parse per-file options. These can combine (e.g. REEL WITH NO
        # REWIND), so this must loop and keep applying options until
        # none match, rather than stopping after the first one.
        while True:
            token = token_stream.peek()
            if token and token.type == TokenType.REEL:
                reel = True
                token_stream.consume()
                skip_whitespace(token_stream)
            elif cls._matches_option_word(token, TokenType.UNIT, "UNIT"):
                unit = True
                token_stream.consume()
                skip_whitespace(token_stream)
            elif cls._matches_option_word(token, TokenType.WITH, "WITH"):
                # WITH is an optional prefix -- ``CLOSE F LOCK`` and
                # ``CLOSE F NO REWIND`` are equally standard (NIST
                # IX216A / OBSQ3A write both). Consume it and let the next
                # iteration pick up the option word itself.
                token_stream.consume()
                skip_whitespace(token_stream)
            elif cls._matches_option_word(token, TokenType.NO, "NO"):
                token_stream.consume()
                skip_whitespace(token_stream)
                # Consume REWIND (lexer maps "REWIND" to TokenType.NO_REWIND)
                nxt = token_stream.peek()
                if cls._matches_option_word(nxt, TokenType.NO_REWIND, "REWIND"):
                    token_stream.consume()
                    skip_whitespace(token_stream)
                no_rewind = True
            elif cls._matches_option_word(token, TokenType.LOCK, "LOCK"):
                token_stream.consume()
                skip_whitespace(token_stream)
                with_lock = True
            elif (
                token
                and token.value
                and token.value.upper() == "FOR"
                and _removal_follows(token_stream)
            ):
                # ``CLOSE F REEL FOR REMOVAL`` -- the tape option that
                # goes with REEL/UNIT. Previously FOR and REMOVAL were
                # recorded as two more file names.
                token_stream.consume()  # FOR
                skip_whitespace(token_stream)
                token_stream.consume()  # REMOVAL
                skip_whitespace(token_stream)
                for_removal = True
            else:
                break

        return reel, unit, no_rewind, with_lock, for_removal

    def parse(
        self, token_stream: ITokenStream, context: Any | None = None
    ) -> IOCloseStatement:
        """Parse a CLOSE statement."""
        stmt, start_token = create_statement(token_stream, IOCloseStatement)
        start_column = token_column(start_token)

        skip_whitespace(token_stream)

        # Parse one or more file names with options
        while not token_stream.is_empty():
            token = token_stream.peek()
            if not token or token.type == TokenType.PERIOD:
                break
            if token.type in SEPARATOR_TOKEN_TYPES:
                # ``CLOSE F1, F2, F3`` (NIST SQ128A) -- separators between
                # file names are punctuation, not the end of the list.
                token_stream.consume()
                skip_whitespace(token_stream)
                continue
            # A following statement's verb that lexes as a plain IDENTIFIER
            # (e.g. PURGE/RAISE/RESUME have no dedicated TokenType) must not
            # be folded into the file-name list when CLOSE has no trailing
            # period.
            if token.type != TokenType.IDENTIFIER or is_statement_boundary(token):
                break
            # A missing period on this CLOSE followed by what looks like the
            # next paragraph/section header (H9): stop instead of folding it
            # into the file-name list. Disambiguated by indentation (Area A
            # vs Area B) so a file name that merely wraps onto its own
            # continuation line -- legitimate for any file in the list, not
            # just the first -- isn't misread as a boundary and dropped.
            if looks_like_paragraph_boundary(
                token_stream
            ) and looks_dedented_relative_to(token_stream, start_column):
                warn_paragraph_boundary_swallowed(token_stream)
                break

            file_name = token.value
            token_stream.consume()
            skip_whitespace(token_stream)

            reel, unit, no_rewind, with_lock, for_removal = self._parse_file_options(
                token_stream
            )
            stmt.add_file(
                file_name,
                reel=reel,
                unit=unit,
                no_rewind=no_rewind,
                with_lock=with_lock,
                for_removal=for_removal,
            )

        # Consume period if present
        token = token_stream.peek()
        if token and token.type == TokenType.PERIOD:
            token_stream.consume()

        return stmt
