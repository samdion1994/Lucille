"""Keep every box of the map small enough to lay out.

The viewer lays out a box's cards with ELK when the box opens. The time
grows much faster than the cards: about 1.5 s for 30 cards, 20 s for 380,
five minutes for 310 cards with 1,800 links. A mainframe export often keeps
thousands of members in one folder, so :func:`cap_boxes` splits every box
holding more than :data:`MAX_CARDS` cards (files or smaller boxes) into
smaller boxes of names in order, nested as deep as it takes.

A box's cuts fall where the names' prefixes change when one is near
(``CB...`` apart from ``CO...``), so a box reads as one family of members;
it is named after the prefix its members share, or the first and last
name it holds.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath

#: The most cards a box of the map shows.
MAX_CARDS = 40
#: The cards a new box is cut to hold, before its cuts move to a nearby
#: prefix change (by at most an eighth either way, so it stays under
#: :data:`MAX_CARDS`).
_TARGET = 32


@dataclass
class Box:
    """A box of the map: its id, parent, label, viewer kind, summary and
    every file under it (``graph._RawNode`` while it is built)."""

    id: str
    parent: str | None
    label: str
    kind: str
    summary: str
    paths: list[str] = field(default_factory=list)


def _name(path: str) -> str:
    return PurePosixPath(path).stem.upper()


def _cuts(keys: list[str], pieces: int) -> list[int]:
    """Where *keys* (sorted) split into *pieces* runs of near-equal size,
    each cut moved to a nearby prefix change: the start of each run after
    the first."""
    size = len(keys) / pieces
    reach = max(1, int(size / 8))
    cuts: list[int] = []
    for n in range(1, pieces):
        ideal = round(n * size)
        lo = max((cuts[-1] if cuts else 0) + 1, ideal - reach)
        hi = min(len(keys) - 1, ideal + reach)
        best, best_score = ideal, -1
        for i in range(lo, hi + 1):
            # the shorter the shared prefix across the cut, the better
            shared = len(_common(keys[i - 1], keys[i]))
            score = (16 - shared) * 4 - abs(i - ideal)
            if score > best_score:
                best, best_score = i, score
        if best > (cuts[-1] if cuts else 0):
            cuts.append(best)
    return cuts


def _common(a: str, b: str) -> str:
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    return a[:n]


def _label(run: list[str], before: str, after: str) -> str:
    """``CB*`` when every name in *run* starts with a prefix the names next
    to it (*before*, *after*) do not, else ``FIRST – LAST``."""
    prefix = run[0]
    for key in run[1:]:
        prefix = _common(prefix, key)
    if (
        len(prefix) >= 2
        and not before.startswith(prefix)
        and not after.startswith(prefix)
    ):
        return f"{prefix}*"
    if len(run) == 1:
        return run[0]
    return f"{run[0]} – {run[-1]}"


def _slug(text: str) -> str:
    out = "".join(c if c.isalnum() or c in "_.-" else "_" for c in text)
    return out.strip("_") or "_"


def _split(
    box: Box,
    cards: list[tuple[str, str]],
    taken: set[str],
) -> list[tuple[Box, list[tuple[str, str]]]]:
    """New boxes under *box* for its *cards* (sorted ``(name, card)``):
    at most :data:`MAX_CARDS`, each with the cards it holds."""
    pieces = min(MAX_CARDS, math.ceil(len(cards) / _TARGET))
    keys = [name for name, _ in cards]
    bounds = [0, *_cuts(keys, pieces), len(cards)]
    out = []
    for start, end in zip(bounds, bounds[1:], strict=False):
        run = keys[start:end]
        before = keys[start - 1] if start else ""
        after = keys[end] if end < len(keys) else ""
        label = _label(run, before, after)
        base = f"{box.id}.{_slug(label.replace(' – ', '-'))}"
        found, n = base, 1
        while found in taken:
            n += 1
            found = f"{base}-{n}"
        taken.add(found)
        out.append(
            (
                Box(found, box.id, label, "feature", "", []),
                cards[start:end],
            )
        )
    return out


def cap_boxes(boxes: list[Box], owner: dict[str, str]) -> list[Box]:
    """*boxes* (parents before children) with every box over
    :data:`MAX_CARDS` cards split into nested boxes; *owner* (file path ->
    box id) is updated for the files that moved down."""
    by_id = {b.id: b for b in boxes}
    kids: dict[str, list[str]] = defaultdict(list)
    for b in boxes:
        if b.parent is not None:
            kids[b.parent].append(b.id)
    direct: dict[str, list[str]] = defaultdict(list)
    for path, box_id in owner.items():
        direct[box_id].append(path)
    taken = set(by_id)
    new_ids: set[str] = set()
    out: list[Box] = []
    todo = list(boxes)
    while todo:
        box = todo.pop(0)
        out.append(box)
        cards = sorted(
            [(by_id[k].label, "n:" + k) for k in kids[box.id]]
            + [(_name(p), "f:" + p) for p in direct[box.id]],
            key=lambda c: (c[0].upper(), c[1]),
        )
        if len(cards) <= MAX_CARDS:
            continue
        made = []
        for new, held in _split(box, cards, taken):
            new_ids.add(new.id)
            for _, card in held:
                if card.startswith("n:"):
                    by_id[card[2:]].parent = new.id
                    kids[new.id].append(card[2:])
                else:
                    owner[card[2:]] = new.id
                    direct[new.id].append(card[2:])
            by_id[new.id] = new
            made.append(new)
        kids[box.id] = [b.id for b in made]
        direct[box.id] = []
        todo[:0] = made  # their own cards are checked next
    for box in out:  # the files under each new box, and its summary
        if box.id in new_ids:
            box.paths = _paths_under(box.id, kids, direct)
            groups = len(kids[box.id])
            box.summary = (
                f"{len(box.paths)} members in {groups} groups, {box.label}."
                if groups
                else f"{len(box.paths)} members named {box.label}."
            )
    return out


def _paths_under(
    box_id: str, kids: dict[str, list[str]], direct: dict[str, list[str]]
) -> list[str]:
    paths: list[str] = []
    stack = [box_id]
    while stack:
        current = stack.pop()
        paths.extend(direct[current])
        stack.extend(kids[current])
    return sorted(paths)
