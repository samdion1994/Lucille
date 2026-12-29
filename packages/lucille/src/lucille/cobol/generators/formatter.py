"""AST pretty-printer and source formatter for parsed COBOL programs.

Renders a :class:`~lucille.cobol.models.program.CobolProgram` AST into clean,
canonical fixed-format (Area A col 8, Area B col 12, col 72 wrap) or
free-format COBOL source code.

Public entry points:
- :class:`FormatOptions` — immutable formatting configuration
- :class:`CobolFormatter` — stateful formatter over a ``CobolProgram`` AST
- :func:`format_program` — convenience wrapper returning formatted source text
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from lucille.core.lines import split_source_lines

from ..models.program import CobolDivision, CobolProgram
from ._format_data import (
    format_data_division,
    format_environment_division,
    format_identification_division,
)
from ._format_stmts import format_procedure_division

__all__ = ["CobolFormatter", "FormatOptions", "format_program"]

FormatStyle = Literal["fixed", "free"]
KeywordCase = Literal["upper", "lower"]
IdentifierCase = Literal["preserve", "upper", "lower"]

_FIXED_AREA_A_COL = 7  # 0-based offset -> COBOL column 8
_FIXED_AREA_B_COL = 11  # 0-based offset -> COBOL column 12
_FIXED_MAX_LINE_LENGTH = 72
_MIN_LINE_LENGTH = 20

# Tokenizes a COBOL expression/operand string while keeping quoted literals
# (including typed literals like X'FF', NX'0041', N'AB', Z'Hi') and
# scientific-notation numbers (e.g. 1.5E+2, 1E-3) intact.
_EXPR_TOKEN_RE = re.compile(
    r"""
    (?:[Nn][Xx]|[Uu][Xx]|[Bb][Xx]|[Nn][Cc]|[A-Za-z])'(?:''|[^'])*'
    |(?:[Nn][Xx]|[Uu][Xx]|[Bb][Xx]|[Nn][Cc]|[A-Za-z])"(?:""|[^"])*"
    |'(?:''|[^'])*'
    |"(?:""|[^"])*"
    |(?:\d+\.\d*|\.\d+)[Ee][+-]?\d+
    |\d+[Ee][+-]\d+
    |\d+\.\d+
    |[A-Za-z0-9][A-Za-z0-9_-]*
    |>=|<=|<>|\*\*
    |\S
    """,
    re.VERBOSE,
)

# Keywords that commonly appear inside expression / condition / operand strings
# so keyword_case and identifier_case can style them accurately.
_EXPR_KEYWORDS: frozenset[str] = frozenset(
    {
        "ADDRESS",
        "ALL",
        "ALPHABETIC",
        "ALPHABETIC-LOWER",
        "ALPHABETIC-UPPER",
        "AND",
        "ANY",
        "BY",
        "CORR",
        "CORRESPONDING",
        "EQUAL",
        "EQUALS",
        "FALSE",
        "FUNCTION",
        "GREATER",
        "HIGH-VALUE",
        "HIGH-VALUES",
        "IN",
        "IS",
        "LENGTH",
        "LESS",
        "LOW-VALUE",
        "LOW-VALUES",
        "NEGATIVE",
        "NOT",
        "NULL",
        "NULLS",
        "NUMERIC",
        "OF",
        "OR",
        "POSITIVE",
        "QUOTE",
        "QUOTES",
        "SPACE",
        "SPACES",
        "THAN",
        "THROUGH",
        "THRU",
        "TO",
        "TRUE",
        "ZERO",
        "ZEROES",
        "ZEROS",
    }
)

_NUMBER_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?$")


@dataclass(frozen=True)
class FormatOptions:
    """Configuration for :class:`CobolFormatter`.

    Attributes:
        style: ``"fixed"`` (Area A at col 8, Area B at col 12, default 72-col
            margin) or ``"free"`` (0-based indentation).
        indent: Number of spaces per indentation level (default ``4``).
        keyword_case: Case for COBOL keywords: ``"upper"`` or ``"lower"``.
        identifier_case: Case for user-defined identifiers: ``"preserve"``,
            ``"upper"``, or ``"lower"``.
        line_length: Maximum line width before wrapping (default ``72``;
            capped at ``72`` in ``"fixed"`` style).
    """

    style: FormatStyle = "fixed"
    indent: int = 4
    keyword_case: KeywordCase = "upper"
    identifier_case: IdentifierCase = "preserve"
    line_length: int = 72

    def __post_init__(self) -> None:
        if self.style not in ("fixed", "free"):
            raise ValueError(f"Invalid style: {self.style!r} (expected 'fixed'/'free')")
        if self.keyword_case not in ("upper", "lower"):
            raise ValueError(
                f"Invalid keyword_case: {self.keyword_case!r} "
                "(expected 'upper'/'lower')"
            )
        if self.identifier_case not in ("preserve", "upper", "lower"):
            raise ValueError(
                f"Invalid identifier_case: {self.identifier_case!r} "
                "(expected 'preserve'/'upper'/'lower')"
            )
        if self.indent < 0:
            raise ValueError(f"indent must be non-negative, got {self.indent}")
        if self.line_length < _MIN_LINE_LENGTH:
            raise ValueError(
                f"line_length must be >= {_MIN_LINE_LENGTH}, got {self.line_length}"
            )
        if self.style == "fixed" and self.line_length > _FIXED_MAX_LINE_LENGTH:
            raise ValueError(
                f"fixed-format line_length must be <= {_FIXED_MAX_LINE_LENGTH}, "
                f"got {self.line_length}"
            )


_TYPED_QUOTED_RE = re.compile(
    r"^(?:NX|UX|BX|NC|[XNGZUBH])?(?:'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\")$",
    re.IGNORECASE,
)


def _is_quoted(text: str) -> bool:
    """Return True if *text* is a single- or double-quoted (or typed) COBOL literal."""
    return len(text) >= 2 and _TYPED_QUOTED_RE.match(text) is not None


def _parse_splittable_literal(token: str) -> tuple[str, str, str, str] | None:
    """Split *token* into ``(lead, quote, inner, trailing)`` if it holds one literal.

    Handles plain literals (``'abc'``, ``'abc'.``), typed literals
    (``X'0102...'``, ``NX'...'``, ``Z'...'``, ``N'...'``), and parenthesized
    literals (``('abc')``, ``(X'0102...').``).
    """
    start = -1
    for idx, ch in enumerate(token):
        if ch in ("'", '"'):
            start = idx
            break
    if start < 0:
        return None
    quote = token[start]
    i = start + 1
    n = len(token)
    while i < n:
        if token[i] == quote:
            if i + 1 < n and token[i + 1] == quote:
                i += 2
                continue
            lead = token[:start]
            inner = token[start + 1 : i]
            trailing = token[i + 1 :]
            if "'" in trailing or '"' in trailing:
                return None
            return lead, quote, inner, trailing
        i += 1
    return None


def _split_wrap_tokens(text: str) -> list[str]:
    """Split *text* on whitespace without splitting inside quoted literals."""
    tokens: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                if i + 1 < n and text[i + 1] == quote:
                    buf.append(text[i + 1])
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch.isspace():
            if buf:
                tokens.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
        i += 1
    if buf:
        tokens.append("".join(buf))
    return tokens


def _split_fixed_literal(
    prefix: str, token: str, cont_col: int, max_len: int
) -> list[str]:
    """Split an overlong quoted literal across fixed-format continuation lines.

    Fixed-format COBOL ``-`` continuation lines always pad the preceding line
    with spaces through column 72, so any continued line MUST fill all the way
    to column 72 (ignoring smaller ``max_len``) to avoid injecting phantom
    spaces into the literal.
    """
    split_col = _FIXED_MAX_LINE_LENGTH
    if len(prefix) + len(token) <= split_col:
        return [f"{prefix}{token}"]
    parsed = _parse_splittable_literal(token)
    if parsed is None:
        return [f"{prefix}{token}"]
    lead, quote, inner, trailing = parsed
    core = f"{lead}{quote}{inner}{quote}"
    if trailing and len(prefix) + len(core) <= split_col:
        return [f"{prefix}{core}", f"{' ' * cont_col}{trailing}"]
    open_text = f"{prefix}{lead}{quote}"
    if len(open_text) >= split_col:
        open_text = f"{' ' * _FIXED_AREA_B_COL}{lead}{quote}"
    avail = max(1, split_col - len(open_text))
    lines: list[str] = [f"{open_text}{inner[:avail]}"]
    cont_pad = " " * max(0, cont_col - 7)
    cont_prefix = f"      -{cont_pad}{quote}"
    pos = avail
    if pos >= len(inner):
        lines.append(f"{cont_prefix}{quote}{trailing}")
        return lines
    _append_literal_continuations(
        lines, inner, pos, cont_prefix, quote, trailing, cont_col, split_col
    )
    return lines


def _append_literal_continuations(
    lines: list[str],
    inner: str,
    pos: int,
    cont_prefix: str,
    quote: str,
    trailing: str,
    cont_col: int,
    max_len: int,
) -> None:
    """Append fixed-format ``-`` continuation lines for ``inner[pos:]``."""
    full_chunk = max(1, max_len - len(cont_prefix))
    while pos < len(inner):
        rem = inner[pos:]
        if len(cont_prefix) + len(rem) + 1 + len(trailing) <= max_len:
            lines.append(f"{cont_prefix}{rem}{quote}{trailing}")
            return
        if trailing and len(cont_prefix) + len(rem) + 1 <= max_len:
            lines.append(f"{cont_prefix}{rem}{quote}")
            lines.append(f"{' ' * cont_col}{trailing}")
            return
        lines.append(f"{cont_prefix}{rem[:full_chunk]}")
        pos += full_chunk
    lines.append(f"{cont_prefix}{quote}{trailing}")


class FormatWriter:
    """Column-aware line buffer shared across division and statement formatters."""

    def __init__(
        self, options: FormatOptions, *, decimal_point_is_comma: bool = False
    ) -> None:
        self.options = options
        self.decimal_point_is_comma = decimal_point_is_comma
        self._lines: list[str] = []

    @property
    def area_a_col(self) -> int:
        """0-based starting column for Area A elements."""
        return _FIXED_AREA_A_COL if self.options.style == "fixed" else 0

    @property
    def area_b_col(self) -> int:
        """0-based starting column for Area B elements."""
        if self.options.style == "fixed":
            return _FIXED_AREA_B_COL
        return self.options.indent

    def level_col(self, depth: int) -> int:
        """0-based starting column for nested Area B items at *depth* (0-based)."""
        base = self.area_b_col + depth * self.options.indent
        max_start = max(self.area_b_col, self.options.line_length - 32)
        return min(base, max_start)

    def kw(self, text: str) -> str:
        """Format a COBOL keyword or keyword phrase according to ``keyword_case``."""
        return text.lower() if self.options.keyword_case == "lower" else text.upper()

    def ident(self, name: str) -> str:
        """Format a COBOL identifier according to ``identifier_case``."""
        if not name or _is_quoted(name) or _NUMBER_RE.match(name):
            return self._format_number(name) if _NUMBER_RE.match(name) else name
        if self.options.identifier_case == "upper":
            return name.upper()
        if self.options.identifier_case == "lower":
            return name.lower()
        return name

    def _format_number(self, text: str) -> str:
        if self.decimal_point_is_comma and "." in text:
            return text.replace(".", ",")
        return text

    def literal_or_ident(self, text: str) -> str:
        """Format a single operand that may be a literal, keyword, or identifier."""
        stripped = text.strip()
        if not stripped:
            return ""
        if _is_quoted(stripped):
            return stripped
        if _NUMBER_RE.match(stripped):
            return self._format_number(stripped)
        if stripped.upper() in _EXPR_KEYWORDS:
            return self.kw(stripped)
        if any(ch in stripped for ch in (" ", "(", ")", ":", "'", '"')):
            return self.expr(stripped)
        return self.ident(stripped)

    def quote_literal(self, value: str, quote: str = "'") -> str:
        """Return *value* wrapped in COBOL quotes if not already quoted."""
        if _is_quoted(value):
            return value
        escaped = value.replace(quote, quote * 2)
        return f"{quote}{escaped}{quote}"

    def expr(self, text: str) -> str:
        """Style keywords and identifiers inside an expression or operand string."""
        if not text:
            return ""
        parts = _EXPR_TOKEN_RE.findall(text)
        if not parts:
            return text.strip()
        styled = [self._style_expr_token(tok) for tok in parts]
        return self._join_expr_tokens(styled)

    def _style_expr_token(self, token: str) -> str:
        if _is_quoted(token):
            return token
        if _NUMBER_RE.match(token):
            return self._format_number(token)
        if token.upper() in _EXPR_KEYWORDS:
            return self.kw(token)
        if token[0].isalnum() and any(ch.isalpha() for ch in token):
            return self.ident(token)
        return token

    @staticmethod
    def _join_expr_tokens(tokens: list[str]) -> str:
        out: list[str] = []
        for tok in tokens:
            if not out:
                out.append(tok)
                continue
            prev = out[-1]
            if tok in (",", ")", ":") or prev.endswith(("(", ":")):
                out.append(tok)
            else:
                out.append(f" {tok}")
        return "".join(out)

    def blank_line(self) -> None:
        """Append a single blank separator line (suppressing leading/duplicate blanks)."""
        if self._lines and self._lines[-1] != "":
            self._lines.append("")

    def emit_area_a(self, text: str) -> None:
        """Emit an Area A line, wrapping into Area B if it exceeds ``line_length``."""
        self.emit(text, col=self.area_a_col, cont_col=self.area_b_col)

    def emit_area_b(self, text: str, depth: int = 0) -> None:
        """Emit an Area B line at *depth*, wrapping with extra indent if needed."""
        col = self.level_col(depth)
        cont = self.level_col(depth + 1)
        self.emit(text, col=col, cont_col=cont)

    def emit_raw_block_lines(self, lines: list[str], depth: int = 0) -> None:
        """Emit pre-split lines (e.g. EXEC SQL/CICS/DLI body) inside Area B."""
        col = self.level_col(depth)
        for line in lines:
            stripped = line.strip()
            if stripped:
                self.emit(stripped, col=col, cont_col=self.level_col(depth + 1))

    def emit(self, text: str, *, col: int, cont_col: int | None = None) -> None:
        """Emit *text* starting at 0-based *col*, wrapping at ``line_length``."""
        cleaned = text.strip()
        if not cleaned:
            return
        max_len = self.options.line_length
        wrap_col = self.area_b_col if cont_col is None else cont_col
        if col + len(cleaned) <= max_len:
            self._lines.append(f"{' ' * col}{cleaned}")
            return
        tokens = _split_wrap_tokens(cleaned)
        self._emit_wrapped_tokens(tokens, col, wrap_col, max_len)

    def _emit_wrapped_tokens(
        self, tokens: list[str], first_col: int, cont_col: int, max_len: int
    ) -> None:
        cur_col = first_col
        cur = ""
        split_limit = (
            _FIXED_MAX_LINE_LENGTH if self.options.style == "fixed" else max_len
        )
        for tok in tokens:
            candidate = f"{cur} {tok}" if cur else tok
            if cur_col + len(candidate) <= max_len:
                cur = candidate
                continue
            if cur:
                self._lines.append(f"{' ' * cur_col}{cur}")
                cur_col = cont_col
                cur = ""
            if cur_col + len(tok) > split_limit and self._can_split_literal(tok):
                self._lines.extend(
                    _split_fixed_literal(" " * cur_col, tok, cont_col, split_limit)
                )
                cur_col = cont_col
            else:
                if cur_col + len(tok) > max_len and cur_col > self.area_b_col:
                    cur_col = max(self.area_b_col, max_len - len(tok))
                cur = tok
        if cur:
            self._lines.append(f"{' ' * cur_col}{cur}")

    def _can_split_literal(self, token: str) -> bool:
        return (
            self.options.style == "fixed"
            and _parse_splittable_literal(token) is not None
        )

    def render(self) -> str:
        """Return the final formatted source text ending with a single newline."""
        while self._lines and self._lines[-1] == "":
            self._lines.pop()
        if not self._lines:
            return ""
        return "\n".join(self._lines) + "\n"


def _emit_division(writer: FormatWriter, division: CobolDivision) -> None:
    """Dispatch a single division node to its specialized formatter."""
    name = division.division_name.upper()
    if name == "IDENTIFICATION":
        format_identification_division(writer, division)
    elif name == "ENVIRONMENT":
        format_environment_division(writer, division)
    elif name == "DATA":
        format_data_division(writer, division)
    elif name == "PROCEDURE":
        format_procedure_division(writer, division)


def _has_decimal_point_is_comma(program: CobolProgram) -> bool:
    env = program.environment_division
    if env is None:
        return False
    config = env._sections.get("CONFIGURATION")
    if config is None:
        return False
    special = config.get_metadata("special_names")
    return bool(isinstance(special, dict) and special.get("decimal_point_is_comma"))


def _collect_all_units(root: CobolProgram) -> list[CobolProgram]:
    """Collect *root* and all reachable contained/stacked units in declaration order."""
    ordered: list[CobolProgram] = []
    seen: set[int] = set()
    stack: list[CobolProgram] = [root]
    while stack:
        unit = stack.pop()
        uid = id(unit)
        if uid in seen:
            continue
        seen.add(uid)
        ordered.append(unit)
        for child in reversed(unit.contained_programs):
            if id(child) not in seen:
                stack.append(child)
    return ordered


def _build_unit_tree(
    root: CobolProgram,
) -> tuple[dict[int, list[CobolProgram]], list[CobolProgram]]:
    """Build ``parent_id -> direct children`` and top-level stacked units."""
    all_units = _collect_all_units(root)
    known_ids = {id(u) for u in all_units}
    children_by_parent: dict[int, list[CobolProgram]] = {}
    stacked: list[CobolProgram] = []
    for unit in all_units[1:]:
        parent = unit.enclosing_program
        if parent is not None and id(parent) in known_ids:
            children_by_parent.setdefault(id(parent), []).append(unit)
        else:
            stacked.append(unit)
    return children_by_parent, stacked


def _emit_unit_end_marker(writer: FormatWriter, program: CobolProgram) -> None:
    """Emit the ``END PROGRAM/CLASS/FACTORY/OBJECT/METHOD/FUNCTION`` trailer."""
    kind = (program.unit_kind or "PROGRAM").upper()
    if kind in ("FACTORY", "OBJECT"):
        writer.blank_line()
        writer.emit_area_a(f"{writer.kw(f'END {kind}')}.")
        return
    if not program.program_name:
        return
    writer.blank_line()
    if kind == "METHOD":
        writer.emit_area_a(
            f"{writer.kw('END METHOD')} {writer.quote_literal(program.program_name)}."
        )
        return
    end_kw = (
        f"END {kind}" if kind in ("PROGRAM", "CLASS", "FUNCTION") else "END PROGRAM"
    )
    writer.emit_area_a(f"{writer.kw(end_kw)} {writer.ident(program.program_name)}.")


def _format_unit(
    writer: FormatWriter,
    program: CobolProgram,
    children_by_parent: dict[int, list[CobolProgram]],
    *,
    emit_end_marker: bool,
) -> None:
    """Format one compilation unit (and any units nested inside it)."""
    prev_comma = writer.decimal_point_is_comma
    writer.decimal_point_is_comma = _has_decimal_point_is_comma(program)
    try:
        _format_unit_body(
            writer,
            program,
            children_by_parent,
            emit_end_marker=emit_end_marker,
        )
    finally:
        writer.decimal_point_is_comma = prev_comma


def _format_unit_body(
    writer: FormatWriter,
    program: CobolProgram,
    children_by_parent: dict[int, list[CobolProgram]],
    *,
    emit_end_marker: bool,
) -> None:
    division_order = ("IDENTIFICATION", "ENVIRONMENT", "DATA", "PROCEDURE")
    emitted_any = False
    for div_name in division_order:
        division = program.get_division(div_name)
        if division is None:
            continue
        if emitted_any:
            writer.blank_line()
        _emit_division(writer, division)
        emitted_any = True

    if not emitted_any:
        kind = (program.unit_kind or "PROGRAM").upper()
        if kind in ("FACTORY", "OBJECT"):
            writer.emit_area_a(f"{writer.kw(kind)}.")
        elif program.program_name:
            writer.emit_area_a(f"{writer.kw('IDENTIFICATION DIVISION')}.")
            writer.emit_area_a(
                f"{writer.kw('PROGRAM-ID')}. {writer.ident(program.program_name)}."
            )

    for child in children_by_parent.get(id(program), []):
        writer.blank_line()
        _format_unit(writer, child, children_by_parent, emit_end_marker=True)

    if emit_end_marker:
        _emit_unit_end_marker(writer, program)


class CobolFormatter:
    """Pretty-printer turning a :class:`CobolProgram` AST into COBOL source."""

    def __init__(self, options: FormatOptions | None = None) -> None:
        self.options = options or FormatOptions()

    def format(self, program: CobolProgram) -> str:
        """Format *program* (including nested/stacked units) as COBOL source."""
        writer = FormatWriter(self.options)
        children_by_parent, stacked = _build_unit_tree(program)
        root_children = children_by_parent.get(id(program), [])
        root_kind = (program.unit_kind or "PROGRAM").upper()
        need_end = bool(
            stacked
            or root_children
            or root_kind in ("CLASS", "FACTORY", "OBJECT", "METHOD")
        )
        _format_unit(
            writer,
            program,
            children_by_parent,
            emit_end_marker=need_end,
        )
        for unit in stacked:
            writer.blank_line()
            _format_unit(writer, unit, children_by_parent, emit_end_marker=True)
        return writer.render()


def format_program(
    ast: CobolProgram,
    options: FormatOptions | None = None,
) -> str:
    """Format a parsed :class:`CobolProgram` AST into COBOL source code.

    Args:
        ast: Parsed COBOL program AST.
        options: Optional :class:`FormatOptions` controlling style, casing,
            indentation, and line length.

    Returns:
        Formatted COBOL source string terminated by ``\\n``.
    """
    return CobolFormatter(options).format(ast)


def split_formatted_lines(text: str) -> list[str]:
    """Split COBOL text into lines using :func:`split_source_lines`."""
    return split_source_lines(text)
