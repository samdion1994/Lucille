"""ENTRY statement parser for PL/1."""

from ...lexer import Token, TokenType
from ...models.ast_base import SourceLocation
from ...models.statements.misc import EntryStatement
from ._utils import parse_paren_list, raw_between
from .call_parser import KEYWORD_TYPES


class EntryStatementParser:
    """Parses ENTRY name [(params)] statements."""

    def __init__(self, *, keep_raw: bool = True):
        self.keep_raw = keep_raw

    def parse_labelled_from_tokens(
        self,
        tokens: list[Token],
        pos: int,
        source: str,
    ) -> tuple[EntryStatement | None, int]:
        """Parse a real PL/I secondary entry point: ``NAME: ENTRY [(params)];``

        *pos* is the index of the label identifier, the way
        ``ProcedureStatementParser`` takes ``NAME: PROCEDURE``. This is the
        only form the language actually has — the entry's name is a label
        prefix, never a word after the keyword. PL/I has no reserved words,
        so a keyword such as ``OPTIONS`` is a valid label too.
        """
        name_tok = tokens[pos]
        if pos + 2 >= len(tokens):
            return None, pos
        if (
            (
                name_tok.type != TokenType.IDENTIFIER
                and name_tok.type not in KEYWORD_TYPES
            )
            or tokens[pos + 1].type != TokenType.COLON
            or tokens[pos + 2].type != TokenType.ENTRY
        ):
            return None, pos

        pos += 3  # past NAME : ENTRY
        params, pos = parse_paren_list(tokens, pos)
        pos = _skip_to_statement_end(tokens, pos)
        raw = raw_between(source, name_tok.offset, tokens, pos) if self.keep_raw else ""

        return (
            EntryStatement(
                SourceLocation(name_tok.line, name_tok.column),
                name=name_tok.value.upper(),
                parameters=params,
                raw_statement=raw,
            ),
            pos,
        )

    def parse_from_tokens(
        self,
        tokens: list[Token],
        pos: int,
        source: str,
    ) -> tuple[EntryStatement | None, int]:
        """Parse the keyword-first form: ``ENTRY name [(params)] ;``

        Not PL/I syntax — kept because the parser has always accepted it — so
        it is only ever read at the start of a statement. Anywhere else the
        ``ENTRY`` keyword is a DECLARE *attribute* (``DCL FOO ENTRY VARIABLE;``,
        ``DCL FOO ENTRY LIMITED EXTERNAL;``), and taking the word after it as
        an entry-point name invented entry points called ``VARIABLE`` and
        ``LIMITED`` — which then suppressed any real ``CALL`` to a program of
        that name, since the walker filters calls that resolve to a local
        entry point. The caller enforces the statement-start rule; see
        ``PL1Parser._starts_statement``.
        """
        entry_tok = tokens[pos]
        pos += 1  # skip ENTRY

        if pos >= len(tokens):
            return None, pos

        name_tok = tokens[pos]
        if name_tok.type != TokenType.IDENTIFIER:
            return None, pos
        pos += 1

        params, pos = parse_paren_list(tokens, pos)
        pos = _skip_to_statement_end(tokens, pos)
        raw = (
            raw_between(source, entry_tok.offset, tokens, pos) if self.keep_raw else ""
        )

        return (
            EntryStatement(
                SourceLocation(entry_tok.line, entry_tok.column),
                name=name_tok.value.upper(),
                parameters=params,
                raw_statement=raw,
            ),
            pos,
        )


def _skip_to_statement_end(tokens: list[Token], pos: int) -> int:
    """Advance past ENTRY header options (RETURNS/OPTIONS/...) to ``;`` or EOF."""
    while pos < len(tokens) and tokens[pos].type not in (
        TokenType.SEMICOLON,
        TokenType.EOF,
    ):
        pos += 1
    return pos
