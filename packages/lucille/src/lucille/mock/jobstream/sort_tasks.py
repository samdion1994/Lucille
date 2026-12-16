"""DFSORT's OUTFIL and JOINKEYS, and IEBGENER's control statements.

`jobstream.utilities` emulates a sort's main task (INCLUDE, INREC, SORT,
SUM, OUTREC) on one input and one output. This module adds:

* `outfil_plan` / `sort_outputs`: `OUTFIL FNAMES=dd[,INCLUDE=|OMIT=(...)]
  [,BUILD=|OUTREC=(...)]` and `OUTFIL ...,SAVE` (the records no other
  OUTFIL kept) send the sorted records to several DDs;
* `join_plan` / `JoinPlan.join`: `JOINKEYS FILE=F1|F2,FIELDS=(p,l,A,...)`
  (or `F1=dd` / `F2=dd`), `REFORMAT FIELDS=(F1:p,l,F2:p,l,?)`, `JOIN
  UNPAIRED[,F1][,F2][,ONLY]` pair the records of two inputs, which the
  main task then reads;
* `iebgener_plan`: IEBGENER's `GENERATE` and `RECORD FIELD=(length,
  input-position|'literal',,output-position)`.

Anything else raises `UtilityGap`, as in `utilities`.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from lucille.mock.jobstream.utilities import (
    SortPlan,
    UtilityGap,
    _apply_outrec,
    _condition,
    _operand_field,
    _split_top_level,
    build_plan,
    parse_build_items,
    split_records,
)
from lucille.mock.jobstream.utilities import check_sort as check_main_task

_Test = Callable[[bytes], bool]
_SUBOPERAND_RE = re.compile(r"^(?P<name>[A-Z]+)=\((?P<body>.*)\)$", re.DOTALL)

# -- OUTFIL -------------------------------------------------------------


@dataclass
class Outfil:
    """One OUTFIL statement: the DDs it writes, the records it keeps."""

    fnames: list[str]
    keep: _Test | None = None
    save: bool = False
    build: Callable[[bytes], bytes] | None = None
    width: int | None = None


def _fnames(value: str) -> list[str]:
    value = value.strip()
    if value.startswith("(") and value.endswith(")"):
        value = value[1:-1]
    return [name.strip().upper() for name in value.split(",") if name.strip()]


def _outfil_condition(name: str, body: str) -> _Test:
    items = [item.strip() for item in _split_top_level(body, ",")]
    if any(item.startswith("(") for item in items):
        raise UtilityGap(f"OUTFIL {name}=: a nested condition is not emulated")
    test = _condition(items)
    return (lambda record: not test(record)) if name == "OMIT" else test


def _outfil(operand: str) -> Outfil:
    from lucille.mock.jobstream.utilities import pieces_width

    spec = Outfil(fnames=["SORTOUT"])
    for part in _split_top_level(operand, ","):
        word = part.strip()
        upper = word.upper()
        if upper == "SAVE":
            spec.save = True
            continue
        if upper.startswith(("FNAMES=", "FILES=")):
            names = _fnames(word.split("=", 1)[1])
            spec.fnames = (
                names if upper.startswith("FNAMES=") else [f"SORTOF{n}" for n in names]
            )
            continue
        match = _SUBOPERAND_RE.match(word)
        name = match.group("name").upper() if match else ""
        if name in ("INCLUDE", "OMIT") and match is not None:
            if spec.keep is not None:
                raise UtilityGap("OUTFIL with both INCLUDE= and OMIT=")
            spec.keep = _outfil_condition(name, match.group("body"))
        elif name in ("BUILD", "OUTREC") and match is not None:
            pieces = parse_build_items(match.group("body"))
            spec.build = build_plan(pieces)
            spec.width = pieces_width(pieces)
        else:
            raise UtilityGap(f"OUTFIL {word} is not emulated")
    if spec.save and spec.keep is not None:
        raise UtilityGap("OUTFIL with both SAVE and INCLUDE= or OMIT=")
    return spec


def outfil_plan(statements: list[tuple[str, str]]) -> list[Outfil]:
    """The OUTFIL statements, in order (empty without one)."""
    return [
        _outfil(_operand_field(rest)) for verb, rest in statements if verb == "OUTFIL"
    ]


def outfil_names(statements: list[tuple[str, str]]) -> list[str]:
    """Every DD the OUTFIL statements write, in order, each once."""
    names: dict[str, None] = {}
    for spec in outfil_plan(statements):
        names.update(dict.fromkeys(spec.fnames))
    return list(names)


def sort_outputs(
    data: bytes,
    statements: list[tuple[str, str]],
    record_length: int | None,
    out_lengths: dict[str, int | None],
) -> dict[str, bytes]:
    """DD name -> the records an OUTFIL statement writes there (OUTREC
    applied first, then the OUTFIL's own INCLUDE/OMIT and BUILD, each
    fitted to that DD's LRECL in `out_lengths` when known)."""
    plan = SortPlan(statements)
    specs = outfil_plan(statements)
    records, framed = plan.records(data, record_length)
    if plan.outrec is not None:
        outrec = plan.outrec
        records = [
            outrec(record[:-1]) + b"\n" if framed else outrec(record)
            for record in records
        ]
    chosen = _distribute(records, specs, framed)
    out: dict[str, bytes] = {}
    for spec in specs:
        for name in spec.fnames:
            out[name] = _written(chosen.get(name, []), framed, out_lengths.get(name))
    return out


_Picked = list[tuple[bytes, Callable[[bytes], bytes] | None]]


def _distribute(
    records: list[bytes], specs: list[Outfil], framed: bool
) -> dict[str, _Picked]:
    """DD name -> the records (with the OUTFIL's BUILD) sent there: each
    non-SAVE OUTFIL takes what its INCLUDE/OMIT keeps (all without one),
    then each SAVE one takes what no OUTFIL with a condition kept."""
    kept_by_some = [False] * len(records)
    chosen: dict[str, _Picked] = {}

    def send(spec: Outfil, record: bytes) -> None:
        for name in spec.fnames:
            chosen.setdefault(name, []).append((record, spec.build))

    for spec in (s for s in specs if not s.save):
        for index, record in enumerate(records):
            if spec.keep is None:
                send(spec, record)
            elif spec.keep(record[:-1] if framed else record):
                kept_by_some[index] = True
                send(spec, record)
    for spec in (s for s in specs if s.save):
        for index, record in enumerate(records):
            if not kept_by_some[index]:
                send(spec, record)
    return chosen


def _written(
    picked: _Picked,
    framed: bool,
    out_length: int | None,
) -> bytes:
    parts: list[bytes] = []
    for record, build in picked:
        if build is not None:
            parts.append(_apply_outrec([record], build, framed, out_length))
        elif framed or not out_length:
            parts.append(record)
        else:
            parts.append(record[:out_length].ljust(out_length, b" "))
    return b"".join(parts)


# -- JOINKEYS -------------------------------------------------------------

_JOIN_FIELD_RE = re.compile(r"(\d+),(\d+),(A|D)", re.IGNORECASE)
_REFORMAT_RE = re.compile(r"^(F1|F2):(\d+),(\d+)$", re.IGNORECASE)


@dataclass
class JoinPlan:
    """What a JOINKEYS application pairs and builds."""

    keys: dict[str, list[tuple[int, int]]] = field(default_factory=dict)
    ddnames: dict[str, str] = field(
        default_factory=lambda: {"F1": "SORTJNF1", "F2": "SORTJNF2"}
    )
    reformat: list[tuple[str, int, int]] = field(default_factory=list)
    indicator_at: list[int] = field(default_factory=list)
    unpaired: set[str] = field(default_factory=set)
    only: bool = False

    @property
    def width(self) -> int:
        return sum(length for _, _, length in self.reformat) + len(self.indicator_at)

    def join(self, f1: list[bytes], f2: list[bytes]) -> list[bytes]:
        """The joined records, in key order (F1's order within a key)."""
        left = _keyed(f1, self.keys["F1"])
        right = _keyed(f2, self.keys["F2"])
        out: list[bytes] = []
        for key in sorted(set(left) | set(right)):
            ones, twos = left.get(key, []), right.get(key, [])
            if ones and twos:
                if not self.only:
                    out.extend(self._build(a, b) for a in ones for b in twos)
            elif ones and "F1" in self.unpaired:
                out.extend(self._build(a, None) for a in ones)
            elif twos and "F2" in self.unpaired:
                out.extend(self._build(None, b) for b in twos)
        return out

    def _build(self, one: bytes | None, two: bytes | None) -> bytes:
        if one is not None and two is not None:
            indicator = b"B"
        else:
            indicator = b"1" if one is not None else b"2"
        pieces: list[bytes] = []
        for index, (side, start, length) in enumerate(self.reformat):
            for _ in range(self.indicator_at.count(index)):
                pieces.append(indicator)
            record = one if side == "F1" else two
            if record is None:
                pieces.append(b" " * length)
            else:
                pieces.append(record[start - 1 : start - 1 + length].ljust(length))
        for _ in range(self.indicator_at.count(len(self.reformat))):
            pieces.append(indicator)
        return b"".join(pieces)


def _keyed(
    records: list[bytes], fields: list[tuple[int, int]]
) -> dict[bytes, list[bytes]]:
    from lucille.mock.jobstream.utilities import _EBCDIC_ORDER

    grouped: dict[bytes, list[bytes]] = {}
    for record in records:
        key = b"".join(
            record[p - 1 : p - 1 + n].ljust(n).translate(_EBCDIC_ORDER)
            for p, n in fields
        )
        grouped.setdefault(key, []).append(record)
    return grouped


def _joinkeys(plan: JoinPlan, operand: str) -> None:
    side: str | None = None
    fields: list[tuple[int, int]] | None = None
    ddname: str | None = None
    for part in _split_top_level(operand, ","):
        word = part.strip().upper()
        if word in ("FILE=F1", "FILE=F2"):
            side = word[-2:]
        elif word.startswith(("F1=", "F2=")):
            side, ddname = word[:2], word[3:]
        elif word.startswith("FIELDS=(") and word.endswith(")"):
            spec = word[len("FIELDS=(") : -1]
            found = _JOIN_FIELD_RE.findall(spec)
            if ",".join(",".join(f) for f in found) != spec.replace(" ", ""):
                raise UtilityGap(f"JOINKEYS FIELDS=({spec}) is not emulated")
            if any(order.upper() == "D" for _, _, order in found):
                raise UtilityGap("JOINKEYS with a descending key is not emulated")
            parsed_fields = [(int(p), int(n)) for p, n, _ in found]
            if any(p <= 0 or n <= 0 for p, n in parsed_fields):
                raise UtilityGap(f"JOINKEYS FIELDS=({spec}) has a non-positive offset")
            fields = parsed_fields
        elif word not in ("SORTED", "NOSEQCK"):
            raise UtilityGap(f"JOINKEYS {part.strip()} is not emulated")
    if side is None or fields is None:
        raise UtilityGap(f"JOINKEYS {operand} names no file or no FIELDS=")
    plan.keys[side] = fields
    if ddname:
        plan.ddnames[side] = ddname


def _reformat(plan: JoinPlan, operand: str) -> None:
    match = re.match(r"^FIELDS=\((?P<items>.*)\)$", operand.strip(), re.IGNORECASE)
    if match is None:
        raise UtilityGap(f"REFORMAT {operand} is not emulated")
    items = [item.strip() for item in _split_top_level(match.group("items"), ",")]
    side = ""
    i = 0
    while i < len(items):
        if items[i] == "?":
            plan.indicator_at.append(len(plan.reformat))
            i += 1
            continue
        head = items[i]
        if ":" in head:
            side, head = head.split(":", 1)
            side = side.upper()
        if side not in ("F1", "F2") or i + 1 >= len(items):
            raise UtilityGap(f"REFORMAT item {items[i]!r} is not emulated")
        if not (head.isdigit() and items[i + 1].isdigit()):
            raise UtilityGap(f"REFORMAT item {items[i]!r} is not emulated")
        start, length = int(head), int(items[i + 1])
        if start <= 0 or length <= 0:
            raise UtilityGap(f"REFORMAT item {items[i]!r} has a non-positive offset")
        plan.reformat.append((side, start, length))
        i += 2


def _join(plan: JoinPlan, operand: str) -> None:
    words = [w.strip().upper() for w in _split_top_level(operand, ",")]
    if not words or words[0] != "UNPAIRED":
        raise UtilityGap(f"JOIN {operand} is not emulated")
    named = {w for w in words[1:] if w in ("F1", "F2")}
    plan.unpaired = named or {"F1", "F2"}
    plan.only = "ONLY" in words
    if set(words[1:]) - {"F1", "F2", "ONLY"}:
        raise UtilityGap(f"JOIN {operand} is not emulated")


def join_plan(statements: list[tuple[str, str]]) -> JoinPlan | None:
    """The JOINKEYS application of the control statements, None without
    JOINKEYS."""
    if not any(verb == "JOINKEYS" for verb, _ in statements):
        return None
    plan = JoinPlan()
    readers = {"JOINKEYS": _joinkeys, "REFORMAT": _reformat, "JOIN": _join}
    for verb, rest in statements:
        reader = readers.get(verb)
        if reader is not None:
            reader(plan, _operand_field(rest))
    if set(plan.keys) != {"F1", "F2"}:
        raise UtilityGap("JOINKEYS needs one statement for F1 and one for F2")
    if [n for _, n in plan.keys["F1"]] != [n for _, n in plan.keys["F2"]]:
        raise UtilityGap("JOINKEYS keys of F1 and F2 differ in length")
    if not plan.reformat:
        raise UtilityGap("JOINKEYS without REFORMAT FIELDS= is not emulated")
    return plan


def _unframed_records(data: bytes, lrecl: int | None) -> list[bytes]:
    from lucille.mock.jobstream.utilities import line_framed

    records = split_records(data, lrecl)
    if line_framed(data, lrecl):
        return [r[:-1] if r.endswith(b"\n") else r for r in records]
    return records


def join_records(
    plan: JoinPlan,
    f1: bytes,
    f2: bytes,
    lrecls: tuple[int | None, int | None],
) -> bytes:
    """The joined records, fixed length, for the main task to read."""
    return b"".join(
        plan.join(_unframed_records(f1, lrecls[0]), _unframed_records(f2, lrecls[1]))
    )


def main_task(statements: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The statements left for the main task once JOINKEYS read theirs."""
    return [
        (verb, rest)
        for verb, rest in statements
        if verb not in ("JOINKEYS", "REFORMAT", "JOIN")
    ]


def check_sort(statements: list[tuple[str, str]]) -> None:
    """Raise `UtilityGap` for SORT control statements the emulation would
    not do, OUTFIL and JOINKEYS included, without any data."""
    check_main_task(statements)
    outfil_plan(statements)
    join_plan(statements)


# -- IEBGENER ---------------------------------------------------------------

_IEBGENER_IGNORED = frozenset({"GENERATE"})
_IEBGENER_GAPS = frozenset({"EXITS", "LABELS", "MEMBER"})
_IEBGENER_VERBS = _IEBGENER_IGNORED | _IEBGENER_GAPS | {"RECORD"}


@dataclass
class _GenField:
    length: int
    source: int | bytes
    output: int


def _subparameters(body: str) -> list[str]:
    """`body` split at commas outside quotes, empty positions kept
    (`4,1,,1` is four)."""
    parts, current, quoted = [], "", False
    for char in body:
        if char == "'":
            quoted = not quoted
        if char == "," and not quoted:
            parts.append(current.strip())
            current = ""
        else:
            current += char
    parts.append(current.strip())
    return parts


def _gen_field(body: str) -> _GenField:
    parts = _subparameters(body)
    parts += [""] * (4 - len(parts))
    length, source, conversion, output = parts[:4]
    if (
        len(parts) > 4
        or conversion
        or not length.isdigit()
        or (output and not output.isdigit())
    ):
        raise UtilityGap(f"IEBGENER FIELD=({body}) is not emulated")
    literal = re.fullmatch(r"'((?:[^']|'')*)'", source)
    origin: int | bytes
    if literal is not None:
        origin = literal.group(1).replace("''", "'").encode("latin-1")
    elif source.isdigit() or not source:
        origin = int(source or "1")
    else:
        raise UtilityGap(f"IEBGENER FIELD=({body}) is not emulated")
    length_i = int(length)
    output_i = int(output or "1")
    if length_i <= 0 or output_i <= 0 or (isinstance(origin, int) and origin <= 0):
        raise UtilityGap(f"IEBGENER FIELD=({body}) has a non-positive offset")
    return _GenField(length_i, origin, output_i)


def _record_fields(operand: str) -> list[_GenField]:
    fields: list[_GenField] = []
    for part in _split_top_level(operand, ","):
        if not part.strip():
            continue
        match = _SUBOPERAND_RE.match(part.strip().upper().replace(" ", ""))
        if match is None or match.group("name") != "FIELD":
            raise UtilityGap(f"IEBGENER RECORD {part.strip()} is not emulated")
        body = part.strip()[part.strip().index("(") + 1 : -1]
        fields.append(_gen_field(body))
    if not fields:
        raise UtilityGap("IEBGENER RECORD has no FIELD= operands")
    return fields


def iebgener_plan(lines: list[str]) -> list[_GenField] | None:
    """The fields of IEBGENER's `RECORD FIELD=` statements, None when the
    control statements only copy (`GENERATE` alone, or none).

    Raises:
        UtilityGap: A conversion (PZ, ZP, HE), an IDENT, a label, exit or
            member statement, or more than one RECORD group.
    """
    from lucille.mock.jobstream.utilities import control_statements

    fields: list[_GenField] | None = None
    for verb, rest in control_statements(lines, _IEBGENER_VERBS):
        operand = _operand_field(rest)
        if verb in _IEBGENER_IGNORED:
            continue
        if verb in _IEBGENER_GAPS or verb != "RECORD":
            raise UtilityGap(f"IEBGENER {verb} statement is not emulated")
        if fields is not None:
            raise UtilityGap("IEBGENER with more than one RECORD statement")
        fields = _record_fields(operand)
    return fields


def generate_records(
    fields: list[_GenField], data: bytes, in_lrecl: int | None, out_lrecl: int | None
) -> bytes:
    """Each SYSUT1 record rebuilt by `fields` into a SYSUT2 record (blank
    where no field lands), `out_lrecl` long when known."""
    width = out_lrecl or max(f.output - 1 + f.length for f in fields)
    out: list[bytes] = []
    for record in _unframed_records(data, in_lrecl):
        built = bytearray(b" " * width)
        for spec in fields:
            if isinstance(spec.source, bytes):
                piece = spec.source[: spec.length].ljust(spec.length)
            else:
                start = spec.source - 1
                piece = record[start : start + spec.length].ljust(spec.length)
            built[spec.output - 1 : spec.output - 1 + spec.length] = piece
        out.append(bytes(built[:width]))
    return b"".join(out)
