"""IMS MFS (Message Format Service) definitions: FMT, DEV, DPAGE, DFLD, MSG.

``parse_mfs(source)`` returns the formats (screen layouts) and messages
(MOD/MID) of an MFS member, with each ``DFLD`` at its row and column so an
IMS 3270 screen can be drawn from source just like BMS.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ._asm import (
    AsmStatement,
    OperandValue,
    _split_top_level,
    as_int,
    flatten,
    keyword_texts,
    read_statements,
)

#: MFS defaults a 3270 Model 2 screen to 24 x 80.
DEFAULT_SIZE = (24, 80)

#: IBM's recommended screen sizes for symbolic ``DEV TYPE=3270-An`` names
#: (installation-defined in DFSUDT0x; explicit ``SIZE=(rows,cols)`` wins).
_SYMBOLIC_SIZES: dict[int, tuple[int, int]] = {
    1: (12, 80),
    2: (24, 80),
    3: (32, 80),
    4: (43, 80),
    5: (12, 40),
    6: (6, 40),
    7: (27, 132),
    8: (62, 160),
}
_SYMBOLIC_3270 = re.compile(r"^3270-A(\d+)$")

_COLOR_ALIASES: dict[str, str] = {
    "BLUE": "BLUE",
    "RED": "RED",
    "PINK": "PINK",
    "GREEN": "GREEN",
    "TURQ": "TURQUOISE",
    "TURQUOISE": "TURQUOISE",
    "YELLOW": "YELLOW",
    "NEUTRAL": "NEUTRAL",
    "WHITE": "NEUTRAL",
}


@dataclass
class MfsField:
    """One DFLD: a constant, an input field, or an output field."""

    name: str | None
    row: int | None
    column: int | None
    length: int | None
    attributes: list[str]
    initial: str | None
    line: int
    color: str | None = None
    div_type: str = "INOUT"

    @property
    def kind(self) -> str:
        """``input``, ``output``, or ``constant``."""
        if self.initial is not None or not self.name:
            return "constant"
        protected = "PROT" in self.attributes or self.div_type == "OUTPUT"
        return "output" if protected else "input"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "row": self.row,
            "column": self.column,
            "length": self.length,
            "attributes": self.attributes,
            "initial": self.initial,
            "color": self.color,
            "line": self.line,
        }


@dataclass
class MfsPage:
    """One DPAGE (or implicit page) inside a FMT."""

    name: str
    rows: int
    columns: int
    line: int
    cursor: tuple[int, int] | None = None
    fields: list[MfsField] = field(default_factory=list)


@dataclass
class MfsFormat:
    """One FMT ... FMTEND block."""

    name: str
    line: int
    rows: int = DEFAULT_SIZE[0]
    columns: int = DEFAULT_SIZE[1]
    pages: list[MfsPage] = field(default_factory=list)


@dataclass
class MfsMessage:
    """One MSG ... MSGEND block (MID or MOD) referencing a FMT."""

    name: str
    msg_type: str
    fmt_name: str | None
    line: int


@dataclass
class MfsDefinitions:
    """All formats and messages parsed from an MFS member."""

    formats: list[MfsFormat] = field(default_factory=list)
    messages: list[MfsMessage] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "MFS",
            "formats": [
                {
                    "name": fmt.name,
                    "rows": fmt.rows,
                    "columns": fmt.columns,
                    "line": fmt.line,
                    "pages": [
                        {
                            "name": p.name,
                            "rows": p.rows,
                            "columns": p.columns,
                            "fields": [f.to_dict() for f in p.fields],
                        }
                        for p in fmt.pages
                    ],
                }
                for fmt in self.formats
            ],
            "messages": [
                {
                    "name": m.name,
                    "type": m.msg_type,
                    "fmt": m.fmt_name,
                    "line": m.line,
                }
                for m in self.messages
            ],
            "warnings": self.warnings,
        }


_MODEL_SIZES: dict[str, tuple[int, int]] = {
    "1": (12, 40),
    "2": (24, 80),
    "3": (32, 80),
    "4": (43, 80),
    "5": (27, 132),
}


def _dev_size(stmt: AsmStatement) -> tuple[int, int]:
    explicit = flatten(stmt.keyword("SIZE") or [])
    if len(explicit) == 2:
        rows, cols = as_int(explicit[0]), as_int(explicit[1])
        if rows and cols:
            return (rows, cols)
    tokens = [t.upper() for t in flatten(stmt.keyword("TYPE") or [])]
    if not tokens:
        return DEFAULT_SIZE
    first = tokens[0]
    if first == "3270":
        if len(tokens) > 1 and tokens[1] in _MODEL_SIZES:
            return _MODEL_SIZES[tokens[1]]
        return DEFAULT_SIZE
    match = _SYMBOLIC_3270.match(first)
    if match is not None:
        return _SYMBOLIC_SIZES.get(int(match.group(1)), DEFAULT_SIZE)
    return DEFAULT_SIZE


def _pair_ints(value: OperandValue | None) -> tuple[int | None, int | None]:
    items = flatten(value) if value is not None else []
    row = as_int(items[0]) if len(items) > 0 else None
    col = as_int(items[1]) if len(items) > 1 else None
    return row, col


def _normalize_attrs(
    stmt: AsmStatement, is_cursor: bool
) -> tuple[list[str], str | None]:
    raw = [a.upper() for a in flatten(stmt.keyword("ATTR") or [])]
    eattr = [a.upper() for a in flatten(stmt.keyword("EATTR") or [])]
    attrs: list[str] = []
    for tok in raw:
        if tok == "HI":
            attrs.append("BRT")
        elif tok == "NODISP":
            attrs.append("DRK")
        elif tok == "MOD":
            attrs.append("FSET")
        else:
            attrs.append(tok)
    if is_cursor and "IC" not in attrs:
        attrs.append("IC")
    color: str | None = None
    for tok in (*raw, *eattr):
        if tok in _COLOR_ALIASES:
            color = _COLOR_ALIASES[tok]
            break
    if color is None and stmt.text("COLOR"):
        c_tok = (stmt.text("COLOR") or "").upper()
        color = _COLOR_ALIASES.get(c_tok)
    return attrs, color


_QUOTED_LITERAL = re.compile(r"^[CX]?'(.*)'$", re.DOTALL | re.IGNORECASE)


def _decode_literal(raw: str) -> str | None:
    """Decode an MFS literal (``'...'``, ``C'...'``, or ``X'...'`` in cp037)."""
    text = raw.strip()
    match = _QUOTED_LITERAL.match(text)
    if match is None:
        return None
    inner = match.group(1)
    if text[:2].upper() == "X'":
        try:
            return bytes.fromhex(inner).decode("cp037")
        except ValueError:
            return None
    return inner.replace("''", "'").replace("&&", "&")


def _initial_text(stmt: AsmStatement) -> str | None:
    for part in _split_top_level(stmt.operand_text):
        raw = part.strip()
        if not raw:
            continue
        if raw.startswith(("'", "(")) or "=" not in raw.split("'", 1)[0]:
            decoded = _decode_literal(raw)
            if decoded is not None:
                return decoded
            break
    raw_text = keyword_texts(stmt).get("TEXT")
    if raw_text is not None:
        decoded = _decode_literal(raw_text)
        if decoded is not None:
            return decoded
    return stmt.text("TEXT")


def _is_cursor_pos(page: MfsPage, row: int | None, col: int | None) -> bool:
    return (
        page.cursor is not None
        and row is not None
        and col is not None
        and page.cursor == (row, col)
    )


class _MfsBuilder:
    def __init__(self) -> None:
        self.result = MfsDefinitions()
        self.fmt: MfsFormat | None = None
        self.page: MfsPage | None = None
        self.div_type = "INOUT"
        self.dev_rows = DEFAULT_SIZE[0]
        self.dev_columns = DEFAULT_SIZE[1]
        self.has_dev = False

    def warn(self, stmt: AsmStatement, message: str) -> None:
        self.result.warnings.append({"line": stmt.line, "message": message})

    def fmt_start(self, stmt: AsmStatement) -> None:
        if not stmt.name:
            self.fmt = None
            self.page = None
            self.div_type = "INOUT"
            self.dev_rows, self.dev_columns = DEFAULT_SIZE
            self.has_dev = False
            self.warn(stmt, "FMT without a format name")
            return
        self.fmt = MfsFormat(name=stmt.name.upper(), line=stmt.line)
        self.result.formats.append(self.fmt)
        self.page = None
        self.div_type = "INOUT"
        self.dev_rows, self.dev_columns = DEFAULT_SIZE
        self.has_dev = False

    def fmt_end(self, _stmt: AsmStatement) -> None:
        self.fmt = None
        self.page = None
        self.div_type = "INOUT"
        self.dev_rows, self.dev_columns = DEFAULT_SIZE
        self.has_dev = False

    def dev_stmt(self, stmt: AsmStatement) -> None:
        if self.fmt is None:
            self.warn(stmt, "DEV outside a FMT")
            return
        rows, cols = _dev_size(stmt)
        self.dev_rows = rows
        self.dev_columns = cols
        if not self.has_dev:
            self.fmt.rows = rows
            self.fmt.columns = cols
            self.has_dev = True
        self.page = None
        self.div_type = "INOUT"

    def div_stmt(self, stmt: AsmStatement) -> None:
        if self.fmt is None:
            self.warn(stmt, "DIV outside a FMT")
            return
        self.div_type = (stmt.text("TYPE") or "INOUT").upper()

    def dpage_stmt(self, stmt: AsmStatement) -> None:
        if self.fmt is None:
            self.warn(stmt, "DPAGE outside a FMT")
            return
        r, c = _pair_ints(stmt.keyword("CURSOR"))
        cursor = (r, c) if r is not None and c is not None else None
        self.page = MfsPage(
            name=(stmt.name or self.fmt.name).upper(),
            rows=self.dev_rows,
            columns=self.dev_columns,
            line=stmt.line,
            cursor=cursor,
        )
        self.fmt.pages.append(self.page)

    def dfld_stmt(self, stmt: AsmStatement) -> None:
        if self.fmt is None:
            self.warn(stmt, "DFLD outside a FMT")
            return
        if self.page is None:
            self.page = MfsPage(
                name=self.fmt.name,
                rows=self.dev_rows,
                columns=self.dev_columns,
                line=self.fmt.line,
            )
            self.fmt.pages.append(self.page)
        row, col = _pair_ints(stmt.keyword("POS"))
        initial = _initial_text(stmt)
        lth = as_int(stmt.keyword("LTH"))
        if lth is None and initial is not None:
            lth = len(initial)
        attrs, color = _normalize_attrs(stmt, _is_cursor_pos(self.page, row, col))
        if initial is not None and "PROT" not in attrs:
            attrs.append("PROT")
        self.page.fields.append(
            MfsField(
                name=stmt.name.upper() if stmt.name else None,
                row=row,
                column=col,
                length=lth,
                attributes=attrs,
                initial=initial,
                line=stmt.line,
                color=color,
                div_type=self.div_type,
            )
        )

    def msg_stmt(self, stmt: AsmStatement) -> None:
        if not stmt.name:
            self.warn(stmt, "MSG without a message name")
            return
        sor = flatten(stmt.keyword("SOR") or [])
        fmt_name = sor[0].upper() if sor else None
        self.result.messages.append(
            MfsMessage(
                name=stmt.name.upper(),
                msg_type=(stmt.text("TYPE") or "OUTPUT").upper(),
                fmt_name=fmt_name,
                line=stmt.line,
            )
        )


def parse_mfs(source: str) -> MfsDefinitions:
    """Parse all FMT/DPAGE/DFLD and MSG blocks of an IMS MFS member."""
    builder = _MfsBuilder()
    handlers = {
        "FMT": builder.fmt_start,
        "FMTEND": builder.fmt_end,
        "DEV": builder.dev_stmt,
        "DIV": builder.div_stmt,
        "DPAGE": builder.dpage_stmt,
        "DFLD": builder.dfld_stmt,
        "MSG": builder.msg_stmt,
    }
    for stmt in read_statements(source):
        handler = handlers.get(stmt.operation)
        if handler is not None:
            handler(stmt)
    return builder.result
