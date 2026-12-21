"""A DL/I database in memory, built from its DBD, for `lu mock screens`.

An IMS program reads and changes a database through a PCB: ``GU``, ``GN`` and
``GNP`` (with ``GHU``, ``GHN`` and ``GHNP`` to hold a segment for a change),
``ISRT``, ``REPL`` and ``DLET``, each with segment search arguments (SSAs)
that name a segment type and, qualified, compare its fields. `DliDatabase`
keeps the segments of one physical database as a tree in hierarchical order,
as the DBD lays them out: children grouped by segment type in DBD order, each
type in key order. `DliPcb` is one PCB's view of it: its position, its
parentage, the segment it holds, and the PCB mask fields a call sets (status
code, segment level and name, key feedback).

What a call does that is not emulated (a command code other than ``-``,
``F``, ``L``, ``D`` on a get call, a field type it cannot compare) is reported
through `DliCall.problem`, so a scenario never passes on a guess.

The data a scenario starts with is a file of segments in hierarchical order,
one per line: the segment name in the first 8 columns, its data after
(`load_segments`).
"""

from __future__ import annotations

import copy
import weakref
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from lucille.mock.runtime.vsam_store import ebcdic_order

#: Status codes (two characters, as the PCB mask holds them).
OK = "  "
GA = "GA"  # an unqualified GN moved up to a higher level
GK = "GK"  # an unqualified GN moved to another segment type, same level
GE = "GE"  # not found
GB = "GB"  # end of the database
GP = "GP"  # GNP with no parentage
II = "II"  # ISRT of a segment whose key is there already
DJ = "DJ"  # REPL or DLET with no get hold call just before
DA = "DA"  # REPL or DLET that changed the key
AC = "AC"  # SSAs out of hierarchical order, or an unknown segment
AJ = "AJ"  # an SSA that cannot be read
AK = "AK"  # an SSA field the segment does not have
AM = "AM"  # a call the PCB's processing options do not allow
AD = "AD"  # an unknown function

GET_CALLS = frozenset({"GU", "GN", "GNP", "GHU", "GHN", "GHNP"})
DB_CALLS = GET_CALLS | {"ISRT", "REPL", "DLET"}
#: Command codes a get call may carry here.
#: Command codes a get call may carry (``D``, a path call, is refused).
_GET_CODES = frozenset("FL")
#: Processing options that let a PCB read a segment (R and D include G).
_READ_OPTIONS = "GRDA"
_OPERATORS = {
    "= ": "EQ",
    " =": "EQ",
    "EQ": "EQ",
    ">=": "GE",
    "=>": "GE",
    "GE": "GE",
    "<=": "LE",
    "=<": "LE",
    "LE": "LE",
    "> ": "GT",
    " >": "GT",
    "GT": "GT",
    "< ": "LT",
    " <": "LT",
    "LT": "LT",
    "\xac=": "NE",
    "=\xac": "NE",
    "!=": "NE",
    "=!": "NE",
    "NE": "NE",
}
_AND = frozenset("*&#")
_OR = frozenset("+|")


@dataclass
class DliSegmentType:
    """One SEGM of the DBD, with what a call needs of it."""

    name: str
    parent: str | None
    length: int
    level: int
    #: The sequence field: (offset, length, unique), or None.
    key: tuple[int, int, bool] | None
    #: FIELD name -> (offset, length, type).
    fields: dict[str, tuple[int, int, str]]


@dataclass(eq=False)
class DliSegment:
    """One occurrence of a segment."""

    type: str
    data: bytearray
    parent: DliSegment | None = None
    children: list[DliSegment] = field(default_factory=list)

    def path(self) -> list[DliSegment]:
        out: list[DliSegment] = []
        node: DliSegment | None = self
        while node is not None:
            out.append(node)
            node = node.parent
        return out[::-1]


@dataclass
class Qualification:
    field: str
    operator: str
    value: bytes
    #: How it joins the one after it: "AND", "OR" or "" for the last.
    connector: str = ""


@dataclass
class Ssa:
    segment: str
    codes: str = ""
    qualifications: list[Qualification] = field(default_factory=list)

    @property
    def qualified(self) -> bool:
        return bool(self.qualifications)


class SsaError(ValueError):
    """An SSA that cannot be used: `status` is what IMS answers."""

    def __init__(self, status: str, message: str) -> None:
        super().__init__(message)
        self.status = status


def _zoned_number(data: bytes) -> Decimal | None:
    text = data.decode("latin-1").strip()
    if not text:
        return None
    negative = False
    if text[0] in "+-":
        negative = text[0] == "-"
        text = text[1:]
    elif text[-1] in "+-":
        negative = text[-1] == "-"
        text = text[:-1]
    if not text or (len(text) > 1 and not text[:-1].isdigit()):
        return None
    last = text[-1]
    if last.isdigit():
        digit = last
    else:
        mapped = _overpunch_digit(last)
        if mapped is None:
            return None
        digit = mapped
        negative = negative or last in "}JKLMNOPQRpqrstuvwxy"
    value = Decimal(text[:-1] + digit)
    return -value if negative else value


def _number(data: bytes, kind: str) -> Decimal | None:
    """A numeric field's value, None when its bytes are not that type."""
    try:
        if kind == "P":
            if not data:
                return None
            digits = data.hex()
            sign = digits[-1].upper()
            value = Decimal(digits[:-1] or "0")
            return -value if sign in ("B", "D") else value
        if kind == "Z":
            return _zoned_number(data)
        if kind in ("F", "H"):
            return Decimal(int.from_bytes(data, "big", signed=True))
    except (InvalidOperation, ValueError):
        return None
    return None


def _overpunch_digit(char: str) -> str | None:
    for digits in ("{ABCDEFGHI", "}JKLMNOPQR", "pqrstuvwxy"):
        if char in digits:
            return str(digits.index(char))
    return None


def _compare(left: bytes, right: bytes, kind: str) -> int:
    if kind in ("P", "Z", "F", "H"):
        a, b = _number(left, kind), _number(right, kind)
        if a is not None and b is not None:
            return (a > b) - (a < b)
    if kind == "C":
        # IMS compares character fields in EBCDIC: letters before digits;
        # two values that sort alike (text ``A`` and a loaded ``\xC1``)
        # stay two values, told apart by their raw bytes.
        lkey = (ebcdic_order(left, text=True), left)
        rkey = (ebcdic_order(right, text=True), right)
        return (lkey > rkey) - (lkey < rkey)
    return (left > right) - (left < right)


def _holds(operator: str, order: int) -> bool:
    return {
        "EQ": order == 0,
        "NE": order != 0,
        "GT": order > 0,
        "GE": order >= 0,
        "LT": order < 0,
        "LE": order <= 0,
    }[operator]


class DliDatabase:
    """The segments of one physical database."""

    def __init__(self, name: str, types: Sequence[DliSegmentType]) -> None:
        self.name = name.upper()
        self.types = {t.name: t for t in types}
        self.order = [t.name for t in types]
        self.roots: list[DliSegment] = []
        #: The PCBs open on it: a DLET through one moves another's resume
        #: point when it removes that point.
        self.pcbs: weakref.WeakSet[DliPcb] = weakref.WeakSet()

    @classmethod
    def from_dbd(cls, database: Any) -> DliDatabase:
        """From a `lucille.defs` ImsDatabase."""
        types: list[DliSegmentType] = []
        for seg in database.segments:
            fields: dict[str, tuple[int, int, str]] = {}
            key: tuple[int, int, bool] | None = None
            for item in seg.fields:
                if item.start is None or item.bytes is None:
                    continue
                kind = str(item.type or "C").upper()[:1]
                fields[item.name.upper()] = (item.start - 1, item.bytes, kind)
                if item.sequence and key is None:
                    key = (item.start - 1, item.bytes, bool(item.unique))
            types.append(
                DliSegmentType(
                    name=seg.name.upper(),
                    parent=seg.parent.upper() if seg.parent else None,
                    length=int(seg.bytes or 0),
                    level=int(seg.level or 1),
                    key=key,
                    fields=fields,
                )
            )
        return cls(database.name, types)

    # -- the tree ---------------------------------------------------------------

    def key_of(self, segment: DliSegment) -> bytes:
        key = self.types[segment.type].key
        if key is None:
            return b""
        offset, length, _ = key
        return bytes(segment.data[offset : offset + length])

    def concatenated_key(self, segment: DliSegment) -> bytes:
        return b"".join(self.key_of(node) for node in segment.path())

    def walk(
        self, start: Sequence[DliSegment] | None = None, visible: Any = None
    ) -> Iterator[DliSegment]:
        """Every segment in hierarchical order (a subtree whose root
        `visible` refuses is left out)."""
        stack = list(reversed(self.roots if start is None else start))
        while stack:
            node = stack.pop()
            if visible is not None and not visible(node.type):
                continue
            yield node
            stack.extend(reversed(node.children))

    def _siblings(self, parent: DliSegment | None) -> list[DliSegment]:
        return self.roots if parent is None else parent.children

    def insert(self, segment: DliSegment, parent: DliSegment | None) -> bool:
        """Put `segment` under `parent` in hierarchical order; False when a
        unique key is there already."""
        siblings = self._siblings(parent)
        rank = self.order.index(segment.type)
        key_spec = self.types[segment.type].key
        key = self.key_of(segment)
        at = len(siblings)
        for index, other in enumerate(siblings):
            other_rank = self.order.index(other.type)
            if other_rank < rank:
                continue
            if other_rank > rank:
                at = index
                break
            if key_spec is None:
                continue  # no key: after every occurrence of its type
            other_key = self.key_of(other)
            if other_key == key and key_spec[2]:
                return False
            if self._key_order(segment.type, other_key) > self._key_order(
                segment.type, key
            ):
                at = index
                break
        segment.parent = parent
        siblings.insert(at, segment)
        return True

    def _key_order(self, segment_type: str, key: bytes) -> tuple[bytes, bytes]:
        """Where *key* sorts: a character key in EBCDIC order then by its
        bytes (as a qualification compares: ``A`` and X'C1' tie in EBCDIC
        but are two keys), a binary or packed one (``TYPE=X``, ``H``,
        ``F``, ``P``) by its bytes."""
        seg = self.types[segment_type]
        if seg.key is None:
            return key, key
        offset, length, _ = seg.key
        kind = next(
            (k for o, n, k in seg.fields.values() if (o, n) == (offset, length)), "C"
        )
        return (ebcdic_order(key, text=True) if kind == "C" else key), key

    def remove(self, segment: DliSegment) -> None:
        self._siblings(segment.parent).remove(segment)

    def snapshot(self) -> list[DliSegment]:
        return copy.deepcopy(self.roots)

    def restore(self, roots: list[DliSegment]) -> None:
        # A copy: the saved snapshot stays as it was for a second backout.
        self.roots = copy.deepcopy(roots)

    def all_segments(self) -> list[DliSegment]:
        return list(self.walk())

    # -- loading ------------------------------------------------------------------

    def load_segments(self, lines: Sequence[bytes]) -> list[str]:
        """Load segments given in hierarchical order, one per line (name in
        columns 1-8, data after): what is wrong with the lines."""
        problems: list[str] = []
        last: dict[str, DliSegment] = {}
        for number, raw in enumerate(lines, 1):
            line = raw.rstrip(b"\r\n")
            if not line.strip():
                continue
            name = line[:8].decode("latin-1").strip().upper()
            kind = self.types.get(name)
            if kind is None:
                problems.append(f"line {number}: {name!r} is no segment of {self.name}")
                continue
            data = line[8:]
            if len(data) > kind.length:
                problems.append(
                    f"line {number}: {name} holds {len(data)} bytes, more than "
                    f"its {kind.length}"
                )
                continue
            parent = last.get(kind.parent) if kind.parent else None
            if kind.parent and parent is None:
                problems.append(f"line {number}: {name} comes before any {kind.parent}")
                continue
            segment = DliSegment(name, bytearray(data.ljust(kind.length, b" ")))
            if not self.insert(segment, parent):
                problems.append(f"line {number}: a second {name} with the same key")
                continue
            last[name] = segment
            for other in self.order:
                # A new parent ends the children of the one before it.
                if self._is_below(other, name):
                    last.pop(other, None)
        return problems

    def _is_below(self, name: str, ancestor: str) -> bool:
        parent = self.types[name].parent
        while parent is not None:
            if parent == ancestor:
                return True
            parent = self.types[parent].parent
        return False

    def dump(self) -> list[bytes]:
        """The segments as `load_segments` reads them."""
        return [
            node.type.encode("latin-1").ljust(8) + bytes(node.data).rstrip(b" ")
            for node in self.walk()
        ]

    def dump_bytes(self) -> bytes:
        """Deterministic preorder unload matching `load_segments`:
        ``<segname 8><data>\\n`` per segment, or ``b""`` when empty."""
        lines = self.dump()
        if not lines:
            return b""
        return b"\n".join(lines) + b"\n"


@dataclass(frozen=True)
class SegmentChange:
    """One differing segment position between two preorder segment dumps."""

    index: int
    segment_type: str
    expected: bytes | None
    actual: bytes | None


def _first_diff_offset(left: bytes, right: bytes) -> int:
    limit = min(len(left), len(right))
    for i in range(limit):
        if left[i] != right[i]:
            return i
    return limit


def _show_segment(raw: bytes, *, start: int = 0) -> str:
    text = raw.decode("latin-1")
    shown = "".join(ch if 32 <= ord(ch) < 127 else "." for ch in text)
    head = "..." if start > 0 else ""
    chunk = shown[start : start + 80]
    tail = "..." if start + 80 < len(shown) else ""
    return f'{head}"{chunk}"{tail}'


def _segment_lines(data: bytes) -> list[bytes]:
    out: list[bytes] = []
    for raw in data.split(b"\n"):
        line = raw.rstrip(b"\r").rstrip(b" ")
        if line.strip():
            out.append(line)
    return out


def _segment_name(raw: bytes | None) -> str:
    if raw is None:
        return ""
    return raw[:8].decode("latin-1").strip().upper()


@dataclass(frozen=True)
class SegmentDiff:
    """Structured diff between two preorder segment sequences."""

    changes: tuple[SegmentChange, ...]
    expected_count: int
    actual_count: int

    @property
    def same(self) -> bool:
        return not self.changes and self.expected_count == self.actual_count

    def format(self, dbd_name: str = "") -> str | None:
        """None when identical, else a concise human-readable diff."""
        if self.same:
            return None
        prefix = f"{dbd_name}: " if dbd_name else ""
        first = self.changes[0]
        if first.expected is not None and first.actual is not None:
            offset = _first_diff_offset(first.expected, first.actual)
            start = max(0, offset - 16) if offset >= 70 else 0
            where = f" at byte {offset + 1}" if start > 0 else ""
            summary = (
                f"{prefix}segment {first.index} differs{where}: "
                f"expected {_show_segment(first.expected, start=start)}, "
                f"got {_show_segment(first.actual, start=start)}"
            )
            if len(self.changes) > 1:
                summary += f" ({len(self.changes)} differences total)"
            return summary
        return (
            f"{prefix}expected {self.expected_count} segment(s), "
            f"got {self.actual_count}"
        )


def dump_segments_bytes(db: DliDatabase) -> bytes:
    """Deterministic preorder ``<segname 8><data>`` unload of *db*."""
    return db.dump_bytes()


def diff_segments(actual: Sequence[bytes], expected: Sequence[bytes]) -> SegmentDiff:
    """Compare two preorder segment sequences (``<segname 8><data>``)."""
    got = [line.rstrip(b"\r\n").rstrip(b" ") for line in actual if line.strip()]
    want = [line.rstrip(b"\r\n").rstrip(b" ") for line in expected if line.strip()]
    changes: list[SegmentChange] = []
    limit = max(len(got), len(want))
    for idx in range(limit):
        a = got[idx] if idx < len(got) else None
        b = want[idx] if idx < len(want) else None
        if a != b:
            seg_type = _segment_name(a) or _segment_name(b)
            changes.append(SegmentChange(idx + 1, seg_type, b, a))
    return SegmentDiff(tuple(changes), len(want), len(got))


def diff_segment_dumps(
    actual: bytes, expected: bytes, *, dbd_name: str = ""
) -> str | None:
    """Compare two preorder segment dump byte blobs (`dump_bytes` format)."""
    return diff_segments(_segment_lines(actual), _segment_lines(expected)).format(
        dbd_name
    )


def diff_databases(actual: DliDatabase, expected: DliDatabase) -> str | None:
    """Compare two `DliDatabase` instances in deterministic preorder."""
    name = actual.name or expected.name
    return diff_segments(actual.dump(), expected.dump()).format(name)


def _command_codes(text: str, ssa: Ssa) -> int:
    """Read ``*codes`` after the segment name; the index after them."""
    index = 8
    if text[index : index + 1] == "*":
        index += 1
        while index < len(text) and text[index] not in "( ":
            ssa.codes += text[index].upper()
            index += 1
        ssa.codes = ssa.codes.replace("-", "")
    return index


def parse_ssa(raw: bytes, database: DliDatabase) -> Ssa:
    """One SSA as the program holds it (raises SsaError)."""
    text = raw.decode("latin-1")
    name = text[:8].strip().upper()
    kind = database.types.get(name)
    if kind is None:
        raise SsaError(AC, f"SSA names {name!r}, no segment of {database.name}")
    ssa = Ssa(name)
    index = _command_codes(text, ssa)
    if index >= len(text) or text[index] == " ":
        return ssa
    if text[index] != "(":
        raise SsaError(AJ, f"SSA for {name}: {text[index]!r} after the segment name")
    index += 1
    while True:
        field_name = text[index : index + 8].strip().upper()
        spec = kind.fields.get(field_name)
        if spec is None:
            raise SsaError(AK, f"SSA field {field_name!r} is no field of {name}")
        operator = _OPERATORS.get(text[index + 8 : index + 10].upper())
        if operator is None:
            raise SsaError(
                AJ, f"SSA for {name}: operator {text[index + 8 : index + 10]!r}"
            )
        start = index + 10
        value = raw[start : start + spec[1]]
        if len(value) < spec[1]:
            raise SsaError(
                AJ, f"SSA for {name}: the value of {field_name} is cut short"
            )
        index = start + spec[1]
        mark = text[index : index + 1]
        qualification = Qualification(field_name, operator, bytes(value))
        ssa.qualifications.append(qualification)
        if mark == ")":
            return ssa
        if mark in _AND:
            qualification.connector = "AND"
        elif mark in _OR:
            qualification.connector = "OR"
        else:
            raise SsaError(AJ, f"SSA for {name}: no ')' after {field_name}")
        index += 1


@dataclass
class DliCall:
    """What one call answered."""

    status: str
    io_area: bytes | None = None
    problem: str | None = None
    emulation_gap: bool = False


class DliPcb:
    """One database PCB of a program: its view of a `DliDatabase`."""

    def __init__(
        self,
        database: DliDatabase,
        procopt: str = "A",
        sensitive: Sequence[str] = (),
        name: str = "",
        *,
        segment_options: Mapping[str, str] | None = None,
    ) -> None:
        self.database = database
        self.procopt = (procopt or "A").upper()
        #: SENSEG PROCOPT= by segment: replaces the PCB's for that segment.
        self.segment_options = {
            name.upper(): option.upper()
            for name, option in (segment_options or {}).items()
        }
        database.pcbs.add(self)
        self.sensitive = {s.upper() for s in sensitive} or set(database.types)
        self.name = name or database.name
        self.position: DliSegment | None = None
        #: After a DLET: the segment the next GN starts from (None: the end).
        self.after_delete: DliSegment | None = None
        #: After a DLET: the parent of the removed segment (for *F rewind).
        self.deleted_parent: DliSegment | None = None
        self.deleted = False
        self.parentage: DliSegment | None = None
        self.held: DliSegment | None = None
        self.status = OK
        self.level = 0
        self.segment_name = ""
        self.key_feedback = b""

    # -- the PCB mask ---------------------------------------------------------------

    def mask(self, length: int) -> bytes:
        """The PCB mask as the program declares it, `length` bytes."""
        sensitive = len(self.sensitive)
        out = (
            self.database.name.encode("latin-1").ljust(8)[:8]
            + f"{self.level:02d}".encode()
            + self.status.encode("latin-1")
            + self.procopt.encode("latin-1").ljust(4)[:4]
            + b"\x00\x00\x00\x00"
            + self.segment_name.encode("latin-1").ljust(8)[:8]
            + len(self.key_feedback).to_bytes(4, "big")
            + sensitive.to_bytes(4, "big")
        )
        rest = max(0, length - len(out))
        out += self.key_feedback[:rest].ljust(rest, b" ")
        return out[:length]

    def reset(self) -> None:
        """A sync point: positions and holds are gone."""
        self.position = None
        self.parentage = None
        self.held = None
        self.after_delete = None
        self.deleted_parent = None
        self.deleted = False

    # -- calls ------------------------------------------------------------------------

    def call(
        self, function: str, io_area: bytes, ssa_bytes: Sequence[bytes]
    ) -> DliCall:
        function = function.strip().upper()
        if function not in DB_CALLS:
            return self._done(
                DliCall(
                    AD,
                    problem=f"DL/I {function} on a database PCB",
                    emulation_gap=True,
                )
            )
        held, self.held = self.held, None
        try:
            ssas = [parse_ssa(raw, self.database) for raw in ssa_bytes]
            self._check_order(ssas)
        except SsaError as exc:
            return self._done(DliCall(exc.status, problem=f"{function}: {exc}"))
        refused = self._refused_codes(function, ssas)
        if refused is not None:
            return self._done(refused)
        if function in GET_CALLS:
            return self._done(self._get(function, ssas))
        if function == "ISRT":
            return self._done(self._isrt(io_area, ssas))
        return self._done(self._change(function, io_area, held))

    def options(self, segment: str) -> str:
        """The processing options that hold for `segment`."""
        return self.segment_options.get(segment, self.procopt)

    def _refused_codes(self, function: str, ssas: Sequence[Ssa]) -> DliCall | None:
        """An AJ for a command code this emulation does not apply to
        `function` (checked before any call can change the database)."""
        codes = set("".join(s.codes for s in ssas))
        allowed = _GET_CODES if function in GET_CALLS else frozenset()
        unknown = "".join(sorted(codes - allowed))
        if not unknown:
            return None
        what = "a path call (D)" if unknown == "D" else f"command code {unknown}"
        return DliCall(
            AJ, problem=f"{function}: {what} is not emulated", emulation_gap=True
        )

    def _done(self, result: DliCall) -> DliCall:
        self.status = result.status
        return result

    def _check_order(self, ssas: Sequence[Ssa]) -> None:
        levels = [self.database.types[s.segment].level for s in ssas]
        for ssa in ssas:
            if ssa.segment not in self.sensitive:
                raise SsaError(
                    AC, f"segment {ssa.segment} is not sensitive in this PCB"
                )
        for upper, lower in zip(ssas, ssas[1:], strict=False):
            if not self.database._is_below(lower.segment, upper.segment):
                raise SsaError(AC, f"SSA {lower.segment} is not below {upper.segment}")
        if levels != sorted(levels):
            raise SsaError(AC, "SSAs out of hierarchical order")

    def _visible(self, name: str) -> bool:
        return name in self.sensitive

    def _matches(self, node: DliSegment, ssas: Sequence[Ssa]) -> bool:
        if not ssas:
            return True
        if node.type != ssas[-1].segment:
            return False
        path = {segment.type: segment for segment in node.path()}
        return all(self._qualifies(path[s.segment], s) for s in ssas if s.qualified)

    def _qualifies(self, node: DliSegment, ssa: Ssa) -> bool:
        kind = self.database.types[node.type]
        group_holds = True
        for item in ssa.qualifications:
            offset, length, field_type = kind.fields[item.field]
            order = _compare(
                bytes(node.data[offset : offset + length]), item.value, field_type
            )
            group_holds = group_holds and _holds(item.operator, order)
            if item.connector == "OR":
                if group_holds:
                    return True
                group_holds = True
        return bool(ssa.qualifications) and group_holds

    def _candidates(
        self, function: str, ssas: Sequence[Ssa] = ()
    ) -> Iterator[DliSegment] | None:
        """The segments a get call looks through, in order (None: GP)."""
        database = self.database
        base = function.replace("GH", "G")
        if base == "GU":
            return database.walk(visible=self._visible)
        if base == "GNP" and self.parentage is None:
            return None
        f_ssa = next((s for s in ssas if "F" in s.codes), None)
        if f_ssa is not None:
            return self._rewind_candidates(base, f_ssa)
        if base == "GNP":
            assert self.parentage is not None
            below = database.walk(self.parentage.children, visible=self._visible)
            if not self.deleted and (
                self.position is self.parentage or not self._gnp_started()
            ):
                return below
            return self._after(below)
        return self._after(database.walk(visible=self._visible))

    def _rewind_candidates(self, base: str, f_ssa: Ssa) -> Iterator[DliSegment]:
        """Candidate segments when an SSA carries command code *F (First):
        back up to the first occurrence of the segment type under its current
        parent (staying within parentage for GNP)."""
        parent_type = self.database.types[f_ssa.segment].parent
        anchor = self.deleted_parent if self.deleted else self.position
        if base == "GNP":
            assert self.parentage is not None
            below = self.database.walk(self.parentage.children, visible=self._visible)
            if parent_type is None:
                return below
            scope = self._ancestor_of_type(anchor, parent_type)
            if (
                scope is not None
                and scope is not self.parentage
                and self._inside(scope, self.parentage)
            ):
                return self._from_node(below, scope)
            return below
        full = self.database.walk(visible=self._visible)
        if parent_type is None:
            return full
        scope = self._ancestor_of_type(anchor, parent_type)
        if scope is None and self.deleted and self.parentage is not None:
            scope = self._ancestor_of_type(self.parentage, parent_type)
        if scope is not None:
            return self._from_node(full, scope)
        if not self.deleted and self.position is None:
            return full
        return self._after(full)

    @staticmethod
    def _ancestor_of_type(node: DliSegment | None, seg_type: str) -> DliSegment | None:
        current = node
        while current is not None:
            if current.type == seg_type:
                return current
            current = current.parent
        return None

    @staticmethod
    def _from_node(
        segments: Iterator[DliSegment], target: DliSegment
    ) -> Iterator[DliSegment]:
        for node in segments:
            if node is target:
                yield node
                yield from segments
                return

    def _has_child_types(self, seg_type: str) -> bool:
        return any(t.parent == seg_type for t in self.database.types.values())

    def _should_set_parentage(self, base: str, found: DliSegment) -> bool:
        if base == "GNP":
            return False
        if (
            base == "GN"
            and self.parentage is not None
            and found.parent is self.parentage
            and not self._has_child_types(found.type)
        ):
            return False
        return True

    def _after(self, segments: Iterator[DliSegment]) -> Iterator[DliSegment]:
        """`segments` from the one after the current position."""
        if self.deleted:
            start = self.after_delete
            for node in segments:
                if start is not None and node is start:
                    yield node
                    yield from segments
                    return
            return
        if self.position is None:
            yield from segments
            return
        passed = False
        for node in segments:
            if passed:
                yield node
            elif node is self.position:
                passed = True

    def _get(self, function: str, ssas: Sequence[Ssa]) -> DliCall:
        base = function.replace("GH", "G")
        target = ssas[-1].segment if ssas else None
        if target is not None and not self._may_read(target):
            return DliCall(
                AM,
                problem=f"{function} of {target} through PROCOPT={self.options(target)}",
            )
        if target is None and not any(self._may_read(s) for s in self.sensitive):
            return DliCall(
                AM,
                problem=f"{function} through PROCOPT={self.procopt}: nothing readable",
            )
        candidates = self._candidates(function, ssas)
        if candidates is None:
            return DliCall(GP)
        if any("L" in s.codes for s in ssas):
            found = self._last_path(list(candidates), ssas)
        else:
            found = next(
                (
                    node
                    for node in candidates
                    if self._may_read(node.type) and self._matches(node, ssas)
                ),
                None,
            )
        if found is None:
            if base == "GN":
                return DliCall(GB)
            if base == "GU" and len(ssas) > 1:
                self._satisfied_levels(function, ssas)
            return DliCall(GE)
        status = OK
        if base != "GU" and not ssas:
            status = self._move_status(found)
        self._land(found, parentage=self._should_set_parentage(base, found))
        if function.startswith("GH"):
            self.held = found
        return DliCall(status, bytes(found.data))

    def _satisfied_levels(self, function: str, ssas: Sequence[Ssa]) -> None:
        """After a get call ends GE: the mask names the lowest level the
        SSAs did satisfy (its level, segment name and concatenated key),
        or level 00 and blanks when not even the first one was."""
        self.level, self.segment_name, self.key_feedback = 0, "", b""
        for depth in range(len(ssas) - 1, 0, -1):
            prefix = ssas[:depth]
            candidates = self._candidates(function, prefix)
            if candidates is None:
                return
            if any("L" in s.codes for s in prefix):
                found = self._last_path(list(candidates), prefix)
            else:
                found = next((n for n in candidates if self._matches(n, prefix)), None)
            if found is not None:
                self.level = self.database.types[found.type].level
                self.segment_name = found.type
                self.key_feedback = self.database.concatenated_key(found)
                return

    def _may_read(self, segment: str) -> bool:
        return any(option in self.options(segment) for option in _READ_OPTIONS)

    def _last_path(
        self, pool: Sequence[DliSegment], ssas: Sequence[Ssa]
    ) -> DliSegment | None:
        """The segment a get call with command code L finds. Level by level,
        an SSA with L takes the last occurrence that qualifies under the one
        chosen above it (under the first occurrence of a level no SSA names
        that holds any), and the levels below search only its dependents; an
        SSA without L moves on to the next occurrence when nothing below it
        qualifies."""
        allowed = {id(node) for node in pool}
        # An SSA above the last looks only at candidates and the occurrences
        # they are in (a GNP stays under its parentage).
        reach = set(allowed)
        for node in pool:
            parent = node.parent
            while parent is not None and id(parent) not in reach:
                reach.add(id(parent))
                parent = parent.parent
        return self._search(list(self.database.roots), ssas, allowed, reach)

    def _search(
        self,
        scope: list[DliSegment],
        ssas: Sequence[Ssa],
        allowed: set[int],
        reach: set[int],
    ) -> DliSegment | None:
        ssa, rest = ssas[0], ssas[1:]
        matches = [
            node
            for node in self.database.walk(scope, visible=self._visible)
            if node.type == ssa.segment
            and (not ssa.qualified or self._qualifies(node, ssa))
            and id(node) in (reach if rest else allowed)
        ]
        if "L" in ssa.codes and matches:
            # Over a level no SSA names, only under its first occurrence
            # that holds any.
            first = self._top(matches[0], scope)
            if first is not matches[0]:
                matches = [m for m in matches if self._top(m, scope) is first]
            matches = matches[-1:]
        for node in matches:
            found = (
                self._search(list(node.children), rest, allowed, reach)
                if rest
                else node
            )
            if found is not None:
                return found
        return None

    @staticmethod
    def _top(node: DliSegment, scope: list[DliSegment]) -> DliSegment:
        """The occurrence of `scope` that `node` is in."""
        current = node
        while current.parent is not None and not any(current is item for item in scope):
            current = current.parent
        return current

    def _gnp_started(self) -> bool:
        """Whether the position is at or below the parentage already."""
        node = self.position
        while node is not None:
            if node is self.parentage:
                return True
            node = node.parent
        return False

    def _move_status(self, found: DliSegment) -> str:
        previous = self.position
        if previous is None or self.deleted:
            return OK
        old = self.database.types[previous.type].level
        new = self.database.types[found.type].level
        if new < old:
            return GA
        if new == old and found.type != previous.type:
            return GK
        return OK

    def _land(self, node: DliSegment, *, parentage: bool) -> None:
        self.position = node
        self.deleted = False
        self.after_delete = None
        self.deleted_parent = None
        if parentage:
            self.parentage = node
        kind = self.database.types[node.type]
        self.level = kind.level
        self.segment_name = node.type
        self.key_feedback = self.database.concatenated_key(node)

    def _isrt(self, io_area: bytes, ssas: Sequence[Ssa]) -> DliCall:
        if not ssas:
            return DliCall(AJ, problem="ISRT with no SSA naming the segment")
        options = self.options(ssas[-1].segment)
        if not any(option in options for option in "IA"):
            return DliCall(
                AM, problem=f"ISRT of {ssas[-1].segment} through PROCOPT={options}"
            )
        if ssas[-1].qualified:
            return DliCall(AJ, problem="ISRT whose last SSA is qualified")
        kind = self.database.types[ssas[-1].segment]
        parent: DliSegment | None = None
        if kind.parent is not None:
            parent = self._parent_for(kind.parent, ssas[:-1])
            if parent is None:
                return DliCall(GE)
        segment = DliSegment(
            kind.name, bytearray(io_area[: kind.length].ljust(kind.length, b" "))
        )
        if not self.database.insert(segment, parent):
            return DliCall(II)
        self._land(segment, parentage=True)
        return DliCall(OK)

    def _parent_for(self, parent_type: str, ssas: Sequence[Ssa]) -> DliSegment | None:
        """The occurrence an ISRT goes under: the one the SSAs above find,
        else the one on the current position's path."""
        if ssas:
            if ssas[-1].segment != parent_type:
                return None
            for found in self.database.walk(visible=self._visible):
                if self._matches(found, ssas):
                    return found
            return None
        node = self.position
        while node is not None and node.type != parent_type:
            node = node.parent
        return node

    def _change(
        self, function: str, io_area: bytes, held: DliSegment | None
    ) -> DliCall:
        if held is None or held is not self.position:
            return DliCall(DJ)
        allowed = "RA" if function == "REPL" else "DA"
        options = self.options(held.type)
        if not any(option in options for option in allowed):
            return DliCall(
                AM, problem=f"{function} of {held.type} through PROCOPT={options}"
            )
        if function == "REPL":
            kind = self.database.types[held.type]
            new = bytes(io_area[: kind.length]).ljust(kind.length, b" ")
            if kind.key is not None:
                offset, length, _ = kind.key
                if new[offset : offset + length] != bytes(
                    held.data[offset : offset + length]
                ):
                    return DliCall(DA)
            held.data[:] = new
            return DliCall(OK)
        following = self._next_after(held)
        deleted_parent = held.parent
        self._move_others_past(held)
        self.database.remove(held)
        self.position = None
        self.deleted = True
        self.after_delete = following
        self.deleted_parent = deleted_parent
        if self._inside(self.parentage, held):
            self.parentage = None
        return DliCall(OK)

    def _move_others_past(self, removed: DliSegment) -> None:
        """Another PCB whose resume point (after its own DLET) is the
        segment this one removes, or below it, resumes after it instead.
        One positioned on (or holding) the segment or a dependent loses its
        position and hold, as after a DLET of its own: its next REPL or
        DLET gets DJ, its next GN goes on after the removed segment."""
        for other in list(self.database.pcbs):
            if other is self:
                continue
            if self._inside(other.held, removed):
                other.held = None
            if self._inside(other.position, removed):
                other.position = None
                other.deleted = True
                other.after_delete = other._next_after(removed)
                other.deleted_parent = removed.parent
            elif other.deleted:
                if self._inside(other.after_delete, removed):
                    other.after_delete = other._next_after(removed)
                if self._inside(other.deleted_parent, removed):
                    other.deleted_parent = removed.parent
            if self._inside(other.parentage, removed):
                other.parentage = None

    def _next_after(self, node: DliSegment) -> DliSegment | None:
        """The segment after `node` and its dependents, in hierarchical order."""
        passed = False
        for other in self.database.walk(visible=self._visible):
            if passed and not self._inside(other, node):
                return other
            if other is node:
                passed = True
        return None

    @staticmethod
    def _inside(node: DliSegment | None, ancestor: DliSegment) -> bool:
        current: DliSegment | None = node
        while current is not None:
            if current is ancestor:
                return True
            current = current.parent
        return False
