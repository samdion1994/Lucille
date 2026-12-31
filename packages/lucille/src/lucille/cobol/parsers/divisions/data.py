"""Data Division parser for COBOL programs.

This module implements parsing of the Data Division which contains:
- FILE SECTION: File descriptions and records
- WORKING-STORAGE SECTION: Working variable definitions
- LOCAL-STORAGE SECTION: Local variable definitions
- LINKAGE SECTION: Program parameter definitions

The :class:`DataDivisionParser` owns the section scan loop, the level-number
hierarchy building, and the AST node creation. The detailed entry parsing is
delegated to focused collaborators:

- :class:`~.data_clauses.DataItemClauseParser` — data-description entries and
  their clauses (PICTURE, VALUE, USAGE, OCCURS, ...)
- :class:`~.data_file_description.FileDescriptionClauseParser` — FD/SD
  file-description clause capture
- :class:`~.data_special_entries.SpecialEntryParser` — level-88 condition
  names, level-66 RENAMES, and data-division EXEC SQL blocks
"""

import re
from dataclasses import dataclass, field
from typing import Any

from lucille.cobol.frontend.interfaces import ITokenStream
from lucille.cobol.lexer import TokenType
from lucille.cobol.models.ast_base import ASTNode, SourceLocation
from lucille.cobol.models.data_items import (
    CobolDataItem,
    ConditionNameItem,
    RenamesItem,
    _implied_picture_usage,
)
from lucille.cobol.models.program import CobolDivision, CobolSection
from lucille.cobol.models.sql_statements import ExecSQLStatement
from lucille.cobol.parsers.statements._utils import (
    exec_sql_interface,
    peek_past_noise,
    skip_whitespace,
)

from .base import DIVISION_KEYWORDS, BaseDivisionParser, at_division_boundary
from .data_clauses import _DIVISION_TOKEN_TYPES, DataItemClauseParser
from .data_file_description import FileDescriptionClauseParser
from .data_report_description import ReportDescriptionClauseParser
from .data_special_entries import SpecialEntryParser

# Usages that only make sense on a numeric item.  A group USAGE of one of
# these is not pushed onto an alphanumeric child (which the compiler would
# reject anyway): leaving it DISPLAY keeps its width the PICTURE's width
# instead of inventing a packed/binary size for a PIC X.
_NUMERIC_ONLY_USAGES: frozenset[str] = frozenset(
    {
        "BINARY",
        "COMP",
        "COMP-3",
        "COMP-4",
        "COMP-5",
        "COMPUTATIONAL",
        "COMPUTATIONAL-3",
        "COMPUTATIONAL-4",
        "COMPUTATIONAL-5",
        "PACKED-DECIMAL",
    }
)
_REPEAT_COUNT_RE = re.compile(r"\(\d+\)")
_NUMERIC_PIC_CHARS = frozenset("S9VP")


def _at_unit_boundary(token_stream: ITokenStream, value_upper: str) -> bool:
    """True at ``END PROGRAM`` / ``END FUNCTION`` or a header-less
    ``PROGRAM-ID`` / ``FUNCTION-ID``: the end of this program's DATA
    DIVISION when it has no PROCEDURE DIVISION. Reading past them swallowed
    the next unit."""
    if value_upper in ("PROGRAM-ID", "FUNCTION-ID"):
        return True
    if value_upper != "END":
        return False
    nxt = token_stream.peek(1)
    offset = 1
    while nxt is not None and nxt.type.name == "NEWLINE":
        offset += 1
        nxt = token_stream.peek(offset)
    return nxt is not None and (nxt.value or "").upper() in ("PROGRAM", "FUNCTION")


def _at_line(token: Any) -> str:
    line = getattr(getattr(token, "location", None), "line", None)
    return f" at line {line}" if line else ""


def _starts_data_entry(token_stream: ITokenStream) -> bool:
    """True when the cursor is at a level number followed by a data-name or
    FILLER: the start of a data description entry."""
    token = token_stream.peek(0)
    if token is None or token.type != TokenType.LEVEL_NUMBER:
        return False
    nxt, _ = peek_past_noise(token_stream, 1)
    return nxt is not None and (
        nxt.type == TokenType.IDENTIFIER or (nxt.value or "").upper() == "FILLER"
    )


def _is_numeric_picture(item: CobolDataItem) -> bool:
    """True when *item* has a plain (unedited) numeric PICTURE."""
    picture = item.picture_clause
    if picture is None or picture.is_edited:
        return False
    body = _REPEAT_COUNT_RE.sub("", picture.pattern.upper())
    return bool(body) and set(body) <= _NUMERIC_PIC_CHARS


def propagate_group_usage_and_sign(
    items: list[Any],
    usage: str | None = None,
    sign_clause: str | None = None,
    usage_unsigned: bool = False,
) -> None:
    """Push a group's USAGE and SIGN clauses down to its subordinates.

    IBM Enterprise COBOL: a USAGE (or SIGN) clause written on a group item
    applies to every subordinate elementary item, and an entry that states
    its own clause overrides it for itself and everything below it.  Without
    this, ``05 G COMP-3. 10 A PIC S9(5).`` sized ``A`` as five DISPLAY
    bytes instead of three packed ones, and every offset after it drifted.

    Decided after clause parsing (``usage_explicit`` is set by
    ``CobolDataItem.set_usage``, which the clause loop calls).  Only entries with
    no USAGE clause of their own inherit; a subordinate group that inherits
    is re-labelled too so the AST says what the storage is, but its
    ``usage_explicit`` stays False.  SIGN is only stamped on signed numeric
    elementary items, the only ones it can describe.
    """
    for item in items:
        if not isinstance(item, CobolDataItem):
            continue
        item_usage = usage
        item_usage_unsigned = usage_unsigned
        if item.group_usage is not None:
            # ``GROUP-USAGE NATIONAL``: the group and everything below it
            # that states no USAGE of its own is national.
            item_usage = item.group_usage
            item_usage_unsigned = False
            if not item.usage_explicit:
                item.usage = item.group_usage
                item.usage_unsigned = False
        elif item.usage_explicit:
            item_usage = item.usage
            item_usage_unsigned = item.usage_unsigned
        elif (
            usage is not None
            and (
                item.picture_clause is None
                or _implied_picture_usage(item.picture_clause) is None
            )
            and (
                usage.upper() not in _NUMERIC_ONLY_USAGES
                or item.picture_clause is None
                or _is_numeric_picture(item)
            )
        ):
            item.usage = usage
            item.usage_unsigned = usage_unsigned
        children = [c for c in item.children if isinstance(c, CobolDataItem)]
        if children:
            propagate_group_usage_and_sign(
                children,
                item_usage,
                item.sign_clause or sign_clause,
                item_usage_unsigned,
            )
        elif (
            item.sign_clause is None
            and sign_clause is not None
            and item.picture_clause is not None
            and item.picture_clause.is_signed
        ):
            item.sign_clause = sign_clause


# Hoisted out of _parse_section -- these were being rebuilt as set
# literals on every call.
_SECTION_KEYWORDS: frozenset[str] = frozenset(
    {
        "SECTION",
        "FILE",
        "WORKING-STORAGE",
        "LOCAL-STORAGE",
        "LINKAGE",
        "DATA",
        "PROCEDURE",
        "ENVIRONMENT",
        "IDENTIFICATION",
    }
)
# REPORT SECTION joined this set on 2026-09-02: its RD entries and report
# groups are parsed (see _parse_section's ``section_name == "REPORT"``
# branches and data_report_description.py) instead of skipped.
_SECTION_BREAK_HEADERS: frozenset[str] = frozenset(
    {"FILE", "WORKING-STORAGE", "LOCAL-STORAGE", "LINKAGE", "REPORT"}
)
# SCREEN SECTION and COMMUNICATION SECTION have their own grammars
# (screen-field clauses, CD entries) that this parser does not model. They
# must still break any section scan that's currently in progress --
# otherwise their content (which also starts with level numbers) is
# silently absorbed as bogus nested items of whatever section preceded them
# (usually WORKING-STORAGE). See _skip_section.
_UNSUPPORTED_SECTION_HEADERS: frozenset[str] = frozenset({"SCREEN", "COMMUNICATION"})

#: Screen-description clause words that can follow a level number in place of
#: a screen-item name (``05 LINE 1 COLUMN 7 ...``). The lexer makes several
#: of them plain identifiers, so they are told apart by spelling.
_SCREEN_CLAUSE_WORDS: frozenset[str] = frozenset(
    {
        "FILLER",
        "LINE",
        "LINES",
        "COLUMN",
        "COL",
        "PLUS",
        "BLANK",
        "BELL",
        "BEEP",
        "BLINK",
        "HIGHLIGHT",
        "LOWLIGHT",
        "REVERSE-VIDEO",
        "UNDERLINE",
        "FOREGROUND-COLOR",
        "FOREGROUND-COLOUR",
        "BACKGROUND-COLOR",
        "BACKGROUND-COLOUR",
        "VALUE",
        "PIC",
        "PICTURE",
        "USING",
        "FROM",
        "TO",
        "AUTO",
        "AUTO-SKIP",
        "SECURE",
        "NO-ECHO",
        "REQUIRED",
        "FULL",
        "ERASE",
        "EOL",
        "EOS",
        "SIGN",
        "JUSTIFIED",
        "JUST",
        "BLANK-WHEN-ZERO",
        "USAGE",
        "OCCURS",
        "GLOBAL",
        "PROMPT",
        "SIZE",
        "CONTROL",
    }
)
_NOISE_TOKEN_TYPES: frozenset[TokenType] = frozenset(
    {TokenType.NEWLINE, TokenType.WHITESPACE, TokenType.COMMENT}
)
#: Screen-field clauses whose operand is a data item: ``FROM`` is DISPLAYed,
#: ``TO`` is stored by ACCEPT, ``USING`` is both.
_SCREEN_DATA_CLAUSES: frozenset[str] = frozenset({"USING", "FROM", "TO"})
#: Screen-field clauses whose value may be a data item rather than a literal
#: (``LINE WS-ROW``, ``FOREGROUND-COLOR IS WS-COLOR``): read when the screen
#: is displayed, so the item is used.
_SCREEN_VALUE_CLAUSES: frozenset[str] = frozenset(
    {
        "LINE",
        "COLUMN",
        "COL",
        "FOREGROUND-COLOR",
        "FOREGROUND-COLOUR",
        "BACKGROUND-COLOR",
        "BACKGROUND-COLOUR",
        "SIZE",
        "CONTROL",
    }
)
#: Words that may sit between such a clause and its value.
_SCREEN_VALUE_NOISE: frozenset[str] = frozenset({"NUMBER", "IS", "PLUS", "+", "-"})


class DataDivisionParser(BaseDivisionParser):
    """Parser for COBOL Data Division.

    Handles data structure definitions with section support.
    Supports FILE, WORKING-STORAGE, LOCAL-STORAGE, and LINKAGE sections.
    """

    division_name: str | None = "DATA"
    division_keywords: tuple[str, ...] = ()

    def __init__(self) -> None:
        """Initialize the Data Division parser and its entry collaborators."""
        super().__init__()
        self._clause_parser = DataItemClauseParser(self)
        self._fd_parser = FileDescriptionClauseParser()
        self._rd_parser = ReportDescriptionClauseParser()
        self._special_entries = SpecialEntryParser(self)

    _DIRECT_SECTIONS: dict[str, str] = {
        "FILE": "file",
        "WORKING-STORAGE": "working_storage",
        "LOCAL-STORAGE": "local_storage",
        "LINKAGE": "linkage",
    }

    @staticmethod
    def _at_division_stop(token_stream: ITokenStream, token_value: str) -> bool:
        """True when *token_value* marks the next division or program unit."""
        # Handle both bare keywords and composite tokens (e.g. "PROCEDURE DIVISION")
        stop_div = ("IDENTIFICATION", "ENVIRONMENT", "PROCEDURE")
        if token_value in stop_div:
            return True
        if any(token_value == f"{kw} DIVISION" for kw in stop_div):
            return True
        return _at_unit_boundary(token_stream, token_value)

    def parse_division(self, token_stream: ITokenStream) -> dict[str, Any]:
        """Parse Data Division content.

        Parses optional sections:
        - FILE SECTION
        - WORKING-STORAGE SECTION
        - LOCAL-STORAGE SECTION
        - LINKAGE SECTION

        Args:
            token_stream: Token stream positioned after division header

        Returns:
            Dictionary containing parsed data sections
        """
        sections: dict[str, Any] = {}

        # Parse sections until we reach next division or EOF
        while not token_stream.is_empty():
            token = token_stream.peek(0)
            # A non-empty stream always has a token at the cursor.
            if not token:  # pragma: no cover
                break

            token_value = token.value.upper()

            # Check if we've reached next division
            if self._at_division_stop(token_stream, token_value):
                break

            # Parse specific sections
            section_key = self._DIRECT_SECTIONS.get(token_value)
            if section_key is not None:
                sections[section_key] = self._parse_section(token_stream, token_value)
            elif token_value == "REPORT" and self._next_is_section_keyword(
                token_stream
            ):
                sections["report"] = self._parse_section(token_stream, "REPORT")
            elif token_value in _UNSUPPORTED_SECTION_HEADERS and (
                self._next_is_section_keyword(token_stream)
            ):
                sections[token_value.lower()] = self._skip_section(
                    token_stream, token_value
                )
            else:
                # Unknown section - skip it for error recovery, but never a
                # data entry without saying so.
                if _starts_data_entry(token_stream):
                    nxt, _ = peek_past_noise(token_stream, 1)
                    self._warn(
                        f"Data entry '{token.value} {nxt.value if nxt else ''}'"
                        f"{_at_line(token)} "
                        "is not inside a section and was skipped"
                    )
                token_stream.consume()

        return sections

    def _warn(self, message: str) -> None:
        add_warning = getattr(self.host, "add_warning", None)
        if callable(add_warning):
            add_warning(message)

    def _parse_section(
        self, token_stream: ITokenStream, section_name: str
    ) -> dict[str, Any]:
        """Parse a data section.

        Format: SECTION-NAME SECTION. [data-items]

        Args:
            token_stream: Token stream positioned at section keyword
            section_name: Name of the section (FILE, WORKING-STORAGE, etc.)

        Returns:
            Dictionary containing section content with parsed data items
        """
        # Capture the section keyword's own location before consuming it (the
        # AST node must report where this section actually starts, not its
        # parent division's location).
        section_token = token_stream.peek(0)
        section_location = section_token.location if section_token else None
        self._consume_section_header(token_stream)

        # Parse data items until we reach next section or division
        state = _SectionState(section_name)
        while not token_stream.is_empty():
            token = token_stream.peek()
            # A non-empty stream always has a token at the cursor.
            if not token:  # pragma: no cover
                break
            # Check if we've reached next section/division (by token type, not
            # just value check)
            if token.type in _DIVISION_TOKEN_TYPES:
                break
            # Cheap parenthesis tracking before any keyword work.
            if token.value in ("(", ")"):
                state.paren_depth += 1 if token.value == "(" else -1
                token_stream.consume()
                continue
            # Compute upper-cased value once per iteration.
            value_upper = token.value.upper() if token.value else ""
            boundary = self._section_boundary(
                token_stream, token, value_upper, section_name
            )
            if boundary == "end":
                break
            if boundary == "skip":
                token_stream.consume()
                continue
            if not self._take_section_entry(token_stream, token, value_upper, state):
                # Skip unexpected tokens
                token_stream.consume()

        # Build hierarchical structure based on level numbers
        hierarchical_items = self._build_data_hierarchy(state.data_items)

        result: dict[str, Any] = {
            "type": section_name.lower().replace("-", "_"),
            "data_items": hierarchical_items,
            "exec_sql_items": state.exec_sql_items,
        }
        if state.report_files:
            result["report_files"] = state.report_files
        # Callers dispatch on the token at the cursor, so it has a location.
        if section_location is not None:  # pragma: no branch
            result["location"] = section_location
        return result

    @staticmethod
    def _consume_section_header(token_stream: ITokenStream) -> None:
        """Consume ``name [SECTION] [.]`` at the cursor."""
        token_stream.consume()
        _dt = token_stream.peek()
        if _dt and _dt.value and _dt.value.upper() == "SECTION":
            token_stream.consume()
        _dp = token_stream.peek()
        if _dp and _dp.type == TokenType.PERIOD:
            token_stream.consume()

    def _section_boundary(
        self,
        token_stream: ITokenStream,
        token: Any,
        value_upper: str,
        section_name: str,
    ) -> str | None:
        """``"end"`` when *token* ends the section, ``"skip"`` for a stray word.

        None when the token belongs to the section.
        """
        # Stop when we encounter the next section header or division header.
        if (
            value_upper in _SECTION_BREAK_HEADERS
            or value_upper in _UNSUPPORTED_SECTION_HEADERS
        ) and self._next_is_section_keyword(token_stream):
            return "end"

        # Also check for section keywords that appear as identifiers
        if value_upper in _SECTION_KEYWORDS and token.type != TokenType.IDENTIFIER:
            # A division word ends the section only at a real division
            # header. A stray one (``DATA`` from a line of prose) used to
            # end it here, and parse_division then skipped every entry up
            # to the next header without a word.
            if value_upper in DIVISION_KEYWORDS and not at_division_boundary(
                token_stream
            ):
                self._warn(
                    f"Unexpected word '{token.value}'{_at_line(token)} in "
                    f"{section_name} SECTION skipped"
                )
                return "skip"
            return "end"

        # A division header split across source lines ("PROCEDURE" at the
        # end of one line, "DIVISION." on the next) reaches this scanner
        # as plain IDENTIFIER tokens — stop without consuming it.
        if value_upper in (
            "IDENTIFICATION",
            "ENVIRONMENT",
            "PROCEDURE",
        ) and at_division_boundary(token_stream):
            return "end"
        if _at_unit_boundary(token_stream, value_upper):
            return "end"
        return None

    def _take_section_entry(
        self,
        token_stream: ITokenStream,
        token: Any,
        value_upper: str,
        state: "_SectionState",
    ) -> bool:
        """Parse the FD, SD, RD, EXEC SQL or data item at the cursor.

        False when the token starts none of them (or sits inside parentheses).
        """
        if state.paren_depth != 0:
            return False
        tok_type = token.type
        # In FILE SECTION, detect FD/SD declarations to build record-to-file mapping
        if state.section_name == "FILE" and (
            tok_type in (TokenType.FD, TokenType.SD)
            or (tok_type == TokenType.IDENTIFIER and value_upper in ("FD", "SD"))
        ):
            self._take_file_description(token_stream, value_upper, state)
            return True
        # In REPORT SECTION, an RD entry introduces the report the
        # following 01-level report groups describe.
        if (
            state.report_group
            and tok_type == TokenType.IDENTIFIER
            and value_upper == "RD"
        ):
            self._take_report_description(token_stream, state)
            return True
        # Parse EXEC SQL blocks that appear in the data division
        # (e.g. DCLGEN-generated DECLARE TABLE or INCLUDE SQLCA)
        if tok_type == TokenType.EXEC or (
            tok_type == TokenType.IDENTIFIER and value_upper == "EXEC"
        ):
            next_tok, _ = peek_past_noise(token_stream, 1)
            if exec_sql_interface(next_tok) is not None:
                sql_stmt = self._parse_exec_sql_in_data(token_stream)
                if sql_stmt is not None:
                    state.exec_sql_items.append(sql_stmt)
                return True
            return False
        # A data item starts with a level number.
        if tok_type == TokenType.LEVEL_NUMBER:
            self._take_level_entry(token_stream, token.value, state)
            return True
        return False

    def _take_file_description(
        self, token_stream: ITokenStream, value_upper: str, state: "_SectionState"
    ) -> None:
        """Consume an FD/SD entry and make it the file of the records after it."""
        state.fd_record_type = "SD" if value_upper == "SD" else "FD"
        token_stream.consume()  # consume FD/SD
        # The file name may start the next line (``FD`` alone on a
        # line); a bare peek saw the NEWLINE and lost the name.
        skip_whitespace(token_stream)
        fd_name_tok = token_stream.peek()
        if fd_name_tok and fd_name_tok.type == TokenType.IDENTIFIER:
            state.fd_name = fd_name_tok.value
            token_stream.consume()  # consume file name
        # Capture the FD/SD clauses (instead of discarding them) so the
        # file's physical layout (block/record sizes, recording mode,
        # labels, code set, EXTERNAL/GLOBAL) is preserved in the AST.
        state.fd_clauses = self._parse_fd_clauses(token_stream)
        if state.fd_name is not None:
            for report in state.fd_clauses.get("report_names", []):
                state.report_files[report.upper()] = state.fd_name

    def _take_report_description(
        self, token_stream: ITokenStream, state: "_SectionState"
    ) -> None:
        """Consume an RD entry and make it the report of the groups after it."""
        token_stream.consume()  # RD
        skip_whitespace(token_stream)
        rd_name_tok = token_stream.peek()
        if rd_name_tok and rd_name_tok.type == TokenType.IDENTIFIER:
            state.rd_name = rd_name_tok.value
            token_stream.consume()
        state.rd_clauses = self._rd_parser.parse_rd_clauses(token_stream)

    def _take_level_entry(
        self, token_stream: ITokenStream, tok_value: str, state: "_SectionState"
    ) -> None:
        """Parse the 88, 66 or data item that starts at the cursor."""
        try:
            lvl = int(tok_value)
        except (ValueError, TypeError):
            lvl = -1
        item: ConditionNameItem | RenamesItem | CobolDataItem | None
        if lvl == 88:
            item = self._parse_condition_name_item(token_stream)
        elif lvl == 66:
            item = self._parse_renames_item(token_stream)
        else:
            item = self._parse_data_item(token_stream, report_group=state.report_group)
            if item:
                state.tag_record(item)
        if item:
            state.data_items.append(item)

    @staticmethod
    def _next_is_section_keyword(token_stream: ITokenStream) -> bool:
        """True if the token after the current one is the SECTION keyword.

        Guards SCREEN/REPORT/COMMUNICATION dispatch against a same-spelled
        non-header use reaching this top-level scan (e.g. an FD's
        ``REPORT IS name`` clause) -- mirrors the lookahead
        ``_parse_section``'s own break check already uses for these headers.
        """
        next_token = token_stream.peek(1)
        return bool(
            next_token and next_token.value and next_token.value.upper() == "SECTION"
        )

    @classmethod
    def _at_skip_section_boundary(
        cls,
        token_stream: ITokenStream,
        tok_type: TokenType,
        value_upper: str,
    ) -> bool:
        """True when the cursor ends a skipped SCREEN/COMMUNICATION section."""
        if tok_type in _DIVISION_TOKEN_TYPES:
            return True
        if (
            value_upper in _SECTION_BREAK_HEADERS
            or value_upper in _UNSUPPORTED_SECTION_HEADERS
        ) and cls._next_is_section_keyword(token_stream):
            return True
        if value_upper in ("IDENTIFICATION", "ENVIRONMENT", "PROCEDURE"):
            if at_division_boundary(token_stream):
                return True
        return _at_unit_boundary(token_stream, value_upper)

    def _skip_section(
        self, token_stream: ITokenStream, section_name: str
    ) -> dict[str, Any]:
        """Consume a SCREEN/REPORT/COMMUNICATION SECTION header and its body.

        These sections have their own grammars (screen-field clauses,
        RD/report-group entries, CD entries) that this parser does not
        model. Rather than let their level-numbered content fall through to
        the generic data-item scanner -- which would misparse screen/report
        clause keywords (COLUMN, TYPE, LINE, ...) as bogus nested data items
        -- the header is consumed and the body is discarded token-by-token up
        to the next section or division boundary, so downstream consumers
        see an (empty) section keyed by its real name instead of corrupted
        WORKING-STORAGE data.

        Args:
            token_stream: Token stream positioned at the section keyword
            section_name: Name of the section (SCREEN, REPORT, COMMUNICATION)

        Returns:
            Dictionary containing an empty section body (no data items)
        """
        section_token = token_stream.peek(0)
        section_location = section_token.location if section_token else None

        # errors=0/warnings=0 must not imply a complete AST (repo convention
        # -- see parser.md's silent-drop audits): flag the discard so
        # consumers relying on the warnings channel see it, even though the
        # section is intentionally unparsed rather than a parse failure.
        add_warning = getattr(self.host, "add_warning", None)
        if callable(add_warning):
            line = getattr(section_location, "line", None)
            where = f" at line {line}" if line else ""
            add_warning(
                f"{section_name} SECTION{where} is not supported; its "
                "content (including any data item declared under it) is "
                "skipped and not represented in the AST"
            )

        # Consume section keyword, optional 'SECTION' keyword, and period --
        # same header shape as _parse_section.
        self._consume_section_header(token_stream)

        # Discard the body until the next section/division header. A SCREEN
        # SECTION still says which data items its fields display and accept
        # (USING / FROM / TO) and what its screen items are called, so those
        # are kept (#501): without them every bound WORKING-STORAGE item
        # read as unused and every DISPLAY/ACCEPT of a screen as undefined.
        screen = section_name.upper() == "SCREEN"
        screen_state = _ScreenSkipState()
        while not token_stream.is_empty():
            token = token_stream.peek()
            # A non-empty stream always has a token at the cursor.
            if not token:  # pragma: no cover
                break

            tok_type = token.type
            tok_value = token.value
            value_upper = tok_value.upper() if tok_value else ""

            if self._at_skip_section_boundary(token_stream, tok_type, value_upper):
                break

            if screen and tok_type not in _NOISE_TOKEN_TYPES:
                screen_state.process_token(token, tok_type, tok_value, value_upper)

            token_stream.consume()

        screen_items, screen_references = screen_state.finalize()

        result: dict[str, Any] = {
            "type": section_name.lower(),
            "data_items": [],
            "exec_sql_items": [],
        }
        if screen_items:
            result["screen_items"] = screen_items
        if screen_references:
            result["screen_references"] = screen_references
        # Callers dispatch on the token at the cursor, so it has a location.
        if section_location is not None:  # pragma: no branch
            result["location"] = section_location
        return result

    def _warn_orphan_condition_name(self, item: ConditionNameItem) -> None:
        add_warning = getattr(self.host, "add_warning", None)
        if not callable(add_warning):
            return
        line = getattr(item.location, "line", None)
        where = f" at line {line}" if line else ""
        add_warning(
            f"Level-88 condition-name '{item.name}'{where} has no data item "
            "before it; it is not in the AST"
        )

    def _build_data_hierarchy(self, data_items: list[Any]) -> list[Any]:
        """Build hierarchical structure from flat list of data items.

        This arranges data items into parent-child relationships based on
        level numbers. Items with higher level numbers become children of
        items with lower level numbers.

        Args:
            data_items: Flat list of parsed data items

        Returns:
            List of top-level data items (01 level), with nested items as children
        """
        if not data_items:
            return []

        top_level_items: list[Any] = []
        stack: list[Any] = []  # Stack of (level, item) pairs

        for item in data_items:
            # Level-88 condition names attach to the most recent item on the stack
            if isinstance(item, ConditionNameItem):
                if stack:
                    stack[-1][1].add_child(item)
                else:
                    # A condition-name must follow its conditional variable;
                    # one with nothing before it never reaches the section
                    # (only data items and RENAMES are added there), so say
                    # so rather than drop the name silently.
                    self._warn_orphan_condition_name(item)
                    top_level_items.append(item)
                # Do NOT push 88-level onto the stack
                continue

            # Level-66 RENAMES are always top-level aliases
            if isinstance(item, RenamesItem):
                top_level_items.append(item)
                continue

            current_level = item.level

            # Level-78 constants (Micro Focus / GnuCOBOL) are compile-time
            # constants, not storage items: they never nest under a preceding
            # item and never close an enclosing 01 group.
            if current_level == 78:
                top_level_items.append(item)
                continue

            # Level 01 and level 77 always start a new top-level entry.
            # A 77 is, by COBOL's level-number rules, never subordinate to
            # anything, but a plain numeric pop (``stack[-1][0] >= 77``)
            # left it attached under whatever elementary item happened to be
            # open (``01 REC. 05 Y1 PIC X. 77 STANDALONE PIC 9.`` nested
            # STANDALONE under Y1).
            if current_level in (1, 77):
                stack.clear()

            # Remove items from stack that have higher or equal level
            while stack and stack[-1][0] >= current_level:
                stack.pop()

            # If stack is empty, this is a top-level item
            if not stack:
                top_level_items.append(item)
            else:
                # Add as child to the most recent item with lower level
                parent_item = stack[-1][1]
                parent_item.add_child(item)

            # Add current item to stack
            stack.append((current_level, item))

        propagate_group_usage_and_sign(top_level_items)
        return top_level_items

    # ------------------------------------------------------------------
    # Delegating wrappers.
    #
    # The entry-level parsing lives in the collaborator classes (see the
    # module docstring). These wrappers keep the historical method names on
    # the division parser itself.
    # ------------------------------------------------------------------

    def _parse_data_item(
        self, token_stream: ITokenStream, report_group: bool = False
    ) -> CobolDataItem | None:
        """Parse a single data item definition (delegates to DataItemClauseParser)."""
        return self._clause_parser.parse_data_item(
            token_stream, report_group=report_group
        )

    def _parse_fd_clauses(self, token_stream: ITokenStream) -> dict[str, Any]:
        """Parse FD/SD clauses (delegates to FileDescriptionClauseParser)."""
        return self._fd_parser.parse_fd_clauses(token_stream)

    def _parse_condition_name_item(
        self, token_stream: ITokenStream
    ) -> ConditionNameItem | None:
        """Parse a level-88 condition name item (delegates to SpecialEntryParser)."""
        return self._special_entries.parse_condition_name_item(token_stream)

    def _parse_renames_item(self, token_stream: ITokenStream) -> RenamesItem | None:
        """Parse a level-66 RENAMES item (delegates to SpecialEntryParser)."""
        return self._special_entries.parse_renames_item(token_stream)

    def _parse_exec_sql_in_data(
        self, token_stream: ITokenStream
    ) -> ExecSQLStatement | None:
        """Parse a data-division EXEC SQL block (delegates to SpecialEntryParser)."""
        return self._special_entries.parse_exec_sql_in_data(token_stream)

    def _create_ast_node(
        self,
        division_token: Any,
        division_content: dict[str, Any],
        start_location: SourceLocation,
    ) -> ASTNode:
        """Create AST node for Data Division.

        Creates a CobolDivision node with data sections.

        Args:
            division_token: The DATA token
            division_content: Parsed content from parse_division()
            start_location: Start location for the AST node

        Returns:
            CobolDivision AST node with data sections
        """
        # Create division node
        division_node = CobolDivision("DATA", start_location)

        # Create sections as parsed
        section_map = {
            "file": "FILE",
            "working_storage": "WORKING-STORAGE",
            "local_storage": "LOCAL-STORAGE",
            "linkage": "LINKAGE",
            "screen": "SCREEN",
            "report": "REPORT",
            "communication": "COMMUNICATION",
        }

        for key, section_name in section_map.items():
            if key in division_content:
                section_content = division_content[key]
                section_location = (
                    section_content.get("location", start_location)
                    if isinstance(section_content, dict)
                    else start_location
                )
                section = CobolSection(section_name, section_location)

                # Add parsed data items to section
                if (
                    isinstance(division_content[key], dict)
                    and "data_items" in division_content[key]
                ):
                    for data_item in division_content[key]["data_items"]:
                        if isinstance(data_item, CobolDataItem):
                            section.add_data_item(data_item)
                        elif isinstance(data_item, RenamesItem):
                            # RenamesItem is not a CobolDataItem but must be in the AST tree
                            section.add_child(data_item)
                    # EXEC SQL blocks (DECLARE TABLE, INCLUDE SQLCA, etc.)
                    for sql_node in division_content[key].get("exec_sql_items", []):
                        section.add_child(sql_node)
                    report_files = division_content[key].get("report_files")
                    if report_files:
                        section.set_metadata("report_files", dict(report_files))
                    for screen_key in ("screen_items", "screen_references"):
                        screen_value = division_content[key].get(screen_key)
                        if screen_value:
                            section.set_metadata(screen_key, list(screen_value))

                division_node.add_section(section)

        # Store metadata
        division_node.metadata.update(
            {
                "has_file": "file" in division_content,
                "has_working_storage": "working_storage" in division_content,
                "has_local_storage": "local_storage" in division_content,
                "has_linkage": "linkage" in division_content,
                "has_screen": "screen" in division_content,
                "has_report": "report" in division_content,
                "has_communication": "communication" in division_content,
            }
        )

        return division_node


@dataclass
class _SectionState:
    """What ``_parse_section`` keeps while it reads one data section."""

    section_name: str
    data_items: list[ConditionNameItem | RenamesItem | CobolDataItem] = field(
        default_factory=list
    )
    exec_sql_items: list[ExecSQLStatement] = field(default_factory=list)
    #: Nesting depth of parentheses.
    paren_depth: int = 0
    #: FD/SD file name for FILE SECTION items.
    fd_name: str | None = None
    #: FD/SD clauses (BLOCK CONTAINS, RECORD, LABEL, etc.) for the file the
    #: current 01-level records belong to. Captured rather than discarded so
    #: the record layout's physical attributes survive into the AST.
    fd_clauses: dict[str, Any] = field(default_factory=dict)
    #: Whether the current record's file description used "FD" or "SD" --
    #: an SD (sort/merge work file) is not a real file a program OPENs, and
    #: downstream tooling (e.g. a boundary inventory) needs to tell the two
    #: apart rather than treating every FILE SECTION entry as an FD.
    fd_record_type: str | None = None
    #: REPORT SECTION: the RD every following report group belongs to,
    #: and its captured clauses (PAGE LIMIT, CONTROLS, ...).
    rd_name: str | None = None
    rd_clauses: dict[str, Any] = field(default_factory=dict)
    #: FILE SECTION: report name (upper) -> the FD whose ``REPORT IS``
    #: names it. A report file has no record description, so this is the
    #: only place the link survives into the AST (section metadata
    #: ``report_files``).
    report_files: dict[str, str] = field(default_factory=dict)

    @property
    def report_group(self) -> bool:
        return self.section_name == "REPORT"

    def tag_record(self, data_item: CobolDataItem) -> None:
        """Tag an 01-level report group or FILE SECTION record with its RD/FD."""
        if data_item.level != 1:
            return
        if self.report_group:
            if self.rd_name is not None:
                data_item.set_metadata("rd_report_name", self.rd_name)
            data_item.set_metadata("rd_clauses", dict(self.rd_clauses))
        # Tag 01-level FILE SECTION records with their parent FD name
        if self.section_name == "FILE" and self.fd_name is not None:
            data_item.set_metadata("fd_file_name", self.fd_name)
            if self.fd_clauses:
                data_item.set_metadata("fd_clauses", dict(self.fd_clauses))
            if self.fd_record_type is not None:
                data_item.set_metadata("fd_record_type", self.fd_record_type)


@dataclass
class _ScreenSkipState:
    """Tracks screen items and bound data references while skipping SCREEN SECTION."""

    screen_items: list[dict[str, Any]] = field(default_factory=list)
    screen_references: list[dict[str, Any]] = field(default_factory=list)
    entry_start: bool = True  # the next level number starts an entry
    expect_name: int | None = None  # level number just seen
    expect_operand: str | None = None  # USING / FROM / TO just seen
    reference: dict[str, Any] | None = None  # operand being collected

    def _flush_reference(self) -> None:
        if self.reference is not None:
            self.screen_references.append(
                {k: v for k, v in self.reference.items() if k not in ("open", "depth")}
            )
            self.reference = None

    def _continue_reference_subscript(
        self, tok_type: TokenType, tok_value: str
    ) -> bool:
        if self.reference is None:
            return False
        if not (
            self.reference["depth"]
            or (tok_type == TokenType.LEFT_PAREN and not self.reference["open"])
        ):
            return False
        # A subscript / reference modifier of the operand
        # (``USING WS-E(I)``): its names are data uses too.
        if tok_type == TokenType.LEFT_PAREN:
            self.reference["depth"] += 1
        elif tok_type == TokenType.RIGHT_PAREN:
            self.reference["depth"] -= 1
        self.reference["text"] += f" {tok_value}"
        return True

    def _advance_reference(
        self, tok_type: TokenType, tok_value: str, value_upper: str
    ) -> None:
        if self.reference is None:
            return
        if value_upper in ("OF", "IN") and not self.reference["open"]:
            self.reference["text"] += f" {value_upper} "
            self.reference["open"] = True
        elif self.reference["open"] and tok_type == TokenType.IDENTIFIER:
            self.reference["text"] += tok_value
            self.reference["open"] = False
        else:
            self._flush_reference()

    def _handle_expected_operand(
        self,
        token: Any,
        tok_type: TokenType,
        tok_value: str,
        value_upper: str,
    ) -> None:
        assert self.expect_operand is not None
        positional = self.expect_operand not in _SCREEN_DATA_CLAUSES
        if positional and value_upper in _SCREEN_VALUE_NOISE:
            return  # LINE NUMBER IS ..., LINE PLUS ...: keep waiting
        if tok_type == TokenType.IDENTIFIER and not (
            positional and value_upper in _SCREEN_CLAUSE_WORDS
        ):
            self.reference = {
                "clause": self.expect_operand,
                "text": tok_value,
                "line": getattr(token.location, "line", None),
                "column": getattr(token.location, "column", 1),
                "open": False,
                "depth": 0,
            }
        self.expect_operand = None

    def process_token(
        self,
        token: Any,
        tok_type: TokenType,
        tok_value: str,
        value_upper: str,
    ) -> None:
        """Process one non-noise token inside a SCREEN SECTION."""
        if self._continue_reference_subscript(tok_type, tok_value):
            self.entry_start = False
            return
        self._advance_reference(tok_type, tok_value, value_upper)
        if self.expect_operand is not None:
            self._handle_expected_operand(token, tok_type, tok_value, value_upper)
        elif self.expect_name is not None:
            if (
                tok_type == TokenType.IDENTIFIER
                and value_upper not in _SCREEN_CLAUSE_WORDS
            ):
                self.screen_items.append(
                    {
                        "name": tok_value,
                        "level": self.expect_name,
                        "line": getattr(token.location, "line", None),
                        "column": getattr(token.location, "column", 1),
                    }
                )
            self.expect_name = None
        elif self.entry_start and tok_type == TokenType.LEVEL_NUMBER:
            self.expect_name = int(tok_value) if tok_value.isdigit() else 0
        if (
            self.reference is None
            and self.expect_operand is None
            and (
                value_upper in _SCREEN_DATA_CLAUSES
                or value_upper in _SCREEN_VALUE_CLAUSES
            )
        ):
            self.expect_operand = value_upper
        self.entry_start = tok_type == TokenType.PERIOD

    def finalize(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Flush any trailing reference and return collected items and refs."""
        self._flush_reference()
        return self.screen_items, self.screen_references
