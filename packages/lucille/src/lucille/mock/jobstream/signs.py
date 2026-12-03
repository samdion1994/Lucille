"""How a signed DISPLAY field keeps its sign in a run's data files.

`native` is GnuCOBOL's own ASCII form: a positive value ends in a plain
digit, a negative one in `p` to `y`. `mainframe` is what a z/OS file holds
once it is transcoded to ASCII: `{` and A to I for a positive last digit,
`}` and J to R for a negative one (`+12.34` in a `S9(3)V99` is `0123D`).

With `mainframe` the step's program is compiled to read and write that
form (`lu mock run --signs mainframe`, GnuCOBOL's `-fsign=EBCDIC`), so data
taken off a mainframe needs no conversion and the files the run writes
carry the characters the mainframe's would. Records Lucille generates from
a layout are written in GnuCOBOL's form and rewritten here.
"""

from __future__ import annotations

from typing import Any

NATIVE = "native"
MAINFRAME = "mainframe"
SIGN_MODES = (NATIVE, MAINFRAME)

_POSITIVE = b"{ABCDEFGHI"
_NEGATIVE = b"}JKLMNOPQR"
#: GnuCOBOL's sign byte -> the mainframe's.
_TO_MAINFRAME = {
    **{ord("0") + d: _POSITIVE[d] for d in range(10)},
    **{ord("p") + d: _NEGATIVE[d] for d in range(10)},
}


def sign_offsets(specs: list[Any]) -> tuple[list[int], int]:
    """(the offset of each overpunched sign byte, the record length) of a
    byte-complete layout (`RealFilePlan.specs`). A sign with a byte of its
    own (SIGN SEPARATE) is `+` or `-` in both forms and is left out, as is
    every binary, packed and edited field."""
    offsets = []
    at = 0
    for spec in specs:
        width = int(getattr(spec, "storage_size", 0) or 0)
        clause = str(getattr(spec, "sign_clause", "") or "").upper()
        zoned = (
            str(getattr(spec, "usage", "") or "DISPLAY").upper() == "DISPLAY"
            and str(getattr(spec, "category", "")) == "numeric"
        )
        if zoned and getattr(spec, "is_signed", False) and "SEPARATE" not in clause:
            offsets.append(at if "LEADING" in clause else at + width - 1)
        at += width
    return offsets, at


def _rewrite(record: bytearray, start: int, offsets: list[int], end: int) -> None:
    for offset in offsets:
        index = start + offset
        if index < end:
            record[index] = _TO_MAINFRAME.get(record[index], record[index])


def to_mainframe(data: bytes, specs: list[Any], line_sequential: bool) -> bytes:
    """`data` (records `encode_rows` wrote in GnuCOBOL's form) with every
    overpunched sign byte in the mainframe's form."""
    offsets, length = sign_offsets(specs)
    if not offsets or not length:
        return data
    out = bytearray(data)
    if not line_sequential:
        for start in range(0, len(out), length):
            _rewrite(out, start, offsets, min(start + length, len(out)))
        return bytes(out)
    start = 0
    while start < len(out):
        end = out.find(b"\n", start)
        end = len(out) if end < 0 else end
        _rewrite(out, start, offsets, end)
        start = end + 1
    return bytes(out)


_MAINFRAME_OVERPUNCH = frozenset(_POSITIVE + _NEGATIVE)
_NATIVE_NEG = frozenset(range(ord("p"), ord("z")))


def _iter_record_slices(data: bytes, length: int, line_sequential: bool) -> list[bytes]:
    if not line_sequential:
        return [data[i : i + length] for i in range(0, len(data), length)]
    return [line.rstrip(b"\r") for line in data.split(b"\n") if line]


def detect_mainframe_signs(
    data: bytes, specs: list[Any], line_sequential: bool = False
) -> bool:
    """Return True when overpunched signed DISPLAY bytes in *data* use the
    mainframe convention (``{A-I`` / ``}J-R``) and never GnuCOBOL's native
    negative form (``p-y``)."""
    offsets, length = sign_offsets(specs)
    if not offsets or not length or not data:
        return False
    saw_mainframe = False
    for rec in _iter_record_slices(data, length, line_sequential)[:200]:
        for offset in offsets:
            if offset >= len(rec):
                continue
            byte = rec[offset]
            if byte in _NATIVE_NEG:
                return False
            if byte in _MAINFRAME_OVERPUNCH:
                saw_mainframe = True
    return saw_mainframe
