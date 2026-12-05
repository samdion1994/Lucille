"""The COMMAREA a CICS program copies into its own storage.

An online program rarely tests DFHCOMMAREA itself. It copies it into a
WORKING-STORAGE record first (``MOVE DFHCOMMAREA(1:EIBCALEN) TO
CARDDEMO-COMMAREA``) and branches on that record's fields. A scenario's
witness for such a field is a value the *caller* must have passed: it
reaches the program only when the test sets the field, copies the record
into DFHCOMMAREA where the program reads it from, and passes a length that
covers it. This module finds those copies; `ProgramFixtureGenerator` uses
them to hand the witnesses to the scenario's entry parameters.

Only a copy whose place is exact is reported: a start of ``1`` or
``LENGTH OF <record> + 1``, an extent that takes in the whole record, into
a whole record with a known length that fits the declared DFHCOMMAREA, and
no other record copied from the same bytes. Anything else is left out.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..layout.offsets import compute_record_layout
from ..layout.program import ProgramLayoutIndex
from ..models.program import CobolProgram

COMMAREA = "DFHCOMMAREA"
EIBCALEN = "DFHEIBLK.EIBCALEN"

_SOURCE_RE = re.compile(
    r"^DFHCOMMAREA\s*(?:\(\s*(?P<start>[^:]+?)\s*:\s*(?P<length>.*?)\s*\))?$",
    re.IGNORECASE | re.DOTALL,
)
_LENGTH_OF_RE = re.compile(r"^LENGTH\s+OF\s+(?P<name>[A-Z0-9-]+)$", re.IGNORECASE)
_AFTER_RECORD_RE = re.compile(
    r"^LENGTH\s+OF\s+(?P<name>[A-Z0-9-]+)\s*\+\s*1$", re.IGNORECASE
)


@dataclass(frozen=True)
class CommareaCopy:
    """One record the program fills from DFHCOMMAREA."""

    #: The record copied into.
    record: str
    #: The first byte of DFHCOMMAREA it is copied from, 1-based.
    start: int
    #: The record's length in bytes.
    length: int

    @property
    def end(self) -> int:
        """The COMMAREA length (EIBCALEN) that covers the whole record."""
        return self.start + self.length - 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "from": self.record,
            "to": COMMAREA,
            "start": self.start,
            "length": self.length,
        }


def _record_length(index: ProgramLayoutIndex, name: str) -> int | None:
    """The exact byte length of the 01 record *name*, or None."""
    record = index.record_named(name)
    if record is None:
        return None
    layout = compute_record_layout(record)
    if not layout or layout[0].length_ambiguous or layout[0].byte_length <= 0:
        return None
    return layout[0].byte_length


def _start_of(text: str | None, index: ProgramLayoutIndex) -> int | None:
    """The 1-based byte a reference modifier's start names, or None."""
    if text is None:
        return 1
    if text.strip() == "1":
        return 1
    match = _AFTER_RECORD_RE.match(text.strip())
    if match is None:
        return None
    before = _record_length(index, match.group("name"))
    return None if before is None else before + 1


def _covers(text: str | None, record: str, length: int, start: int) -> bool:
    """Whether a reference modifier's length *text* takes in the whole
    record: none written (the rest of the COMMAREA), ``LENGTH OF`` the
    record itself, a number at least as large, or ``EIBCALEN`` from byte 1
    (the whole COMMAREA, which the scenario makes long enough). A shorter
    or unknown extent leaves the record's tail as spaces."""
    text = (text or "").strip().upper()
    if not text:
        return True
    if text.isdigit():
        return int(text) >= length
    if text == "EIBCALEN":
        return start == 1
    match = _LENGTH_OF_RE.match(text)
    return match is not None and match.group("name").upper() == record


def _exact_copy(
    match: re.Match[str], record: str, index: ProgramLayoutIndex, capacity: int
) -> CommareaCopy | None:
    """The copy into *record* a MOVE's source describes, when its place is
    exact and it fits the declared DFHCOMMAREA."""
    start = _start_of(match.group("start"), index)
    length = _record_length(index, record)
    if start is None or length is None or start + length - 1 > capacity:
        return None
    if not _covers(match.group("length"), record, length, start):
        return None
    return CommareaCopy(record=record, start=start, length=length)


def _apart(copies: list[CommareaCopy]) -> list[CommareaCopy]:
    """*copies* without those whose bytes of DFHCOMMAREA overlap another's:
    setting one record would overwrite the other's values."""
    return [
        copy
        for copy in copies
        if not any(
            other is not copy and other.start <= copy.end and copy.start <= other.end
            for other in copies
        )
    ]


def commarea_copies(ast: CobolProgram, index: ProgramLayoutIndex) -> list[CommareaCopy]:
    """The records `ast` copies DFHCOMMAREA into, in source order. A record
    that any MOVE fills from a place that is not exact, or from two
    different places, is left out (which bytes it holds depends on the
    path taken), and so are records copied from overlapping bytes."""
    capacity = _record_length(index, COMMAREA)
    if capacity is None:
        return []
    linkage = index.linkage_records()
    found: dict[str, CommareaCopy | None] = {}
    for move in ast.find_all_by_type("MoveStatement"):
        source = str(getattr(move, "source", "") or "").strip()
        match = _SOURCE_RE.match(source)
        if match is None:
            continue
        targets = [str(t).strip().upper() for t in getattr(move, "targets", ()) or ()]
        plain = len(targets) == 1 and not getattr(move, "is_corresponding", False)
        for name in targets:
            record = index.record_named(name)
            if record is None or any(record is r for r in linkage):
                continue
            copy = _exact_copy(match, name, index, capacity) if plain else None
            found[name] = (
                copy if copy is not None and found.get(name, copy) == copy else None
            )
    return _apart([copy for copy in found.values() if copy is not None])


def clamp_length(value: str) -> str:
    """`value` as a COMMAREA length CICS can pass: never negative. A solver
    answers ``EIBCALEN <= 0`` with a negative number, and a negative length
    breaks ``OCCURS ... DEPENDING ON EIBCALEN`` in the program under test."""
    try:
        return "0" if int(value) < 0 else value
    except ValueError:
        return value
