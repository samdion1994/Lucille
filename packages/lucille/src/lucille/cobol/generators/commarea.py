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
``LENGTH OF <record> + 1``, into a whole record with a known length that
fits the declared DFHCOMMAREA. Anything else is left out.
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
    r"^DFHCOMMAREA\s*(?:\(\s*(?P<start>[^:]+?)\s*:.*\))?$", re.IGNORECASE | re.DOTALL
)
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


def commarea_copies(ast: CobolProgram, index: ProgramLayoutIndex) -> list[CommareaCopy]:
    """The records `ast` copies DFHCOMMAREA into, in source order. A record
    copied from two different places is left out: which bytes it holds
    depends on the path taken."""
    capacity = _record_length(index, COMMAREA)
    if capacity is None:
        return []
    found: dict[str, CommareaCopy | None] = {}
    for move in ast.find_all_by_type("MoveStatement"):
        source = str(getattr(move, "source", "") or "").strip()
        targets = list(getattr(move, "targets", ()) or ())
        match = _SOURCE_RE.match(source)
        if (
            match is None
            or len(targets) != 1
            or getattr(move, "is_corresponding", False)
        ):
            continue
        name = str(targets[0]).strip().upper()
        record = index.record_named(name)
        if record is None or any(record is r for r in index.linkage_records()):
            continue
        start = _start_of(match.group("start"), index)
        length = _record_length(index, name)
        if start is None or length is None or start + length - 1 > capacity:
            continue
        copy = CommareaCopy(record=name, start=start, length=length)
        found[name] = copy if found.get(name, copy) == copy else None
    return [copy for copy in found.values() if copy is not None]


def clamp_length(value: str) -> str:
    """`value` as a COMMAREA length CICS can pass: never negative. A solver
    answers ``EIBCALEN <= 0`` with a negative number, and a negative length
    breaks ``OCCURS ... DEPENDING ON EIBCALEN`` in the program under test."""
    try:
        return "0" if int(value) < 0 else value
    except ValueError:
        return value
