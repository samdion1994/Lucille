"""Make a key of several fields agree as a whole.

``build.link`` gives each linked column the values of the key column it is
moved into, one column at a time. That is enough for a key of one field. A
key of several fields (``TYPE-CD`` + ``CAT-CD``) needs the *combination* to
exist in the keyed file: two columns that each hold values of the file can
still pair a type with a category no record has, and the program's READ
then fails on nearly every record.

:func:`match_keys` runs after the columns are shared. For each keyed file
whose key has two or more linked parts:

- parts fed by **one** file (a transaction's type and category looked up in
  the category file): each record of the feeding file takes the parts of one
  record of the keyed file, together;
- parts fed by **several** files (a group from the account file, a type and
  a category from the balance file): the keyed file is rebuilt to hold every
  combination of what those files hold, each first cut to a few distinct
  values so the product stays near ``PRODUCT_ROWS`` times the rows asked
  for. A feeding column is never rewritten when that could give two
  records of its own file one key (one of them would be dropped): the
  whole key, or a field of the key unless the key's other fields, none of
  them drawn before, already tell every record apart. When such a column
  has too many values the keyed file is left as it was and a note says so.

A column already drawn for one keyed file is not drawn again for another:
a later file's combinations are chosen among those that agree with it, and
a record with none keeps its values.

``result.notes`` gets a line for every pair of files whose combinations
still do not all exist.
"""

from __future__ import annotations

import itertools
import math
import random
from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lucille.scan.testdata.build import Result, Table

_Node = tuple[str, int]

#: A rebuilt keyed file holds at most this many times the rows asked for.
PRODUCT_ROWS = 10


@dataclass
class _Feed:
    """The key parts of one keyed file that one other file feeds:
    ``columns[i]`` of *source* is moved into ``parts[i]`` of the key."""

    source: str
    columns: list[int]
    parts: list[int]


def key_parts(table: Table) -> set[int]:
    """The fields inside *table*'s key that are not the whole key."""
    if table.layout.key is None:
        return set()
    start, size = table.layout.key
    return {
        index
        for index, (offset, length) in enumerate(table.spans)
        if start <= offset and offset + length <= start + size and length < size
    }


def _feeds(
    tables: dict[str, Table], pairs: list[tuple[_Node, _Node]]
) -> dict[str, list[_Feed]]:
    """Keyed file -> its feeds, for the files with two or more linked key
    parts. A file feeding a part from two of its columns counts the first."""
    found: dict[str, dict[str, dict[int, int]]] = {}
    for (source, column), (target, part) in sorted(pairs):
        if part in key_parts(tables[target]) and source != target:
            found.setdefault(target, {}).setdefault(source, {}).setdefault(part, column)
    out = {}
    for target, by_source in found.items():
        if len({part for parts in by_source.values() for part in parts}) < 2:
            continue
        out[target] = [
            _Feed(source, list(parts.values()), list(parts))
            for source, parts in sorted(by_source.items())
        ]
    return out


def _cover(feeds: list[_Feed]) -> list[_Feed]:
    """Feeds that together give every linked part once: the widest first,
    each later one cut to the parts not yet given."""
    cover: list[_Feed] = []
    given: set[int] = set()
    for feed in sorted(feeds, key=lambda f: (-len(f.parts), f.source)):
        new = [i for i, part in enumerate(feed.parts) if part not in given]
        if new:
            cover.append(
                _Feed(
                    feed.source,
                    [feed.columns[i] for i in new],
                    [feed.parts[i] for i in new],
                )
            )
            given.update(feed.parts[i] for i in new)
    return cover


def _tuples(table: Table, columns: list[int]) -> list[tuple[str, ...]]:
    """The distinct combinations *table* holds in *columns*, in row order."""
    return list(
        dict.fromkeys(tuple(row[c] for c in columns) for row in table.data.rows)
    )


def keeps_keys_apart(
    name: str,
    table: Table,
    columns: list[int],
    drawn: Collection[tuple[str, int]] = (),
) -> bool:
    """Whether *columns* of *table* can be rewritten without giving two
    records one key (`finish` would then keep only one). Never the whole
    key. A field of the key only when the key's other fields, leaving out
    those already *drawn*, tell every record apart on their own."""
    if any(table.is_key(column) for column in columns):
        return False
    parts = key_parts(table)
    if not parts.intersection(columns):
        return True
    rest = sorted(
        part for part in parts if part not in columns and (name, part) not in drawn
    )
    rows = table.data.rows
    return len({tuple(row[c] for c in rest) for row in rows}) == len(rows)


def _can_cut(
    table: Table,
    feed: _Feed,
    limit: int,
    bound: Collection[tuple[str, int]] = (),
    drawn: Collection[tuple[str, int]] = (),
) -> bool:
    """True when *feed*'s columns already have at most *limit* distinct
    combinations, or may be redrawn: the file's keys stay apart
    (:func:`keeps_keys_apart`), and none is matched as part of a whole
    key elsewhere (*bound*), which redrawing them alone would break."""
    if len(_tuples(table, feed.columns)) <= limit:
        return True
    if any((feed.source, column) in bound for column in feed.columns):
        return False
    return keeps_keys_apart(feed.source, table, feed.columns, drawn)


def _cut(table: Table, feed: _Feed, limit: int, rng: random.Random) -> None:
    """Leave at most *limit* distinct combinations in *feed*'s columns of
    its file."""
    kept = _tuples(table, feed.columns)
    if len(kept) <= limit:
        return
    kept = kept[:limit]
    allowed = set(kept)
    for row in table.data.rows:
        if tuple(row[c] for c in feed.columns) not in allowed:
            for column, value in zip(feed.columns, rng.choice(kept), strict=True):
                row[column] = value


def _rebuild(
    tables: dict[str, Table],
    target: str,
    cover: list[_Feed],
    rows: int,
    rng: random.Random,
    bound: Collection[tuple[str, int]] = (),
    settled: set[tuple[str, int]] | None = None,
    kept: Collection[tuple[str, int]] = (),
) -> bool:
    """Give *target* a record for every combination of what the *cover*
    files hold in its key parts (module doc); False when it was left as it
    was. A feed with a column in *kept* (the key of an alternate index
    path, whose values `link` made distinct) keeps every value it has; the
    other feeds share what the budget leaves."""
    table = tables[target]
    base = [list(row) for row in table.data.rows]
    if not base:
        return False
    budget = PRODUCT_ROWS * max(rows, 1)
    whole = [f for f in cover if any((f.source, c) in kept for c in f.columns)]
    others = [f for f in cover if f not in whole]
    fixed = math.prod(len(_tuples(tables[f.source], f.columns)) for f in whole)
    share = budget / max(fixed, 1)
    limit = max(2, int(share ** (1 / len(others)))) if others else 0
    drawn = settled or set()
    if not all(
        _can_cut(tables[feed.source], feed, limit, bound, drawn) for feed in others
    ):
        return False
    # With many feeds the floor of two values each is itself too many.
    sizes = [
        min(limit, len(_tuples(tables[feed.source], feed.columns))) for feed in others
    ]
    if fixed == 0 or (others and 0 in sizes) or fixed * math.prod(sizes) > budget:
        return False
    for feed in others:
        if len(_tuples(tables[feed.source], feed.columns)) > limit:
            _cut(tables[feed.source], feed, limit, rng)
            if settled is not None:
                settled.update((feed.source, column) for column in feed.columns)
    choices = [_tuples(tables[feed.source], feed.columns) for feed in cover]
    made = []
    for number, combination in enumerate(itertools.product(*choices)):
        row = list(base[number % len(base)])
        for feed, values in zip(cover, combination, strict=True):
            for part, value in zip(feed.parts, values, strict=True):
                row[part] = value
        made.append(row)
    table.data.rows = made
    return True


def _copy(
    tables: dict[str, Table],
    target: str,
    feed: _Feed,
    rng: random.Random,
    settled: set[tuple[str, int]] | None = None,
    kept: Collection[tuple[str, int]] = (),
) -> None:
    """Each record of *feed*'s file takes its key parts from one record of
    *target*, together, unless that could give two of its records one
    key (:func:`keeps_keys_apart`). *settled*: the (file, column) already drawn for another keyed
    file; a record only takes a combination that agrees with those, and
    keeps its values when *target* holds none. The columns drawn here are
    added to it. *kept* (the keys of alternate index paths) are held like
    *settled* ones, so the distinct values `link` gave them stay."""
    source = tables[feed.source]
    held = _tuples(tables[target], feed.parts)
    if not held or not keeps_keys_apart(
        feed.source, source, feed.columns, settled or ()
    ):
        return
    fixed = [
        place
        for place, column in enumerate(feed.columns)
        if (settled and (feed.source, column) in settled)
        or (feed.source, column) in kept
    ]
    # one lookup per call, not a scan of *held* per record
    by_fixed: dict[tuple[str, ...], list[tuple[str, ...]]] = {}
    for values in held:
        by_fixed.setdefault(tuple(values[i] for i in fixed), []).append(values)
    for row in source.data.rows:
        if fixed:
            agreeing = by_fixed.get(tuple(row[feed.columns[i]] for i in fixed), [])
            if not agreeing:
                continue
            chosen = rng.choice(agreeing)
        else:
            chosen = rng.choice(held)
        for column, value in zip(feed.columns, chosen, strict=True):
            row[column] = value
    if settled is not None:
        settled.update((feed.source, column) for column in feed.columns)


def _order(feeds: dict[str, list[_Feed]]) -> list[str]:
    """The keyed files, one that feeds another before it."""
    left = sorted(feeds)
    done: list[str] = []
    while left:
        ready = [
            t
            for t in left
            if not any(f.source in left and f.source != t for f in feeds[t])
        ]
        take = ready[0] if ready else left[0]
        done.append(take)
        left.remove(take)
    return done


def _missing(tables: dict[str, Table], target: str, feed: _Feed) -> int:
    """How many records of *feed*'s file hold a combination *target* lacks."""
    held = set(_tuples(tables[target], feed.parts))
    rows = tables[feed.source].data.rows
    return sum(1 for row in rows if tuple(row[c] for c in feed.columns) not in held)


def match_keys(
    tables: dict[str, Table],
    pairs: list[tuple[_Node, _Node]],
    rows: int,
    seed: int,
    result: Result,
    kept: Collection[tuple[str, int]] = (),
) -> None:
    """Make the keys of several fields agree as a whole (module doc).
    *pairs* are the links ``build.link`` applied, as ``(dataset, field)``
    nodes; *rows* is the number of records asked for; *kept* the columns
    whose values are not cut (the keys of alternate index paths)."""
    rng = random.Random(seed)
    feeds = _feeds(tables, pairs)
    rebuilt: set[str] = set()
    #: Columns matched together with others, as a whole key: (file, column,
    #: the keyed file they are matched in).
    pairs_of = {
        (feed.source, column, target)
        for target in feeds
        for feed in feeds[target]
        if len(feed.parts) > 1
        for column in feed.columns
    }
    #: Columns a keyed file already drew, not to be drawn again for another.
    settled: set[tuple[str, int]] = set()
    for target in _order(feeds):
        cover = _cover(feeds[target])
        # what redrawing a column for this file would break in another
        bound = {(source, column) for source, column, to in pairs_of if to != target}
        if len(cover) == 1:
            _copy(tables, target, cover[0], rng, settled, kept)
        elif _rebuild(tables, target, cover, rows, rng, bound, settled, kept):
            rebuilt.add(target)
        else:
            if tables[target].data.rows:
                result.notes.append(
                    f"{target}: its key is fed by {', '.join(f.source for f in cover)} "
                    "with too many values to hold every combination; the key's "
                    "fields agree one by one only"
                )
            continue
        covering = {f.source for f in cover}
        for feed in feeds[target]:
            # A rebuilt file holds only what its cover files hold, so every
            # other file feeding it, one of a single key part too, takes
            # its values from it again; unless that column is matched as
            # part of a whole key elsewhere, which redrawing it alone would
            # break (the records left without a key are counted below).
            whole = len(feed.parts) > 1 or (
                target in rebuilt and (feed.source, feed.columns[0]) not in bound
            )
            if whole and feed.source not in covering:
                _copy(tables, target, feed, rng, settled, kept)
    for target in sorted(feeds):
        for feed in feeds[target]:
            missing = _missing(tables, target, feed)
            if (len(feed.parts) > 1 or target in rebuilt) and missing:
                result.notes.append(
                    f"{missing} of {len(tables[feed.source].data.rows)} records of "
                    f"{feed.source} hold a key no record of {target} has"
                )
