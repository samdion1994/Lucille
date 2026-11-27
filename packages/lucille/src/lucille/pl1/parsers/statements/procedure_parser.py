"""PROCEDURE declaration parser for PL/1."""

from ...lexer import Token, TokenType
from ...models.ast_base import SourceLocation
from ...models.statements.misc import ProcedureDecl
from ._utils import parse_paren_list, raw_between


class ProcedureStatementParser:
    """Parses name : PROCEDURE/PROC [(params)] [options] statements."""

    def __init__(self, *, keep_raw: bool = True):
        self.keep_raw = keep_raw

    def parse_from_tokens(
        self,
        tokens: list[Token],
        pos: int,
        source: str,
    ) -> tuple[ProcedureDecl | None, int]:
        """Parse: name : PROCEDURE/PROC [(params)] [OPTIONS(...)] ... ;"""
        name_tok = tokens[pos]
        proc_start_offset = name_tok.offset
        pos += 1  # skip name
        pos += 1  # skip :
        pos += 1  # skip PROCEDURE/PROC

        params, pos = parse_paren_list(tokens, pos)

        # Collect options until semicolon or EOF
        options: list[str] = []
        _OPT_TYPES = {
            TokenType.OPTIONS,
            TokenType.RETURNS,
            TokenType.RECURSIVE,
            TokenType.REORDER,
            TokenType.EXTERNAL,
        }
        options_detail: dict[str, str | None] = {}
        while pos < len(tokens) and tokens[pos].type not in (
            TokenType.SEMICOLON,
            TokenType.EOF,
        ):
            if tokens[pos].type in _OPT_TYPES:
                keyword = tokens[pos].value.upper()
                options.append(keyword)
                argument, pos = _option_argument(tokens, pos + 1, source)
                options_detail[keyword] = argument
                continue
            pos += 1

        raw = (
            raw_between(source, proc_start_offset, tokens, pos) if self.keep_raw else ""
        )

        return (
            ProcedureDecl(
                SourceLocation(name_tok.line, name_tok.column),
                name=name_tok.value.upper(),
                parameters=params,
                options=options,
                options_detail=options_detail,
                raw_statement=raw,
            ),
            pos,
        )


def _option_argument(
    tokens: list[Token], pos: int, source: str
) -> tuple[str | None, int]:
    """Return the source text inside ``( ... )`` at *pos*, and the next pos.

    ``OPTIONS(MAIN, LINKAGE(SYSTEM))`` gives ``"MAIN, LINKAGE(SYSTEM)"``;
    an option keyword without parentheses gives ``None``.
    """
    if pos >= len(tokens) or tokens[pos].type != TokenType.LPAREN:
        return None, pos
    start = tokens[pos].offset + 1
    depth = 0
    while pos < len(tokens) and tokens[pos].type != TokenType.EOF:
        kind = tokens[pos].type
        if kind == TokenType.LPAREN:
            depth += 1
        elif kind == TokenType.RPAREN:
            depth -= 1
            if depth == 0:
                text = " ".join(source[start : tokens[pos].offset].split())
                return text.upper(), pos + 1
        elif kind == TokenType.SEMICOLON:
            break
        pos += 1
    return None, pos
