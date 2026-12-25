"""CALL statement parser for PL/1."""

from ...lexer import _KEYWORDS, Token, TokenType
from ...models.ast_base import SourceLocation
from ...models.statements.base import NestingContext
from ...models.statements.call import CallStatement
from ._utils import parse_paren_items, raw_between


class CallStatementParser:
    """Parses CALL target [(args)] statements."""

    def __init__(self, *, keep_raw: bool = True):
        self.keep_raw = keep_raw

    def parse_from_tokens(
        self,
        tokens: list[Token],
        pos: int,
        source: str,
        ctx_stack: list[NestingContext],
    ) -> tuple[CallStatement | None, int]:
        """Parse: CALL target [(args)] ;"""
        call_tok = tokens[pos]
        pos += 1  # skip CALL

        if pos >= len(tokens):
            return None, pos

        target_tok = tokens[pos]

        # PL/I has no reserved words: an entry may be named CALL, END, ...
        if target_tok.type == TokenType.IDENTIFIER or target_tok.type in KEYWORD_TYPES:
            target = target_tok.value.upper()
            is_dynamic = False
            pos += 1
        elif target_tok.type == TokenType.STRING_LITERAL:
            target = target_tok.value.upper()
            is_dynamic = True
            pos += 1
        else:
            return None, pos

        # A locator- or structure-qualified entry variable (P->FN, X.Y):
        # the entry is only known at run time, so it is no program name.
        qualified, pos = _qualified_tail(tokens, pos)
        is_entry_variable = bool(qualified)
        if is_entry_variable:
            target += qualified
            is_dynamic = True

        items, pos = parse_paren_items(tokens, pos)
        raw = raw_between(source, call_tok.offset, tokens, pos) if self.keep_raw else ""

        return (
            CallStatement(
                SourceLocation(call_tok.line, call_tok.column),
                target=target,
                arguments=[text for text, _ in items],
                literal_arguments=[literal for _, literal in items],
                is_dynamic=is_dynamic,
                is_entry_variable=is_entry_variable,
                raw_statement=raw,
                nesting=list(ctx_stack),
            ),
            pos,
        )


#: Every keyword token type: any of them can also be an ordinary name.
KEYWORD_TYPES = frozenset(_KEYWORDS.values())


def _skip_subscript(tokens: list[Token], pos: int) -> int | None:
    """If *pos* starts a balanced ``(...)`` subscript, return index after ``)``."""
    if pos >= len(tokens) or tokens[pos].type != TokenType.LPAREN:
        return None
    depth = 0
    while pos < len(tokens):
        kind = tokens[pos].type
        if kind == TokenType.LPAREN:
            depth += 1
        elif kind == TokenType.RPAREN:
            depth -= 1
            if depth == 0:
                return pos + 1
        elif kind in (TokenType.SEMICOLON, TokenType.EOF):
            return None
        pos += 1
    return None


def _match_qualifier(tokens: list[Token], pos: int) -> tuple[str, int] | None:
    """Match a ``->name`` or ``.name`` qualifier starting at *pos*."""
    if pos >= len(tokens):
        return None
    tok = tokens[pos]
    if (
        tok.type == TokenType.UNKNOWN
        and tok.value == "-"
        and pos + 2 < len(tokens)
        and tokens[pos + 1].type == TokenType.UNKNOWN
        and tokens[pos + 1].value == ">"
        and _is_name(tokens[pos + 2])
    ):
        return "->" + tokens[pos + 2].value.upper(), pos + 3
    if (
        tok.type == TokenType.UNKNOWN
        and tok.value == "."
        and pos + 1 < len(tokens)
        and _is_name(tokens[pos + 1])
    ):
        return "." + tokens[pos + 1].value.upper(), pos + 2
    return None


def _qualified_tail(tokens: list[Token], pos: int) -> tuple[str, int]:
    """Consume ``->name`` / ``.name`` qualifiers after a CALL target, including
    subscripts before a qualifier (``ARR(1).FN``).

    The lexer has no token for ``-``, ``>`` or ``.``; each is an UNKNOWN
    token.
    """
    parts: list[str] = []
    while pos < len(tokens):
        qual = _match_qualifier(tokens, pos)
        if qual is not None:
            parts.append(qual[0])
            pos = qual[1]
            continue
        after_sub = _skip_subscript(tokens, pos)
        if after_sub is not None:
            qual = _match_qualifier(tokens, after_sub)
            if qual is not None:
                parts.append(qual[0])
                pos = qual[1]
                continue
        break
    return "".join(parts), pos


def _is_name(tok: Token) -> bool:
    return tok.type == TokenType.IDENTIFIER or tok.type in KEYWORD_TYPES
