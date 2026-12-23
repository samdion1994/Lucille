"""Data-item clause parsing for the DATA DIVISION.

Collaborator of :class:`~lucille.cobol.parsers.divisions.data.DataDivisionParser`:
parses one data-description entry (``level-number data-name [clauses].``) and
each of its clauses (PICTURE, VALUE, USAGE, SIGN, SYNCHRONIZED, JUSTIFIED,
BLANK WHEN ZERO, EXTERNAL, GLOBAL, REDEFINES, OCCURS).
"""

import re
from collections.abc import Callable, Iterable
from typing import Any, ClassVar

from lucille.cobol._literals import quote_literal
from lucille.cobol._storage import FIXED_SIZE_USAGES, is_known_usage
from lucille.cobol.frontend.interfaces import ITokenStream
from lucille.cobol.lexer import Token, TokenType
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import CobolDataItem, OccursClause, PictureClause
from lucille.cobol.parsers.statements._utils import (
    UNRESERVED_KEYWORD_TYPES,
    peek_past_noise,
)

from ..._vocabulary import ZERO_WORDS

# Constants for COMP/COMPUTATIONAL usage keywords and token types.
# These appear in multiple parsing methods; keeping them in one place avoids
# duplication and makes adding new variants trivial.
_COMP_KEYWORDS: frozenset[str] = frozenset(
    {
        "COMP",
        "COMP-1",
        "COMP-2",
        "COMP-3",
        "COMP-4",
        "COMP-5",
        "COMPUTATIONAL",
        "COMPUTATIONAL-1",
        "COMPUTATIONAL-2",
        "COMPUTATIONAL-3",
        "COMPUTATIONAL-4",
        "COMPUTATIONAL-5",
        "BINARY",
        "PACKED-DECIMAL",
        # COBOL 2002 usages, which may also be written without the USAGE
        # keyword (``05 X BINARY-LONG.``), #524.
        "FLOAT-SHORT",
        "FLOAT-LONG",
        *FIXED_SIZE_USAGES,
    }
)

_COMP_TOKEN_TYPES: frozenset[TokenType] = frozenset(
    {
        TokenType.COMP_1,
        TokenType.COMP_2,
        TokenType.COMP_3,
        TokenType.COMP_4,
        TokenType.COMP_5,
    }
)

_POINTER_KEYWORDS: frozenset[str] = frozenset(
    {
        "POINTER",
        "POINTER-32",
        "POINTER-64",
        "PROCEDURE-POINTER",
        "FUNCTION-POINTER",
    }
)

# USAGE values with no token type of their own that may be written without
# the USAGE keyword. ``DISPLAY-1`` is a token type of its own
# (``TokenType.DISPLAY_1``) and is matched on that as well.
_BARE_USAGE_WORDS: frozenset[str] = frozenset({"NATIONAL", "UTF-8", "DISPLAY-1"})

# Words that can only be a (vendor) USAGE in clause position: they cannot be
# a clause keyword, and a data-name cannot follow the clauses of its entry.
_USAGE_SHAPED_RE = re.compile(
    r"^(?:COMP(?:UTATIONAL)?-[0-9A-Z]+|BINARY-[A-Z][A-Z0-9-]*|FLOAT-[A-Z][A-Z0-9-]*"
    r"|PROGRAM-POINTER)$"
)

# Hoisted out of _parse_picture_clause -- the union was being rebuilt on
# every iteration of that method's inner loop.
_PICTURE_TERMINATOR_KEYWORDS: frozenset[str] = frozenset(
    _COMP_KEYWORDS
    | _POINTER_KEYWORDS
    | {
        "VALUE",
        "USAGE",
        "OCCURS",
        "REDEFINES",
        "SIGN",
        # ``PIC S999 LEADING SEPARATE`` -- the SIGN word itself is optional
        # (NIST NC117A/NC118A), so the direction words must stop the
        # picture scan too, or they are glued into the pattern.
        "LEADING",
        "TRAILING",
        "SEPARATE",
        "SYNCHRONIZED",
        "SYNC",
        "JUSTIFIED",
        "JUST",
        "BLANK",
        "EXTERNAL",
        "GLOBAL",
        # Enterprise COBOL 6.x clauses that may follow a PICTURE: ``PIC X(8)
        # VOLATILE``, ``PIC U BYTE-LENGTH 120``, ``PIC U DYNAMIC LENGTH``,
        # and OO COBOL's ``OBJECT REFERENCE``. None is a picture symbol
        # string, so each is a safe terminator.
        "VOLATILE",
        # ``PIC X(50) BASED`` (Micro Focus / GnuCOBOL; pairs with ALLOCATE
        # and FREE). It used to be glued onto the picture (``X(50)BASED``).
        "BASED",
        "BYTE-LENGTH",
        "DYNAMIC",
        "OBJECT",
        # The USAGE word is optional, so ``PIC N(5) NATIONAL`` / ``PIC U(4)
        # UTF-8`` name their usage straight after the picture. Both lex as
        # IDENTIFIERs, which the picture scan collects: ``NATIONAL`` was
        # glued onto the pattern (``N(5)NATIONAL``, sized 3 bytes).
        # (DISPLAY / DISPLAY-1 have token types of their own and already
        # stopped the scan.)
        *_BARE_USAGE_WORDS,
        # Report-group clause words (REPORT SECTION, 2026-09-02): ``PIC ZZ9
        # SOURCE WS-X`` must stop the picture scan at SOURCE. None of these
        # is a valid picture string, so they are safe terminators everywhere.
        "SOURCE",
        "SUM",
        "COLUMN",
        "COL",
        "LINE",
        "NEXT",
        "GROUP",
        "TYPE",
        "PRESENT",
    }
)
# Clause words that begin a REPORT SECTION report-group clause (only
# honoured when ``parse_data_item`` runs with ``report_group=True``).
_REPORT_CLAUSE_STARTS: frozenset[str] = frozenset(
    {"TYPE", "LINE", "NEXT", "COLUMN", "COL", "SOURCE", "SUM", "GROUP", "PRESENT"}
)
# A report-group entry is anonymous (``01 TYPE IS PAGE HEADING.``, ``05 LINE
# NUMBER IS 1.``, ``10 COLUMN 1 PIC X``) when its level is followed directly
# by any clause word rather than a data-name.
_REPORT_ANONYMOUS_STARTS: frozenset[str] = _REPORT_CLAUSE_STARTS | frozenset(
    {"PIC", "PICTURE", "VALUE", "USAGE", "JUST", "JUSTIFIED", "BLANK", "SIGN"}
)
# Words at which a free-text report clause operand list (TYPE ..., SUM ...,
# PRESENT WHEN ...) ends.
_REPORT_OPERAND_STOPS: frozenset[str] = _PICTURE_TERMINATOR_KEYWORDS | frozenset(
    {"PIC", "PICTURE", "OCCURS", "REDEFINES", "UPON", "RESET"}
)
# After one of these a one-/two-digit integer (which lexes as a
# LEVEL_NUMBER) is an operand -- ``PRESENT WHEN WS-I > 1`` -- not the level
# number of a following data entry.
_REPORT_OPERATOR_WORDS: frozenset[str] = frozenset(
    {
        "=",
        ">",
        "<",
        ">=",
        "<=",
        "+",
        "-",
        "*",
        "/",
        "**",
        "AND",
        "OR",
        "NOT",
        "THAN",
        "TO",
        "EQUAL",
        "EQUALS",
        "GREATER",
        "LESS",
        "IS",
    }
)
# ``,`` / ``;`` between data-item clauses are separators, not clauses.
# Words that open the next OCCURS phrase, never a key or an index name.
_OCCURS_PHRASE_WORDS = frozenset({"ASCENDING", "DESCENDING", "INDEXED", "KEY"})
_CLAUSE_SEPARATOR_TOKEN_TYPES: frozenset[TokenType] = frozenset(
    {TokenType.COMMA, TokenType.SEMICOLON}
)
_PICTURE_PATTERN_TOKEN_TYPES: frozenset[TokenType] = frozenset(
    {
        TokenType.IDENTIFIER,
        TokenType.NUMERIC_LITERAL,
        TokenType.STRING_LITERAL,
        TokenType.LEVEL_NUMBER,
    }
)
# Editing symbols that the lexer emits as their own token types (rather than
# folding into an IDENTIFIER): currency ($), fixed/floating sign (+/-), and the
# check-protect (*) and stroke (/) insertion characters. Collected verbatim so
# edited pictures such as ``$$$,$$9.99`` or ``ZZ9.99-`` survive extraction.
_PICTURE_SYMBOL_TOKEN_TYPES: frozenset[TokenType] = frozenset(
    {
        TokenType.CURRENCY,
        TokenType.MINUS,
        TokenType.PLUS,
        TokenType.MULTIPLY_OP,  # '*' check-protect symbol -- NOT the MULTIPLY
        TokenType.DIVIDE_OP,  # '/' stroke/slash editing symbol -- NOT the DIVIDE
        # *statement* keyword tokens (see audit finding M16 in the CHANGELOG: using
        # the statement tokens here silently truncated slash/asterisk-edited
        # PICTURE patterns at the first edit symbol).
    }
)
# Token types that may legitimately follow an *interior* decimal point in a
# picture (i.e. the fractional digits / edit symbols).
_PICTURE_DECIMAL_FOLLOW_TYPES: frozenset[TokenType] = (
    _PICTURE_PATTERN_TOKEN_TYPES | _PICTURE_SYMBOL_TOKEN_TYPES
)

#: Punctuation that is still a PICTURE character when it abuts the token
#: after it (``PIC 999..``, ``PIC 999.,.``): a comma or period is a
#: separator only when a space follows it.
_PICTURE_PUNCTUATION: frozenset[TokenType] = frozenset(
    {TokenType.PERIOD, TokenType.COMMA}
)

_DIVISION_TOKEN_TYPES: frozenset[TokenType] = frozenset(
    {
        TokenType.IDENTIFICATION_DIVISION,
        TokenType.ENVIRONMENT_DIVISION,
        TokenType.DATA_DIVISION,
        TokenType.PROCEDURE_DIVISION,
    }
)

#: ``<word> SECTION`` headers of the DATA DIVISION. Matched by value (and a
#: following ``SECTION``) since REPORT / SCREEN / COMMUNICATION lex as plain
#: identifiers and ``FILE`` lexes as FILE_SECTION even in ``FILE STATUS``.
_DATA_SECTION_HEADER_WORDS: frozenset[str] = frozenset(
    {
        "FILE",
        "WORKING-STORAGE",
        "LOCAL-STORAGE",
        "LINKAGE",
        "REPORT",
        "SCREEN",
        "COMMUNICATION",
    }
)

#: File/sort/report description entries open with these level indicators.
_LEVEL_INDICATOR_WORDS: frozenset[str] = frozenset({"FD", "SD", "RD"})

# Non-meaningful tokens (layout only) that the clause loop skips silently —
# warning on these would be noise.
_WHITESPACE_TOKEN_TYPES: frozenset[TokenType] = frozenset(
    {
        TokenType.NEWLINE,
        TokenType.WHITESPACE,
        TokenType.COMMENT,
        TokenType.CONTINUATION,
    }
)


def data_entry_ending_header(token_stream: ITokenStream, offset: int = 0) -> str | None:
    """The header text when the token *offset* ahead opens something no
    data-description entry can contain -- a DIVISION header, a DATA DIVISION
    section header (``FILE`` / ``WORKING-STORAGE`` / ``LOCAL-STORAGE`` /
    ``LINKAGE`` / ``REPORT`` / ``SCREEN`` / ``COMMUNICATION SECTION``) or an
    FD / SD / RD level indicator -- so it ends an entry whose period was
    left off (issue #559). ``None`` otherwise."""
    token = token_stream.peek(offset)
    if token is None:
        return None
    word = (token.value or "").strip().upper()
    if token.type in _DIVISION_TOKEN_TYPES:
        return word if word.endswith(" DIVISION") else f"{word} DIVISION"
    if word in _LEVEL_INDICATOR_WORDS:
        return word
    if word in _DATA_SECTION_HEADER_WORDS:
        i = offset + 1
        while True:
            nxt = token_stream.peek(i)
            if nxt is None or nxt.type not in _WHITESPACE_TOKEN_TYPES:
                break
            i += 1
        if nxt is not None and (nxt.value or "").upper() == "SECTION":
            return f"{word} SECTION"
    return None


def literal_source(token: Token) -> str:
    """A STRING_LITERAL token rendered back as COBOL source text.

    A typed literal (``X"4142"``, ``Z"..."``, ``N"..."``) keeps its prefixed
    source text from ``raw_value``, as the MOVE/DISPLAY parsers already do:
    re-quoting only the decoded content silently turned the two-byte hex
    literal ``X"4142"`` into the four-character text literal ``"4142"``.
    """
    return token.raw_value if token.raw_value else quote_literal(token.value)


def _follows_gap(prev: Token, token: Token) -> bool:
    """True when *token* sits on *prev*'s line but not immediately after it.

    Columns come from the lexer, which keeps them contiguous across a merged
    continuation line, so the only way to a gap on one line is whitespace in
    the source.
    """
    if token.location.line != prev.location.line:
        return False
    return token.location.column > prev.location.column + len(
        prev.raw_value or prev.value
    )


def _abuts(first: Token, second: Token) -> bool:
    """True when single-character *first* is followed by *second* with no
    space between them (same line, next column)."""
    floc = first.location
    sloc = second.location
    return bool(sloc.line == floc.line and sloc.column == floc.column + 1)


def _is_word(token: Token, token_type: TokenType, word: str) -> bool:
    """True when *token* is *token_type*, or an IDENTIFIER spelling *word*."""
    return token.type == token_type or (
        token.type == TokenType.IDENTIFIER
        and bool(token.value)
        and token.value.upper() == word
    )


#: A data-item clause handler, called with the clause word peeked (not yet
#: consumed): ``(self, token_stream, token, data_item, location,
#: report_group)``. See ``DataItemClauseParser._CLAUSE_HANDLERS``.
_ClauseHandler = Callable[
    ["DataItemClauseParser", ITokenStream, Token, CobolDataItem, SourceLocation, bool],
    None,
]


def _clause_table(
    *entries: tuple[Iterable[str], _ClauseHandler],
) -> dict[str, _ClauseHandler]:
    """Map each clause word to its handler. *entries* are in priority order:
    a word listed in more than one entry keeps the first handler, exactly
    as the first matching branch of an ``elif`` chain would win."""
    table: dict[str, _ClauseHandler] = {}
    for words, handler in entries:
        for word in words:
            table.setdefault(word, handler)
    return table


# Clause words that may follow an OCCURS count written on the next line
# (``OCCURS`` / ``3 VALUE 0.``, META-C16). Like PIC, they cannot follow a
# level number in practice: an entry names its item first.
_COUNT_FOLLOW_CLAUSES = frozenset(
    {
        "VALUE",
        "VALUES",
        "USAGE",
        "BINARY",
        "COMP",
        "COMPUTATIONAL",
        "COMP-1",
        "COMP-2",
        "COMP-3",
        "COMP-4",
        "COMP-5",
        "COMPUTATIONAL-1",
        "COMPUTATIONAL-2",
        "COMPUTATIONAL-3",
        "COMPUTATIONAL-4",
        "COMPUTATIONAL-5",
        "PACKED-DECIMAL",
        "DISPLAY",
        "SYNC",
        "SYNCHRONIZED",
        "JUSTIFIED",
        "JUST",
        "BLANK",
        "SIGN",
        "STEP",  # report writer: OCCURS n STEP m
    }
)


class _PictureScan:
    """The state ``parse_picture_clause`` carries from token to token."""

    __slots__ = ("parts", "paren_depth", "currency_symbols", "prev_token")

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.paren_depth = 0  # Track parenthesis nesting
        self.currency_symbols: set[str] = set()
        # The last token collected into the pattern on the current line.
        # A PICTURE character-string has no embedded spaces, so a word that
        # sits on the same line as the pattern but *after a gap* is the
        # next clause (or a stray word), never more picture: ``PIC X(3)
        # VALUES ARE 'ABC'`` used to glue ``VALUES`` on (``X(3)VALUES``,
        # sized 0) and ``PIC X(3) FOO`` read as ``X(3)FOO``. The keyword
        # list (``_PICTURE_TERMINATOR_KEYWORDS``) still ends the scan early
        # for known clause words; the gap rule is what catches the ones it
        # does not list. Reset at a line break so a pattern continued on
        # the next line (which ``_picture_line_break`` tolerates) is
        # unaffected.
        self.prev_token: Token | None = None


class DataItemClauseParser:
    """Parses a single data-description entry and its clauses.

    Holds a back-reference to the owning :class:`DataDivisionParser` so
    warnings reach the host parser's warning channel.
    """

    def __init__(self, parser: Any) -> None:
        """Initialize with the owning division parser.

        Args:
            parser: The ``DataDivisionParser`` this collaborator belongs to.
        """
        self._parser = parser
        # Non-``$`` currency symbols (``CURRENCY SIGN IS '£'``) the most
        # recent parse_picture_clause() collected; read by
        # _picture_clause() right after.
        self._picture_currency_symbols: frozenset[str] = frozenset()

    def _picture_clause(self, pattern: str, location: SourceLocation) -> PictureClause:
        """Build the PictureClause for the pattern parse_picture_clause()
        just returned, with the declared currency symbols it contains."""
        host = getattr(self._parser, "host", None)
        signs = getattr(host, "currency_signs", None) or {}
        # A declared letter symbol (``PICTURE SYMBOL 'F'``) is no CURRENCY
        # token -- it lexes inside the PICTURE word -- so it is found in the
        # pattern itself (#491).
        symbols = self._picture_currency_symbols | {
            symbol
            for symbol, sign in signs.items()
            if symbol in pattern
            and (symbol.isalpha() or (symbol == "$" and sign != "$"))
        }
        return PictureClause(
            pattern,
            location,
            currency_symbols=symbols,
            decimal_point_is_comma=bool(getattr(host, "decimal_point_is_comma", False)),
            currency_signs={
                symbol: signs[symbol] for symbol in symbols if symbol in signs
            },
        )

    def parse_data_item(
        self, token_stream: ITokenStream, report_group: bool = False
    ) -> CobolDataItem | None:
        """Parse a single data item definition.

        Format: level-number data-name [clauses].

        Args:
            token_stream: Token stream positioned at level number
            report_group: True inside a REPORT SECTION -- the entry may be
                anonymous (``01 TYPE IS DETAIL.``) and the report-group
                clauses (TYPE, LINE, NEXT GROUP, COLUMN, SOURCE, SUM, GROUP
                INDICATE, PRESENT WHEN) are parsed into
                ``metadata["report_clauses"]`` instead of being dropped.

        Returns:
            CobolDataItem or None if parsing fails
        """
        token = token_stream.peek()
        if not token or token.type != TokenType.LEVEL_NUMBER:
            return None

        try:
            level = int(token.value)
        except (ValueError, AttributeError):
            return None

        location = token.location
        token_stream.consume()  # Consume level number

        name, implicit_filler = self._parse_entry_name(
            token_stream, level, location, report_group
        )

        # Create data item
        data_item = CobolDataItem(name, level, location)
        if implicit_filler:
            data_item.is_filler = True

        self._parse_clauses(token_stream, data_item, location, report_group)
        return data_item

    def _parse_entry_name(
        self,
        token_stream: ITokenStream,
        level: int,
        location: SourceLocation,
        report_group: bool,
    ) -> tuple[str, bool]:
        """Consume the data-name after the level number.

        Returns ``(name, implicit_filler)``; an entry with no data-name gets
        an ``ANONYMOUS-<level>-<line>`` name.
        """
        # Get data name. It may sit on the line after its level number
        # (NIST NC205A writes ``02\n    SPACING-2.``); without crossing the
        # break the item became anonymous and the name was dropped as an
        # unparsed clause token. A NEWLINE is only crossed when the next
        # meaningful token can actually be a name -- an IDENTIFIER or
        # FILLER, or an unreserved keyword used as a name (``77`` then
        # ``GOTO PIC X`` on the next line, CORPUS-C2) -- so a bare level
        # number at end of line followed by the *next* item's level number is
        # left exactly as before.
        token = token_stream.peek()
        if token and token.type == TokenType.NEWLINE:
            following = self._peek_next_meaningful(token_stream, 0)
            if following and (
                following.type == TokenType.IDENTIFIER
                or following.type in UNRESERVED_KEYWORD_TYPES
                or (following.value and following.value.upper() == "FILLER")
            ):
                self._skip_newlines(token_stream)
                token = token_stream.peek()

        if (
            report_group
            and token
            and token.value
            and token.value.upper() in _REPORT_ANONYMOUS_STARTS
        ):
            # ``01 TYPE IS PAGE HEADING.`` -- the clause word is not a name.
            return f"ANONYMOUS-{level}-{location.line}", False
        if token and (
            token.type == TokenType.IDENTIFIER or token.type in UNRESERVED_KEYWORD_TYPES
        ):
            token_stream.consume()
            return token.value, False
        if token and token.value and token.value.upper() == "FILLER":
            token_stream.consume()
            return "FILLER", False
        # Anonymous data item; ``location`` is always a SourceLocation.
        # Outside a report group, an entry with no data-name is FILLER
        # with the word omitted (``05 PIC X(3).``).
        return f"ANONYMOUS-{level}-{location.line}", not report_group

    def _parse_clauses(
        self,
        token_stream: ITokenStream,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        """Parse clauses until the period or the next entry.

        Each clause word is dispatched through ``_CLAUSE_HANDLERS`` (keyed
        by the upper-cased word) or, failing that, ``_CLAUSE_TYPE_HANDLERS``
        (keyed by token type); anything else is warned about and skipped.
        """
        while not token_stream.is_empty():
            token = token_stream.peek()
            if not token:
                break

            tok_type = token.type

            # Period ends this data item
            if tok_type == TokenType.PERIOD:
                token_stream.consume()
                break

            # Level number starts next item
            if tok_type == TokenType.LEVEL_NUMBER:
                break

            # ``,`` / ``;`` between clauses are separators (NIST NC245A:
            # ``77 TEMP; PIC S999999.``, ``PIC X, VALUE 'A'``), not clauses.
            if tok_type in _CLAUSE_SEPARATOR_TOKEN_TYPES:
                token_stream.consume()
                continue

            if self._entry_ends_before(token_stream, token, data_item):
                break

            # Upper-case the token value once for the dispatch lookup.
            value_upper = token.value.upper() if token.value else ""
            handler = self._CLAUSE_HANDLERS.get(value_upper)
            if handler is None:
                handler = self._CLAUSE_TYPE_HANDLERS.get(tok_type)
            if handler is None:
                handler = DataItemClauseParser._clause_unknown
            handler(self, token_stream, token, data_item, location, report_group)

    def _entry_ends_before(
        self, token_stream: ITokenStream, token: Token, data_item: CobolDataItem
    ) -> bool:
        """True when *token* (not consumed) closes the entry whose period
        was left off: a DIVISION / DATA DIVISION section header, or EXEC SQL.
        """
        # A DIVISION or DATA DIVISION section header ends this data item
        # (don't consume it): its period was left off, and IBM assumes
        # one. Issue #559: the loop used to stop at DIVISION tokens only,
        # so ``01 A PIC X`` + ``LINKAGE SECTION.`` ate the header and
        # every LINKAGE item landed in the previous section.
        header = data_entry_ending_header(token_stream)
        if header:
            self._warn_item_missing_period(token, header, data_item)
            return True

        # An EXEC SQL block ends this data item without consuming it.
        # A data-division EXEC SQL statement (e.g. DCLGEN's
        # ``EXEC SQL INCLUDE SQLCA END-EXEC``) is recognized by the
        # section-level scan loop (``DataDivisionParser._parse_section``)
        # -- but only when that loop sees the leading EXEC token fresh.
        # If the previous data item's terminating period was omitted
        # (a common real-world slip, especially right before a COPY- or
        # DCLGEN-inserted block), this per-item clause loop would
        # otherwise treat EXEC/SQL/INCLUDE/SQLCA/END-EXEC one token at a
        # time as unrecognized clauses and drop the whole SQL statement
        # from the AST. Breaking here (implicitly closing the item, same
        # as the LEVEL_NUMBER/division-token cases) hands the EXEC
        # token back to the section loop so it parses normally.
        if not _is_word(token, TokenType.EXEC, "EXEC"):
            return False
        nxt = self._peek_next_meaningful(token_stream)
        return bool(nxt and _is_word(nxt, TokenType.SQL, "SQL"))

    # ------------------------------------------------------------------
    # Clause handlers. Each is called with the clause word peeked, not yet
    # consumed: (self, token_stream, token, data_item, location,
    # report_group). ``_CLAUSE_HANDLERS`` below maps clause words to them.
    # ------------------------------------------------------------------

    def _clause_unknown(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # Skip unknown tokens/clauses. PERIOD, LEVEL_NUMBER, and
        # division tokens are already handled at the top of the
        # loop (they ``break`` before we get here), so the only
        # remaining case is "consume and continue". Record a warning
        # for meaningful (non-whitespace) tokens so a data-item clause
        # this parser does not yet support is not dropped completely
        # silently — symmetric with the ENVIRONMENT division's SELECT
        # handling.
        if self._bare_usage_word(token, data_item):
            # ``05 X PIC 9(4) COMP-X`` / ``05 X BINARY-LONG``: a USAGE written
            # without the USAGE keyword. Read it as the usage, so an unknown
            # one is reported and its length flagged instead of the item
            # being sized as DISPLAY (or as 0 bytes) with no flag (ORACLE-C3).
            usage = (token.value or "").upper()
            data_item.set_usage(usage)
            token_stream.consume()
            if usage.startswith("BINARY-"):
                self._skip_newlines(token_stream)
                nxt = token_stream.peek()
                if nxt is not None and (nxt.value or "").upper() in (
                    "SIGNED",
                    "UNSIGNED",
                ):
                    data_item.usage_unsigned = (nxt.value or "").upper() == "UNSIGNED"
                    token_stream.consume()
            if not is_known_usage(usage):
                self._warn_unknown_usage(token, usage)
            return
        self._warn_dropped_data_token(token, data_item)
        token_stream.consume()

    @staticmethod
    def _bare_usage_word(token: Token, data_item: CobolDataItem) -> bool:
        """True for a word in clause position that can only be a USAGE:
        a fixed-size usage (``BINARY-LONG``) or one shaped like a vendor
        usage (``COMP-X``, ``COMP-6``, ``BINARY-C-LONG``, ``FLOAT-DECIMAL-16``,
        ``PROGRAM-POINTER``), when no USAGE was given yet."""
        if token.type != TokenType.IDENTIFIER or data_item.usage_explicit:
            return False
        word = (token.value or "").upper()
        return word in FIXED_SIZE_USAGES or bool(_USAGE_SHAPED_RE.match(word))

    def _clause_picture(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        token_stream.consume()  # Consume PIC keyword
        picture_pattern = self.parse_picture_clause(token_stream)
        if picture_pattern:
            data_item.set_picture_clause(
                self._picture_clause(picture_pattern, location)
            )

    def _clause_value(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        token_stream.consume()  # Consume VALUE keyword
        value = self.parse_value_clause(token_stream)
        if value:
            data_item.set_value_clause(value)

    def _clause_usage(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        token_stream.consume()  # Consume USAGE keyword
        if self._at_object_reference(token_stream):
            self._parse_object_reference(token_stream, data_item)
        else:
            usage = self.parse_usage_clause(token_stream, data_item=data_item)
            if usage:
                data_item.set_usage(usage)

    def _clause_object(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # OBJECT REFERENCE [class-name] without the USAGE keyword
        if self._at_object_reference(token_stream):
            self._parse_object_reference(token_stream, data_item)
        else:
            self._clause_unknown(token_stream, token, data_item, location, report_group)

    def _clause_volatile(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # VOLATILE (Enterprise COBOL 6.2)
        data_item.is_volatile = True
        token_stream.consume()

    def _clause_based(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # BASED (Micro Focus / GnuCOBOL): storage comes from ALLOCATE.
        data_item.metadata["based"] = True
        token_stream.consume()

    def _clause_byte_length(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # PIC U BYTE-LENGTH n (UTF-8, Enterprise COBOL 6.3)
        token_stream.consume()  # BYTE-LENGTH
        self._skip_clause_separators(token_stream)
        if self._consume_if(token_stream, "IS") is not None:
            self._skip_clause_separators(token_stream)
        length = self._consume_integer(token_stream)
        if length is None:
            self._warn_dropped_data_token(token, data_item)
        else:
            data_item.set_byte_length(length)

    def _clause_dynamic_length(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # DYNAMIC LENGTH [LIMIT [IS] n] (Enterprise COBOL 6.3)
        token_stream.consume()  # DYNAMIC
        self._skip_clause_separators(token_stream)
        self._consume_if(token_stream, "LENGTH")
        self._skip_clause_separators(token_stream)
        limit: int | None = None
        if self._consume_if(token_stream, "LIMIT") is not None:
            self._skip_clause_separators(token_stream)
            if self._consume_if(token_stream, "IS") is not None:
                self._skip_clause_separators(token_stream)
            limit = self._consume_integer(token_stream)
        data_item.set_dynamic_length(limit)

    def _clause_usage_word(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # A USAGE value written without the USAGE keyword: COMP, COMP-3,
        # ... (by word or by COMP_n token type); POINTER, PROCEDURE-POINTER,
        # FUNCTION-POINTER; and NATIONAL / DISPLAY-1 / UTF-8
        # (``05 X PIC N(5) NATIONAL.``, ``05 X PIC G(4) DISPLAY-1.``).
        # None of the last three can name a data item, so in clause
        # position each is the usage; before, NATIONAL was glued onto the
        # PICTURE and DISPLAY-1 dropped with an "Unparsed token" warning.
        data_item.set_usage(token.value.upper() if token.value else "")
        token_stream.consume()

    def _clause_binary_sign(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # ``BINARY-LONG [SIGNED|UNSIGNED]`` written without the USAGE
        # keyword: the sign does not change the width (#524).
        if (data_item.usage or "").upper().startswith("BINARY-"):
            data_item.usage_unsigned = (token.value or "").upper() == "UNSIGNED"
            token_stream.consume()
        else:
            self._clause_unknown(token_stream, token, data_item, location, report_group)

    def _clause_display(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # DISPLAY without the USAGE keyword (``05 X PIC X(3) DISPLAY.``).
        # DISPLAY lexes as the verb token, which no branch accepted, so
        # the clause was dropped with an "Unparsed token" warning (32
        # times across the NIST corpus). A data item can never be
        # *named* DISPLAY, so in clause position it is the usage.
        data_item.set_usage("DISPLAY")
        token_stream.consume()

    def _clause_index(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # INDEX without the USAGE keyword: ``05 X [USAGE [IS]] INDEX.``
        # -- both USAGE and IS are optional in the grammar, and INDEX
        # is a reserved word, so a bare INDEX in clause position is
        # unambiguously the usage (a data item can never be *named*
        # INDEX). USAGE IS INDEX already worked via parse_usage_clause;
        # only this bare form fell through to the unknown-clause branch
        # and was dropped with an "Unparsed token 'INDEX'" warning.
        data_item.set_usage("INDEX")
        token_stream.consume()

    def _clause_group_usage(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # GROUP-USAGE [IS] NATIONAL | UTF-8 (a national / UTF-8 group:
        # every subordinate elementary item takes that usage -- applied
        # by ``propagate_group_usage_and_sign`` once the hierarchy is
        # built). It used to be dropped with two "Unparsed token"
        # warnings, leaving ``PIC 9`` children sized as DISPLAY.
        token_stream.consume()  # GROUP-USAGE
        self._consume_if(token_stream, "IS")
        group_usage = self._consume_if(token_stream, "NATIONAL", "UTF-8")
        if group_usage is None:
            self._warn_dropped_data_token(token, data_item)
        else:
            data_item.group_usage = group_usage

    def _clause_sign(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # SIGN clause: SIGN [IS] LEADING|TRAILING [SEPARATE [CHARACTER]]
        # (each keyword may start a continuation line -- and the
        # direction read is restricted to LEADING/TRAILING: the old
        # any-truthy-value read recorded a raw "\n" as the sign clause
        # whenever SIGN IS landed at the end of a 72-column line)
        token_stream.consume()
        self._skip_newlines(token_stream)
        nxt = token_stream.peek()
        if nxt and nxt.value and nxt.value.upper() == "IS":
            token_stream.consume()
        self._parse_sign_direction(token_stream, data_item)

    def _clause_sign_direction(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # The same clause with the SIGN word omitted -- ``[SIGN IS]
        # LEADING|TRAILING [SEPARATE [CHARACTER]]`` is the standard's
        # grammar, and NIST NC117A/NC118A write ``PIC S999 LEADING
        # SEPARATE`` and ``01 MULTIPLY-DATA LEADING SEPARATE.``
        # (a group-level sign clause). Neither word can name a data
        # item, so in clause position they are unambiguous.
        self._parse_sign_direction(token_stream, data_item)

    def _clause_synchronized(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # SYNCHRONIZED / SYNC [IS] [LEFT|RIGHT] clause
        data_item.synchronized = True
        # (IS and the direction may start the next line: ``SYNCHRONIZED``
        # then ``RIGHT`` on its own line lost RIGHT with a warning)
        token_stream.consume()
        self._skip_newlines(token_stream)
        nxt = token_stream.peek()
        if nxt and nxt.type == TokenType.IS:
            token_stream.consume()
            self._skip_newlines(token_stream)
            nxt = token_stream.peek()
        if nxt and nxt.value and nxt.value.upper() in {"LEFT", "RIGHT"}:
            token_stream.consume()

    def _clause_justified(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # JUSTIFIED / JUST [IS] [RIGHT] clause
        data_item.justified = True
        # (IS and the direction may start the next line: ``SYNCHRONIZED``
        # then ``RIGHT`` on its own line lost RIGHT with a warning)
        token_stream.consume()
        self._skip_newlines(token_stream)
        nxt = token_stream.peek()
        if nxt and nxt.type == TokenType.IS:
            token_stream.consume()
            self._skip_newlines(token_stream)
            nxt = token_stream.peek()
        if nxt and nxt.value and nxt.value.upper() == "RIGHT":
            token_stream.consume()

    def _clause_blank_when_zero(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # BLANK WHEN ZERO clause. Any of its words may start a new line
        # (NIST NC104A split as ``BLANK`` / ``WHEN ZERO.``): left unread,
        # the next line's ``WHEN ZERO`` was dropped with a warning.
        token_stream.consume()
        for words in (("WHEN",), ZERO_WORDS):
            nxt = self._peek_next_meaningful(token_stream, offset=0)
            if nxt is None or (nxt.value or "").upper() not in words:
                continue
            while token_stream.consume() is not nxt:
                pass
        data_item.blank_when_zero = True

    def _clause_external(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # EXTERNAL clause: [IS] EXTERNAL [AS literal]
        data_item.is_external = True
        token_stream.consume()
        # AS and its literal may each start a new line (META-C15)
        nxt = self._peek_past_newlines(token_stream)
        if nxt and nxt.value and nxt.value.upper() == "AS":
            self._skip_newlines(token_stream)
            token_stream.consume()
            self._skip_newlines(token_stream)
            lit = token_stream.peek()
            if lit and lit.type in (
                TokenType.STRING_LITERAL,
                TokenType.IDENTIFIER,
            ):
                token_stream.consume()

    def _clause_global(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # GLOBAL clause: [IS] GLOBAL
        data_item.is_global = True
        token_stream.consume()

    def _clause_is(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # Leading "IS" ahead of EXTERNAL / GLOBAL / a bare
        # USAGE-family keyword (POINTER, PROCEDURE-POINTER,
        # FUNCTION-POINTER, INDEX). EXTERNAL and GLOBAL are standard
        # "[IS] <keyword>" clauses; the USAGE-omitted POINTER/INDEX
        # forms accept the same optional "IS" as a real-world IBM
        # Enterprise convention. The keyword itself is handled by its
        # own handler on the very next loop iteration, so this handler
        # only needs to swallow the "IS" -- silently, since nothing is
        # actually lost. Falling through to the generic "unknown token"
        # handler instead would misreport a dropped-content warning for
        # a clause that in fact parsed completely.
        nxt = self._peek_next_meaningful(token_stream)
        nxt_upper = nxt.value.upper() if nxt and nxt.value else ""
        if (
            nxt_upper in _POINTER_KEYWORDS
            or nxt_upper in _BARE_USAGE_WORDS
            or nxt_upper in ("EXTERNAL", "GLOBAL", "INDEX")
        ):
            token_stream.consume()  # Consume the optional IS
        else:
            self._warn_dropped_data_token(token, data_item)
            token_stream.consume()

    def _clause_report(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        # REPORT SECTION report-group clauses (TYPE, LINE, NEXT GROUP,
        # COLUMN, SOURCE, SUM, GROUP INDICATE, PRESENT WHEN); outside a
        # report group the word is an unknown clause.
        if report_group:
            self._parse_report_clause(token_stream, data_item, token.value.upper())
        else:
            self._clause_unknown(token_stream, token, data_item, location, report_group)

    def _clause_redefines(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        token_stream.consume()  # Consume REDEFINES keyword
        # The target may sit on the next line (continuation).
        self._skip_newlines(token_stream)
        redef_token = token_stream.peek()
        if redef_token and (
            redef_token.type == TokenType.IDENTIFIER
            or redef_token.type in UNRESERVED_KEYWORD_TYPES
        ):
            data_item.set_redefines(redef_token.value)
            token_stream.consume()

    def _clause_occurs(
        self,
        token_stream: ITokenStream,
        token: Token,
        data_item: CobolDataItem,
        location: SourceLocation,
        report_group: bool,
    ) -> None:
        token_stream.consume()  # Consume OCCURS keyword
        self._parse_occurs_clause(token_stream, data_item, location)

    # Clause word -> handler. Built in the priority order of the elif chain
    # this table replaced; ``_clause_table`` keeps the first entry for a
    # word that appears in more than one set.
    _CLAUSE_HANDLERS: ClassVar[dict[str, _ClauseHandler]] = _clause_table(
        (("PICTURE", "PIC"), _clause_picture),
        (("VALUE",), _clause_value),
        (("USAGE",), _clause_usage),
        (("OBJECT",), _clause_object),
        (("VOLATILE",), _clause_volatile),
        (("BASED",), _clause_based),
        (("BYTE-LENGTH",), _clause_byte_length),
        (("DYNAMIC",), _clause_dynamic_length),
        (_COMP_KEYWORDS, _clause_usage_word),
        (_POINTER_KEYWORDS, _clause_usage_word),
        (("SIGNED", "UNSIGNED"), _clause_binary_sign),
        (("DISPLAY",), _clause_display),
        (("INDEX",), _clause_index),
        (("GROUP-USAGE",), _clause_group_usage),
        (_BARE_USAGE_WORDS, _clause_usage_word),
        (("SIGN",), _clause_sign),
        (("LEADING", "TRAILING"), _clause_sign_direction),
        (("SYNCHRONIZED", "SYNC"), _clause_synchronized),
        (("JUSTIFIED", "JUST"), _clause_justified),
        (("BLANK",), _clause_blank_when_zero),
        (("EXTERNAL",), _clause_external),
        (("GLOBAL",), _clause_global),
        (("IS",), _clause_is),
        (_REPORT_CLAUSE_STARTS, _clause_report),
        (("REDEFINES",), _clause_redefines),
        (("OCCURS",), _clause_occurs),
    )
    # Token type -> handler, consulted when the word has no entry above:
    # COMP-n token types, the DISPLAY verb token and DISPLAY-1.
    _CLAUSE_TYPE_HANDLERS: ClassVar[dict[TokenType, _ClauseHandler]] = {
        **dict.fromkeys(_COMP_TOKEN_TYPES, _clause_usage_word),
        TokenType.DISPLAY: _clause_display,
        TokenType.DISPLAY_1: _clause_usage_word,
    }

    def _parse_sign_direction(
        self, token_stream: ITokenStream, data_item: CobolDataItem
    ) -> None:
        """Parse ``LEADING|TRAILING [SEPARATE [CHARACTER]]`` into
        ``data_item.sign_clause`` (each word may start a continuation line;
        the read is restricted to LEADING/TRAILING so a raw newline is never
        recorded as the direction). Shared by the ``SIGN [IS] ...`` branch and
        the bare form with the SIGN word omitted."""
        self._skip_newlines(token_stream)
        dir_tok = token_stream.peek()
        if not (
            dir_tok
            and dir_tok.value
            and dir_tok.value.upper() in ("LEADING", "TRAILING")
        ):
            return
        direction = dir_tok.value.upper()
        token_stream.consume()
        self._skip_newlines(token_stream)
        sep = token_stream.peek()
        if sep and sep.value and sep.value.upper() == "SEPARATE":
            token_stream.consume()
            self._skip_newlines(token_stream)
            ch = token_stream.peek()
            if ch and ch.value and ch.value.upper() == "CHARACTER":
                token_stream.consume()
            direction = direction + " SEPARATE"
        data_item.sign_clause = direction

    # ------------------------------------------------------------------
    # REPORT SECTION report-group clauses
    # ------------------------------------------------------------------

    def _report_clauses(self, data_item: CobolDataItem) -> dict[str, Any]:
        clauses = data_item.get_metadata("report_clauses")
        if clauses is None:
            clauses = {}
            data_item.set_metadata("report_clauses", clauses)
        return clauses  # type: ignore[no-any-return]

    def _consume_integer(self, token_stream: ITokenStream) -> int | None:
        """Consume an unsigned integer operand (``BYTE-LENGTH 120``,
        ``LIMIT 4000``) whatever the lexer called it -- a two-digit count
        lexes as a LEVEL_NUMBER token -- returning None, consuming nothing,
        when the next token is not one."""
        token = token_stream.peek()
        if token is None or not token.value or not str(token.value).isdigit():
            return None
        token_stream.consume()
        return int(token.value)

    @staticmethod
    def _at_object_reference(token_stream: ITokenStream) -> bool:
        """True at ``OBJECT REFERENCE`` (the stream is at ``OBJECT`` or, after
        a consumed USAGE keyword, at ``[IS] OBJECT``)."""
        # Each word may start the next line (``OBJECT <newline> REFERENCE``);
        # a fixed-offset peek saw the NEWLINE and recorded plain OBJECT.
        first, at = peek_past_noise(token_stream, 0)
        if first is not None and first.type == TokenType.IS:
            first, at = peek_past_noise(token_stream, at + 1)
        if first is None or (first.value or "").upper() != "OBJECT":
            return False
        second, _ = peek_past_noise(token_stream, at + 1)
        return bool(second is not None and (second.value or "").upper() == "REFERENCE")

    def _parse_object_reference(
        self, token_stream: ITokenStream, data_item: CobolDataItem
    ) -> None:
        """Consume ``[IS] OBJECT REFERENCE [[FACTORY OF] class-name |
        ACTIVE-CLASS]`` and record it on *data_item* (IBM OO COBOL)."""
        if self._consume_if(token_stream, "IS") is not None:
            pass
        self._skip_newlines(token_stream)
        token_stream.consume()  # OBJECT
        self._skip_newlines(token_stream)
        token_stream.consume()  # REFERENCE
        self._skip_clause_separators(token_stream)
        class_name: str | None = None
        nxt = token_stream.peek()
        nxt_upper = (nxt.value or "").upper() if nxt is not None else ""
        if nxt is not None and nxt_upper == "FACTORY":
            token_stream.consume()
            self._skip_clause_separators(token_stream)
            self._consume_if(token_stream, "OF")
            self._skip_clause_separators(token_stream)
            nxt = token_stream.peek()
            nxt_upper = (nxt.value or "").upper() if nxt is not None else ""
        if (
            nxt is not None
            and nxt.type == TokenType.IDENTIFIER
            and nxt_upper not in _PICTURE_TERMINATOR_KEYWORDS
            and nxt_upper not in ("PIC", "PICTURE")
        ):
            class_name = nxt.value
            token_stream.consume()
        data_item.set_object_reference(class_name)

    def _consume_if(self, token_stream: ITokenStream, *words: str) -> str | None:
        """Consume the next meaningful token when its upper-cased value is
        one of *words*; return that value, else None (nothing consumed)."""
        self._skip_newlines(token_stream)
        token = token_stream.peek()
        if token and token.value and token.value.upper() in words:
            token_stream.consume()
            return token.value.upper()
        return None

    def _report_position(self, token_stream: ITokenStream) -> str | None:
        """``[PLUS] integer`` or ``NEXT PAGE`` -- the operand shape shared by
        LINE, NEXT GROUP and COLUMN. Returned as text ("1", "PLUS 2",
        "NEXT PAGE"); None when nothing operand-shaped follows."""
        self._skip_newlines(token_stream)
        token = token_stream.peek()
        if token and (token.value or "").upper() == "NEXT":
            # ``NEXT PAGE`` is a position; ``NEXT GROUP`` starts its own
            # clause and must be left for the clause loop.
            following = self._peek_next_meaningful(token_stream)
            if not (following and (following.value or "").upper() == "PAGE"):
                return None
            token_stream.consume()  # NEXT
            self._skip_newlines(token_stream)  # PAGE may start a line (META-C22)
            token_stream.consume()  # PAGE
            return "NEXT PAGE"
        plus = self._consume_if(token_stream, "PLUS")
        self._skip_newlines(token_stream)
        token = token_stream.peek()
        if token and token.type in (TokenType.LEVEL_NUMBER, TokenType.NUMERIC_LITERAL):
            token_stream.consume()
            if plus:
                return f"PLUS {token.value}"
            # ``LINE [NUMBER IS] integer ON NEXT PAGE`` (COBOL-85): an
            # absolute line on a fresh page. Before 2026-09-28 the ``ON``
            # was warned about and dropped, and ``NEXT PAGE`` was misread
            # as a ``NEXT GROUP`` clause with no operand.
            if self._at_on_next_page(token_stream):
                for _ in range(3):  # ON NEXT PAGE
                    self._skip_newlines(token_stream)
                    token_stream.consume()
                return f"{token.value} ON NEXT PAGE"
            return str(token.value)
        return "PLUS" if plus else None

    def _at_on_next_page(self, token_stream: ITokenStream) -> bool:
        """True when the next three meaningful tokens are ``ON NEXT PAGE``
        (nothing consumed)."""
        words: list[str] = []
        offset = 0
        while len(words) < 3:
            token = token_stream.peek(offset)
            if token is None:
                return False
            offset += 1
            if token.type == TokenType.NEWLINE:
                continue
            words.append((token.value or "").upper())
        return words == ["ON", "NEXT", "PAGE"]

    def _report_operands(self, token_stream: ITokenStream) -> list[str]:
        """Free-text operands up to the next clause word, period, level
        number or division header (TYPE ..., SUM ..., PRESENT WHEN ...)."""
        words: list[str] = []
        depth = 0
        while not token_stream.is_empty():
            self._skip_newlines(token_stream)
            token = token_stream.peek()
            if token is None or token.type == TokenType.PERIOD:
                break
            # A one-/two-digit integer lexes as LEVEL_NUMBER whatever it
            # means. Inside a subscript (``SUM WS-AMT (1)``) or after an
            # operator (``PRESENT WHEN WS-I > 1``) it is an operand; only
            # elsewhere is it the level number of the next entry (a
            # missing period). Before 2026-09-28 every such integer ended
            # the clause, and the clause loop then opened a phantom data
            # item at it, dropping the rest of the entry.
            if (
                token.type == TokenType.LEVEL_NUMBER
                and depth == 0
                and not (words and words[-1].upper() in _REPORT_OPERATOR_WORDS)
            ):
                break
            if token.type in _DIVISION_TOKEN_TYPES:
                break
            upper = (token.value or "").upper()
            if depth == 0 and (
                upper in _REPORT_CLAUSE_STARTS or upper in _REPORT_OPERAND_STOPS
            ):
                break
            if token.type == TokenType.LEFT_PAREN:
                depth += 1
            elif token.type == TokenType.RIGHT_PAREN:
                depth = max(0, depth - 1)
            value = token.value or ""
            if token.type == TokenType.STRING_LITERAL:
                # Keep a literal distinguishable from a data name
                # (``PRESENT WHEN WS-FLAG = 'Y'``, not ``= Y``).
                value = "'" + value.replace("'", "''") + "'"
            words.append(value)
            token_stream.consume()
        return words

    @staticmethod
    def _group_report_operands(words: list[str]) -> list[str]:
        """Fold each operand's subscript and ``OF``/``IN`` qualifiers into
        one string, so ``SUM WS-AMT (1) WS-AMT (2)`` lists two operands
        (``WS-AMT ( 1 )``, ``WS-AMT ( 2 )``), not eight words."""
        grouped: list[str] = []
        depth = 0
        glue_next = False
        for word in words:
            upper = word.upper()
            if grouped and (depth > 0 or glue_next or word == "("):
                grouped[-1] = f"{grouped[-1]} {word}"
            elif grouped and upper in ("OF", "IN"):
                grouped[-1] = f"{grouped[-1]} {word}"
                glue_next = True
                continue
            else:
                grouped.append(word)
            glue_next = False
            if word == "(":
                depth += 1
            elif word == ")":
                depth = max(0, depth - 1)
        return grouped

    def _collect_report_positions(
        self, token_stream: ITokenStream, clauses: dict[str, Any], key: str
    ) -> None:
        """Consume optional NUMBER(S) / IS|ARE and append all report positions."""
        self._consume_if(token_stream, "NUMBER", "NUMBERS")
        self._consume_if(token_stream, "IS", "ARE")
        positions = clauses.setdefault(key, [])
        position = self._report_position(token_stream)
        while position is not None:
            positions.append(position)
            position = self._report_position(token_stream)

    def _parse_report_sum_clause(
        self, token_stream: ITokenStream, clauses: dict[str, Any]
    ) -> None:
        """Parse ``SUM operands [UPON ...] [RESET [ON] ...]``."""
        operands = self._group_report_operands(self._report_operands(token_stream))
        entry: dict[str, Any] = {"operands": operands}
        if self._consume_if(token_stream, "UPON"):
            entry["upon"] = self._report_operands(token_stream)
        if self._consume_if(token_stream, "RESET"):
            self._consume_if(token_stream, "ON")
            entry["reset_on"] = " ".join(self._report_operands(token_stream))
        clauses.setdefault("sum", []).append(entry)

    def _parse_report_clause(
        self, token_stream: ITokenStream, data_item: CobolDataItem, word: str
    ) -> None:
        """Parse one report-group clause starting at *word* (already peeked,
        not yet consumed) into ``metadata["report_clauses"]``."""
        clauses = self._report_clauses(data_item)
        token_stream.consume()  # the clause word
        if word == "TYPE":
            self._consume_if(token_stream, "IS")
            clauses["type"] = " ".join(self._report_operands(token_stream))
        elif word == "LINE":
            self._collect_report_positions(token_stream, clauses, "line")
        elif word == "NEXT":
            self._consume_if(token_stream, "GROUP")
            self._consume_if(token_stream, "IS")
            clauses["next_group"] = self._report_position(token_stream)
        elif word in ("COLUMN", "COL"):
            self._collect_report_positions(token_stream, clauses, "column")
        elif word == "SOURCE":
            self._consume_if(token_stream, "IS")
            clauses["source"] = " ".join(self._report_operands(token_stream))
        elif word == "SUM":
            self._parse_report_sum_clause(token_stream, clauses)
        elif word == "GROUP":
            self._consume_if(token_stream, "INDICATE")
            clauses["group_indicate"] = True
        elif word == "PRESENT":
            self._consume_if(token_stream, "WHEN")
            clauses["present_when"] = " ".join(self._report_operands(token_stream))

    def _parse_occurs_clause(
        self,
        token_stream: ITokenStream,
        data_item: CobolDataItem,
        location: SourceLocation,
    ) -> None:
        """Parse an OCCURS clause (the OCCURS keyword is already consumed).

        Handles fixed and variable (``min TO max DEPENDING ON var``) table
        sizes, repeatable ``ASCENDING/DESCENDING KEY`` clauses, and
        ``INDEXED BY`` index names. Attaches the resulting
        :class:`OccursClause` to *data_item* when a table size was captured.
        """
        occurs = OccursClause(location)
        min_count, max_count, unbounded = self._read_occurs_minimum(token_stream)
        max_count, unbounded = self._read_occurs_maximum(
            token_stream, min_count, max_count, unbounded
        )

        # Skip optional TIMES keyword (may be preceded by newlines)
        self._skip_clause_separators(token_stream)
        nxt = token_stream.peek()
        if nxt and nxt.value and nxt.value.upper() == "TIMES":
            token_stream.consume()

        depending_var = self._read_occurs_depending_on(token_stream, occurs)
        self._parse_occurs_phrases(token_stream, occurs)

        if unbounded:
            occurs.is_unbounded = True
            occurs.set_variable_occurs(min_count, None, depending_var)
            data_item.set_occurs_clause(occurs)
            return

        if depending_var:
            occurs.set_variable_occurs(min_count, max_count, depending_var)
        else:
            occurs.set_fixed_occurs(max_count or 0)

        if occurs.max_times is not None:
            data_item.set_occurs_clause(occurs)

    def _read_occurs_minimum(
        self, token_stream: ITokenStream
    ) -> tuple[int, int | None, bool]:
        """Read the first (minimum or fixed) count, or ``UNBOUNDED``.

        Returns ``(min_count, max_count, unbounded)``.
        """
        # Read first (minimum or fixed) count. The count may sit on the
        # line after OCCURS (a long data name pushing OCCURS to the end of
        # its 72-column line is routine in real decks) -- without crossing
        # the line break, a two-digit count on the next line (which lexes
        # as LEVEL_NUMBER) was misread by the caller's clause loop as a
        # *new data item's level number*, fabricating a phantom item while
        # this OCCURS silently recorded a table size of 0. The crossing is
        # guarded, though: when the count would come from a *following*
        # line and is a LEVEL_NUMBER token, it is only accepted if the
        # token after it reads like the OCCURS clause continuing -- else a
        # malformed ``OCCURS`` with no count at all would swallow the
        # *next data item's own level number* as the count, deleting that
        # item from the AST (a worse failure than the missing count).
        # Same-line counts keep the historical unconditional read.
        min_count = 0
        max_count: int | None = 0
        # ``OCCURS UNBOUNDED DEPENDING ON counter`` (Enterprise COBOL 5+, a
        # LINKAGE SECTION table with no declared maximum): there is no
        # count to read, the minimum is 1 and the maximum stays None.
        # Peeked without consuming layout: the count read below keeps its
        # own line-crossing guard, which a consumed newline would defeat.
        first = self._peek_next_meaningful(token_stream, offset=0)
        if first is not None and (first.value or "").upper() == "UNBOUNDED":
            self._skip_clause_separators(token_stream)
            token_stream.consume()
            return 1, None, True
        count_token, count_offset = self._peek_count_token(token_stream)
        if count_token is not None:
            try:
                min_count = int(count_token.value)
                max_count = min_count
            except (TypeError, ValueError):
                pass
            for _ in range(count_offset + 1):
                token_stream.consume()
        return min_count, max_count, False

    def _read_occurs_maximum(
        self,
        token_stream: ITokenStream,
        min_count: int,
        max_count: int | None,
        unbounded: bool,
    ) -> tuple[int | None, bool]:
        """Read an optional ``TO max`` / ``TO UNBOUNDED``; returns the
        updated ``(max_count, unbounded)``."""
        # Variable OCCURS: OCCURS min TO max [TIMES] DEPENDING ON var
        # (TO and the max count may each start a continuation line too;
        # the max-count read carries the same crossing guard as the first)
        self._skip_clause_separators(token_stream)
        nxt = token_stream.peek()
        if not (nxt and nxt.value and nxt.value.upper() == "TO"):
            return max_count, unbounded
        token_stream.consume()  # consume TO
        # ``OCCURS min TO UNBOUNDED`` (Enterprise COBOL 6.x): no declared
        # maximum, the same as the bare ``OCCURS UNBOUNDED`` form above.
        after_to = self._peek_next_meaningful(token_stream, offset=0)
        if after_to is not None and (after_to.value or "").upper() == "UNBOUNDED":
            self._skip_clause_separators(token_stream)
            token_stream.consume()
            return None, True
        max_token, max_offset = self._peek_count_token(token_stream)
        if max_token is not None:
            try:
                max_count = int(max_token.value)
            except (TypeError, ValueError):
                max_count = min_count
            for _ in range(max_offset + 1):
                token_stream.consume()
        return max_count, unbounded

    def _read_occurs_depending_on(
        self, token_stream: ITokenStream, occurs: OccursClause
    ) -> str | None:
        """Read an optional ``DEPENDING [ON] var [OF qualifier ...]``;
        returns the variable (qualifiers go on *occurs*)."""
        # DEPENDING ON clause (ON and the variable may each start a
        # continuation line; the variable read requires an IDENTIFIER, so
        # crossing the break can never swallow a level number)
        self._skip_clause_separators(token_stream)
        nxt = token_stream.peek()
        if not (nxt and nxt.value and nxt.value.upper() == "DEPENDING"):
            return None
        token_stream.consume()  # consume DEPENDING
        self._skip_clause_separators(token_stream)
        on_token = token_stream.peek()
        if on_token and on_token.value and on_token.value.upper() == "ON":
            token_stream.consume()  # consume ON
        self._skip_clause_separators(token_stream)
        dep_token = token_stream.peek()
        if not (
            dep_token
            and (
                dep_token.type == TokenType.IDENTIFIER
                or dep_token.type in UNRESERVED_KEYWORD_TYPES
            )
        ):
            return None
        token_stream.consume()
        # ``DEPENDING ON CNT OF CTL``: the qualifiers used to stop
        # the walk, so every KEY / INDEXED BY after them was
        # dropped as an unparsed token.
        occurs.depending_on_qualifiers = self._consume_qualifiers(token_stream)
        return dep_token.value

    def _parse_occurs_phrases(
        self, token_stream: ITokenStream, occurs: OccursClause
    ) -> None:
        """Parse the KEY and INDEXED BY phrases that follow the counts."""
        # ASCENDING / DESCENDING KEY IS key-1 [key-2 ...] phrases (may
        # repeat) and the INDEXED BY phrase, in either order: IBM accepts
        # ``INDEXED BY IX ASCENDING KEY K`` as well as the standard order
        # (#542). The KEY phrases are what makes a table valid for SEARCH
        # ALL (binary search), so dropping them loses real semantics.
        while True:
            self._skip_clause_separators(token_stream)
            nxt = token_stream.peek()
            word = nxt.value.upper() if nxt and nxt.value else ""
            if word in ("ASCENDING", "DESCENDING"):
                self._parse_occurs_key_phrase(token_stream, occurs, word)
            elif word == "INDEXED":
                self._parse_occurs_indexed_by(token_stream, occurs)
            else:
                break

    def _parse_occurs_key_phrase(
        self, token_stream: Any, occurs: Any, direction: str
    ) -> None:
        """``ASCENDING|DESCENDING [KEY] [IS] key-1 [key-2 ...]``."""
        token_stream.consume()  # consume ASCENDING/DESCENDING
        self._skip_clause_separators(token_stream)
        key_kw = token_stream.peek()
        if key_kw and key_kw.value and key_kw.value.upper() == "KEY":
            token_stream.consume()  # consume KEY
        self._skip_clause_separators(token_stream)
        is_kw = token_stream.peek()
        if is_kw and is_kw.value and is_kw.value.upper() == "IS":
            token_stream.consume()  # consume optional IS
        keys: list[str] = []
        while True:
            self._skip_clause_separators(token_stream)
            key_token = token_stream.peek()
            if key_token and key_token.type in (TokenType.COMMA, TokenType.SEMICOLON):
                # Comma-separated key list: the comma is only a
                # separator, never a key name -- consume and continue.
                token_stream.consume()
                continue
            if (
                key_token
                and key_token.type == TokenType.IDENTIFIER
                and key_token.value
                and key_token.value.upper() not in _OCCURS_PHRASE_WORDS
            ):
                keys.append(key_token.value)
                token_stream.consume()
                # A key may be qualified (``KEY IS K1 OF ENTRY``); the
                # key is the bare name, the qualifier only locates it.
                self._consume_qualifiers(token_stream)
            else:
                break
        if keys:
            occurs.add_key_clause(direction, keys)

    def _parse_occurs_indexed_by(self, token_stream: Any, occurs: Any) -> None:
        """``INDEXED [BY] index-1 [index-2 ...]`` (optionally comma-separated;
        INDEXED and BY may straddle a line break). Stops at a following
        ASCENDING / DESCENDING / KEY, which open a KEY phrase (#542)."""
        token_stream.consume()  # consume INDEXED
        self._skip_clause_separators(token_stream)
        by_token = token_stream.peek()
        if by_token and by_token.value and by_token.value.upper() == "BY":
            token_stream.consume()  # consume BY
        while True:
            self._skip_clause_separators(token_stream)
            idx_token = token_stream.peek()
            if idx_token and idx_token.type in (TokenType.COMMA, TokenType.SEMICOLON):
                token_stream.consume()
                continue
            if (
                idx_token
                and idx_token.type == TokenType.IDENTIFIER
                and (idx_token.value or "").upper() not in _OCCURS_PHRASE_WORDS
            ):
                occurs.add_index_name(idx_token.value)
                token_stream.consume()
            else:
                break

    def _warn_item_missing_period(
        self, token: Any, header: str, data_item: Any
    ) -> None:
        """Record that a data item was closed by *header* instead of its
        terminating period (IBM: "a period was assumed before ...")."""
        line = getattr(getattr(token, "location", None), "line", None)
        where = f" at line {line}" if line else ""
        item_name = getattr(data_item, "name", None) or "?"
        host = getattr(self._parser, "host", None)
        add_warning = getattr(host, "add_warning", None)
        if callable(add_warning):
            add_warning(
                f"Data item '{item_name}' missing its terminating period: a "
                f"period was assumed before '{header}'{where}"
            )

    def _warn_unknown_usage(self, token: Any, usage: str) -> None:
        """Record that *usage* is not a USAGE this parser can size."""
        line = getattr(getattr(token, "location", None), "line", None)
        where = f" at line {line}" if line else ""
        host = getattr(self._parser, "host", None)
        add_warning = getattr(host, "add_warning", None)
        if callable(add_warning):
            add_warning(
                f"Unsupported USAGE '{usage}'{where}: its storage size is "
                "unknown, so record offsets from this item on are unreliable"
            )

    def _warn_dropped_data_token(self, token: Any, data_item: Any) -> None:
        """Record a warning for an unrecognized data-item clause token."""
        if token is None or token.type in _WHITESPACE_TOKEN_TYPES:
            return
        value = (token.value or "").strip() if token.value else ""
        if not value:
            return
        line = getattr(getattr(token, "location", None), "line", None)
        where = f" at line {line}" if line else ""
        item_name = getattr(data_item, "name", None) or "?"
        host = getattr(self._parser, "host", None)
        add_warning = getattr(host, "add_warning", None)
        if callable(add_warning):
            add_warning(
                f"Unparsed token '{value}'{where} in data item '{item_name}' "
                "skipped: clause not fully supported; content dropped from the AST"
            )

    @staticmethod
    def _peek_next_meaningful(
        token_stream: ITokenStream, offset: int = 1, max_lookahead: int = 32
    ) -> Any:
        """Look ahead past layout-only tokens (NEWLINE/WHITESPACE/COMMENT/
        CONTINUATION), starting at ``offset`` token(s) past the current
        position. Unlike a plain ``peek(offset)``, this tolerates a clause
        keyword landing on a later source line than the token that precedes
        it (e.g. ``IS`` at end of line, the keyword on the next), which a
        fixed-offset peek would otherwise misclassify as "not this pattern".
        """
        i = offset
        limit = offset + max_lookahead
        while i < limit:
            tok = token_stream.peek(i)
            if tok is None:
                return None
            if tok.type not in _WHITESPACE_TOKEN_TYPES:
                return tok
            i += 1
        return None

    @staticmethod
    def _peek_past_newlines(token_stream: ITokenStream) -> Token | None:
        """The first token after any NEWLINE tokens, without consuming."""
        k = 0
        while True:
            t = token_stream.peek(k)
            if t is None or t.type != TokenType.NEWLINE:
                return t
            k += 1

    @staticmethod
    def _skip_newlines(token_stream: ITokenStream) -> None:
        """Consume any NEWLINE tokens at the current position."""
        while not token_stream.is_empty():
            t = token_stream.peek()
            if t and t.type == TokenType.NEWLINE:
                token_stream.consume()
            else:
                break

    @staticmethod
    def _skip_clause_separators(token_stream: ITokenStream) -> None:
        """Consume NEWLINE, ``,`` and ``;`` tokens at the current position.

        Inside an OCCURS clause the sub-clauses may be comma/semicolon
        separated (NIST NC245A: ``OCCURS 15 TIMES;\n INDEXED BY IN1,
        INDEX1,``); a separator is layout, never an operand.
        """
        while not token_stream.is_empty():
            t = token_stream.peek()
            if t and (
                t.type == TokenType.NEWLINE or t.type in _CLAUSE_SEPARATOR_TOKEN_TYPES
            ):
                token_stream.consume()
            else:
                break

    def _consume_qualifiers(self, token_stream: ITokenStream) -> list[str]:
        """Consume an ``OF|IN data-name`` qualifier chain; return the names.

        ``OCCURS ... DEPENDING ON CNT OF CTL`` is how a counter whose name
        is not unique is written.  ``OF``/``IN`` is only taken when a name
        follows it, so a malformed clause cannot swallow anything else.
        """
        qualifiers: list[str] = []
        while True:
            keyword = self._peek_next_meaningful(token_stream, offset=0)
            if not (
                keyword and keyword.value and keyword.value.upper() in ("OF", "IN")
            ):
                break
            self._skip_newlines(token_stream)
            name = self._peek_next_meaningful(token_stream, offset=1)
            if name is None or (
                name.type != TokenType.IDENTIFIER
                and name.type not in UNRESERVED_KEYWORD_TYPES
            ):
                break
            token_stream.consume()  # OF / IN
            self._skip_newlines(token_stream)
            qualifiers.append(name.value)
            token_stream.consume()
        return qualifiers

    @staticmethod
    def _peek_count_token(token_stream: ITokenStream) -> tuple[Any, int]:
        """Locate an OCCURS count/max token without consuming anything.

        Returns ``(token, newline_offset)`` where *newline_offset* is how
        many NEWLINE tokens precede the count at the current position, or
        ``(None, 0)`` when no acceptable count is present. Non-destructive
        so the caller can decline to cross a line break.

        Acceptance rules encode the error-recovery guard the plain
        skip-newlines-then-read version lacked: a NUMERIC_LITERAL (3+
        digits -- can never start a data item) is always the count; a
        LEVEL_NUMBER on the *same* line keeps the historical unconditional
        read; a LEVEL_NUMBER on a *following* line is the count only when
        the token after it (past further newlines) reads like the OCCURS
        clause continuing (TIMES/TO/DEPENDING/INDEXED/ASCENDING/
        DESCENDING/PIC...) or ending (a period, or end of input). Otherwise -- e.g. a malformed ``OCCURS`` with
        no count, followed by the next item's ``05  WS-NEXT`` -- the
        two-digit token is that next item's own level number, and
        consuming it would delete the item from the AST.
        """
        offset = 0
        tok = token_stream.peek(offset)
        while tok is not None and tok.type == TokenType.NEWLINE:
            offset += 1
            tok = token_stream.peek(offset)
        if tok is None:
            return None, 0
        if tok.type == TokenType.NUMERIC_LITERAL:
            return tok, offset
        if tok.type != TokenType.LEVEL_NUMBER:
            return None, 0
        if offset == 0:
            return tok, 0
        follow_offset = offset + 1
        follow = token_stream.peek(follow_offset)
        # a separator comma after the count is a separator space (META-C16)
        while follow is not None and (
            follow.type in (TokenType.NEWLINE, TokenType.SEMICOLON)
            or follow.value == ","
        ):
            follow_offset += 1
            follow = token_stream.peek(follow_offset)
        # A data item's level number is followed by its name (a user word or
        # FILLER) or, for a nameless entry, by a clause; the count is
        # followed by TIMES/TO/... or by the entry's terminating period.
        # A period or end of input after the token therefore means it is
        # the count: ``OCCURS`` at the end of one line and ``60.`` on the
        # next (NIST EXEC85) had read as a phantom ``60`` item.
        if follow is None or follow.type in (TokenType.PERIOD, TokenType.EOF):
            return tok, offset
        follow_upper = follow.value.upper() if follow.value else ""
        if (
            follow_upper
            in (
                "TIMES",
                "TO",
                "DEPENDING",
                "INDEXED",
                "ASCENDING",
                "DESCENDING",
                "KEY",
                "PIC",
                "PICTURE",
            )
            or follow_upper in _COUNT_FOLLOW_CLAUSES
        ):
            return tok, offset
        return None, 0

    @staticmethod
    def _period_is_picture_decimal(period: Any, nxt: Any) -> bool:
        """Decide whether a PERIOD token is an editing decimal point.

        An interior decimal point is written with no surrounding space, so the
        next token sits on the same line in the immediately adjacent column and
        is itself a picture symbol (e.g. the ``.`` in ``ZZ9.99``). The entry's
        terminating period, by contrast, is followed by whitespace, a newline,
        or a different construct.
        """
        if nxt is None or nxt.type in (TokenType.NEWLINE, TokenType.EOF):
            return False
        # A period abutting a comma or the entry's terminating period is
        # still a PICTURE character: ``PIC 999..`` is the 4-byte ``999.``.
        if nxt.type not in _PICTURE_DECIMAL_FOLLOW_TYPES | _PICTURE_PUNCTUATION:
            return False
        return _abuts(period, nxt)

    def parse_picture_clause(self, token_stream: ITokenStream) -> str | None:
        """Parse PICTURE clause pattern.

        Returns the picture pattern string (e.g., 'X(10)', '9(5)', '9(7)V99',
        'ZZ,ZZ9.99-', '$$$,$$9.99').
        """
        # Optional IS: PICTURE IS <pattern> / PIC IS <pattern>. Consumed
        # here (rather than by callers) so every caller gets it.
        # Previously unhandled: the pattern-token dispatch below has no
        # branch for TokenType.IS, so an unconsumed IS fell straight
        # through to the caller's clause loop, which (seeing no picture
        # pattern was returned) moved on and then silently dropped IS, the
        # whole pattern, and any numeric literal in it (misread as a new
        # data item's level number) as unrecognized clause tokens.
        self._skip_newlines(token_stream)
        is_token = token_stream.peek()
        if is_token and is_token.type == TokenType.IS:
            token_stream.consume()
            self._skip_newlines(token_stream)

        scan = _PictureScan()
        while not token_stream.is_empty():
            token = token_stream.peek()
            if not token:
                break
            # Stop at specific keywords when outside parentheses
            if scan.paren_depth == 0 and self._picture_ends_before(
                token_stream, token, scan.prev_token
            ):
                break
            if not self._collect_picture_token(token_stream, token, scan):
                break

        self._picture_currency_symbols = frozenset(scan.currency_symbols)
        result = "".join(scan.parts) if scan.parts else None
        return result

    def _picture_ends_before(
        self, token_stream: ITokenStream, token: Token, prev_token: Token | None
    ) -> bool:
        """True when *token* (outside parentheses, not consumed) ends the
        picture pattern rather than continuing it."""
        if (
            token.type in _PICTURE_PATTERN_TOKEN_TYPES
            and prev_token is not None
            and _follows_gap(prev_token, token)
        ):
            return True
        if token.type == TokenType.PERIOD:
            # An interior '.' is an editing decimal point and stays in the
            # pattern (``_collect_picture_token`` appends it); the
            # terminating period ends the clause.
            return not self._period_is_picture_decimal(token, token_stream.peek(1))
        # Stop at keywords that follow picture clause
        if token.value and token.value.upper() in _PICTURE_TERMINATOR_KEYWORDS:
            return True
        # Also stop at COMP token types
        return token.type in _COMP_TOKEN_TYPES

    def _collect_picture_token(
        self, token_stream: ITokenStream, token: Token, scan: "_PictureScan"
    ) -> bool:
        """Consume *token* into the pattern held by *scan*. False when the
        pattern ends here (the token may or may not have been consumed)."""
        tok_type = token.type
        # Collect picture pattern tokens
        if tok_type in _PICTURE_PATTERN_TOKEN_TYPES:
            # All these token types can be part of a picture pattern.
            # A numeric literal's value is canonical (``9,9`` under
            # DECIMAL-POINT IS COMMA reads ``9.9``); the picture wants
            # the characters as written.
            token_value = (
                token.raw_value
                if tok_type == TokenType.NUMERIC_LITERAL and token.raw_value
                else token.value
            )
            if scan.paren_depth == 0 and token_value.endswith("."):
                scan.parts.append(token_value[:-1])
                token_stream.consume()
                return False
            scan.parts.append(token_value)
            token_stream.consume()
        # Editing symbols emitted as their own token types ($ + - * /)
        elif tok_type in _PICTURE_SYMBOL_TOKEN_TYPES:
            scan.parts.append(token.value)
            if tok_type == TokenType.CURRENCY and token.value != "$":
                # A SPECIAL-NAMES CURRENCY SIGN symbol (the lexer only
                # emits a non-``$`` CURRENCY token for a declared one).
                scan.currency_symbols.add(token.value)
            token_stream.consume()
        elif tok_type == TokenType.PERIOD and scan.paren_depth == 0:
            # Only reached for an interior editing decimal point:
            # ``_picture_ends_before`` stops at the terminating period.
            scan.parts.append(".")
            token_stream.consume()
        elif token.value in ("(", ")"):
            scan.parts.append(token.value)
            scan.paren_depth += 1 if token.value == "(" else -1
            token_stream.consume()
        elif token.value == ",":
            # An editing comma (``ZZ,ZZ9``) is always followed by more
            # pattern; a comma followed by a clause word, the period or
            # a line break is the NIST-style clause separator (``PIC X,
            # VALUE 'A'``) and must not be glued onto the pattern.
            if scan.paren_depth == 0 and self._comma_ends_picture(token_stream):
                token_stream.consume()
                return False
            scan.parts.append(token.value)
            token_stream.consume()
        elif tok_type == TokenType.SEMICOLON and scan.paren_depth == 0:
            # ``PIC S999999; OCCURS 10 TIMES`` (NIST NC245A)
            token_stream.consume()
            return False
        elif tok_type == TokenType.NEWLINE:
            return self._picture_line_break(token_stream, scan)
        else:
            return False
        scan.prev_token = token
        return True

    def _picture_line_break(
        self, token_stream: ITokenStream, scan: "_PictureScan"
    ) -> bool:
        """A NEWLINE inside the pattern. False when it ends the pattern
        (NEWLINE left unconsumed).

        Outside parentheses a line break is a separator like a space, so it
        ends the character-string (a PICTURE string is split across lines
        only by a ``-`` continuation line, which normalization has already
        joined). Gluing the next line on read ``PIC X(3)`` / ``VALUES ...``
        as the pattern ``X(3)VALUES``.
        """
        if scan.paren_depth == 0:
            next_item_token = self._picture_clause_next_item_token(token_stream)
            if next_item_token is not None:
                self._warn_picture_clause_missing_terminator(next_item_token)
            return False
        token_stream.consume()
        scan.prev_token = None
        return True

    @staticmethod
    def _comma_ends_picture(token_stream: ITokenStream) -> bool:
        """True when the ``,`` at the current position is a clause separator
        rather than an editing symbol: nothing pattern-shaped follows it."""
        nxt = token_stream.peek(1)
        if nxt is None:
            return True
        if nxt.type == TokenType.PERIOD:
            # A comma is a separator only when a space follows it: abutting
            # the entry's terminating period it is the picture's last
            # character (``PIC 9,9,9,.`` is 6 bytes, NIST NC125A).
            comma = token_stream.peek()
            return comma is None or not _abuts(comma, nxt)
        if nxt.type in (TokenType.NEWLINE, TokenType.EOF):
            return True
        if nxt.type in _COMP_TOKEN_TYPES:
            return True
        value = (nxt.value or "").upper()
        return value in _PICTURE_TERMINATOR_KEYWORDS or value in ("PIC", "PICTURE")

    @staticmethod
    def _picture_clause_next_item_token(token_stream: ITokenStream) -> Any:
        """Look past the NEWLINE at the current stream position for a fresh
        ``level-number [data-name]`` header (the start of the *next* data
        item entry, possibly anonymous/FILLER) rather than more picture
        pattern.

        A bare, unparenthesized LEVEL_NUMBER never legally appears inside a
        PICTURE pattern -- occurrence/repetition counts are always written
        in parentheses (e.g. ``9(05)``) -- but the lexer types every 1-2
        digit integer as LEVEL_NUMBER regardless of context, including the
        legitimate case of a multi-line picture pattern built only from the
        two digit-shaped picture symbols, ``9`` (digit position) and ``0``
        (zero-insertion) -- e.g. a pattern split as ``PIC 9\\n99.``. Two
        independent signals distinguish a genuine next-item header from
        that case:

        - The LEVEL_NUMBER's value contains a digit other than ``0``/``9``
          (e.g. the ``5`` in ``05``) -- no legal PICTURE symbol produces
          such a digit, so the token can only be a real level number,
          regardless of what follows it (covers unnamed/anonymous items
          and items introduced directly by a clause keyword, e.g.
          ``05  REDEFINES ...`` with no data-name).
        - The LEVEL_NUMBER is immediately followed by an IDENTIFIER (a
          named or ``FILLER`` data item -- both lex as IDENTIFIER) --
          covers the remaining case of an all-0/9 level number (``99``,
          ``90``, ...) that happens to carry a name.

        Returns the LEVEL_NUMBER token when either signal fires, else None
        -- preserving the legitimate multi-line PICTURE continuation case
        (e.g. ``PIC 9(5)\\n   V99.``), where the token after the newline is
        not a LEVEL_NUMBER at all.
        """
        offset = 0
        token = token_stream.peek(offset)
        while token is not None and token.type == TokenType.NEWLINE:
            offset += 1
            token = token_stream.peek(offset)
        if token is None or token.type != TokenType.LEVEL_NUMBER:
            return None
        value = token.value or ""
        if value and any(ch not in "09" for ch in value):
            return token
        next_token = token_stream.peek(offset + 1)
        if next_token is None or next_token.type != TokenType.IDENTIFIER:
            return None
        return token

    def _warn_picture_clause_missing_terminator(self, next_item_token: Any) -> None:
        """Record a warning when a PICTURE clause is stopped early because
        what follows its newline looks like the next data item's own
        level-number/name pair. Consistent with the ``ParseResult.warnings``
        "dropped-content signal" contract other silent-drop fixes in this
        codebase use -- this is the difference between a clean-looking
        `success=True, warnings=[]` parse and one that actually lost data.
        """
        line = getattr(getattr(next_item_token, "location", None), "line", None)
        where = f" before line {line}" if line else ""
        host = getattr(self._parser, "host", None)
        add_warning = getattr(host, "add_warning", None)
        if callable(add_warning):
            add_warning(
                f"PICTURE clause has no terminating period{where}: stopped "
                "at what looks like the next data item's level number and "
                "name; the terminating period may have been lost to "
                "fixed-format column-72 truncation"
            )

    def parse_value_clause(self, token_stream: ITokenStream) -> str | None:
        """Parse VALUE clause value.

        Returns the value string.

        The lexer types 1-2 digit integers as LEVEL_NUMBER everywhere (even
        after VALUE), so LEVEL_NUMBER is accepted as a numeric literal here —
        after a consumed VALUE keyword a level number can only be a literal.
        A MINUS/PLUS token followed by a numeric is a signed literal.

        The clause's operand may start on the physical line after the
        `VALUE`/`IS` keyword with no fixed-format `-` continuation
        indicator required (ordinary multi-line clause continuation, legal
        COBOL, same as any other clause in this division) -- so NEWLINE
        tokens are skipped both before and after an optional `IS`, mirroring
        `_skip_newlines`'s use elsewhere in this file (e.g. the OCCURS
        ASCENDING/DESCENDING KEY and INDEXED BY clauses).
        """
        self._skip_newlines(token_stream)
        token = token_stream.peek()
        if not token:
            return None

        # Optional IS: VALUE IS <literal>
        if token.type == TokenType.IS:
            token_stream.consume()
            self._skip_newlines(token_stream)
            token = token_stream.peek()
            if not token:
                return None

        # ALL <literal>: the literal (or figurative constant) fills the
        # item by repetition, e.g. VALUE ALL '='. Returned as
        # `ALL "<literal>"` so the clause round-trips as legal COBOL
        # (MOVE ALL "=" TO X). A bare ALL with nothing repeatable after
        # it keeps the previous plain-figurative-constant behavior.
        if token.type == TokenType.FIGURATIVE_CONSTANT and token.value.upper() == "ALL":
            token_stream.consume()
            self._skip_newlines(token_stream)
            literal = token_stream.peek()
            if literal and literal.type == TokenType.STRING_LITERAL:
                token_stream.consume()
                return f"ALL {literal_source(literal)}"
            if literal and literal.type == TokenType.FIGURATIVE_CONSTANT:
                token_stream.consume()
                return f"ALL {literal.value}"
            return "ALL"

        sign = ""
        if token.type in (TokenType.MINUS, TokenType.PLUS):
            next_token = token_stream.peek(1)
            if next_token and next_token.type in (
                TokenType.NUMERIC_LITERAL,
                TokenType.LEVEL_NUMBER,
            ):
                sign = token.value
                token_stream.consume()
                token = next_token
            else:
                return None

        if token.type in [
            TokenType.STRING_LITERAL,
            TokenType.NUMERIC_LITERAL,
            TokenType.FIGURATIVE_CONSTANT,
            TokenType.LEVEL_NUMBER,
        ]:
            value = (
                literal_source(token)
                if token.type == TokenType.STRING_LITERAL
                else f"{sign}{token.value}"
            )
            token_stream.consume()
            return value
        elif token.type == TokenType.IDENTIFIER:
            value = token.value
            token_stream.consume()
            return value

        return None

    def _consume_binary_sign(
        self,
        token_stream: ITokenStream,
        data_item: CobolDataItem | None,
    ) -> None:
        """Consume optional ``SIGNED`` / ``UNSIGNED`` after ``BINARY-*``."""
        self._skip_newlines(token_stream)
        nxt = token_stream.peek()
        if nxt is not None and (nxt.value or "").upper() in ("SIGNED", "UNSIGNED"):
            if data_item is not None:
                data_item.usage_unsigned = (nxt.value or "").upper() == "UNSIGNED"
            token_stream.consume()

    def parse_usage_clause(
        self,
        token_stream: ITokenStream,
        data_item: CobolDataItem | None = None,
    ) -> str | None:
        """Parse USAGE clause value.

        Returns the usage type (e.g., COMP-3, COMP-5, DISPLAY, DISPLAY-1).

        Optional IS: USAGE IS <keyword> / USAGE <keyword>. Consumed here,
        mirroring the ``parse_picture_clause`` / ``parse_value_clause`` IS
        handling above, so a leading IS token doesn't fall through
        unmatched (none of the branches below accept ``TokenType.IS``) and
        get silently dropped -- with a spurious "Unparsed token" warning --
        by the caller's generic clause-recovery branch.
        """
        self._skip_newlines(token_stream)
        is_token = token_stream.peek()
        if is_token and is_token.type == TokenType.IS:
            token_stream.consume()
            self._skip_newlines(token_stream)

        token = token_stream.peek()
        if not token:
            return None

        # Check for COMP token types first (COMP_1, COMP_2, etc.)
        if token.type in _COMP_TOKEN_TYPES:
            usage = token.value.upper()
            token_stream.consume()
            return usage

        # DISPLAY-1 lexes as its own token type (see lexer.py's DISPLAY-1
        # keyword mapping), not IDENTIFIER and not a value in
        # _COMP_KEYWORDS, so it needs an explicit check here.
        if token.type == TokenType.DISPLAY_1:
            usage = token.value.upper()
            token_stream.consume()
            return usage

        # Check for regular IDENTIFIER
        if token.type == TokenType.IDENTIFIER:
            usage = token.value.upper()
            token_stream.consume()
            if usage in FIXED_SIZE_USAGES and usage.startswith("BINARY-"):
                # ``BINARY-LONG [SIGNED|UNSIGNED]``: the sign does not
                # change the width, but UNSIGNED flips signedness.
                self._consume_binary_sign(token_stream, data_item)
            elif not is_known_usage(usage):
                # A word nothing here can size (``USAGE IS COMPX``, a vendor
                # extension): say so instead of storing it silently (#524).
                self._warn_unknown_usage(token, usage)
            return usage

        # Check for COMP variations that are tokenized differently
        if token.value and token.value.upper() in _COMP_KEYWORDS:
            usage = token.value.upper()
            token_stream.consume()
            return usage

        return None
