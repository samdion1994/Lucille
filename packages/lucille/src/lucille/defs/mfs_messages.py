"""IMS Message Format Service (MFS) source: formats (FMT) and messages (MSG).

An IMS screen is two halves. The *format* (``FMT`` ... ``FMTEND``) is what the
terminal shows: its device fields (``DFLD``), each at a row and column, and the
program function keys (``DEV PFK=``). The *messages* (``MSG`` ... ``MSGEND``)
say how a screen becomes the input message a program reads (a ``MSG
TYPE=INPUT``, the MID) and how the message a program inserts becomes a screen
(a ``MSG TYPE=OUTPUT``, the MOD): each message field (``MFLD``) names the
device field it comes from or goes to, or a literal, with its length.

``parse_mfs_messages(source)`` returns both halves of a member, so a screen can be drawn
and the input message a program will read can be built from what a user typed.
Only what that needs is modelled: one device and one division per format (the
first; a second is a warning), one physical page (``DPAGE``) and one logical
page (``LPAGE``) per message. ``TABLE``/``IF`` editing, ``PASSWORD`` and paging
statements are counted as warnings, never guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ._asm import (
    AsmStatement,
    _split_top_level,
    as_int,
    as_list,
    flatten,
    keyword_texts,
    read_statements,
)

#: A 3270 model 2 screen, which MFS assumes when DEV names no other size.
DEFAULT_MFS_SIZE = (24, 80)
#: Screen size by 3270 model (``DEV TYPE=(3270,n)``).
_MODEL_SIZES = {
    "1": (12, 40),
    "2": (24, 80),
    "3": (32, 80),
    "4": (43, 80),
    "5": (27, 132),
}
#: IBM's recommended screen sizes for symbolic ``DEV TYPE=3270-An`` names
#: (installation-defined in DFSUDT0x; explicit ``SIZE=(rows,cols)`` wins).
_SYMBOLIC_SIZES = {
    1: (12, 80),
    2: (24, 80),
    3: (32, 80),
    4: (43, 80),
    5: (12, 40),
    6: (6, 40),
    7: (27, 132),
    8: (62, 160),
}
#: ``MFLD (name,literal)`` system literals: MFS fills them in, not the user.
SYSTEM_LITERALS = frozenset(
    {
        "LTNAME",
        "TIME",
        "DATE1",
        "DATE2",
        "DATE3",
        "DATE4",
        "YYDDD",
        "MMDDYY",
        "DDMMYY",
        "YYMMDD",
        "LPAGENO",
        "MODNAME",
    }
)
#: Statements of an MFS member this module reads past without modelling.
_NOT_MODELLED = frozenset({"TABLE", "IF", "ENDTAB", "PASSWORD", "PDB", "PD", "RCD"})
_QUOTED = re.compile(r"^[CX]?'(.*)'$", re.DOTALL | re.IGNORECASE)


@dataclass
class MfsDeviceField:
    """One ``DFLD``: a literal shown on the screen, or a named field."""

    name: str | None
    row: int | None
    column: int | None
    length: int | None
    attributes: list[str]
    literal: str | None
    line: int
    div_type: str = "INOUT"

    @property
    def kind(self) -> str:
        """``input`` (a named field the user can type in), ``output`` (named,
        protected or in ``DIV TYPE=OUTPUT``) or ``constant`` (a literal)."""
        if self.literal is not None or not self.name:
            return "constant"
        if "PROT" in self.attributes or self.div_type == "OUTPUT":
            return "output"
        return "input"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "row": self.row,
            "column": self.column,
            "length": self.length,
            "attributes": self.attributes,
            "literal": self.literal,
            "line": self.line,
        }


@dataclass
class MfsDeviceFormat:
    """One ``FMT``: the device fields of its first device and division."""

    name: str
    device_type: str
    rows: int
    columns: int
    line: int
    fields: list[MfsDeviceField] = field(default_factory=list)
    #: ``DEV PFK=(name, ...)``: the device field a function key fills in.
    pfk_field: str | None = None
    #: function key number -> the literal it puts in `pfk_field`.
    pfk_literals: dict[int, str] = field(default_factory=dict)
    #: ``DEV SYSMSG=``: the field IMS writes its own messages to.
    sysmsg_field: str | None = None

    def device_field(self, name: str) -> MfsDeviceField | None:
        wanted = name.upper()
        return next((f for f in self.fields if f.name == wanted), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "device_type": self.device_type,
            "rows": self.rows,
            "columns": self.columns,
            "line": self.line,
            "pfk_field": self.pfk_field,
            "pfk_literals": {str(k): v for k, v in sorted(self.pfk_literals.items())},
            "sysmsg_field": self.sysmsg_field,
            "fields": [f.to_dict() for f in self.fields],
        }


@dataclass
class MfsMessageField:
    """One ``MFLD``: where a stretch of the message comes from or goes to."""

    source: str | None
    """The device field (``DFLD`` name), or None."""
    literal: str | None
    """A literal: the whole field (no `source`) or, with a `source`, what an
    input message holds when the user left the field alone."""
    system: str | None
    """A system literal (``DATE2``, ``LTNAME``, ...) MFS fills in."""
    length: int
    justify: str
    fill: str
    attribute_bytes: int
    """Bytes of attributes before the data in an output message
    (``ATTR=YES``: 2, plus 2 per extended attribute)."""
    line: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "literal": self.literal,
            "system": self.system,
            "length": self.length,
            "justify": self.justify,
            "fill": self.fill,
            "attribute_bytes": self.attribute_bytes,
            "line": self.line,
        }


@dataclass
class MfsSegment:
    name: str | None
    line: int
    fields: list[MfsMessageField] = field(default_factory=list)

    @property
    def length(self) -> int:
        return sum(f.length + f.attribute_bytes for f in self.fields)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "line": self.line,
            "length": self.length,
            "fields": [f.to_dict() for f in self.fields],
        }


@dataclass
class MfsMessageLayout:
    """One ``MSG``: an input message (MID) or an output message (MOD)."""

    name: str
    type: str
    """``INPUT`` or ``OUTPUT``."""
    format: str | None
    """The format it maps (``SOR=``'s first name)."""
    next: str | None
    """``NXT=``: for an output message, the input message the screen it
    paints is read with."""
    line: int
    segments: list[MfsSegment] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.type,
            "format": self.format,
            "next": self.next,
            "line": self.line,
            "segments": [s.to_dict() for s in self.segments],
        }


@dataclass
class MfsMessageDefinitions:
    """The formats and messages of one MFS member, and what could not be read."""

    formats: list[MfsDeviceFormat] = field(default_factory=list)
    messages: list[MfsMessageLayout] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)

    def format(self, name: str) -> MfsDeviceFormat | None:
        wanted = name.upper()
        return next((f for f in self.formats if f.name == wanted), None)

    def message(self, name: str) -> MfsMessageLayout | None:
        wanted = name.upper()
        return next((m for m in self.messages if m.name == wanted), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "MFS",
            "formats": [f.to_dict() for f in self.formats],
            "messages": [m.to_dict() for m in self.messages],
            "warnings": self.warnings,
        }


def _literal(raw: str) -> str | None:
    """A quoted MFS literal's text (``'A''B'`` -> ``A'B``, ``X'C1'`` as
    cp037 text), None when `raw` is not quoted."""
    text = raw.strip()
    match = _QUOTED.match(text)
    if match is None:
        return None
    inner = match.group(1)
    if text.upper().startswith("X'"):
        try:
            return bytes.fromhex(inner).decode("cp037")
        except ValueError:
            return None
    return inner.replace("''", "'").replace("&&", "&")


def _positional(stmt: AsmStatement) -> list[str]:
    """The operand field's top-level operands as written, quotes kept, the
    keyword ones left out."""
    parts = [part.strip() for part in _split_top_level(stmt.operand_text)]
    return [
        part
        for part in parts
        if part and (part.startswith(("'", "(")) or "=" not in part.split("'")[0])
    ]


def _device_size(stmt: AsmStatement) -> tuple[str, tuple[int, int]]:
    """(device type as written, screen size) of a ``DEV``."""
    items = [str(item).upper() for item in flatten(stmt.keyword("TYPE") or [])]
    device = ",".join(items) or "3270"
    size = _MODEL_SIZES.get(items[1]) if len(items) > 1 else None
    explicit = as_list(stmt.keyword("SIZE"))
    if len(explicit) == 2:
        rows, cols = as_int(explicit[0]), as_int(explicit[1])
        if rows and cols:
            size = (rows, cols)
    match = re.match(r"3270-A(\d+)$", items[0]) if items else None
    if size is None and match is not None:
        size = _SYMBOLIC_SIZES.get(int(match.group(1)))
    return device, size or DEFAULT_MFS_SIZE


def _pfk(stmt: AsmStatement) -> tuple[str | None, dict[int, str]]:
    """``PFK=(name,'lit1','lit2',...)`` or ``PFK=(name,01='lit',...)``."""
    match = re.search(r"\bPFK=\(", stmt.operand_text, re.IGNORECASE)
    if match is None:
        return None, {}
    start = match.end() - 1
    depth = 0
    quote = False
    end = len(stmt.operand_text)
    for index in range(start, len(stmt.operand_text)):
        char = stmt.operand_text[index]
        if char == "'":
            quote = not quote
        elif not quote and char == "(":
            depth += 1
        elif not quote and char == ")":
            depth -= 1
            if depth == 0:
                end = index
                break
    parts = [p.strip() for p in _split_top_level(stmt.operand_text[start + 1 : end])]
    if not parts or not parts[0]:
        return None, {}
    literals: dict[int, str] = {}
    for position, part in enumerate(parts[1:], 1):
        key, _, value = part.partition("=")
        if value and key.strip().isdigit() and _literal(value) is not None:
            literals[int(key)] = _literal(value) or ""
        elif _literal(part) is not None:
            literals[position] = _literal(part) or ""
    return parts[0].upper(), literals


def _fill(stmt: AsmStatement) -> str:
    # The operand as written: FILL='0' is the literal 0, which the parsed
    # value (quotes taken off) no longer tells from a keyword.
    raw = keyword_texts(stmt).get("FILL", "").strip()
    if not raw:
        return " "
    if raw.upper() == "NULL":
        return "\x00"
    if raw.upper() == "PT":
        return " "
    literal = _literal(raw)
    return literal[:1] if literal else " "


def _attribute_bytes(stmt: AsmStatement) -> int:
    items = [str(item).upper() for item in flatten(stmt.keyword("ATTR") or [])]
    if not items or items[0] != "YES":
        return 0
    extended = as_int(items[1]) if len(items) > 1 else 0
    return 2 + 2 * (extended or 0)


class _MfsBuilder:
    def __init__(self) -> None:
        self.result = MfsMessageDefinitions()
        self.format: MfsDeviceFormat | None = None
        self.devices = 0
        self.message: MfsMessageLayout | None = None
        self.segment: MfsSegment | None = None
        self.pages = 0
        self.divisions = 0
        self.div_type = "INOUT"

    def warn(self, stmt: AsmStatement, message: str) -> None:
        self.result.warnings.append({"line": stmt.line, "message": message})

    # -- formats --------------------------------------------------------------

    def fmt(self, stmt: AsmStatement) -> None:
        if not stmt.name:
            self.warn(stmt, "FMT without a format name")
            self.format = None
            return
        self.format = MfsDeviceFormat(
            name=stmt.name.upper(),
            device_type="3270",
            rows=DEFAULT_MFS_SIZE[0],
            columns=DEFAULT_MFS_SIZE[1],
            line=stmt.line,
        )
        self.devices = 0
        self.pages = 0
        self.divisions = 0
        self.div_type = "INOUT"
        self.result.formats.append(self.format)

    def dev(self, stmt: AsmStatement) -> None:
        if self.format is None:
            self.warn(stmt, "DEV outside a FMT")
            return
        self.devices += 1
        if self.devices > 1:
            self.warn(stmt, f"format {self.format.name}: only the first DEV is read")
            return
        device, (rows, cols) = _device_size(stmt)
        self.format.device_type = device
        self.format.rows, self.format.columns = rows, cols
        self.format.pfk_field, self.format.pfk_literals = _pfk(stmt)
        sysmsg = stmt.text("SYSMSG")
        self.format.sysmsg_field = sysmsg.upper() if sysmsg else None
        self.div_type = "INOUT"

    def div(self, stmt: AsmStatement) -> None:
        if self.format is None:
            self.warn(stmt, "DIV outside a FMT")
            return
        if self.devices <= 1:
            self.divisions += 1
            if self.divisions == 1:
                self.div_type = (stmt.text("TYPE") or "INOUT").upper()
            elif self.divisions > 1:
                self.warn(
                    stmt, f"format {self.format.name}: only the first DIV is read"
                )

    def dpage(self, stmt: AsmStatement) -> None:
        if self.format is not None and self.devices <= 1:
            self.pages += 1
            if self.pages > 1:
                self.warn(
                    stmt, f"format {self.format.name}: only the first DPAGE is read"
                )

    def dfld(self, stmt: AsmStatement) -> None:
        if self.format is None:
            self.warn(stmt, "DFLD outside a FMT")
            return
        if self.devices > 1 or self.pages > 1 or self.divisions > 1:
            return
        positional = _positional(stmt)
        literal = _literal(positional[0]) if positional else None
        position = as_list(stmt.keyword("POS"))
        row = as_int(position[0]) if len(position) >= 2 else None
        column = as_int(position[1]) if len(position) >= 2 else None
        length = as_int(stmt.keyword("LTH"))
        if length is None and literal is not None:
            length = len(literal)
        attributes = [str(a).upper() for a in flatten(stmt.keyword("ATTR") or [])]
        if literal is not None and "PROT" not in attributes:
            attributes.append("PROT")  # a literal is always protected
        self.format.fields.append(
            MfsDeviceField(
                name=stmt.name.upper() if stmt.name else None,
                row=row,
                column=column,
                length=length,
                attributes=attributes,
                literal=literal,
                line=stmt.line,
                div_type=self.div_type,
            )
        )

    def fmtend(self, _stmt: AsmStatement) -> None:
        self.format = None
        self.devices = 0
        self.pages = 0
        self.divisions = 0
        self.div_type = "INOUT"

    # -- messages -------------------------------------------------------------

    def msg(self, stmt: AsmStatement) -> None:
        if not stmt.name:
            self.warn(stmt, "MSG without a message name")
            self.message = None
            return
        kind = (stmt.text("TYPE") or "INPUT").upper()
        source = flatten(stmt.keyword("SOR") or [])
        nxt = stmt.text("NXT")
        self.message = MfsMessageLayout(
            name=stmt.name.upper(),
            type="OUTPUT" if kind.startswith("OUT") else "INPUT",
            format=str(source[0]).upper() if source else None,
            next=nxt.upper() if nxt else None,
            line=stmt.line,
        )
        self.segment = None
        self.pages = 0
        self.result.messages.append(self.message)

    def lpage(self, stmt: AsmStatement) -> None:
        if self.message is not None:
            self.pages += 1
            if self.pages > 1:
                self.warn(
                    stmt, f"message {self.message.name}: only the first LPAGE is read"
                )

    def seg(self, stmt: AsmStatement) -> None:
        if self.message is None:
            self.warn(stmt, "SEG outside a MSG")
            return
        if self.pages > 1:
            return
        self.segment = MfsSegment(stmt.name.upper() if stmt.name else None, stmt.line)
        self.message.segments.append(self.segment)

    def mfld(self, stmt: AsmStatement) -> None:
        if self.message is None:
            self.warn(stmt, "MFLD outside a MSG")
            return
        if self.pages > 1:
            return
        if self.segment is None:
            # MFS starts a message with a segment of its own when no SEG does.
            self.segment = MfsSegment(None, stmt.line)
            self.message.segments.append(self.segment)
        source, literal, system = self._mfld_source(stmt)
        length = as_int(stmt.keyword("LTH"))
        if length is None:
            length = len(literal) if literal is not None else 1
        justify = (stmt.text("JUST") or "L").upper()[:1]
        self.segment.fields.append(
            MfsMessageField(
                source=source,
                literal=literal,
                system=system,
                length=length,
                justify="R" if justify == "R" else "L",
                fill=_fill(stmt),
                attribute_bytes=_attribute_bytes(stmt),
                line=stmt.line,
            )
        )

    def _mfld_source(
        self, stmt: AsmStatement
    ) -> tuple[str | None, str | None, str | None]:
        positional = _positional(stmt)
        if not positional:
            return None, None, None
        first = positional[0]
        literal = _literal(first)
        if literal is not None:
            return None, literal, None
        if first.startswith("(") and first.endswith(")"):
            parts = [p.strip() for p in _split_top_level(first[1:-1])]
            name = parts[0].upper() if parts and parts[0] else None
            second = parts[1] if len(parts) > 1 else ""
            literal = _literal(second)
            system = second.upper() if second and literal is None else None
            if system is not None and system not in SYSTEM_LITERALS:
                self.warn(stmt, f"MFLD system literal {system} is not known")
            return name, literal, system
        return first.upper(), None, None

    def msgend(self, _stmt: AsmStatement) -> None:
        self.message = None
        self.segment = None
        self.pages = 0


def parse_mfs_messages(source: str) -> MfsMessageDefinitions:
    """The formats and messages of an MFS member."""
    from .mfs import expand_mfs_do

    builder = _MfsBuilder()
    handlers = {
        "FMT": builder.fmt,
        "DEV": builder.dev,
        "DIV": builder.div,
        "DPAGE": builder.dpage,
        "DFLD": builder.dfld,
        "FMTEND": builder.fmtend,
        "MSG": builder.msg,
        "LPAGE": builder.lpage,
        "SEG": builder.seg,
        "MFLD": builder.mfld,
        "MSGEND": builder.msgend,
    }
    for stmt in expand_mfs_do(read_statements(source), builder.warn):
        handler = handlers.get(stmt.operation)
        if handler is not None:
            handler(stmt)
        elif stmt.operation in _NOT_MODELLED:
            builder.warn(stmt, f"{stmt.operation} is not modelled")
    return builder.result
