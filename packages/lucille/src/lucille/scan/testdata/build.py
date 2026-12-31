"""Generate the files of a :class:`~.plan.Plan`.

Each dataset's rows come from ``lu cobol``'s generator (the values honour
each field's PICTURE, USAGE and level 88 values), as record images: EBCDIC
code page 037 (``CODE_PAGE``; the only one the generator writes), fixed length, packed and binary fields as z/OS holds them. Then:

1. fields a program uses as the key of another file take their values from
   that file (:func:`link`): the linked columns form groups; in a group, a
   column that is the whole key of its file gives the values, a second such
   column holds the same set, and every other column draws from it. Only
   columns of the same PICTURE and USAGE are linked, so a shared value is
   the same bytes in both files;
2. a key of several fields is made to agree as a whole (``match.py``): a
   record that feeds the key takes the fields of one keyed record together,
   and a keyed file whose key is fed by several files holds every
   combination of theirs;
3. an indexed file's records are put in key order with one record per key
   (:func:`finish`), as ``REPRO`` into a KSDS needs.

Before all that, a field the plan says holds digits only (``Plan.digits``:
moved to a numeric item of its length) gets digits (:func:`use_digits`).
"""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.cobol import api as cobol_api
from lucille.scan.discover import decode
from lucille.scan.testdata.match import keeps_keys_apart, key_parts, match_keys
from lucille.scan.testdata.plan import AlternatePath, Column, Layout, Link, Plan

_Node = tuple[str, int]


class MockDataError(Exception):
    """The layout could not be read or generated from."""


def program_records(
    path: Path, dirs: list[str], warnings: list[str] | None = None
) -> list[Any]:
    """The record roots of the program at *path*, ``COPY`` expanded from
    *dirs*; each FILE SECTION record carries its FD as ``fd_file_name``."""
    try:
        text = decode(path.read_bytes())
        return list(
            cobol_api.parse_copybook_records(
                text, filename=path.name, copybook_paths=dirs, warnings=warnings
            )
        )
    except (OSError, cobol_api.CopybookLayoutError) as exc:
        raise MockDataError(f"{path.name}: {exc}") from exc


#: The code page of every file: the one ``lucille.cobol``'s record encoder
#: and decoder use for EBCDIC (``EBCDIC_CODEC``, ``cp037``), with no other
#: to choose.
CODE_PAGE = "IBM-037"
#: The characters at the same byte in every Latin EBCDIC code page (IBM's
#: invariant set). Any other character (``! | [ ] ^ @ # $`` and the rest)
#: is a different byte under code page 500, 1047 or a national page.
INVARIANT = frozenset(
    " ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    "+<=>%&*\"'(),_-./:;?"
)


@dataclass
class Table:
    """One dataset's generated rows."""

    layout: Layout
    data: Any
    #: Per field, its ``(offset, length)`` in the record.
    spans: list[tuple[int, int]]
    raw: bytes = b""
    #: Field index -> the level 88 digits it keeps to (empty: any digits),
    #: for each field :func:`use_digits` gave digits.
    digit_fields: dict[int, list[str]] = field(default_factory=dict)
    #: Field index -> its line in ``Result.digits``.
    digit_lines: dict[int, str] = field(default_factory=dict)

    @property
    def length(self) -> int:
        return sum(self.spans[-1]) if self.spans else 0

    def field_at(self, column: Column) -> int | None:
        try:
            return self.spans.index((column.offset, column.length))
        except ValueError:
            return None

    def fields_in(self, column: Column) -> list[int] | None:
        """The fields that make up *column* exactly, in order: one for an
        elementary field, several for a group key; ``None`` when no run of
        fields fills it."""
        exact = self.field_at(column)
        if exact is not None:
            return [exact]
        end = column.offset + column.length
        inside = [
            i
            for i, (offset, length) in enumerate(self.spans)
            if offset >= column.offset and offset + length <= end and length
        ]
        covered = sum(self.spans[i][1] for i in inside)
        if not inside or self.spans[inside[0]][0] != column.offset:
            return None
        return inside if covered == column.length else None

    def kind(self, index: int) -> tuple[Any, ...]:
        spec = self.data.fields[index]
        return (spec.picture, spec.usage, spec.category, spec.size)

    def is_key(self, index: int) -> bool:
        return self.layout.key == self.spans[index]

    def values(self, index: int) -> list[str]:
        return [row[index] for row in self.data.rows]

    def variant_characters(self) -> str:
        """The characters of the rows whose byte depends on the code page
        (those outside ``INVARIANT``), sorted."""
        used = {ch for row in self.data.rows for cell in row for ch in cell}
        return "".join(sorted(used - INVARIANT))


@dataclass
class Result:
    tables: list[Table] = field(default_factory=list)
    #: The links applied, and what could not be done.
    links: list[Link] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    #: One line per field given digits only, with why.
    digits: list[str] = field(default_factory=list)


def _spans(specs: list[Any]) -> list[tuple[int, int]]:
    out, offset = [], 0
    for spec in specs:
        length = cobol_api.record_length([spec])
        out.append((offset, length))
        offset += length
    return out


def _record_item(records: list[Any], name: str) -> Any:
    """The 01 *name* of *records*, or the group a dotted *name* paths to
    within one (a group at the start of a record, read INTO)."""
    first, *rest = name.split(".")
    item = next((r for r in records if str(r.name).upper() == first), None)
    for part in rest:
        if item is None:
            return None
        item = next(
            (
                c
                for c in getattr(item, "children", [])
                if str(getattr(c, "name", "")).upper() == part
            ),
            None,
        )
    return item


def generate(layout: Layout, root: Path, rows: int, seed: int) -> Table:
    """*rows* records of *layout*'s record; raises :class:`MockDataError`
    when the record cannot be read or is not fixed length."""
    dirs = [str(root / d) for d in layout.dirs]
    records = program_records(root / layout.path, dirs)
    record = _record_item(records, layout.record)
    if record is None:
        raise MockDataError(f"{layout.program} has no record {layout.record}")
    layout.lrecl = max(layout.lrecl, _record_contains(record))
    options = cobol_api.DataGeneratorOptions(rows=rows, seed=seed).for_record_image()
    try:
        data = cobol_api.CopybookDataGenerator(options).generate_from_record(record)
    except cobol_api.CopybookLayoutError as exc:
        raise MockDataError(str(exc)) from exc
    if data.is_variable_length:
        raise MockDataError(
            f"{layout.record} is variable length (OCCURS DEPENDING ON or RECORD "
            "VARYING); only fixed-length records are written"
        )
    table = Table(layout, data, _spans(data.fields))
    if not data.fields or table.length <= 0:
        raise MockDataError(
            f"{layout.record} has no fields (0-byte record; a COPY member may be missing)"
        )
    return table


def _record_contains(record: Any) -> int:
    """The FD's fixed ``RECORD CONTAINS n CHARACTERS`` (0 for none, or a
    range): the file's records are *n* bytes even when every 01 under the
    FD is shorter (the rest of each record is spaces)."""
    block = (record.get_metadata("fd_clauses") or {}).get("record") or {}
    declared = block.get("max")
    if declared is None or block.get("min") is not None or block.get("varying"):
        return 0
    return int(declared)


def _encode(
    table: Table, charset: cobol_api.Charset = cobol_api.Charset.EBCDIC
) -> list[bytes]:
    options = cobol_api.EncodingOptions(charset=charset)
    raw = table.data.to_records(options)
    size = table.length
    images = [raw[i : i + size] for i in range(0, len(raw), size)] if size else []
    lrecl = table.layout.lrecl
    if lrecl > size:
        # read INTO a shorter area: the rest of the file's record is spaces
        pad = (b"\x40" if charset is cobol_api.Charset.EBCDIC else b" ") * (
            lrecl - size
        )
        images = [image + pad for image in images]
        images = _padding_keys(images, table, charset)
    return images


def _key_misfit(layout: Layout, table: Table) -> str | None:
    """Why no generated record of *table* can hold *layout*'s key, if none
    can. A key past the end of a record read INTO a shorter area lies in
    the padding, which :func:`_encode` fills with a key per record."""
    if layout.key is None:
        return None
    start, end = layout.key[0], sum(layout.key)
    if end <= table.length:
        return None
    if start >= table.length and end <= layout.lrecl:
        if not layout.key_text:
            # the padding key is written as digits: COMP / COMP-3 bytes
            # would be invalid
            return (
                f"the key at bytes {start + 1}..{end} lies past {layout.record} "
                f"and is binary or packed: no key is written there"
            )
        return None
    if start < table.length:
        return (
            f"{layout.record} ends at byte {table.length}, inside the key at "
            f"bytes {start + 1}..{end}: no generated record holds a whole key"
        )
    return (
        f"{layout.record} generates {table.length} bytes and the file's record "
        f"is {layout.lrecl}, too short for the key at bytes {start + 1}..{end}"
    )


def _padding_keys(
    images: list[bytes], table: Table, charset: cobol_api.Charset
) -> list[bytes]:
    """*images* with a key of its own in each record's padding, when the
    key lies past the generated record (a shorter area read INTO)."""
    key = table.layout.key
    if key is None or key[0] < table.length:
        return images
    start, length = key
    codec = "cp037" if charset is cobol_api.Charset.EBCDIC else "latin-1"
    out = []
    for number, image in enumerate(images, 1):
        value = str(number).zfill(length)[-length:].encode(codec)
        out.append(image[:start] + value + image[start + length :])
    return out


def finish(table: Table, charset: cobol_api.Charset = cobol_api.Charset.EBCDIC) -> None:
    """Encode *table*; an indexed file's records in key order, one per key."""
    images = _encode(table, charset=charset)
    order = list(range(len(images)))
    if table.layout.key is not None:
        start, size = table.layout.key
        seen: set[bytes] = set()
        kept = []
        for i in sorted(order, key=lambda i: images[i][start : start + size]):
            key = images[i][start : start + size]
            if key not in seen:
                seen.add(key)
                kept.append(i)
        order = kept
    table.data.rows = [table.data.rows[i] for i in order]
    table.raw = b"".join(images[i] for i in order)


def _groups(pairs: list[tuple[_Node, _Node]]) -> list[list[_Node]]:
    """The connected groups of *pairs*' nodes, each sorted."""
    parent: dict[_Node, _Node] = {}

    def find(node: _Node) -> _Node:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for one, other in pairs:
        parent[find(one)] = find(other)
    groups: dict[_Node, list[_Node]] = {}
    for node in sorted(parent):
        groups.setdefault(find(node), []).append(node)
    return sorted(groups.values())


def _resolve(
    tables: dict[str, Table], links: list[Link], result: Result
) -> list[tuple[_Node, _Node]]:
    """Each link as a pair of ``(dataset, field index)``; one whose columns
    are not single fields of a kind a MOVE carries the value between is
    noted and left out."""
    pairs = []
    for link in links:
        ends = []
        for column in (link.source, link.target):
            table = tables.get(column.dataset)
            index = table.field_at(column) if table else None
            if table is not None and index is not None:
                ends.append((table, index))
        why = _unlinked(ends, link)
        if why:
            result.notes.append(f"not linked ({why}): {link.why}")
        else:
            pairs.append(tuple((t.layout.dataset, i) for t, i in ends))
            result.links.append(link)
    return pairs  # type: ignore[return-value]


def _unlinked(ends: list[tuple[Table, int]], link: Link) -> str:
    """Why *link* is not applied, or ``""``."""
    if len(ends) < 2:
        return "not one field in both records"
    if link.changed:
        return f"{link.changed} changes the value on the way"
    if ends[0][0].kind(ends[0][1]) == ends[1][0].kind(ends[1][1]):
        return ""
    if _same_digits(ends[0], ends[1]) or _same_class(ends[0], ends[1]):
        return ""
    return "PICTURE or USAGE differ"


def _value_class(table: Table, index: int) -> str:
    """``"integer"`` for a numeric field with no decimals, ``"text"`` for an
    alphanumeric or alphabetic one, ``""`` for any other: a MOVE between
    two fields of one class keeps the value (a text one padded with
    spaces), whatever their sizes and usages."""
    spec = _spec(table, index)
    category = str(getattr(spec, "category", ""))
    if category == "numeric" and not spec.decimal_digits:
        return "integer"
    if category in ("alphanumeric", "alphabetic"):
        return "text"
    return ""


def _capacity(table: Table, index: int) -> int:
    """How many digits (integer) or characters (text) field *index* holds."""
    spec = _spec(table, index)
    if _value_class(table, index) == "integer":
        return int(spec.integer_digits)
    return int(spec.size)


def _spec(table: Table, index: int) -> Any:
    """Field *index*'s spec, or None where the table has none."""
    fields = getattr(table.data, "fields", None) or []
    return fields[index] if index < len(fields) else None


def _same_class(one: tuple[Table, int], other: tuple[Table, int]) -> bool:
    kind = _value_class(*one)
    return bool(kind) and kind == _value_class(*other)


def _same_digits(one: tuple[Table, int], other: tuple[Table, int]) -> bool:
    """A zoned ``9(n)`` and an ``X(n)`` given digits only (`use_digits`)
    hold the same bytes for the same value: they may share values."""
    kinds = []
    for table, index in (one, other):
        picture, usage, category, size = table.kind(index)
        display = str(usage or "DISPLAY").upper() == "DISPLAY"
        numeric = str(category).upper().startswith("NUMERIC")
        signed = "S" in str(picture).upper() or "V" in str(picture).upper()
        if not display or signed or "EDITED" in str(category).upper():
            return False  # an edited key (ZZ9) holds "  1" where X(3) holds 001
        kinds.append((numeric, size, numeric or index in table.digit_fields))
    return (
        kinds[0][1] == kinds[1][1]
        and kinds[0][0] != kinds[1][0]
        and all(digits for _, _, digits in kinds)
    )


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


def _share(
    tables: dict[str, Table],
    group: list[_Node],
    targets: set[_Node],
    rng: random.Random,
    drawn: set[_Node],
    notes: list[str],
    alternate: frozenset[_Node] = frozenset(),
) -> bool:
    """Give every column of *group* values of one of them (module doc). A
    field of a file's own key keeps its values when drawing it could give
    two records one key (`match.keeps_keys_apart`; *drawn*: the columns
    already given values), and a note says so. A column that is the key of
    an alternate index path (*alternate*) takes each value once while the
    values last: a CICS READ through a path with two records for one key
    answers DUPKEY, which a program reading one record treats as an
    error. False when no value fits every field: the link is not applied."""
    owners = [n for n in group if tables[n[0]].is_key(n[1])]
    giver = _with_conditions(tables, group) or _narrowest(
        tables, group, (owners or [n for n in group if n in targets] or group)[0]
    )
    given = _unique(tables[giver[0]].values(giver[1]))
    pool = _fitting(tables, group, given)
    if not pool:
        notes.append(
            f"{giver[0]}: {_field_name(tables[giver[0]], giver[1])} keeps its own "
            "values: none of them fits every field it is moved to"
        )
        return False
    for dataset, index in group:
        table = tables[dataset]
        if (dataset, index) == giver:
            if len(pool) < len(given):
                _keep_to_pool(table, index, pool, rng, notes, dataset)
            continue
        if (dataset, index) in owners:
            del table.data.rows[len(pool) :]
            values = rng.sample(pool, len(table.data.rows))
        elif not keeps_keys_apart(dataset, table, [index], drawn):
            dropped = _draw_key_part(
                table, index, pool, rng, once=(dataset, index) in alternate
            )
            name = _field_name(table, index)
            if dropped is None:
                notes.append(
                    f"{dataset}: {name} is a field of the file's key and keeps "
                    f"its own values (taking those of {giver[0]} would give "
                    "every record one key)"
                )
                continue
            if dropped:
                notes.append(
                    f"{dataset}: {dropped} record(s) left out: {name} takes the "
                    f"values of {giver[0]}, and no free key was left for them"
                )
            drawn.add((dataset, index))
            continue
        elif (dataset, index) in alternate:
            values = _distinct_first(pool, len(table.data.rows), rng)
        else:
            values = [rng.choice(pool) for _ in table.data.rows]
        drawn.add((dataset, index))
        for row, value in zip(table.data.rows, values, strict=True):
            row[index] = value
    return True


def _keep_to_pool(
    table: Table,
    index: int,
    pool: list[str],
    rng: random.Random,
    notes: list[str],
    dataset: str,
) -> None:
    """The giver's values that are not in *pool* take one that is: a value
    that does not survive the MOVE (a sign an unsigned key drops, too many
    digits) would find no record. A field of the giver's own key cannot
    take another record's value: those records are left out, with a note."""
    if table.is_key(index):
        kept = [row for row in table.data.rows if row[index] in pool]
        dropped = len(table.data.rows) - len(kept)
        if dropped:
            table.data.rows[:] = kept
            notes.append(
                f"{dataset}: {dropped} record(s) left out: their "
                f"{_field_name(table, index)} does not fit every field it is "
                "moved to"
            )
        return
    for row in table.data.rows:
        if row[index] not in pool:
            row[index] = rng.choice(pool)


def _link_node(tables: dict[str, Table], one: Link) -> _Node | None:
    """*one*'s target as a ``(dataset, field index)``, None when no table
    holds it."""
    table = tables.get(one.target.dataset)
    index = table.field_at(one.target) if table is not None else None
    return None if index is None else (one.target.dataset, index)


def _with_conditions(tables: dict[str, Table], group: list[_Node]) -> _Node | None:
    """The field of *group* whose level 88 values its values keep to
    (``88 TXN-VALID VALUES 'DB' 'CR' 'RF'``), if any: the program tests
    them, so every column of the group takes them (the type file is keyed
    on DB, CR and RF)."""
    for dataset, index in group:
        if getattr(_spec(tables[dataset], index), "condition_values", None):
            return dataset, index
    return None


def _narrowest(tables: dict[str, Table], group: list[_Node], first: _Node) -> _Node:
    """The field of *group* that holds the fewest digits or characters
    (``9(5)`` moved into a ``9(9)`` key): its values fit every other one.
    *first* when all are alike."""
    sized = [
        (_capacity(tables[n[0]], n[1]), n)
        for n in group
        if _value_class(tables[n[0]], n[1])
    ]
    if len(sized) < len(group) or len({size for size, _ in sized}) < 2:
        return first
    least = min(size for size, _ in sized)
    if _capacity(tables[first[0]], first[1]) == least:
        return first
    return next(n for size, n in sized if size == least)


def _fitting(
    tables: dict[str, Table], group: list[_Node], pool: list[str]
) -> list[str]:
    """*pool* without the values a field of *group* cannot hold as they
    are: a negative one when a field is unsigned (a MOVE there drops the
    sign), one with more digits or characters than a field holds (a MOVE
    there cuts it; a level 88 value of a wider field)."""
    unsigned = any(
        _value_class(tables[n[0]], n[1]) == "integer"
        and not _spec(tables[n[0]], n[1]).is_signed
        for n in group
    )
    integer = [
        _capacity(tables[n[0]], n[1])
        for n in group
        if _value_class(tables[n[0]], n[1]) == "integer"
    ]
    text = [
        _capacity(tables[n[0]], n[1])
        for n in group
        if _value_class(tables[n[0]], n[1]) == "text"
    ]
    # 99PP holds only multiples of 100: a value it cannot hold exactly
    # comes out of the MOVE changed (1234 as 1200)
    scaled = max(
        (
            int(getattr(_spec(tables[n[0]], n[1]), "scaling_positions", 0) or 0)
            for n in group
            if _value_class(tables[n[0]], n[1]) == "integer"
        ),
        default=0,
    )

    def fits(value: str) -> bool:
        plain = str(value).strip()
        if unsigned and plain.startswith("-"):
            return False
        digits = plain.lstrip("+-").lstrip("0")
        if integer and digits.isdigit() and len(digits) > min(integer):
            return False
        if scaled > 0 and digits.isdigit() and int(digits) % 10**scaled:
            return False
        return not (text and len(str(value).rstrip()) > min(text))

    return [value for value in pool if fits(value)]


def _field_name(table: Table, index: int) -> Any:
    """Field *index*'s name, or the index where the table has no names."""
    fields = getattr(table.data, "fields", None) or []
    return getattr(fields[index], "name", index) if index < len(fields) else index


def _draw_key_part(
    table: Table, index: int, pool: list[str], rng: random.Random, once: bool = False
) -> int | None:
    """Give field *index*, a part of *table*'s key, values of *pool* so no
    two records get one key: each record the first value (in random order)
    whose whole key is still free, and a record with none left is dropped.
    The value a link wants then holds in every record (TRANCATG's type is
    a TRANTYPE type), at the cost of records. The number of records left
    out, or None, changing nothing, when no record would be left. With
    *once* (the field is also an alternate index key, where two records of
    one value answer DUPKEY or are refused) each value goes to one record
    only, whatever the key's other parts hold."""
    distinct = list(dict.fromkeys(pool))
    if once:  # one draw without replacement: no rescans of the pool
        values = rng.sample(distinct, min(len(table.data.rows), len(distinct)))
        # fewer values than records: the records past the last value drop
        drawn = list(zip(table.data.rows, values, strict=False))
        return _keep_drawn(table, index, drawn)
    others = [p for p in sorted(key_parts(table)) if p != index]
    # per value of the key's other parts, the values of *index* taken so far
    taken: dict[tuple[Any, ...], set[str]] = {}
    kept: list[tuple[list[Any], str]] = []
    for row in table.data.rows:
        used = taken.setdefault(tuple(row[p] for p in others), set())
        value = _free_value(distinct, used, rng)
        if value is not None:
            used.add(value)
            kept.append((row, value))
    return _keep_drawn(table, index, kept)


def _keep_drawn(
    table: Table, index: int, kept: list[tuple[list[Any], str]]
) -> int | None:
    """Set field *index* of the *kept* records, drop the others; how many
    were dropped, or None, changing nothing, when none is kept."""
    if not kept:
        return None
    dropped = len(table.data.rows) - len(kept)
    for row, value in kept:
        row[index] = value
    table.data.rows = [row for row, _ in kept]
    return dropped


def _free_value(distinct: list[str], used: set[str], rng: random.Random) -> str | None:
    """A random value of *distinct* not in *used*, None when none is left:
    a few random draws first (cheap while most are free), then a draw from
    the values left."""
    if len(used) >= len(distinct):
        return None
    for _ in range(8):
        value = rng.choice(distinct)
        if value not in used:
            return value
    return rng.choice([v for v in distinct if v not in used])


def _distinct_first(pool: list[str], count: int, rng: random.Random) -> list[str]:
    """*count* values of *pool*: each value once, in random order, then
    random ones when there are more records than values."""
    first = rng.sample(pool, min(count, len(pool)))
    return first + [rng.choice(pool) for _ in range(count - len(first))]


def _alternate_columns(
    tables: dict[str, Table], paths: Sequence[AlternatePath]
) -> frozenset[_Node]:
    """The fields that are the key of an alternate index path."""
    found = set()
    for path in paths:
        table = tables.get(path.base)
        index = (
            table.field_at(Column(path.base, path.offset, path.length))
            if table
            else None
        )
        if index is not None:
            found.add((path.base, index))
    return frozenset(found)


def link(
    tables: dict[str, Table],
    links: list[Link],
    seed: int,
    result: Result,
    rows: int = 0,
    paths: Sequence[AlternatePath] = (),
) -> None:
    """Make linked columns agree, then the keys of several fields as a
    whole (module doc). *rows*: the records asked for per file, which
    bounds a keyed file rebuilt to hold every combination. *paths*: the
    alternate index paths, whose keys take distinct values first."""
    pairs = _resolve(tables, links, result)
    targets = {target for _, target in pairs}
    rng = random.Random(seed)
    drawn: set[_Node] = set()
    alternate = _alternate_columns(tables, paths)
    declined: set[_Node] = set()
    lost: dict[str, list[list[str]]] = {}
    for group in _groups(pairs):
        held = {name: list(tables[name].data.rows) for name, _ in group}
        if not _share(tables, group, targets, rng, drawn, result.notes, alternate):
            declined.update(group)
        _note_lost_rows(tables, held, lost)
    if declined:
        # a group no value fits keeps its own values: not a link, so its
        # fields are masked like any other (`_mask_tables`)
        result.links[:] = [
            one for one in result.links if _link_node(tables, one) not in declined
        ]
        # nor do the keys: a composite key must not copy a value that does
        # not fit it
        pairs = [pair for pair in pairs if pair[0] not in declined]
    if lost:
        # a giver key's records left out (`_keep_to_pool`) may hold values
        # an earlier group shared: whoever holds those through an applied
        # link takes one that stayed
        _repoint_links(tables, result.links, _with_lost(tables, result, lost), rng)
    match_keys(tables, pairs, rows or _most_rows(tables), seed, result, alternate)


def _note_lost_rows(
    tables: dict[str, Table],
    held: dict[str, list[list[str]]],
    lost: dict[str, list[list[str]]],
) -> None:
    """Add to *lost* the records of *held* (rows by dataset, before) that
    are no longer in their table."""
    for name, rows in held.items():
        now = tables[name].data.rows
        if len(now) < len(rows):
            kept = {id(row) for row in now}
            lost.setdefault(name, []).extend(r for r in rows if id(r) not in kept)


def _with_lost(
    tables: dict[str, Table], result: Result, lost: dict[str, list[list[str]]]
) -> dict[Column, set[str]]:
    """Per link target in a file that lost records: the values it holds
    and the values of the records it lost (`_repoint_links`' *before*)."""
    before: dict[Column, set[str]] = {}
    for applied in result.links:
        table = tables.get(applied.target.dataset)
        index = table.field_at(applied.target) if table else None
        if table is None or index is None or applied.target.dataset not in lost:
            continue
        gone = {row[index] for row in lost[applied.target.dataset]}
        before[applied.target] = set(table.values(index)) | gone
    return before


def _most_rows(tables: dict[str, Table]) -> int:
    return max((len(t.data.rows) for t in tables.values()), default=0)


def _mask_tables(
    tables: dict[str, Table], links: list[Link], result: Result, seed: int = 0
) -> None:
    """Mask non-key, non-linked PII columns across generated tables; a
    masked field that holds digits only (:func:`use_digits`) is masked with
    digits."""
    protected: dict[str, set[int]] = {}
    for link in links:
        for col in (link.source, link.target):
            table = tables.get(col.dataset)
            idx = table.field_at(col) if table is not None else None
            if idx is not None:
                protected.setdefault(col.dataset, set()).add(idx)
    for dataset, table in tables.items():
        skip = set(protected.get(dataset, ()))
        key_span = table.layout.key
        for idx, (off, length) in enumerate(table.spans):
            if table.is_key(idx) or (
                key_span is not None
                and off < key_span[0] + key_span[1]
                and key_span[0] < off + length
            ):
                skip.add(idx)
        masked_rows, masked_fields = cobol_api.mask_rows(
            table.data.fields, table.data.rows, skip_indices=skip
        )
        _digits_after_mask(table, masked_rows, seed)
        table.data.rows = masked_rows
        if masked_fields:
            names = ", ".join(sorted(masked_fields))
            result.notes.append(f"{dataset}: masked PII field(s): {names}")


def _digits_after_mask(table: Table, masked: list[list[Any]], seed: int) -> None:
    """Draw digits again into the fields of *table* that hold digits only
    and that the mask changed (*masked* are its rows after the mask)."""
    dataset = table.layout.dataset
    for index, allowed in table.digit_fields.items():
        length = table.spans[index][1]
        rng = random.Random(f"mask:{seed}:{dataset}:{index}")
        for number, (before, after) in enumerate(
            zip(table.data.rows, masked, strict=True), start=1
        ):
            if after[index] != before[index]:
                after[index] = _digits_for(length, number, False, rng, allowed)


def use_digits(table: Table, plan: Plan, seed: int, result: Result) -> None:
    """Give the fields of *table* that *plan* says hold digits only (module
    doc) digits: the file's key 1, 2, 3... (each record its own, in the
    order a program adding one more expects), another field random digits,
    the same for the same *seed*. A field with level 88 values keeps to
    those of them that are digits, or is left as generated when none is."""
    for column, why in sorted(plan.digits.items()):
        index = (
            table.field_at(column) if column.dataset == table.layout.dataset else None
        )
        if index is None:
            continue
        spec = table.data.fields[index]
        domain = [str(v) for v in getattr(spec, "condition_values", None) or ()]
        allowed = sorted({v for v in domain if v.isdigit() and len(v) == column.length})
        if domain and not allowed:
            continue
        rng = random.Random(f"{seed}:{column.dataset}:{column.offset}")
        for number, row in enumerate(table.data.rows, start=1):
            row[index] = _digits_for(
                column.length, number, table.is_key(index), rng, allowed
            )
        table.digit_fields[index] = allowed
        name = getattr(spec, "name", index)
        table.digit_lines[index] = f"{column.dataset}: {name} holds digits ({why})"
        result.digits.append(table.digit_lines[index])


def _distinct_alternates(
    tables: dict[str, Table],
    plan: Plan,
    seed: int,
    result: Result,
    charset: cobol_api.Charset = cobol_api.Charset.EBCDIC,
    *,
    vary: bool = True,
) -> None:
    """Give each unique alternate key (`Plan.unique`) one record per value,
    as z/OS needs (BLDINDEX into a UNIQUEKEY index, or a WRITE, fails on
    the first duplicate): a repeated value is replaced by a fresh one the
    generator makes for that field; a field a link fills keeps its values,
    so its repeats are left out instead, with a note; with *vary* off (the
    values are masked), every repeat is."""
    linked = {
        (column.dataset, column.offset, column.length)
        for applied in result.links
        for column in (applied.source, applied.target)
    }
    for dataset, spans in sorted(plan.unique.items()):
        table = tables.get(dataset)
        if table is None:
            continue
        keys: list[_Key] = []
        for span in sorted(spans):
            indices = table.fields_in(Column(dataset, *span))
            if not indices:
                continue
            # a group key: a field no link fills takes the new values, the
            # last first; none in the record key: a new value there could
            # repeat a record key, and `finish` would leave out a record a
            # link uses
            varies = [
                i
                for i in reversed(indices)
                if vary
                and (dataset, *table.spans[i]) not in linked
                and not _in_record_key(table, i)
            ]
            fresh = _FreshValues(table, plan.root, seed)
            keys.append(_Key(indices, varies, fresh, span))
        _distinct_keys(table, keys, result, charset)


class _FreshValues(dict[int, list[str]]):
    """Field index -> its `_fresh_values`, made the first time a repair
    needs them (making them may generate a whole table)."""

    def __init__(self, table: Table, root: Path, seed: int) -> None:
        super().__init__()
        self._source = (table, root, seed)

    def __missing__(self, index: int) -> list[str]:
        table, root, seed = self._source
        values = self[index] = _fresh_values(table, index, root, seed)
        return values


@dataclass
class _Key:
    """A unique alternate key of a table: its fields, those that may take
    a new value (the first tried first) and the values each may take, and
    where it lies in the record."""

    indices: list[int]
    varies: list[int]
    fresh: dict[int, list[str]]
    span: tuple[int, int]


def _in_record_key(table: Table, index: int) -> bool:
    """Whether field *index* of *table* overlaps its record key."""
    key = table.layout.key
    if key is None:
        return False
    offset, length = table.spans[index]
    return offset < key[0] + key[1] and key[0] < offset + length


def _distinct_keys(
    table: Table,
    keys: list[_Key],
    result: Result,
    charset: cobol_api.Charset = cobol_api.Charset.EBCDIC,
) -> None:
    """Make each of *table*'s unique keys distinct. Two keys may share a
    field, so a value given to repair one can repeat the other: passes go
    on until one changes nothing; past `_DISTINCT_PASSES`, repeats are left
    out (leaving a record out never repeats a key). Last, two records whose
    key is the same once encoded (two texts, one byte string) are repaired
    the same way on their bytes, or one is left out."""
    dropped = [0] * len(keys)
    for round_ in range(_DISTINCT_PASSES + 1):
        changed = False
        last = round_ == _DISTINCT_PASSES
        for n, key in enumerate(keys):
            gone, touched = _make_distinct(
                table, key.indices, [] if last else key.varies, key.fresh
            )
            dropped[n] += gone
            changed = changed or touched
        if not changed:
            break
    for n, gone in enumerate(_drop_encoded_repeats(table, keys, charset)):
        dropped[n] += gone
    for n, key in enumerate(keys):
        if dropped[n]:
            name = " ".join(str(_field_name(table, i)) for i in key.indices)
            result.notes.append(
                f"{table.layout.dataset}: {dropped[n]} record(s) left out: "
                f"{name} is a unique alternate key and "
                "no other value was left for them"
            )


def _drop_encoded_repeats(
    table: Table, keys: list[_Key], charset: cobol_api.Charset
) -> list[int]:
    """Make each record's bytes at every unique key differ from an earlier
    record's: a repeat first takes a fresh value in a field its key may
    vary (as `_make_distinct` does, checked on the bytes this time), else
    the record is left out; the number left out per key."""
    if not keys or not table.data.rows:
        return [0] * len(keys)
    images = _encode(table, charset=charset)
    seen: list[set[bytes]] = [set() for _ in keys]
    dropped = [0] * len(keys)
    kept = []
    for row, image in zip(list(table.data.rows), images, strict=False):
        found: list[bytes] | None = _key_bytes(image, keys)
        repeat = _repeat(found or [], seen)
        if repeat is not None:
            found = _encoded_repair(table, row, keys, keys[repeat], seen, charset)
        if found is None:
            dropped[repeat or 0] += 1
            continue
        for n, b in enumerate(found):
            seen[n].add(b)
        kept.append(row)
    table.data.rows = kept
    return dropped


def _key_bytes(image: bytes, keys: list[_Key]) -> list[bytes]:
    return [image[k.span[0] : k.span[0] + k.span[1]] for k in keys]


def _repeat(found: list[bytes], seen: list[set[bytes]]) -> int | None:
    return next((n for n, b in enumerate(found) if b in seen[n]), None)


def _encoded_repair(
    table: Table,
    row: list[str],
    keys: list[_Key],
    key: _Key,
    seen: list[set[bytes]],
    charset: cobol_api.Charset,
) -> list[bytes] | None:
    """*row* with a field *key* may vary set to the first of its fresh
    values whose bytes repeat no key seen (*row* changed), or None (*row*
    as it was)."""
    rows = table.data.rows
    for vary in key.varies:
        before = row[vary]
        for value in key.fresh[vary]:
            row[vary] = value
            table.data.rows = [row]
            try:
                found = _key_bytes(_encode(table, charset=charset)[0], keys)
            finally:
                table.data.rows = rows
            if _repeat(found, seen) is None:
                return found
        row[vary] = before
    return None


#: The passes `_distinct_keys` makes over keys that share fields before it
#: leaves repeats out instead.
_DISTINCT_PASSES = 20


def _settle_alternates(
    tables: dict[str, Table],
    plan: Plan,
    seed: int,
    result: Result,
    charset: cobol_api.Charset = cobol_api.Charset.EBCDIC,
    *,
    vary: bool = True,
) -> None:
    """Check the unique alternate keys again after links (one may fill
    one); a record that goes there may hold a key another file took, so a
    value of the key that went is replaced, in each file holding it through
    a link, by one that stayed. That may repeat a unique key again: rounds
    until no record goes. A round goes on only when a linked value went,
    which only a record leaving does, so the rounds end; the cap is a
    guard, noted if it is ever reached. A record key a re-pointed link
    repeats loses its record in the same round (`finish`), so the last
    `finish` leaves out no record a link still uses. *vary*: as for
    `_distinct_alternates`."""
    rng = random.Random(seed + 104729)
    for _ in range(_SETTLE_ROUNDS):
        before = _linked_target_values(tables, result.links)
        _distinct_alternates(tables, plan, seed, result, charset, vary=vary)
        for table in tables.values():
            finish(table, charset=charset)
        if not _repoint_links(tables, result.links, before, rng):
            return
    result.notes.append(
        f"unique alternate keys still repeat after {_SETTLE_ROUNDS} rounds of "
        "re-pointing links; a load into a UNIQUEKEY index may fail"
    )


#: The most rounds :func:`_settle_alternates` takes (each one drops a record).
_SETTLE_ROUNDS = 10_000


def _linked_target_values(
    tables: dict[str, Table], links: list[Link]
) -> dict[Column, set[str]]:
    held: dict[Column, set[str]] = {}
    for applied in links:
        table = tables.get(applied.target.dataset)
        index = table.field_at(applied.target) if table else None
        if table is not None and index is not None:
            held[applied.target] = set(table.values(index))
    return held


def _repoint_links(
    tables: dict[str, Table],
    links: list[Link],
    before: dict[Column, set[str]],
    rng: random.Random,
) -> int:
    """Give each linked field holding a key value that went one that stayed;
    the number of values changed. A field changed here may be the key
    another link points at (A holds B's key, B holds C's): the values it
    lost count as gone too, and the links are walked again until none
    changes."""
    gone_from = {column: set(values) for column, values in before.items()}
    changed = 0
    for _ in range(len(links) + 1):
        moved = sum(
            _repoint_once(tables, applied, gone_from, rng, links) for applied in links
        )
        changed += moved
        if not moved:
            break
    return changed


def _repoint_once(
    tables: dict[str, Table],
    applied: Link,
    gone_from: dict[Column, set[str]],
    rng: random.Random,
    links: Sequence[Link] = (),
) -> int:
    """One link of :func:`_repoint_links`: its source rows holding a value
    its target lost get one the target holds; each value replaced is noted
    as gone from the source column. A source field that is its file's own
    key takes only a value no other record holds (`finish` keeps one record
    per key); a record with none left goes, and what it held is gone from
    every column a link of *links* points at in its file."""
    target = tables.get(applied.target.dataset)
    source = tables.get(applied.source.dataset)
    if target is None or source is None or applied.target not in gone_from:
        return 0
    t_index = target.field_at(applied.target)
    s_index = source.field_at(applied.source)
    if t_index is None or s_index is None:
        return 0
    stayed = sorted(set(target.values(t_index)))
    gone = gone_from[applied.target] - set(stayed)
    if not gone or not stayed:
        return 0
    if source.is_key(s_index):
        return _repoint_key(
            source, applied, s_index, (gone, stayed), gone_from, rng, links
        )
    moved = 0
    for row in source.data.rows:
        if row[s_index] in gone:
            gone_from.setdefault(applied.source, set()).add(row[s_index])
            row[s_index] = rng.choice(stayed)
            moved += 1
    return moved


def _repoint_key(
    source: Table,
    applied: Link,
    s_index: int,
    values: tuple[set[str], list[str]],
    gone_from: dict[Column, set[str]],
    rng: random.Random,
    links: Sequence[Link],
) -> int:
    """:func:`_repoint_once` for a source field that is its file's key:
    *values* is (gone, stayed)."""
    gone, stayed = values
    used = {row[s_index] for row in source.data.rows if row[s_index] not in gone}
    free = [value for value in stayed if value not in used]
    kept, moved = [], 0
    for row in source.data.rows:
        if row[s_index] not in gone:
            kept.append(row)
            continue
        gone_from.setdefault(applied.source, set()).add(row[s_index])
        moved += 1
        if free:
            row[s_index] = free.pop(rng.randrange(len(free)))
            kept.append(row)
            continue
        for other in links:  # the record goes, and what it held with it
            index = source.field_at(other.target)
            if other.target.dataset == applied.source.dataset and index is not None:
                gone_from.setdefault(other.target, set()).add(row[index])
    source.data.rows[:] = kept
    return moved


def _fresh_values(table: Table, index: int, root: Path, seed: int) -> list[str]:
    """Values the generator makes for field *index* of *table*'s record,
    beyond those it holds: a wider pool to replace repeats from. A field
    that holds digits only (`use_digits`) draws digits, kept to its level
    88 values."""
    count = max(4 * len(table.data.rows), 100)
    if index in table.digit_fields:
        allowed = table.digit_fields[index]
        if allowed:
            return list(allowed)
        rng = random.Random(f"fresh:{seed}:{table.layout.dataset}:{index}")
        length = table.spans[index][1]
        return _unique(
            [_digits_for(length, n, False, rng, allowed) for n in range(1, count + 1)]
        )
    try:
        more = generate(table.layout, root, count, seed + 7919)
    except MockDataError:
        return []
    if more.spans != table.spans:
        return []
    return _unique(more.values(index))


def _make_distinct(
    table: Table,
    indices: list[int],
    varies: list[int],
    fresh: dict[int, list[str]],
) -> tuple[int, bool]:
    """Each record of *table* a value of the key made of fields *indices*
    no other has: a repeat gives the first field of *varies* that can the
    next value of its *fresh* not yet used with the key's other fields
    (``(a,0)`` and ``(b,0)`` may both take ``1``), or is dropped (always,
    with no *varies*). The number of records dropped, and whether any
    record changed or went."""
    seen: set[tuple[str, ...]] = set()
    # per field varied and value of the key's other fields, how far into
    # its fresh values it got
    tried: dict[tuple[int, tuple[str, ...]], int] = {}
    kept = []
    changed = False
    for row in table.data.rows:
        key: tuple[str, ...] | None = tuple(row[i] for i in indices)
        if key in seen:
            key = next(
                (
                    found
                    for vary in varies
                    if (found := _fresh_key(row, indices, vary, fresh, seen, tried))
                ),
                None,
            )
            changed = True
        if key is None:
            continue
        seen.add(key)
        kept.append(row)
    dropped = len(table.data.rows) - len(kept)
    table.data.rows = kept
    return dropped, changed


def _fresh_key(
    row: list[str],
    indices: list[int],
    vary: int,
    fresh: dict[int, list[str]],
    seen: set[tuple[str, ...]],
    tried: dict[tuple[int, tuple[str, ...]], int],
) -> tuple[str, ...] | None:
    """*row*'s key with field *vary* set to the first of its *fresh* values
    that makes it unseen (*row* changed), or None."""
    pool = fresh[vary]
    others = (vary, tuple(row[i] for i in indices if i != vary))
    at = tried.get(others, 0)
    while at < len(pool):
        candidate = tuple(pool[at] if i == vary else row[i] for i in indices)
        at += 1
        if candidate not in seen:
            tried[others] = at
            row[vary] = pool[at - 1]
            return candidate
    tried[others] = at
    return None


def _check_digits(tables: dict[str, Table], result: Result) -> None:
    """Take back the claim that a field holds digits where a link then gave
    it values of another field that are not (a key kept to its level 88
    letters): the link stands, the report says so."""
    for dataset, table in tables.items():
        for index, line in table.digit_lines.items():
            if all(str(row[index]).isdigit() for row in table.data.rows):
                continue
            if line in result.digits:
                result.digits.remove(line)
            name = getattr(table.data.fields[index], "name", index)
            result.notes.append(
                f"{dataset}: {name} is moved to a numeric item but a link gives "
                "it values that are not digits, so a check that it IS NUMERIC "
                "fails"
            )


def _digits_for(
    length: int, number: int, key: bool, rng: random.Random, allowed: list[str]
) -> str:
    """The digits of record *number*: a key counts 1, 2, 3..., another field
    draws at random; from *allowed* (level 88 values) when there are any."""
    if allowed:
        return allowed[(number - 1) % len(allowed)] if key else rng.choice(allowed)
    top = 10**length
    return str(number % top if key else rng.randrange(top)).zfill(length)


def _layout_notes(dataset: str, table: Table) -> list[str]:
    """What the generator says about how it wrote a layout that a reader of
    the files must know: COMP-1/COMP-2 written as IEEE 754, not z/OS
    hexadecimal floating point; a record generated through a REDEFINES."""
    notes = [
        f"{dataset}: {caveat}"
        for caveat in table.data.caveats
        if " generated through " in caveat
    ]
    floats = sorted(
        {
            spec.qualified_name
            for spec in table.data.fields
            if spec.usage.upper().replace("COMPUTATIONAL", "COMP") in _FLOAT_USAGES
        }
    )
    if floats:
        notes.append(
            f"{dataset}: COMP-1/COMP-2 written as IEEE 754, not z/OS hexadecimal "
            f"floating point (a program compiled without FLOAT(IEEE) reads other "
            f"numbers): {', '.join(floats)}"
        )
    return notes


_FLOAT_USAGES = frozenset({"COMP-1", "COMP-2", "FLOAT-SHORT", "FLOAT-LONG"})


def _apply_row_overrides(
    table: Table,
    row_overrides: Mapping[str, Sequence[Mapping[int, str]]] | None,
) -> bool:
    """Apply validated scenario field overrides onto *table*'s initial rows."""
    if not row_overrides:
        return False
    scenarios = row_overrides.get(table.layout.dataset)
    if not scenarios:
        return False
    applied = False
    for row, fields in zip(table.data.rows, scenarios, strict=False):
        for index, value in fields.items():
            if 0 <= index < len(row):
                row[index] = value
                applied = True
    return applied


def _apply_all_row_overrides(
    tables: Mapping[str, Table],
    row_overrides: Mapping[str, Sequence[Mapping[int, str]]] | None,
    *,
    charset: cobol_api.Charset,
) -> None:
    """Apply scenario overrides onto final sorted tables and re-encode raw bytes."""
    if not row_overrides:
        return
    for table in tables.values():
        if _apply_row_overrides(table, row_overrides):
            finish(table, charset=charset)


def build(
    plan: Plan,
    rows: int,
    seed: int,
    *,
    mask_pii: bool = False,
    charset: cobol_api.Charset = cobol_api.Charset.EBCDIC,
    row_overrides: Mapping[str, Sequence[Mapping[int, str]]] | None = None,
) -> Result:
    """Generate every dataset of *plan*: *rows* records each before one per
    key is kept; the same *seed* gives the same files."""
    result = Result(notes=list(plan.notes))
    tables: dict[str, Table] = {}
    for number, layout in enumerate(plan.layouts):
        try:
            table = generate(layout, plan.root, rows, seed + number)
        except MockDataError as exc:
            plan.skipped.append((layout.dataset, str(exc)))
            continue
        reason = _key_misfit(layout, table)
        if reason is not None:
            # Every key slice would be short or empty, and `finish` would
            # keep one record for all of them.
            plan.skipped.append((layout.dataset, reason))
            continue
        result.notes.extend(_layout_notes(layout.dataset, table))
        if table.length != layout.length:
            result.notes.append(
                f"{layout.dataset}: {layout.record} generates {table.length} bytes, "
                f"the scan says {layout.length}"
            )
        use_digits(table, plan, seed, result)
        # One record per key before values are shared, so a key column gives
        # as many values as it has records.
        finish(table, charset=charset)
        tables[layout.dataset] = table
    # Unique alternate keys get fresh values before links share them, and
    # are checked again after (a link may fill one: its repeats go).
    _distinct_alternates(tables, plan, seed, result, charset)
    link(tables, plan.links, seed, result, rows, plan.paths)
    if mask_pii:
        # Only a link that was applied keeps its field from the mask.
        _mask_tables(tables, result.links, result, seed)
    # after the mask, a repeat is left out rather than given a new value:
    # the generator's values are not masked
    _settle_alternates(tables, plan, seed, result, charset, vary=not mask_pii)
    for table in tables.values():
        finish(table, charset=charset)
    # Apply validated non-key scenario overrides after link(), masking, and
    # final KSDS key sorting so rows 1..N match README.md scenario provenance.
    _apply_all_row_overrides(tables, row_overrides, charset=charset)
    _check_digits(tables, result)
    result.tables = list(tables.values())
    return result
