"""
HLASM Lexer — tokenizes IBM High Level Assembler source code.

HLASM uses fixed-column source format:
  Columns 1–8:   Label (optional)
  Columns 10–14: Operation (opcode or macro name)
  Columns 16–71: Operands
  Column 72:     Continuation indicator
  Columns 73–80: Sequence number (ignored)
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum, auto

# Re-exported: parser.py and callers import split_source_lines from here.
from lucille.core.lines import split_source_lines

logger = logging.getLogger(__name__)


class TokenType(Enum):
    """Token types produced by the HLASM lexer."""

    LABEL = auto()
    OPCODE = auto()
    OPERAND = auto()
    COMMENT = auto()
    CONTINUATION = auto()
    STRING_LITERAL = auto()  # C'...' character literals
    HEX_LITERAL = auto()  # X'...' hex literals
    BLANK_COMMENT = auto()  # Lines starting with *
    SEQUENCE_NUMBER = auto()  # Cols 73-80


@dataclass
class Token:
    """A single token produced by the HLASM lexer."""

    type: TokenType
    value: str
    line: int
    column: int

    def __repr__(self) -> str:
        return f"Token({self.type.name}, {self.value!r}, line={self.line}, col={self.column})"


# Regex for C'...' and X'...' literals in operands.
# C'...' uses doubled apostrophes to embed quotes: C'IT''S' — handled by (?:[^']|'')*.
_STRING_LITERAL_RE = re.compile(r"C'(?:[^']|'')*'", re.IGNORECASE)
_HEX_LITERAL_RE = re.compile(r"X'[0-9A-Fa-f]*'", re.IGNORECASE)


#: Default column 72 (1-based) continuation indicator; statements live in cols 1-71.
_CONTINUATION_COLUMN = 72
#: Default continue column (16, 1-based) for continuation records.
_CONTINUE_COLUMN = 16


@dataclass(frozen=True)
class _Margins:
    """Active HLASM input margins (1-based columns), defaulting to ``ICTL 1,71,16``."""

    begin: int = 1
    end: int = 71
    continue_col: int | None = _CONTINUE_COLUMN

    @property
    def area_width(self) -> int:
        return self.end - self.begin + 1

    @property
    def continuation_col(self) -> int | None:
        if self.end >= 80 or self.continue_col is None:
            return None
        return self.end + 1

    @property
    def continue_offset(self) -> int:
        """0-based offset inside the sliced statement area where continuation text starts."""
        if self.continue_col is None:
            return self.area_width
        return self.continue_col - self.begin


_DEFAULT_MARGINS = _Margins()


def _build_ictl_margins(nums: list[int]) -> _Margins | None:
    """Validate parsed integer operands of ``ICTL`` per IBM HLASM 1.6 bounds."""
    begin = nums[0]
    if not (1 <= begin <= 40):
        return None
    if len(nums) == 1:
        return _Margins(begin=begin, end=71, continue_col=16 if begin < 16 else None)
    end = nums[1]
    if not (41 <= end <= 80) or end < begin + 5:
        return None
    if len(nums) == 2:
        return _Margins(begin=begin, end=end, continue_col=None)
    cont = nums[2]
    if end >= 80 or not (2 <= cont <= 40) or cont <= begin:
        return None
    return _Margins(begin=begin, end=end, continue_col=cont)


def _parse_ictl(tokens: list[Token]) -> _Margins | None:
    """Parse an unlabelled ``ICTL begin[,end[,continue]]`` directive, or None."""
    if any(t.type == TokenType.LABEL for t in tokens):
        return None
    opcode = next((t.value.upper() for t in tokens if t.type == TokenType.OPCODE), None)
    if opcode != "ICTL":
        return None
    operand = next((t.value for t in tokens if t.type == TokenType.OPERAND), None)
    if not operand:
        return None
    parts = [p.strip() for p in operand.split(",")]
    if not (1 <= len(parts) <= 3) or not all(p.isdigit() for p in parts):
        return None
    return _build_ictl_margins([int(p) for p in parts])


def _statement_area(line_text: str, margins: _Margins = _DEFAULT_MARGINS) -> str:
    """Return the part of *line_text* a statement is built from (cols begin..end)."""
    return line_text.rstrip("\n\r")[margins.begin - 1 : margins.end]


def _is_comment_record(statement_area: str) -> bool:
    """Return True for a full-line comment: ``*`` in begin column, or ``.*``.

    ``.*`` in columns begin..begin+1 is an internal (macro) comment. A sequence
    symbol such as ``.SEQ`` in column begin is a label, not a comment.
    """
    return statement_area.startswith(("*", ".*"))


def has_continuation(line_text: str, margins: _Margins = _DEFAULT_MARGINS) -> bool:
    """Return True when *line_text* is continued on the following record.

    Column ``end + 1`` (default 72, 0-indexed 71) holds the continuation
    indicator: any non-blank character there means the statement carries on
    into the next record (when continuations are permitted by *margins*).
    """
    cont_col = margins.continuation_col
    if cont_col is None:
        return False
    stripped = line_text.rstrip("\n\r")
    return len(stripped) >= cont_col and bool(stripped[cont_col - 1].strip())


#: Attribute letters that may precede an apostrophe without opening a quoted
#: literal: ``L'AREA`` is the length attribute of AREA, ``T'&P`` the type of
#: a macro parameter, and so on.
_ATTRIBUTE_LETTERS = frozenset("LTDIKNOS")
#: Characters that can sit just before an attribute letter.
_ATTRIBUTE_PRECEDERS = frozenset("(,+-*/= ")


def is_attribute_reference(text: str, i: int) -> bool:
    """Return True when the apostrophe at ``text[i]`` is a data attribute.

    ``L'X`` / ``T'&P`` / ``K'&P`` read an attribute of a symbol; the
    apostrophe opens no literal. The attribute letter must start a term (start
    of the text or after a delimiter) and the apostrophe must be followed by a
    symbol (or ``&``, ``=``, ``*``). ``L'1.5'`` -- an L-type constant -- is
    still a literal because a digit follows.
    """
    if i == 0 or text[i - 1].upper() not in _ATTRIBUTE_LETTERS:
        return False
    before = text[i - 2] if i >= 2 else ""
    after = text[i + 1] if i + 1 < len(text) else ""
    return (before == "" or before in _ATTRIBUTE_PRECEDERS) and (
        after.isalpha() or after in "@#$&=*_"
    )


#: Conditional-assembly instructions whose operands are expressions that may
#: contain blanks inside parentheses: ``AIF ('&X' EQ 'Y').SKIP``.
CONDITIONAL_ASSEMBLY_OPCODES = frozenset(
    {"AIF", "AIFB", "AGO", "AGOB", "SETA", "SETB", "SETC", "SETAF", "SETCF", "ACTR"}
)


#: Non-alphabetic characters valid at the start of an HLASM symbol/macro name.
_SYMBOL_START_EXTRA = frozenset("$#@_")


def is_symbol_start(text: str) -> bool:
    """Return True when *text* starts with a valid HLASM symbol/macro character."""
    return bool(text) and (text[0].isalpha() or text[0] in _SYMBOL_START_EXTRA)


def _split_operand_field(
    text: str,
    start: int,
    in_quotes: bool,
    depth: int | None = None,
) -> tuple[int, int, bool, int | None]:
    """Find the operand field inside *text*, starting the scan at *start*.

    HLASM ends the operand field at the first blank that is **not** inside a
    quoted literal; whatever follows is the record's comment field.  Scanning
    for that blank rather than splitting on a double space is what keeps
    ``MVC   MSG,=C'HELLO  WORLD'`` in one piece.  An apostrophe that is a data
    attribute reference (``L'AREA``) opens no literal.

    When *in_quotes* is True (continuation of an open quoted literal starting
    in column 16), leading spaces at *start* are part of the literal and are
    preserved rather than skipped.

    *depth* is the parenthesis depth carried from earlier records of a
    conditional-assembly statement, whose expressions may hold blanks inside
    parentheses; ``None`` (every other statement) means blanks inside
    parentheses end the field as usual.

    Returns ``(operand_start, operand_end, in_quotes_after, depth_after)`` as
    indices into *text*; ``operand_start == operand_end`` means the record has
    no operands.
    """
    i = start
    if not in_quotes:
        while i < len(text) and text[i].isspace():
            i += 1
    operand_start = i
    while i < len(text):
        ch = text[i]
        if ch == "'":
            # A doubled apostrophe is an escaped quote inside a literal, not a
            # close-then-reopen, so it leaves the quote state alone.
            if in_quotes and i + 1 < len(text) and text[i + 1] == "'":
                i += 2
                continue
            if in_quotes or not is_attribute_reference(text, i):
                in_quotes = not in_quotes
        elif in_quotes:
            pass
        elif depth is not None and ch == "(":
            depth += 1
        elif depth is not None and ch == ")":
            depth = max(depth - 1, 0)
        elif ch.isspace() and not depth:
            break
        i += 1
    return operand_start, i, in_quotes, depth


def _split_exec_field(
    text: str,
    start: int,
    in_quotes: bool = False,
    *,
    continued: bool = False,
) -> tuple[int, int, bool]:
    """Find the operand field of an ``EXEC CICS`` / ``EXEC SQL`` record.

    Unlike an ordinary operand list, an EXEC block's operands are
    blank-separated words (``CICS LINK PROGRAM('X')``) read by the CICS
    translator or the DB2 precompiler, so the field runs to the end of the
    statement area rather than stopping at the first blank.

    When a quoted literal stays open at column 71 on a continued record, the
    trailing spaces up to column 71 (and any leading spaces from column 16 of
    the continuation record) are part of that literal and are preserved.
    """
    i = start
    if not in_quotes:
        while i < len(text) and text[i].isspace():
            i += 1
    operand_start = i
    while i < len(text):
        ch = text[i]
        if ch == "'":
            if in_quotes and i + 1 < len(text) and text[i + 1] == "'":
                i += 2
                continue
            if in_quotes or not is_attribute_reference(text, i):
                in_quotes = not in_quotes
        i += 1
    end = len(text) if (in_quotes and continued) else len(text.rstrip())
    return operand_start, max(operand_start, end), in_quotes


_CONDITIONAL_CONTINUATION_ENDERS = ".+-*/(,"


def _operands_continue(
    operand_text: str,
    operand_end: int,
    in_quotes: bool,
    *,
    is_conditional: bool = False,
    area_width: int = _DEFAULT_MARGINS.area_width,
) -> bool:
    """Return True when an operand field carries on into the next record.

    It does when it ends with a comma (the next operand follows in the
    continue column), runs right up to the end column, is inside an open
    quoted literal, is still empty, or (for conditional-assembly statements)
    ends with a continuation operator such as ``.``, ``+``, ``-``, ``*``,
    ``/``, or ``(``. Otherwise it ended at a blank and the record's comment
    field -- including every continuation record after it -- has begun.
    """
    return (
        in_quotes
        or not operand_text
        or operand_text.endswith(",")
        or operand_end >= area_width
        or (is_conditional and operand_text[-1] in _CONDITIONAL_CONTINUATION_ENDERS)
    )


def _literal_tokens(text: str, line_number: int, column: int) -> list[Token]:
    """Emit STRING_LITERAL/HEX_LITERAL tokens for the literals in *text*."""
    tokens: list[Token] = []
    for m in _STRING_LITERAL_RE.finditer(text):
        tokens.append(
            Token(TokenType.STRING_LITERAL, m.group(), line_number, column + m.start())
        )
    for m in _HEX_LITERAL_RE.finditer(text):
        tokens.append(
            Token(TokenType.HEX_LITERAL, m.group(), line_number, column + m.start())
        )
    return tokens


def _scan_label_and_opcode(
    padded: str,
    line_number: int,
    tokens: list[Token],
    *,
    begin_col: int = 1,
) -> tuple[int, str]:
    """Scan optional begin-column label and opcode word; return ``(pos, opcode_upper)``."""
    # Label (begin column): present only when the record does not start blank.
    pos = 0
    if not padded[0].isspace():
        end = pos
        while end < len(padded) and not padded[end].isspace():
            end += 1
        tokens.append(Token(TokenType.LABEL, padded[pos:end], line_number, begin_col))
        pos = end

    # Opcode: the next blank-delimited word, however long.
    while pos < len(padded) and padded[pos].isspace():
        pos += 1
    op_start = pos
    while pos < len(padded) and not padded[pos].isspace():
        pos += 1
    if pos > op_start:
        tokens.append(
            Token(
                TokenType.OPCODE,
                padded[op_start:pos],
                line_number,
                begin_col + op_start,
            )
        )
    return pos, padded[op_start:pos].upper()


def _emit_trailing_tokens(
    area: str,
    raw: str,
    end: int,
    line_number: int,
    tokens: list[Token],
    margins: _Margins = _DEFAULT_MARGINS,
) -> None:
    """Emit COMMENT and CONTINUATION tokens for one statement record."""
    comment_text = area[end:].strip()
    if comment_text:
        tokens.append(
            Token(TokenType.COMMENT, comment_text, line_number, margins.begin + end)
        )
    cont_col = margins.continuation_col
    if cont_col is not None and has_continuation(raw, margins):
        tokens.append(
            Token(
                TokenType.CONTINUATION,
                raw[cont_col - 1],
                line_number,
                cont_col,
            )
        )


def _parse_continuations(
    continuations: list[tuple[str, int]],
    *,
    is_exec: bool,
    is_conditional: bool,
    in_quotes: bool,
    depth: int | None,
    runs_to_col71: bool,
    operands_open: bool,
    operand_parts: list[str],
    tokens: list[Token],
    margins: _Margins = _DEFAULT_MARGINS,
) -> None:
    """Append continuation-record operand chunks and trailing tokens."""
    # Continuation records: their operand text joins this statement's, and they
    # deliberately produce no LABEL/OPCODE of their own.
    cont_offset = margins.continue_offset
    area_width = margins.area_width
    for cont_idx, (cont_text, cont_number) in enumerate(continuations):
        cont_area = _statement_area(cont_text, margins)
        cont_raw = cont_text.rstrip("\n\r")
        was_in_quotes = in_quotes
        if is_exec:
            start, end, in_quotes = _split_exec_field(
                cont_area,
                cont_offset,
                in_quotes,
                continued=cont_idx + 1 < len(continuations),
            )
        elif operands_open:
            start, end, in_quotes, depth = _split_operand_field(
                cont_area, cont_offset, in_quotes, depth
            )
            if end > start:
                operands_open = bool(depth) or _operands_continue(
                    cont_area[start:end],
                    end,
                    in_quotes,
                    is_conditional=is_conditional,
                    area_width=area_width,
                )
        else:
            start = end = cont_offset
        chunk = cont_area[start:end]
        if chunk:
            joiner = _continuation_joiner(
                is_exec=is_exec,
                is_conditional=is_conditional,
                runs_to_col71=runs_to_col71,
                was_in_quotes=was_in_quotes,
                start=start,
                prev_part=operand_parts[-1],
                continue_offset=cont_offset,
            )
            operand_parts.append(joiner + chunk)
            tokens.extend(_literal_tokens(chunk, cont_number, margins.begin + start))
        runs_to_col71 = len(cont_area.rstrip()) == area_width
        _emit_trailing_tokens(cont_area, cont_raw, end, cont_number, tokens, margins)


def _parse_line(
    line_text: str,
    line_number: int,
    continuations: list[tuple[str, int]] | None = None,
    margins: _Margins = _DEFAULT_MARGINS,
) -> list[Token]:
    """Parse one HLASM statement -- a record plus its continuation records.

    Standard fixed-column format (overridable via ``ICTL begin,end,continue``):
      col 1-8:   label (blank when the statement has none)
      col 10-14: opcode, by convention -- a longer mnemonic or macro name runs
                 past column 14 and is still one field
      col 16-71: operands, ending at the first blank outside a quoted literal;
                 the rest of the record is its comment field
      col 72:    continuation indicator (``end + 1``)
      col 73-80: sequence number (ignored)

    Fields are located by scanning for the blanks that separate them rather
    than by slicing fixed columns, because HLASM only *conventionally* puts
    them at 1/10/16: a 7-character macro name like ``GETMAIN`` already runs
    into the operand column, and slicing at 16 would hand back the tail of the
    opcode as the first operand.

    *continuations* carries the ``(text, line_number)`` of each record that
    continues this statement.  Their operand text is appended to this
    statement's single OPERAND token, so a continued statement stays one
    statement instead of the continuation record being read as an opcode of
    its own.
    """
    tokens: list[Token] = []

    padded = _statement_area(line_text, margins)
    raw = line_text.rstrip("\n\r")

    # Blank line
    if not padded.strip():
        return tokens

    # Full-line comment: * in begin column, or the internal (macro) comment .*
    if _is_comment_record(padded):
        tokens.append(Token(TokenType.BLANK_COMMENT, raw, line_number, margins.begin))
        return tokens

    pos, opcode_upper = _scan_label_and_opcode(
        padded, line_number, tokens, begin_col=margins.begin
    )

    # EXEC CICS / EXEC SQL: blank-separated words, no comment field.
    is_exec = opcode_upper == "EXEC"
    depth: int | None = 0 if opcode_upper in CONDITIONAL_ASSEMBLY_OPCODES else None

    # Operand field, then this record's comment field.
    cont_list = continuations or []
    in_quotes = False
    if is_exec:
        operand_start, operand_end, in_quotes = _split_exec_field(
            padded, pos, False, continued=bool(cont_list)
        )
    else:
        operand_start, operand_end, in_quotes, depth = _split_operand_field(
            padded, pos, False, depth
        )
    operand_text = padded[operand_start:operand_end]
    operand_parts = [operand_text]
    operand_column = margins.begin + operand_start

    if operand_text:
        tokens.extend(_literal_tokens(operand_text, line_number, operand_column))

    _emit_trailing_tokens(padded, raw, operand_end, line_number, tokens, margins)

    # Whether the previous record's text runs right up to the end column: its
    # last character and the next record's continue column are then adjacent.
    area_width = margins.area_width
    runs_to_col71 = len(padded.rstrip()) == area_width

    is_conditional = depth is not None

    # Whether the operand field carries on into the next record. Once it has
    # ended at a blank (not after a comma, not inside a literal), every later
    # continuation record is only the rest of the comment field.
    operands_open = (
        is_exec
        or bool(depth)
        or _operands_continue(
            operand_text,
            operand_end,
            in_quotes,
            is_conditional=is_conditional,
            area_width=area_width,
        )
    )

    if cont_list:
        _parse_continuations(
            cont_list,
            is_exec=is_exec,
            is_conditional=is_conditional,
            in_quotes=in_quotes,
            depth=depth,
            runs_to_col71=runs_to_col71,
            operands_open=operands_open,
            operand_parts=operand_parts,
            tokens=tokens,
            margins=margins,
        )

    merged = "".join(operand_parts)
    if merged:
        tokens.append(Token(TokenType.OPERAND, merged, line_number, operand_column))

    return tokens


def _continuation_joiner(
    *,
    is_exec: bool,
    is_conditional: bool,
    runs_to_col71: bool,
    was_in_quotes: bool,
    start: int,
    prev_part: str,
    continue_offset: int = _DEFAULT_MARGINS.continue_offset,
) -> str:
    """Return ``' '`` or ``''`` to place between consecutive continued chunks.

    EXEC words on separate records are separate words unless split across
    end column -> continue column or inside an open quoted literal (whose
    trailing spaces to the end column are already preserved). Conditional-
    assembly continuations (``AIF`` / ``SETB`` / ``SETA``) that begin with
    leading spaces at the continue column preserve a space separator so tokens
    at the end and continue columns are not glued together (e.g. ``AND`` +
    ``NOT`` -> ``ANDNOT``).
    """
    split_word = runs_to_col71 and start == continue_offset
    if is_exec and not split_word and not was_in_quotes:
        return " "
    if (
        is_conditional
        and not was_in_quotes
        and start > continue_offset
        and prev_part
        and not prev_part[-1].isspace()
    ):
        return " "
    return ""


def _is_repro(tokens: list[Token]) -> bool:
    """True when a statement's opcode is ``REPRO``."""
    return any(
        tok.type == TokenType.OPCODE and tok.value.upper() == "REPRO" for tok in tokens
    )


class HlasmLexer:
    """Tokenizer for HLASM (High Level Assembler) source code."""

    def __init__(self) -> None:
        self._tokens: list[Token] = []
        self._errors: list[str] = []

    def tokenize(
        self,
        source: str,
        on_error: Callable[[Exception, int], None] | None = None,
    ) -> list[Token]:
        """Tokenize HLASM source code into a list of tokens.

        Args:
            source: HLASM source code as a string
            on_error: Called with the exception and the line number when a
                statement (a record plus its continuations) fails to
                tokenize; the statement then yields no tokens, the failure is
                listed in :attr:`errors`, and tokenizing goes on. None (the
                default) lets the exception propagate.

        Returns:
            List of Token objects
        """
        self._tokens = []
        self._errors = []

        lines = split_source_lines(source)
        margins = _DEFAULT_MARGINS
        seen_statement = False
        i = 0
        while i < len(lines):
            line_text = lines[i]
            line_num = i + 1
            continuations: list[tuple[str, int]] = []
            stmt_area = _statement_area(line_text, margins)
            if not stmt_area.strip():
                i += 1
                continue
            if _is_comment_record(stmt_area):
                # A comment that reaches the continuation column continues the
                # comment on the next record (HLASM Language Reference,
                # "Comment statements"): that record is comment text, never code.
                comment_tokens = (
                    _parse_line(line_text, line_num, [])
                    if margins == _DEFAULT_MARGINS
                    else _parse_line(line_text, line_num, [], margins=margins)
                )
                self._tokens.extend(comment_tokens)
                while has_continuation(lines[i], margins) and i + 1 < len(lines):
                    i += 1
                    text = lines[i].rstrip("\n\r")
                    self._tokens.append(
                        Token(TokenType.BLANK_COMMENT, text, i + 1, margins.begin)
                    )
                i += 1
                continue
            while has_continuation(lines[i], margins) and i + 1 < len(lines):
                i += 1
                continuations.append((lines[i], i + 1))
            try:
                stmt_tokens = (
                    _parse_line(line_text, line_num, continuations)
                    if margins == _DEFAULT_MARGINS
                    else _parse_line(
                        line_text, line_num, continuations, margins=margins
                    )
                )
            except Exception as exc:
                if on_error is None:
                    raise
                self._errors.append(f"line {line_num}: {exc}")
                on_error(exc, line_num)
                stmt_tokens = []
            self._tokens.extend(stmt_tokens)
            if not seen_statement:
                seen_statement = True
                margins = _parse_ictl(stmt_tokens) or margins
            i += 1
            if _is_repro(stmt_tokens) and i < len(lines):
                # REPRO copies the next record verbatim to the object deck: it
                # is data, never assembled, so it is kept as a comment record
                # (no continuation, no opcode, no dependency).
                data = lines[i].rstrip("\n\r")
                self._tokens.append(Token(TokenType.BLANK_COMMENT, data, i + 1, 1))
                i += 1

        logger.debug(
            "Tokenized %d line(s) into %d token(s)", len(lines), len(self._tokens)
        )
        return self._tokens

    @property
    def errors(self) -> list[str]:
        """Return any lexer errors encountered."""
        return list(self._errors)


def tokenize_hlasm(source: str) -> list[Token]:
    """Convenience function: tokenize HLASM source and return token list.

    Args:
        source: HLASM source code as a string

    Returns:
        List of Token objects
    """
    return HlasmLexer().tokenize(source)


__all__ = [
    "TokenType",
    "Token",
    "HlasmLexer",
    "tokenize_hlasm",
    "has_continuation",
    "is_attribute_reference",
    "is_symbol_start",
    "split_source_lines",
]
