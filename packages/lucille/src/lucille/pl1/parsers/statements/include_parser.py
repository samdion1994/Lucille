"""Include directive parser for PL/1."""

from ...lexer import Token, TokenType
from ...models.ast_base import SourceLocation
from ...models.statements.misc import IncludeDirective
from ._utils import raw_between
from .call_parser import KEYWORD_TYPES


class IncludeStatementParser:
    """Parses %INCLUDE / %COPY directives."""

    def __init__(self, *, keep_raw: bool = True):
        self.keep_raw = keep_raw

    def parse_from_tokens(
        self,
        tokens: list[Token],
        pos: int,
        source: str,
    ) -> tuple[IncludeDirective | None, int]:
        """Parse one %INCLUDE statement and return its first member.

        Kept for callers that expect a single directive; a statement that
        names several members is fully covered by :meth:`parse_all_from_tokens`.
        """
        directives, pos = self.parse_all_from_tokens(tokens, pos, source)
        return (directives[0] if directives else None), pos

    def parse_all_from_tokens(
        self,
        tokens: list[Token],
        pos: int,
        source: str,
    ) -> tuple[list[IncludeDirective], int]:
        """Parse: %INCLUDE item [, item]... ;

        Each *item* is ``member``, ``lib(member)``, or a quoted name
        (``'member'`` / ``lib('member')``). Every item becomes its own
        :class:`IncludeDirective`, all sharing the statement's location and
        raw text.
        """
        inc_tok = tokens[pos]
        pos += 1  # skip %INCLUDE / %COPY

        items: list[tuple[str, str | None]] = []
        while pos < len(tokens):
            item, pos = self._parse_item(tokens, pos)
            if item is not None:
                items.append(item)
            else:
                pos = self._skip_to_separator(tokens, pos)
            if pos < len(tokens) and tokens[pos].type == TokenType.COMMA:
                pos += 1
                continue
            break

        if not items:
            return [], pos

        raw = raw_between(source, inc_tok.offset, tokens, pos) if self.keep_raw else ""
        location = SourceLocation(inc_tok.line, inc_tok.column)
        return [
            IncludeDirective(
                location, member_name=member, library=library, raw_statement=raw
            )
            for member, library in items
        ], pos

    @staticmethod
    def _member_name(token: Token) -> str | None:
        if token.type == TokenType.IDENTIFIER or token.type in KEYWORD_TYPES:
            return token.value.upper()
        if token.type == TokenType.STRING_LITERAL:
            return token.value.strip().upper() or None
        return None

    @staticmethod
    def _skip_to_separator(tokens: list[Token], pos: int, *, depth: int = 0) -> int:
        """Advance past a malformed item to the next top-level ``,``, ``;``, or EOF."""
        while pos < len(tokens):
            tok_type = tokens[pos].type
            if tok_type in (TokenType.SEMICOLON, TokenType.EOF):
                break
            if tok_type == TokenType.LPAREN:
                depth += 1
            elif tok_type == TokenType.RPAREN:
                depth = max(0, depth - 1)
            elif tok_type == TokenType.COMMA and depth == 0:
                break
            pos += 1
        return pos

    def _parse_item(
        self, tokens: list[Token], pos: int
    ) -> tuple[tuple[str, str | None] | None, int]:
        """Parse one ``member`` / ``lib(member)`` item starting at *pos*."""
        member = self._member_name(tokens[pos])
        if member is None:
            return None, pos
        pos += 1

        library = None
        if pos < len(tokens) and tokens[pos].type == TokenType.LPAREN:
            library = member
            pos += 1  # skip (
            inner = self._member_name(tokens[pos]) if pos < len(tokens) else None
            if inner is None:
                return None, self._skip_to_separator(tokens, pos, depth=1)
            member = inner
            pos += 1
            if pos < len(tokens) and tokens[pos].type == TokenType.RPAREN:
                pos += 1  # skip )
        return (member, library), pos
