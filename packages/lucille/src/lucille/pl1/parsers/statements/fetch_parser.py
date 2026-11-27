"""FETCH statement parser for PL/1."""

from ...lexer import Token, TokenType
from ...models.ast_base import SourceLocation
from ...models.statements.base import NestingContext
from ...models.statements.call import FetchStatement
from ._utils import raw_between
from .call_parser import KEYWORD_TYPES


class FetchStatementParser:
    """Parses FETCH target statements."""

    def __init__(self, *, keep_raw: bool = True):
        self.keep_raw = keep_raw

    def parse_from_tokens(
        self,
        tokens: list[Token],
        pos: int,
        source: str,
        ctx_stack: list[NestingContext],
    ) -> tuple[FetchStatement | None, int]:
        """Parse: FETCH target [TITLE('name')] ... ; and return its first entry.

        Kept for callers that expect a single statement; a FETCH that names
        several entries is fully covered by :meth:`parse_all_from_tokens`.
        """
        fetches, pos = self.parse_all_from_tokens(tokens, pos, source, ctx_stack)
        return (fetches[0] if fetches else None), pos

    def parse_all_from_tokens(
        self,
        tokens: list[Token],
        pos: int,
        source: str,
        ctx_stack: list[NestingContext],
    ) -> tuple[list[FetchStatement], int]:
        """Parse: FETCH entry [SET(ptr)] [TITLE(expr)] [, entry ...] ;

        Every entry becomes its own :class:`FetchStatement`, all sharing the
        statement's location, raw text and nesting.
        """
        fetch_tok = tokens[pos]
        pos += 1  # skip FETCH

        entries: list[tuple[str, str | None]] = []
        while pos < len(tokens):
            target_tok = tokens[pos]
            if not (
                target_tok.type in (TokenType.IDENTIFIER, TokenType.STRING_LITERAL)
                or target_tok.type in KEYWORD_TYPES
            ):
                break
            pos += 1
            entries.append((target_tok.value.upper(), _find_title(tokens, pos)))
            # Skip this entry's SET(...) / TITLE(...) options.
            depth = 0
            while pos < len(tokens):
                tok = tokens[pos]
                if tok.type in (TokenType.SEMICOLON, TokenType.EOF):
                    break
                if tok.type == TokenType.LPAREN:
                    depth += 1
                elif tok.type == TokenType.RPAREN:
                    depth -= 1
                elif tok.type == TokenType.COMMA and depth == 0:
                    break
                pos += 1
            if pos < len(tokens) and tokens[pos].type == TokenType.COMMA:
                pos += 1
                continue
            break

        raw = (
            raw_between(source, fetch_tok.offset, tokens, pos) if self.keep_raw else ""
        )
        location = SourceLocation(fetch_tok.line, fetch_tok.column)
        return [
            FetchStatement(
                location,
                target=target,
                raw_statement=raw,
                nesting=list(ctx_stack),
                title=title,
            )
            for target, title in entries
        ], pos


def _find_title(tokens: list[Token], pos: int) -> str | None:
    """Return the ``TITLE('name')`` value of the entry at *pos*, if any.

    Scans the options of this entry only: up to a top-level comma (the next
    entry of ``FETCH A, B TITLE(...)``) or the end of the statement. A TITLE
    whose argument is not a string literal names a variable whose value is
    only known at run time, so no title is reported.
    """
    depth = 0
    while pos < len(tokens):
        tok = tokens[pos]
        if tok.type in (TokenType.SEMICOLON, TokenType.EOF):
            return None
        if tok.type == TokenType.LPAREN:
            depth += 1
        elif tok.type == TokenType.RPAREN:
            depth -= 1
        elif tok.type == TokenType.COMMA and depth == 0:
            return None
        elif (
            depth == 0
            and tok.type == TokenType.IDENTIFIER
            and tok.value.upper() == "TITLE"
            and pos + 3 < len(tokens)
            and tokens[pos + 1].type == TokenType.LPAREN
            and tokens[pos + 2].type == TokenType.STRING_LITERAL
            and tokens[pos + 3].type == TokenType.RPAREN
        ):
            return tokens[pos + 2].value.strip().upper() or None
        pos += 1
    return None
