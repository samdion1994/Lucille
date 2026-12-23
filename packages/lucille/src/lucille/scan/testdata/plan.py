"""What ``lu testdata`` generates, read from the scan database.

Nothing is parsed here. The rows used:

- ``connections`` of type ``COBOL_DATASET_READS`` / ``COBOL_DATASET_WRITES``:
  the dataset a program's file is bound to by a job's DD;
- ``connections`` of type ``file_io_manifest``: each file's organization and
  ``RECORD KEY``;
- ``data_items``: where each field sits in its record;
- ``field_flows``: the records of a file (``READ`` / ``WRITE``), the record a
  file is ``READ ... INTO``, and each ``MOVE`` of a field into another file's
  key;
- ``dataset_touches`` and the JCL text: the ``REPRO INFILE(..) OUTFILE(..)``
  that loads a dataset from a flat file;
- ``connections`` of type ``reads_file`` / ``writes_file`` to a CICS file,
  with the CSD's ``depends_on_dataset`` of that file: the dataset an
  ``EXEC CICS`` command reads, the record it reads ``INTO`` (or writes
  ``FROM``) and the item its ``RIDFLD`` names. A field moved into that item
  holds values of the file's key, as one moved into a batch file's key does.

A field moved to a numeric item of its own length (``PIC X(16)`` to
``PIC 9(16)``, at most ``MAX_HOPS`` MOVEs away) holds digits only
(``Plan.digits``): a program that checks the value ``IS NUMERIC`` then
finds what it expects.

A dataset's layout is the record one reading program holds it in: the record
it is ``READ ... INTO`` when that record is as long as the file's own, else
the file's own record; of several programs, the one whose record names the
most fields. A column is a byte range of a dataset's record, so it means the
same whichever program's record it was found through.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from lucille.core.db import DB_ERRORS, DbConnection, table_columns
from lucille.jcl import api as jcl_api
from lucille.scan.discover import decode

#: A field named as a block of bytes another layout describes (FD-ACCT-DATA,
#: IN-REST, CUST-AREA), not as one value (K-NAME, CODE-DESC).
_BLOCK_NAME = re.compile(
    r"(?:^|-)(?:DATA|REST|AREA|BODY|REC|RECORD|DETAIL|DTL|INFO|BUF|BUFFER)$"
)
_DSN = re.compile(r"^[A-Z0-9@#$][A-Z0-9@#$.\-]*$")
_REPRO = re.compile(
    r"\bREPRO\s+(?:-\s*)?I(?:N)?FILE\s*\(\s*([A-Z0-9@#$]+)\s*\)\s*(?:-\s*)?"
    r"O(?:UT)?FILE\s*\(\s*([A-Z0-9@#$]+)\s*\)",
    re.IGNORECASE,
)
_READS, _WRITES = "COBOL_DATASET_READS", "COBOL_DATASET_WRITES"
#: How many MOVEs back a key's value is followed to a file's record.
MAX_HOPS = 3


@dataclass(frozen=True, order=True)
class Column:
    """A byte range of a dataset's record."""

    dataset: str
    offset: int
    length: int


@dataclass(frozen=True)
class Link:
    """*source* holds values of *target*, a key (or part of one): *why*
    names the program and the MOVE that says so."""

    source: Column
    target: Column
    why: str
    #: A field on the way that a statement other than MOVE changes (``ADD
    #: 1 TO WS-HOLD``): the key then holds another value, and the link is
    #: left out with a note naming it.
    changed: str = ""


@dataclass
class Layout:
    """One dataset to generate."""

    dataset: str
    program: str
    #: The program's source, relative to the repository.
    path: str
    fd: str
    #: The 01 record generated from.
    record: str
    length: int
    #: Folders holding the copybooks the program copies.
    dirs: list[str]
    #: ``(offset, length)`` of the ``RECORD KEY``, for an indexed file.
    key: tuple[int, int] | None = None
    #: The key is text or zoned digits (USAGE DISPLAY): a key written into
    #: the padding past a short INTO record can be its digits.
    key_text: bool = True
    readers: list[str] = field(default_factory=list)
    writers: list[str] = field(default_factory=list)
    #: The flat dataset a job copies into this one (``REPRO``), and the job.
    load_from: str | None = None
    load_job: str | None = None
    #: The file's record length, when *record* is a shorter area it is
    #: read INTO: each record is padded with spaces to it.
    lrecl: int = 0
    #: A generation data group the programs read by generation (``(0)``):
    #: the file goes up as a new generation, ``BASE(+1)``.
    gdg: bool = False


@dataclass
class Plan:
    layouts: list[Layout] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    #: Columns that hold digits only, each with why (module doc).
    digits: dict[Column, str] = field(default_factory=dict)
    #: ``(dataset, why)`` for a dataset programs read that has no layout.
    skipped: list[tuple[str, str]] = field(default_factory=list)
    root: Path = field(default_factory=Path)
    #: The alternate index paths over a dataset (``alternate_paths``).
    paths: list[AlternatePath] = field(default_factory=list)
    #: Per program path, the copybooks it copies (nested ones included).
    copybooks: dict[str, list[str]] = field(default_factory=dict)
    #: Dataset -> ``(offset, length)`` of each unique alternate key: an
    #: ``ALTERNATE RECORD KEY`` without ``WITH DUPLICATES``, or an IDCAMS
    #: ``DEFINE AIX ... UNIQUEKEY`` over it. No two records may share one.
    unique: dict[str, set[tuple[int, int]]] = field(default_factory=dict)
    #: What the output should say about a choice made (a dataset two
    #: programs read with records of different lengths).
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class AlternatePath:
    """An alternate index path: reading *dataset* reads *base* by the
    alternate key at *offset* for *length* bytes (IDCAMS ``KEYS``)."""

    dataset: str
    base: str
    offset: int
    length: int
    unique: bool


@dataclass(frozen=True)
class _Item:
    name: str
    record: str
    offset: int
    length: int
    is_group: bool
    #: An elementary numeric item of USAGE DISPLAY (``PIC 9`` / ``S9``):
    #: its bytes are digits.
    numeric: bool = False
    #: USAGE DISPLAY (text or zoned digits), not COMP / COMP-3 bytes.
    display: bool = True


@dataclass
class _Program:
    name: str
    file_id: int
    path: str
    #: Qualified name -> item.
    items: dict[str, _Item] = field(default_factory=dict)
    #: COBOL file name -> its definition and keys (``file_io_manifest``).
    files: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: COBOL file name -> the 01 records under its FD.
    fd_records: dict[str, set[str]] = field(default_factory=dict)
    #: COBOL file name -> the records it is READ INTO (or the group at the
    #: start of one: ``READ F INTO WS-IN``, WS-IN a 05 at offset 0).
    into: dict[str, set[str]] = field(default_factory=dict)
    #: COBOL file name -> the fields its READ INTO flows reach.
    into_fields: dict[str, set[str]] = field(default_factory=dict)
    #: Qualified names other items redefine.
    redefined: set[str] = field(default_factory=set)
    #: Qualified name -> the items redefining it (exact or partly).
    redefiners: dict[str, set[str]] = field(default_factory=dict)
    #: Records whose fields a statement other than READ, WRITE or REDEFINES
    #: names: the records the program uses.
    used: set[str] = field(default_factory=set)
    #: Qualified name -> the items over exactly its bytes in another record
    #: (an ``01`` that REDEFINES another; the scan's exact REDEFINES flows).
    overlays: dict[str, set[str]] = field(default_factory=dict)
    #: Target qualified name -> the sources MOVEd to it.
    moves: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    #: Qualified name -> the statement (ADD, COMPUTE, STRING...) that
    #: changes the item's value in place.
    changed: dict[str, str] = field(default_factory=dict)
    #: Source qualified name -> the items it is MOVEd to, a table element
    #: (not exact) included: what a value is moved on to, whichever row.
    onward: dict[str, set[str]] = field(default_factory=dict)
    #: COBOL file name -> the datasets jobs bind it to.
    datasets: dict[str, set[str]] = field(default_factory=dict)
    #: COBOL file name -> the datasets it is bound to where the program
    #: reads it (a file written in another job is not what a reader sees).
    reads: dict[str, set[str]] = field(default_factory=dict)
    #: COBOL file name -> dataset -> the (job, step) executions binding it.
    runs: dict[str, dict[str, set[tuple[str, str]]]] = field(default_factory=dict)
    #: CICS file name -> the items its commands read INTO or write FROM,
    #: and the items their RIDFLD names, as the program spells them.
    cics: dict[str, tuple[set[str], set[str]]] = field(default_factory=dict)
    #: CICS file name -> the qualified names of its RIDFLD items.
    cics_keys: dict[str, set[str]] = field(default_factory=dict)
    #: The CICS files read through an alternate index path: their RIDFLD
    #: is not the base cluster's key.
    alternate: set[str] = field(default_factory=set)
    #: Record -> ``(COBOL file, offset, length)`` of each ``WRITE ... FROM``
    #: an item of it (at that offset in the record) that writes the file.
    written_from: dict[str, set[tuple[str, int, int]]] = field(default_factory=dict)
    #: Table elements MOVEd by subscript (``MOVE WT-C(WS-I) TO C-ID``, an
    #: inexact flow): each occurrence holds values of where they go.
    subscripted: set[str] = field(default_factory=set)
    #: ``PROCEDURE DIVISION USING`` parameter number -> its items.
    params: dict[int, set[str]] = field(default_factory=dict)
    #: (called program, argument number) -> the CALL's line -> the items of
    #: that argument there (``CALL 'CUSTIO' USING WS-IO``).
    args: dict[tuple[str, int], dict[int | None, set[str]]] = field(
        default_factory=dict
    )

    def occurrences(self, qualified: str) -> list[int]:
        """The offsets of each occurrence of *qualified* when it sits in
        an OCCURS table (itself or a group above it), else just its own.
        The scan keeps no OCCURS count: it is the room the table takes up
        to the next item after it (or its parent's end), over its length."""
        item = self.items[qualified]
        parts = qualified.split(".")
        offsets = [item.offset]
        for depth in range(len(parts), 1, -1):
            node = ".".join(parts[:depth])
            table = self.items.get(node)
            parent = self.items.get(".".join(parts[: depth - 1]))
            if table is None or parent is None or table.length <= 0:
                continue
            end = parent.offset + parent.length
            prefix = ".".join(parts[: depth - 1]) + "."
            for name, other in self.items.items():
                if (
                    name.startswith(prefix)
                    and "." not in name[len(prefix) :]
                    and other.record == table.record
                    and other.offset > table.offset
                ):
                    end = min(end, other.offset)
            count = (end - table.offset) // table.length
            if count > 1:
                # every repeated ancestor multiplies: O OCCURS 2 > I OCCURS 3
                offsets = [o + k * table.length for o in offsets for k in range(count)]
        return sorted(offsets)

    def together(self, fd: str, dataset: str, other_fd: str, other: str) -> bool:
        """Whether one execution binds *fd* to *dataset* and *other_fd* to
        *other*: a link between two datasets no single job step holds
        together is one no run supports. True when the scan recorded no
        job for either."""
        mine = self.runs.get(fd, {}).get(dataset, set())
        theirs = self.runs.get(other_fd, {}).get(other, set())
        return not mine or not theirs or bool(mine & theirs)

    def record_length(self, record: str) -> int:
        item = self.items.get(record)
        return item.length if item else 0

    def fd_length(self, fd: str) -> int:
        return max(
            (self.record_length(r) for r in self.fd_records.get(fd, ())), default=0
        )

    def record_for(self, fd: str) -> str | None:
        """The record *fd*'s data is held in (module doc)."""
        full = self.fd_length(fd)
        held = [
            r for r in sorted(self.into.get(fd, ())) if self.record_length(r) == full
        ]
        own = sorted(
            self.fd_records.get(fd, ()), key=lambda r: (-self.record_length(r), r)
        )
        # A record read INTO a shorter area (CBTRN03C's 21-byte
        # WS-DATEPARM-RECORD from an 80-byte FD) still says what the first
        # bytes hold; it is padded to the file's length when written. It
        # comes after an own record that describes the data itself.
        shorter = sorted(
            (r for r in self.into.get(fd, ()) if 0 < self.record_length(r) < full),
            key=lambda r: (-self.named_fields(r), -self.record_length(r), r),
        )
        # of the records that describe the data, one the program uses (a
        # header 01 beside the detail 01 the program ADDs from) first
        described = sorted(
            (r for r in own if self.block(fd, r) is None),
            key=lambda r: (r not in self.used, -self.record_length(r), r),
        )
        best = (
            sorted(held, key=lambda r: (-self.named_fields(r), r))
            + described
            + shorter
            + own
        )
        return best[0] if best else None

    def named_fields(self, record: str) -> int:
        """Named elementary fields of *record* (an 01, or a group's path)."""
        inside = record + "."
        return sum(
            1
            for qualified, item in self.items.items()
            if (
                item.record == record
                if "." not in record
                else qualified.startswith(inside)
            )
            and not item.is_group
            and item.name != "FILLER"
        )

    def add_into_parts(self) -> None:
        """A READ INTO a group at the start of a longer record (``READ F
        INTO WS-IN``, WS-IN the first 05 of WS-AREA): the group is a record
        of the file. A group at any other offset puts each field elsewhere
        than in the file, so it stays out."""
        for fd, targets in self.into_fields.items():
            parts = [t.split(".") for t in targets]
            common: list[str] = []
            for names in zip(*parts, strict=False):
                if len(set(names)) != 1:
                    break
                common.append(names[0])
            while common and not getattr(
                self.items.get(".".join(common)), "is_group", False
            ):
                common.pop()
            group = ".".join(common)
            item = self.items.get(group)
            # the fields read INTO must start where the group does: the
            # record's first byte lands at the INTO target, so an ancestor at
            # offset 0 over a target at offset 2 would shift every field
            offsets = [getattr(self.items.get(t), "offset", None) for t in targets]
            aligned = (
                item is not None
                and None not in offsets
                and min(o for o in offsets if o is not None) == item.offset
            )
            if (
                len(common) > 1
                and item is not None
                and item.is_group
                and item.offset == 0
                and aligned
                and 0 < item.length <= self.fd_length(fd)
            ):
                self.into.setdefault(fd, set()).add(group)

    def block(self, fd: str, record: str) -> str | None:
        """Why *record* does not say what *fd*'s data is: more than half of
        it is one named field, and either that field is redefined (the file
        holds several layouts) or the record is the file's own and the
        field is named as a block (`FD-ACCT-DATA`: the program describes
        the bytes elsewhere)."""
        own = record in self.fd_records.get(fd, ())
        for qualified, item in self.items.items():
            named = item.record == record and item.name != "FILLER"
            wide = 2 * item.length > self.record_length(record)
            redefined = self._redefined_elsewhere(fd, qualified)
            # A file's own record with a long field of its own (a code and
            # its description) is a layout; one whose long field is named
            # as a block (FD-ACCT-DATA), or is its only field, holds a
            # layout described elsewhere.
            if (
                named
                and wide
                and not item.is_group
                and (
                    redefined
                    or (
                        own
                        and (
                            # a key and the block (FD-ACCT-ID, FD-ACCT-DATA);
                            # with more fields beside it, CUST-INFO is a value
                            (
                                _BLOCK_NAME.search(item.name)
                                and self.named_fields(record) <= 2
                            )
                            or self.named_fields(record) <= 1
                        )
                    )
                )
            ):
                what = (
                    "which other fields redefine"
                    if not own
                    else "of the file's own record"
                )
                return (
                    f"{record} in {self.name} is mostly one field ({item.name}, "
                    f"{item.length} of {self.record_length(record)} bytes) {what}"
                )
        return None

    def _redefined_elsewhere(self, fd: str, qualified: str) -> bool:
        """Whether an item outside *fd*'s own records redefines *qualified*:
        the 01s under one FD share their bytes (the scan stores them as
        REDEFINES of each other), which says nothing about a block."""
        if qualified not in self.redefined:
            return False
        own = self.fd_records.get(fd, set())
        by = self.redefiners.get(qualified, set())
        return not by or any(
            self.items[o].record not in own for o in by if o in self.items
        )

    def key(self, fd: str) -> tuple[int, int] | None:
        """``(offset, length)`` of *fd*'s RECORD KEY in its record, when the
        file is indexed."""
        item = self.key_item(fd)
        return (item.offset, item.length) if item is not None else None

    def stored_as_display(self, item: _Item) -> bool:
        """Whether *item* holds text or zoned digits only: an elementary
        DISPLAY item, or a group whose elementary items in its bytes all are
        (a group is DISPLAY by default even over COMP-3 children)."""
        if not item.is_group:
            return item.display
        end = item.offset + item.length
        inside = [
            other
            for other in self.items.values()
            if other.record == item.record
            and not other.is_group
            and item.offset <= other.offset < end
        ]
        return bool(inside) and all(other.display for other in inside)

    def key_item(self, fd: str) -> _Item | None:
        """*fd*'s RECORD KEY item, when the file is indexed."""
        spec = self.files.get(fd, {})
        organization = str(spec.get("definition", {}).get("organization") or "")
        name = str(spec.get("keys", {}).get("record_key") or "").upper()
        if organization.upper() != "INDEXED" or not name:
            return None
        records = self.fd_records.get(fd, set())
        for item in self.items.values():
            if item.name == name.split(".")[-1] and item.record in records:
                return item
        return None

    def unique_alternates(self, fd: str) -> Iterator[_Item]:
        """*fd*'s ``ALTERNATE RECORD KEY`` items declared without ``WITH
        DUPLICATES``."""
        return self.alternates(fd, unique_only=True)

    def alternates(self, fd: str, unique_only: bool = False) -> Iterator[_Item]:
        """*fd*'s ``ALTERNATE RECORD KEY`` items (only those without ``WITH
        DUPLICATES`` with *unique_only*)."""
        records = self.fd_records.get(fd, set())
        for alt in self.files.get(fd, {}).get("keys", {}).get("alternate_keys") or []:
            if not isinstance(alt, dict) or (
                unique_only and alt.get("duplicates_allowed")
            ):
                continue
            name = str(alt.get("key") or "").upper().split(".")[-1]
            for item in self.items.values():
                if item.name == name and item.record in records:
                    yield item
                    break

    def file_of(self, record: str) -> list[str]:
        """The COBOL files *record* holds the data of."""
        return sorted(
            fd
            for fd in self.datasets
            if record in self.fd_records.get(fd, ()) or record in self.into.get(fd, ())
        )


def dataset_name(name: str) -> str | None:
    """A dataset name without its GDG generation; None for a temporary or
    symbolic name and for a member of a library."""
    clean = name.strip().upper()
    ref = jcl_api.gdg_reference(clean)
    if ref is not None:
        clean = ref.base
    return clean if _DSN.match(clean) else None


def _rows(con: DbConnection, sql: str, args: Iterable[Any] = ()) -> list[Any]:
    try:
        return con.execute(sql, tuple(args)).fetchall()
    except DB_ERRORS:
        # A scan whose flows could not be stored has no such table.
        return []


def _detail(raw: str | None) -> dict[str, Any]:
    try:
        found = json.loads(raw or "{}")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _load_programs(con: DbConnection) -> dict[int, _Program]:
    programs: dict[int, _Program] = {}
    paths = dict(_rows(con, "SELECT id, path FROM files"))
    for file_id, name, target, raw, kind in _rows(
        con,
        "SELECT source_file_id, source_name, target_name, detail_json, type "
        "FROM connections WHERE type IN (?, ?) ORDER BY id",
        (_READS, _WRITES),
    ):
        detail = _detail(raw)
        dataset, fd = dataset_name(target), detail.get("cobol_file_name")
        if dataset is None or not fd or file_id not in paths:
            continue
        program = programs.setdefault(file_id, _Program(name, file_id, paths[file_id]))
        program.datasets.setdefault(str(fd), set()).add(dataset)
        if kind == _READS:
            program.reads.setdefault(str(fd), set()).add(dataset)
        if detail.get("job"):
            program.runs.setdefault(str(fd), {}).setdefault(dataset, set()).add(
                (str(detail["job"]), str(detail.get("step") or ""))
            )
    _load_cics(con, programs, paths)
    for program in programs.values():
        _load_items(con, program)
        _load_files(con, program)
        _load_flows(con, program)
        program.add_into_parts()
        _resolve_cics(program)
    return programs


def _relations(con: DbConnection) -> dict[str, str]:
    """Alternate index or path -> what it stands over, as the scan recorded
    it from an IDCAMS ``DEFINE AIX ... RELATE(base)`` or ``DEFINE PATH ...
    PATHENTRY(aix)`` (the ``relate`` of a ``names_dataset`` row)."""
    out: dict[str, str] = {}
    for name, raw in _rows(
        con,
        "SELECT target_name, detail_json FROM connections WHERE type = "
        "'names_dataset' AND detail_json LIKE '%\"relate\"%' ORDER BY id",
    ):
        over = dataset_name(str(_detail(raw).get("relate") or ""))
        entry = dataset_name(str(name or ""))
        if entry and over:
            out.setdefault(entry, over)
    return out


def _base(dataset: str, relations: dict[str, str]) -> str:
    """The cluster *dataset* reads: itself, or the base an alternate index
    path stands over."""
    for _ in range(3):
        if dataset not in relations:
            break
        dataset = relations[dataset]
    return dataset


def _cics_datasets(con: DbConnection) -> dict[str, tuple[set[str], bool]]:
    """CICS file -> the datasets whose records it reads (``DSNAME`` in the
    CSD, an alternate index path taken to its base cluster), and whether it
    reads them by an alternate key."""
    relations = _relations(con)
    out: dict[str, tuple[set[str], bool]] = {}
    for name, target in _rows(
        con,
        "SELECT source_name, target_name FROM connections "
        "WHERE type = 'depends_on_dataset' AND source_kind = 'cics_file'",
    ):
        dataset = dataset_name(str(target or ""))
        if dataset:
            base = _base(dataset, relations)
            held, alternate = out.get(str(name).upper(), (set(), False))
            out[str(name).upper()] = (held | {base}, alternate or base != dataset)
    return out


def _load_cics(
    con: DbConnection,
    programs: dict[int, _Program],
    paths: dict[int, str],
) -> None:
    """The CICS files each program's ``EXEC CICS`` commands name, bound to
    the datasets the CSD gives them, with the items of their ``INTO`` /
    ``FROM`` and ``RIDFLD`` (resolved by :func:`_resolve_cics`)."""
    bound = _cics_datasets(con)
    for file_id, name, kind, target, raw in _rows(
        con,
        "SELECT source_file_id, source_name, type, target_name, detail_json "
        "FROM connections WHERE type IN ('reads_file', 'writes_file') "
        "AND target_kind = 'cics_file' ORDER BY id",
    ):
        detail = _detail(raw)
        fd = str(target).upper()
        datasets, alternate = bound.get(fd, (set(), False))
        if detail.get("access_method") != "CICS" or not datasets:
            continue
        if file_id not in paths:
            continue
        program = programs.setdefault(file_id, _Program(name, file_id, paths[file_id]))
        program.datasets.setdefault(fd, set()).update(datasets)
        if kind == "reads_file":
            program.reads.setdefault(fd, set()).update(datasets)
        if alternate:
            program.alternate.add(fd)
        records, keys = program.cics.setdefault(fd, (set(), set()))
        records.update(str(r) for r in detail.get("records") or ())
        keys.update(str(k) for k in detail.get("keys") or ())


def _find(program: _Program, spelled: str) -> str | None:
    """The qualified name of the item *spelled* names (``A``, ``A OF B``,
    ``A(1)``), when exactly one item fits."""
    words = re.sub(r"\(.*", "", spelled).split()
    if not words:
        return None
    name, parents = words[0], [w for w in words[1:] if w not in ("OF", "IN")]
    found = [
        qualified
        for qualified, item in program.items.items()
        if item.name == name and all(f".{p}." in f".{qualified}." for p in parents)
    ]
    return found[0] if len(found) == 1 else None


def _resolve_cics(program: _Program) -> None:
    """A CICS file's records are those of the items its commands read INTO
    (or write FROM) that start a record, so a field sits where the
    dataset's layout has it; its keys are its RIDFLD items."""
    for fd, (records, keys) in program.cics.items():
        for spelled in sorted(records):
            qualified = _find(program, spelled)
            item = program.items.get(qualified or "")
            if item is not None and item.offset == 0:
                program.fd_records.setdefault(fd, set()).add(item.record)
        for spelled in sorted(keys):
            qualified = _find(program, spelled)
            if qualified is not None:
                program.cics_keys.setdefault(fd, set()).add(qualified)


#: The pictures whose bytes are digits only, as ``data_items`` spells them.
_DIGITS = re.compile(r"^S?(?:9|9\(\d+\))+(?:V(?:9|9\(\d+\))+)?$")


def _load_items(con: DbConnection, program: _Program) -> None:
    cols = set(table_columns(con, "data_items"))
    if not cols:
        return
    if "picture" in cols:
        rows = _rows(
            con,
            'SELECT qualified_name, name, record, "offset", length, is_group, usage, '
            "picture FROM data_items WHERE file_id = ?",
            (program.file_id,),
        )
    else:
        # A scan from before ``data_items.picture``: no item is known numeric.
        rows = [
            (*row, "", "")
            for row in _rows(
                con,
                'SELECT qualified_name, name, record, "offset", length, is_group '
                "FROM data_items WHERE file_id = ?",
                (program.file_id,),
            )
        ]
    for qualified, name, record, offset, length, group, usage, picture in rows:
        if offset is not None and length is not None:
            numeric = str(usage or "DISPLAY").upper() == "DISPLAY" and bool(
                _DIGITS.match(str(picture or "").upper().replace(" ", ""))
            )
            program.items[qualified] = _Item(
                name,
                record,
                offset,
                length,
                bool(group),
                numeric,
                str(usage or "DISPLAY").upper() == "DISPLAY",
            )


def _load_files(con: DbConnection, program: _Program) -> None:
    for (raw,) in _rows(
        con,
        "SELECT detail_json FROM connections "
        "WHERE type = 'file_io_manifest' AND source_file_id = ?",
        (program.file_id,),
    ):
        files = _detail(raw).get("files")
        if isinstance(files, dict):
            program.files.update({str(k): v for k, v in files.items()})


def _files_by_dd(program: _Program) -> dict[str, str]:
    """DD (or external) name -> COBOL file name, as flows name a file."""
    by_dd: dict[str, str] = {}
    for fd, spec in program.files.items():
        definition = spec.get("definition", {})
        for key in ("ddname", "physical_name"):
            if definition.get(key):
                by_dd.setdefault(str(definition[key]).upper(), fd)
    return by_dd


def _load_flows(con: DbConnection, program: _Program) -> None:
    by_dd = _files_by_dd(program)
    flows = _rows(
        con,
        "SELECT source_kind, source, target_kind, target, statement, paragraph, "
        "exact, line FROM field_flows WHERE file_id = ? ORDER BY id",
        (program.file_id,),
    )
    for source_kind, source, target_kind, target, *_ in flows:
        item, name = (target, source) if source_kind == "file" else (source, target)
        bound = by_dd.get(str(name).upper())
        if "file" in (source_kind, target_kind) and bound and item in program.items:
            program.fd_records.setdefault(bound, set()).add(program.items[item].record)
    for source_kind, source, target_kind, target, statement, _, _, line in flows:
        _load_call(program, source_kind, source, target_kind, target, statement, line)
    for _, source, _, target, statement, paragraph, exact, _ in flows:
        if statement == "REDEFINES":
            program.redefined.add(source)
            program.redefiners.setdefault(source, set()).add(target)
            if exact and source in program.items and target in program.items:
                program.overlays.setdefault(source, set()).add(target)
        elif source in program.items and target in program.items:
            if statement not in ("READ", "WRITE", "REWRITE", "READ INTO"):
                program.used.update(
                    (program.items[source].record, program.items[target].record)
                )
            if not exact and _subscripted(program, source, target, statement):
                program.subscripted.add(source)
                exact = True
            _load_move(
                program, source, target, statement, (paragraph or "") if exact else None
            )


def _call_slot(name: str) -> tuple[str, int] | None:
    """``CUSTIO#1`` -> ``("CUSTIO", 1)``: a program and an argument number."""
    program, _, number = str(name).rpartition("#")
    return (program.upper(), int(number)) if program and number.isdigit() else None


def _load_call(
    program: _Program,
    source_kind: str,
    source: str,
    target_kind: str,
    target: str,
    statement: str,
    line: int | None = None,
) -> None:
    """Note a CALL argument's items (per CALL statement: two CALLs passing
    different items in one position are two arguments), or a USING
    parameter's."""
    if statement == "CALL" and source_kind == "item" and target_kind == "call":
        slot = _call_slot(target)
        if slot is not None and source in program.items:
            sites = program.args.setdefault(slot, {})
            sites.setdefault(line, set()).add(source)
    elif statement == "PROCEDURE DIVISION USING" and source_kind == "linkage":
        slot = _call_slot(source)
        if slot is not None and target in program.items:
            program.params.setdefault(slot[1], set()).add(target)


def _subscripted(program: _Program, source: str, target: str, statement: str) -> bool:
    """An inexact MOVE from a table element: the scan marks a subscripted
    MOVE inexact (which occurrence is not known), and any occurrence's
    value is what reaches the target. A target shorter than the element
    may take a slice of it (``MOVE ID(I)(4:3) TO KEY``, a window the flow
    does not keep): no whole-field transfer, so it stays inexact."""
    return (
        statement == "MOVE"
        and len(program.occurrences(source)) > 1
        and program.items[target].length >= program.items[source].length
    )


def _load_move(
    program: _Program, source: str, target: str, statement: str, paragraph: str | None
) -> None:
    if statement == "READ INTO":
        into = program.items[target]
        for fd, records in program.fd_records.items():
            if program.items[source].record not in records:
                continue
            program.into_fields.setdefault(fd, set()).add(target)
            if into.offset == program.items[source].offset:
                program.into.setdefault(fd, set()).add(into.record)
    elif statement == "WRITE FROM":
        moved = program.items[source]
        for fd, records in program.fd_records.items():
            if program.items[target].record in records:
                # the FROM item's bytes land at the start of the FD record:
                # a field at offset N of it is at N - its own offset there
                program.written_from.setdefault(moved.record, set()).add(
                    (fd, moved.offset, moved.length)
                )
    elif statement in _CARRIES:
        program.onward.setdefault(source, set()).add(target)
        if paragraph is not None:
            program.moves.setdefault(target, []).append((source, paragraph))
    elif statement in _CHANGES:
        program.changed.setdefault(target, statement)


#: Statements that carry a field's value unchanged into another: a MOVE,
#: and a SORT or MERGE handing records through its work file (USING into
#: the SD record, GIVING out of it, RELEASE FROM and RETURN INTO).
_CARRIES = frozenset(
    {
        "MOVE",
        "MOVE CORRESPONDING",
        "SORT USING",
        "SORT GIVING",
        "MERGE USING",
        "MERGE GIVING",
        "RELEASE FROM",
        "RETURN INTO",
    }
)

#: Statements that change a field's value in place.
_CHANGES = frozenset(
    {
        "ADD",
        "SUBTRACT",
        "MULTIPLY",
        "DIVIDE",
        "COMPUTE",
        "STRING",
        "UNSTRING",
        "INSPECT",
        "INITIALIZE",
    }
)


def _include_books(con: DbConnection) -> dict[int, list[str]]:
    """Per program file, the paths of the copybooks it copies, nested ones
    included."""
    paths = dict(_rows(con, "SELECT id, path FROM files"))
    copies: dict[int, set[int]] = {}
    for source, target in _rows(
        con,
        "SELECT source_file_id, target_file_id FROM connections "
        "WHERE type = 'includes' AND target_file_id IS NOT NULL",
    ):
        copies.setdefault(source, set()).add(target)
    out: dict[int, list[str]] = {}
    for start, first in copies.items():
        seen: set[int] = set()
        todo = list(first)
        while todo:
            book = todo.pop()
            if book not in seen and book in paths:
                seen.add(book)
                todo += copies.get(book, ())
        out[start] = sorted(str(paths[b]) for b in seen)
    return out


def _include_dirs(con: DbConnection) -> dict[int, list[str]]:
    """Per program file, the folders of the copybooks it copies, nested ones
    included."""
    return {
        start: sorted({str(PurePosixPath(b).parent) for b in books})
        for start, books in _include_books(con).items()
    }


def _users(con: DbConnection) -> dict[str, tuple[list[str], list[str]]]:
    """Per dataset, the programs that read it and the ones that write it."""
    out: dict[str, tuple[list[str], list[str]]] = {}
    for kind, name, target, raw in _rows(
        con,
        "SELECT type, source_name, target_name, detail_json FROM connections "
        "WHERE type IN (?, ?) ORDER BY source_name",
        (_READS, _WRITES),
    ):
        dataset = dataset_name(target)
        if dataset is None:
            continue
        # a dataset the step creates (DISP=NEW) holds nothing to read
        # before the program writes it: an output, not an input to make
        created = _detail(raw).get("dd_category") == "creates_dataset"
        users = out.setdefault(dataset, ([], []))[kind == _WRITES or created]
        if name not in users:
            users.append(name)
    return out


def _gdg_bases(con: DbConnection) -> set[str]:
    """The datasets programs read or write by GDG generation."""
    out: set[str] = set()
    for (name,) in _rows(
        con,
        "SELECT DISTINCT target_name FROM connections WHERE type IN (?, ?)",
        (_READS, _WRITES),
    ):
        ref = jcl_api.gdg_reference(str(name or "").strip().upper())
        if ref is not None:
            out.add(ref.base)
    return out


def _writing_steps(con: DbConnection) -> dict[str, list[str]]:
    """Per dataset, the job steps running a utility that write it, as
    ``job JOB (PROGRAM)``."""
    out: dict[str, list[str]] = {}
    for name, job, program in _rows(
        con,
        "SELECT DISTINCT dataset, job, program FROM dataset_touches "
        "WHERE mode IN ('write', 'update') AND program NOT IN "
        "(SELECT source_name FROM connections WHERE type = ?) ORDER BY job, program",
        (_WRITES,),
    ):
        dataset = dataset_name(name or "")
        if dataset:
            out.setdefault(dataset, []).append(f"job {job} ({program})")
    return out


def _candidates(
    programs: dict[int, _Program], dataset: str, readers: list[str]
) -> Iterator[tuple[_Program, str, str]]:
    reader_names = set(readers)
    for program in sorted(programs.values(), key=lambda p: (p.name, p.path)):
        if program.name not in reader_names:
            continue
        # Only a file the program reads the dataset through: one it writes
        # the same dataset through elsewhere has the writer's record.
        for fd, datasets in sorted(program.reads.items()):
            record = program.record_for(fd) if dataset in datasets else None
            if record is not None:
                yield program, fd, record


def _key_item(programs: dict[int, _Program], dataset: str) -> _Item | None:
    for program in sorted(programs.values(), key=lambda p: (p.name, p.path)):
        for fd, datasets in sorted(program.datasets.items()):
            found = program.key_item(fd) if dataset in datasets else None
            if found is not None:
                return found
    return None


def _key_text(programs: dict[int, _Program], dataset: str) -> bool:
    for program in sorted(programs.values(), key=lambda p: (p.name, p.path)):
        for fd, datasets in sorted(program.datasets.items()):
            item = program.key_item(fd) if dataset in datasets else None
            if item is not None:
                return program.stored_as_display(item)
    return True


def _key(programs: dict[int, _Program], dataset: str) -> tuple[int, int] | None:
    item = _key_item(programs, dataset)
    return (item.offset, item.length) if item is not None else None


def _unique_keys(programs: dict[int, _Program], dataset: str) -> set[tuple[int, int]]:
    """The unique alternate keys any program declares on *dataset*."""
    found: set[tuple[int, int]] = set()
    for program in programs.values():
        for fd, datasets in program.datasets.items():
            if dataset in datasets:
                found |= {(i.offset, i.length) for i in program.unique_alternates(fd)}
    return found


def _layouts(con: DbConnection, programs: dict[int, _Program], plan: Plan) -> None:
    dirs = _include_dirs(con)
    steps = _writing_steps(con)
    gdgs = _gdg_bases(con)
    for dataset, (readers, writers) in sorted(_users(con).items()):
        if not readers:
            continue
        found = sorted(
            _candidates(programs, dataset, readers),
            key=lambda c: (-c[0].named_fields(c[2]), c[0].name, c[0].path, c[1]),
        )
        if not found:
            plan.skipped.append(
                (dataset, f"no record of {', '.join(readers)} was found for it")
            )
            continue
        program, fd, record = found[0]
        _note_other_lengths(plan, dataset, found)
        unique = _unique_keys(programs, dataset)
        if unique:
            plan.unique.setdefault(dataset, set()).update(unique)
        thin = program.block(fd, record)
        if thin is not None:
            plan.skipped.append((dataset, thin))
            continue
        plan.layouts.append(
            Layout(
                dataset=dataset,
                program=program.name,
                path=program.path,
                fd=fd,
                record=record,
                length=program.record_length(record),
                lrecl=program.fd_length(fd),
                dirs=dirs.get(program.file_id, []),
                key=_key(programs, dataset),
                key_text=_key_text(programs, dataset),
                readers=readers,
                writers=writers + steps.get(dataset, []),
                gdg=dataset in gdgs,
            )
        )


def _note_other_lengths(
    plan: Plan, dataset: str, found: list[tuple[_Program, str, str]]
) -> None:
    """A note when another reader of *dataset* has a record of another
    length than the one generated from (``found[0]``): one of the programs,
    or the JCL binding them, is wrong, and that program cannot read the
    file written."""
    program, fd, record = found[0]
    length = program.fd_length(fd)
    others = sorted(
        {
            f"{other.name} ({other_record}, {other.fd_length(other_fd)} bytes)"
            for other, other_fd, other_record in found[1:]
            if other.fd_length(other_fd) != length
        }
    )
    if others:
        plan.notes.append(
            f"{dataset}: written from {program.name}'s {record} ({length} bytes);"
            f" also read as {', '.join(others)}: check the programs or the JCL"
        )


def _sources(
    program: _Program, target: str, hops: int = MAX_HOPS
) -> Iterator[tuple[str, str]]:
    """The fields of a file's record whose value reaches *target* through
    MOVEs unchanged, with the paragraph of the last one."""
    for source, paragraph, changed in _moved_from(program, target, hops):
        if not changed:
            yield source, paragraph


def _moved_from(
    program: _Program, target: str, hops: int = MAX_HOPS, changed: str | None = None
) -> Iterator[tuple[str, str, str]]:
    """:func:`_sources`, each with the first field on the way that a
    statement other than MOVE changes (``""`` for none), as
    ``"WS-HOLD (ADD)"``; *target* itself counts (``MOVE TXN-ID TO KEY-ID``
    then ``ADD 1 TO KEY-ID``)."""
    if changed is None:
        statement = program.changed.get(target)
        item = program.items.get(target)
        changed = f"{item.name if item else target} ({statement})" if statement else ""
    for source, paragraph in program.moves.get(target, ()):
        statement = program.changed.get(source)
        via = changed or (
            f"{program.items[source].name} ({statement})" if statement else ""
        )
        if program.file_of(program.items[source].record):
            # READ S, ADD 1 TO S-ID, MOVE S-ID TO K-ID: the record's own
            # field changed after the READ counts too
            yield source, paragraph, via
        elif hops > 1:
            for found, _, why in _moved_from(program, source, hops - 1, via):
                yield found, paragraph, why


def _key_fields(program: _Program, fd: str) -> Iterator[tuple[str, _Item]]:
    """The fields of *fd*'s RECORD KEY, and each ALTERNATE RECORD KEY
    (`READ f KEY IS alt` finds a record by the value moved into it)."""
    key = program.key(fd)
    if key is None:
        return
    alternates = {(i.record, i.offset, i.length) for i in program.alternates(fd)}
    for qualified, item in program.items.items():
        if (item.record, item.offset, item.length) in alternates:
            yield qualified, item
            continue
        inside = key[0] <= item.offset and item.offset + item.length <= sum(key)
        if (
            inside
            and not item.is_group
            and item.record in program.fd_records.get(fd, ())
        ):
            yield qualified, item


def _program_links(program: _Program) -> Iterator[Link]:
    for fd, datasets in sorted(program.datasets.items()):
        for qualified, target in _key_fields(program, fd):
            for source_name, paragraph, changed in _moved_from(program, qualified):
                source = program.items[source_name]
                where = f" in {paragraph}" if paragraph else ""
                why = (
                    f"{program.name} moves {source.name} to {target.name}, "
                    f"the key of {fd}{where}"
                )
                offsets = (
                    program.occurrences(source_name)
                    if source_name in program.subscripted
                    else [source.offset]
                )
                for held in program.file_of(source.record):
                    for one in sorted(program.datasets[held]):
                        for other in sorted(datasets):
                            if not program.together(held, one, fd, other):
                                continue
                            for offset in offsets:
                                yield Link(
                                    Column(one, offset, source.length),
                                    Column(other, target.offset, target.length),
                                    why,
                                    changed,
                                )


def _argument_base(program: _Program, items: set[str]) -> _Item | None:
    """The item a CALL argument names: the group all its items are in."""
    names = [name.split(".") for name in items]
    common: list[str] = []
    for parts in zip(*names, strict=False):
        if len(set(parts)) != 1:
            break
        common.append(parts[0])
    return program.items.get(".".join(common)) if common else None


def _passed_in(
    callee: _Program, linkage: str, callers: list[_Program]
) -> Iterator[tuple[_Program, str]]:
    """The caller items over the bytes of the parameter item *linkage*: a
    CALL USING passes the argument by reference, so a field at offset N of
    the parameter is the field at offset N of the argument."""
    item = callee.items[linkage]
    for number, names in callee.params.items():
        param = _argument_base(callee, names)
        if param is None or item.record != param.record:
            continue
        relative = item.offset - param.offset
        for caller in callers:
            sites = caller.args.get((callee.name.upper(), number), {})
            for _, arg_items in sorted(sites.items(), key=lambda s: s[0] or 0):
                arg = _argument_base(caller, arg_items)
                if arg is None:
                    continue
                for name, other in caller.items.items():
                    if (
                        other.record == arg.record
                        and other.offset == arg.offset + relative
                        and other.length == item.length
                        and not other.is_group
                    ):
                        yield caller, name


def _call_links(programs: dict[int, _Program]) -> Iterator[Link]:
    """A key the program reads by a value its caller passed in (an I/O
    module: ``MOVE LK-KEY TO CUST-ID``, ``READ CUSTF``): the caller's field
    moved into that argument holds values of the key."""
    calling = [p for p in programs.values() if p.args]
    for callee in sorted(programs.values(), key=lambda p: (p.name, p.path)):
        if not callee.params:
            continue
        callers = [
            p for p in calling if any(n == callee.name.upper() for n, _ in p.args)
        ]
        for fd, datasets in sorted(callee.datasets.items()):
            for qualified, target in _key_fields(callee, fd):
                reached = _reached_changes(callee, qualified)
                for linkage, changed in sorted(reached.items()):
                    for caller, arg in _passed_in(callee, linkage, callers):
                        yield from _caller_links(
                            caller, arg, (callee, fd, datasets, target), changed
                        )


def _reached_changes(
    program: _Program, target: str, hops: int = MAX_HOPS
) -> dict[str, str]:
    """Every item whose value reaches *target* through MOVEs, *target*
    itself included, each with the first field on its way to *target* that a statement other than MOVE changes (``""`` for none, as
    :func:`_moved_from`): ``MOVE LK-KEY TO CUST-ID`` then ``ADD 1 TO
    CUST-ID`` changes what LK-KEY carries. An unchanged way wins."""

    def mark(name: str) -> str:
        statement = program.changed.get(name)
        item = program.items.get(name)
        return f"{item.name if item else name} ({statement})" if statement else ""

    found = {target: mark(target)}
    todo = [target]
    for _ in range(hops):
        step: list[str] = []
        for name in todo:
            for source, _ in program.moves.get(name, ()):
                via = found[name] or mark(source)
                if source not in found or (found[source] and not via):
                    found[source] = via
                    step.append(source)
        todo = step
    return found


def _caller_links(
    caller: _Program,
    arg: str,
    called: tuple[_Program, str, set[str], _Item],
    callee_changed: str = "",
) -> Iterator[Link]:
    """The links of a key *called* (callee, its file, that file's datasets,
    the key field) reads by the value *caller* passes as *arg*; a value
    changed in either program is a changed link."""
    callee, fd, datasets, target = called
    for source_name, paragraph, caller_changed in _moved_from(caller, arg):
        changed = caller_changed or callee_changed
        source = caller.items[source_name]
        where = f" in {paragraph}" if paragraph else ""
        why = (
            f"{caller.name} moves {source.name} to {caller.items[arg].name}{where}, "
            f"passed to {callee.name}, which moves it to {target.name}, "
            f"the key of {fd}"
        )
        for held in caller.file_of(source.record):
            for one in sorted(caller.datasets[held]):
                mine = caller.runs.get(held, {}).get(one, set())
                for other in sorted(datasets):
                    theirs = callee.runs.get(fd, {}).get(other, set())
                    if mine and theirs and not mine & theirs:
                        continue
                    yield Link(
                        Column(one, source.offset, source.length),
                        Column(other, target.offset, target.length),
                        why,
                        changed,
                    )


def _held_columns(
    program: _Program, source: _Item, skip: str | None = None
) -> Iterator[tuple[str, str, Column]]:
    """``(file, dataset, column)`` for each dataset whose data *source*'s
    record holds, other than through file *skip*."""
    for held in program.file_of(source.record):
        if held == skip:
            continue
        for one in sorted(program.datasets[held]):
            yield held, one, Column(one, source.offset, source.length)


def _aliases(program: _Program, qualified: str) -> list[str]:
    """*qualified* and the items over the same bytes of its record (one
    that REDEFINES it, or that it redefines), or over exactly its bytes in
    another (an ``01`` REDEFINES)."""
    item = program.items[qualified]
    return sorted(
        {
            name
            for name, other in program.items.items()
            if other.record == item.record
            and (other.offset, other.length) == (item.offset, item.length)
        }
        | program.overlays.get(qualified, set())
    )


def _ridfld_sources(
    program: _Program, fd: str, qualified: str
) -> Iterator[tuple[_Item, str]]:
    """The fields of another file's record that the RIDFLD *qualified* of
    *fd* holds: itself when it is one, else those moved into it (or into
    an item over its bytes); each with why."""
    target = program.items[qualified]
    if any(held != fd for held in program.file_of(target.record)):
        yield target, f"reads {fd} by {target.name}"
        return
    for alias in _aliases(program, qualified):
        for source_name, paragraph in _sources(program, alias):
            source = program.items[source_name]
            where = f" in {paragraph}" if paragraph else ""
            yield (
                source,
                f"moves {source.name} to {program.items[alias].name}, "
                f"the RIDFLD of {fd}{where}",
            )


def _cics_links(program: _Program, keys: dict[str, tuple[int, int]]) -> Iterator[Link]:
    """A field of another file's record that reaches the RIDFLD of a CICS
    command (moved into it, or named by it) holds values of that file's
    key, when the RIDFLD is as long as the whole key."""
    for fd, qualifieds in sorted(program.cics_keys.items()):
        if fd in program.alternate:
            continue
        for qualified in sorted(qualifieds):
            length = program.items[qualified].length
            for source, why in _ridfld_sources(program, fd, qualified):
                for dataset in sorted(program.datasets[fd]):
                    key = keys.get(dataset)
                    if key is None or key[1] != length:
                        continue
                    for _, _, column in _held_columns(program, source, skip=fd):
                        yield Link(
                            column,
                            Column(dataset, key[0], key[1]),
                            f"{program.name} {why}",
                        )


def _links(programs: dict[int, _Program], plan: Plan) -> None:
    made = {layout.dataset for layout in plan.layouts}
    keys = {layout.dataset: layout.key for layout in plan.layouts if layout.key}
    seen: set[tuple[Column, Column]] = set()
    found: list[Link] = []
    for program in sorted(programs.values(), key=lambda p: (p.name, p.path)):
        found += [*_program_links(program), *_cics_links(program, keys)]
    found += list(_call_links(programs))
    # An unchanged link wins over a changed one for the same pair, whichever
    # program gave it (the sort is stable, so program order stays).
    for link in sorted(found, key=lambda one: bool(one.changed)):
        pair = (link.source, link.target)
        same = link.source.dataset == link.target.dataset
        if same or pair in seen or not {pair[0].dataset, pair[1].dataset} <= made:
            continue
        seen.add(pair)
        plan.links.append(link)
    _same_record_links(plan, seen)
    _carried_links(programs, plan, seen)


def _same_record_links(plan: Plan, seen: set[tuple[Column, Column]]) -> None:
    """A dataset with the same record as a linked one (CardDemo's
    DALYTRAN.PS.INIT and TRANSACT.DALY are both TRAN-RECORD) holds the same
    values in its fields: its field takes the link the other's has, unless
    it has one there of its own.

    Only a record that is demonstrably one record counts: both datasets'
    layouts come from one program, or both programs take the 01 from the
    same copybook file (neither declares it itself). Two programs that each
    declare their own TRAN-RECORD of one length, or COPY two different
    books declaring it, share nothing."""
    twins: dict[tuple[str, int], list[str]] = {}
    for lay in plan.layouts:
        twins.setdefault((lay.record, lay.length), []).append(lay.dataset)
    texts: dict[str, str | None] = {}
    books = {lay.dataset: _record_book(plan, lay, texts) for lay in plan.layouts}
    programs = {lay.dataset: lay.path for lay in plan.layouts}
    by_dataset = {lay.dataset: (lay.record, lay.length) for lay in plan.layouts}
    # A twin with a link at that offset to a file of the target's record
    # has one of its own; a link to a file of another record (TRANTYPE
    # beside TRANCATG) is added.
    kind = {lay.dataset: (lay.record, lay.length) for lay in plan.layouts}
    linked = {
        (link.source.dataset, link.source.offset, kind.get(link.target.dataset))
        for link in plan.links
    }
    for link in list(plan.links):
        source = link.source
        for twin in twins.get(by_dataset.get(source.dataset, ("", 0)), []):
            if twin in (source.dataset, link.target.dataset):
                continue
            book = books.get(twin)
            if programs.get(twin) != programs.get(source.dataset) and (
                book is None or book != books.get(source.dataset)
            ):
                continue  # two records of one name, not one record
            if (twin, source.offset, kind.get(link.target.dataset)) in linked:
                continue
            column = Column(twin, source.offset, source.length)
            if (column, link.target) in seen:
                continue
            seen.add((column, link.target))
            linked.add((twin, source.offset, kind.get(link.target.dataset)))
            plan.links.append(
                Link(
                    column,
                    link.target,
                    f"{link.why} (the same record as {source.dataset})",
                    link.changed,
                )
            )


def _carries(program: _Program) -> Iterator[tuple[Column, Column, str]]:
    """``(read column, written column, why)`` for each MOVE of a field of a
    record the program reads to a field (as long) of a record it writes:
    the value is carried from one file to the next (CBTRN02C moves
    DALYTRAN-TYPE-CD to TRAN-TYPE-CD of the TRANSACT file it writes)."""
    for target, sources in sorted(program.moves.items()):
        item = program.items[target]
        record = item.record
        written = sorted(
            {(fd, 0) for fd in program.file_of(record) if not program.reads.get(fd)}
            | {
                (fd, start)
                for fd, start, length in program.written_from.get(record, ())
                if not program.reads.get(fd)
                and start <= item.offset
                and item.offset + item.length <= start + length
            }
        )
        if not written:
            continue
        for source_name, _ in sources:
            source = program.items[source_name]
            if source.length != item.length or source.is_group != item.is_group:
                continue
            why = f"{program.name} moves {source.name} to {item.name}"
            for fd, shift in written:
                for out in sorted(program.datasets.get(fd, ())):
                    for held in program.file_of(source.record):
                        for one in sorted(program.reads.get(held, ())):
                            if not program.together(held, one, fd, out):
                                continue  # two jobs' bindings, no one run
                            yield (
                                Column(one, source.offset, source.length),
                                Column(out, item.offset - shift, item.length),
                                why,
                            )


def _carried_links(
    programs: dict[int, _Program], plan: Plan, seen: set[tuple[Column, Column]]
) -> None:
    """A field whose value a program carries into a written file's field
    takes the link that field has: the next program reading the written
    file looks its value up (POSTTRAN writes DALYTRAN's type into TRANSACT,
    TRANREPT reads TRANTYPE by it)."""
    made = {layout.dataset for layout in plan.layouts}
    carries = [
        carry
        for program in sorted(programs.values(), key=lambda p: (p.name, p.path))
        for carry in _carries(program)
        if carry[0].dataset in made and carry[0].dataset != carry[1].dataset
    ]
    for _ in range(MAX_HOPS):
        by_source: dict[Column, list[Link]] = {}
        for link in plan.links:
            by_source.setdefault(link.source, []).append(link)
        added = False
        for read, written, why in carries:
            for link in by_source.get(written, []):
                if (read, link.target) in seen or read.dataset == link.target.dataset:
                    continue
                seen.add((read, link.target))
                plan.links.append(
                    Link(read, link.target, f"{why}, and {link.why}", link.changed)
                )
                added = True
        if not added:
            return


def _record_book(
    plan: Plan, layout: Layout, texts: dict[str, str | None]
) -> str | None:
    """The copybook *layout*'s 01 record comes from: the one copybook its
    program copies that declares it, when the program's own source does not
    (an unreadable source, no such copybook or several give None)."""
    own = _text(plan, layout.path, texts)
    record = layout.record.split(".")[0]  # a group read INTO: its 01
    if own is None or _declares_record(own, record):
        return None
    books = [
        book
        for book in plan.copybooks.get(layout.path, [])
        if (text := _text(plan, book, texts)) is not None
        and _declares_record(text, record)
    ]
    # two books declaring it (one COPY in an inactive >>IF branch, say):
    # which one the program uses is not known, so it shares with nobody
    return books[0] if len(books) == 1 else None


def _text(plan: Plan, path: str, texts: dict[str, str | None]) -> str | None:
    if path not in texts:
        try:
            texts[path] = decode((plan.root / path).read_bytes())
        except OSError:
            texts[path] = None
    return texts[path]


#: Columns 1-6 of a fixed-format line: a sequence number or blanks.
_SEQUENCE_AREA = re.compile(r"[0-9 ]{6}")
#: ``>>SOURCE [FORMAT] [IS] FREE|FIXED`` and ``$SET SOURCEFORMAT"FREE"``.
_FORMAT_DIRECTIVE = re.compile(
    r">>\s*SOURCE\s+(?:FORMAT\s+)?(?:IS\s+)?(FREE|FIXED)\b"
    r"|\$SET\s+SOURCEFORMAT\s*\(?\s*[\"']?(FREE|FIXED)",
    re.IGNORECASE,
)


def _declares_record(text: str, record: str) -> bool:
    """Whether active (uncommented) source *text* declares ``01 record``,
    the name on the level's line or a later one: the words of the active
    lines are read in order, so the check is linear in the text. A
    fixed-format line counts from column 8 to 72 (no sequence number or
    tag); after ``>>SOURCE FORMAT FREE`` a line counts whole."""
    from lucille.core.lines import split_source_lines

    wanted = record.upper()
    previous = ""
    free = False
    for line in split_source_lines(text):
        if not free and line[6:7] in ("*", "/"):
            continue  # a fixed-format comment
        code = line.split("*>", 1)[0]  # a ``*>`` comment, a directive in it too
        directive = _FORMAT_DIRECTIVE.search(code)
        if directive:
            free = (directive.group(1) or directive.group(2)).upper() == "FREE"
            continue
        if not free and len(code) > 6 and _SEQUENCE_AREA.fullmatch(code[:6]):
            code = code[7:72]  # past the sequence and indicator
        for word in code.upper().split():
            if previous in ("01", "1") and word.rstrip(".") == wanted:
                return True
            previous = word
    return False


def _numeric_reach(program: _Program, start: str) -> _Item | None:
    """The numeric item of *start*'s length its value is moved to, at most
    ``MAX_HOPS`` MOVEs (each to an item of that length) away."""
    length = program.items[start].length
    seen, todo = {start}, [start]
    for _ in range(MAX_HOPS):
        step = []
        for name in todo:
            for target in sorted(program.onward.get(name, ())):
                item = program.items[target]
                if target in seen or item.length != length or item.is_group:
                    continue
                if item.numeric:
                    return item
                seen.add(target)
                step.append(target)
        todo = step
    return None


def _program_digits(program: _Program, made: set[str]) -> Iterator[tuple[Column, str]]:
    for qualified in sorted(program.onward):
        item = program.items[qualified]
        if item.is_group or item.numeric or not program.file_of(item.record):
            continue
        reached = _numeric_reach(program, qualified)
        if reached is None:
            continue
        why = f"{program.name} moves {item.name} to the numeric {reached.name}"
        for _, dataset, column in _held_columns(program, item):
            if dataset in made:
                yield column, why


def _keys_fed_digits(program: _Program, made: set[str]) -> Iterator[tuple[Column, str]]:
    """A text key field a numeric DISPLAY field of another file is moved
    into (``MOVE TXN-PROD (9(6)) TO PROD-CODE (X(6))``): the key holds
    those digits, so the two can share values."""
    for fd, datasets in sorted(program.datasets.items()):
        for qualified, target in _key_fields(program, fd):
            if target.numeric or not target.display or target.is_group:
                continue
            for source_name, _ in _sources(program, qualified):
                source = program.items[source_name]
                if not (source.numeric and source.length == target.length):
                    continue
                why = f"{program.name} moves the numeric {source.name} to {target.name}"
                for dataset in sorted(datasets & made):
                    yield Column(dataset, target.offset, target.length), why


def _digits(programs: dict[int, _Program], plan: Plan) -> None:
    """The columns that hold digits only (module doc), and every column
    linked to one, which takes its values."""
    made = {layout.dataset for layout in plan.layouts}
    for program in sorted(programs.values(), key=lambda p: (p.name, p.path)):
        for column, why in _program_digits(program, made):
            plan.digits.setdefault(column, why)
        for column, why in _keys_fed_digits(program, made):
            plan.digits.setdefault(column, why)
    grew = True
    while grew:
        grew = False
        for link in plan.links:
            for one, other in ((link.source, link.target), (link.target, link.source)):
                if one in plan.digits and other not in plan.digits:
                    plan.digits[other] = f"takes the values of {one.dataset}"
                    grew = True


_JCL_JOB_CARD = re.compile(r"^//([A-Z@#$][A-Z0-9@#$]{0,7})\s+JOB(?:\s|$)", re.I)
_JCL_EXEC_CARD = re.compile(r"^//([A-Z@#$][A-Z0-9@#$]{0,7})?\s+EXEC\b", re.I)


def _step_texts(
    text: str,
) -> tuple[dict[tuple[str, str], str], dict[str, list[str]]]:
    """Slice a JCL member into per-``(job, step)`` card blocks (cols 1-72),
    comment cards (``//*``) left out."""
    from lucille.core.lines import split_source_lines

    by_job_step: dict[tuple[str, str], list[str]] = {}
    by_step: dict[str, list[str]] = {}
    cur_job = ""
    cur_step: str | None = None
    for raw in split_source_lines(text):
        card = raw[:72]
        if card.startswith("//*"):
            # A comment card: a REPRO it mentions is not one the step runs.
            continue
        if m := _JCL_JOB_CARD.match(card):
            cur_job = m.group(1).upper()
            cur_step = None
            continue
        if m := _JCL_EXEC_CARD.match(card):
            cur_step = (m.group(1) or "").upper()
        if cur_step is not None:
            by_job_step.setdefault((cur_job, cur_step), []).append(card)
            by_step.setdefault(cur_step, []).append(card)
    return (
        {k: "\n".join(lines) for k, lines in by_job_step.items()},
        {k: ["\n".join(lines)] for k, lines in by_step.items()},
    )


def _step_code(
    by_job_step: dict[tuple[str, str], str],
    by_step: dict[str, list[str]],
    job: str,
    step: str,
) -> str:
    job_key, step_key = job.upper(), step.upper()
    if (job_key, step_key) in by_job_step:
        return by_job_step[(job_key, step_key)]
    outer = step_key.split(".", 1)[0]
    if (job_key, outer) in by_job_step:
        return by_job_step[(job_key, outer)]
    if step_key in by_step:
        return by_step[step_key][0]
    if outer in by_step:
        return by_step[outer][0]
    return ""


def _repro_pairs(con: DbConnection, root: Path) -> Iterator[tuple[str, str, str]]:
    """``(job, flat dataset, loaded dataset)`` for each REPRO a job's IDCAMS
    step runs between two of its DDs."""
    touches: dict[tuple[int, str, str], dict[str, str]] = {}
    for file_id, job, step, ddname, dataset in _rows(
        con,
        "SELECT file_id, job, step, ddname, dataset FROM dataset_touches "
        "WHERE program = 'IDCAMS' ORDER BY id",
    ):
        clean = dataset_name(dataset or "")
        if clean and ddname:
            touches.setdefault((file_id, str(job), str(step or "")), {})[
                str(ddname).upper()
            ] = clean
    paths = dict(_rows(con, "SELECT id, path FROM files"))
    parsed_files: dict[
        int, tuple[dict[tuple[str, str], str], dict[str, list[str]]]
    ] = {}
    for (file_id, job, step), dds in sorted(touches.items()):
        if file_id not in parsed_files:
            try:
                text = decode((root / paths[file_id]).read_bytes())
            except (OSError, KeyError):
                continue
            parsed_files[file_id] = _step_texts(text)
        by_job_step, by_step = parsed_files[file_id]
        code = _step_code(by_job_step, by_step, job, step)
        for infile, outfile in _REPRO.findall(code):
            source, target = dds.get(infile.upper()), dds.get(outfile.upper())
            if source and target and source != target:
                yield job, source, target


def _loads(con: DbConnection, plan: Plan) -> None:
    by_name = {layout.dataset: layout for layout in plan.layouts}
    # A flat dataset a step of the checkout writes is made there, not
    # uploaded. One a step only updates (read and written in place) must be
    # there first, so it still is the file to generate and load from.
    # A DB2 unload (DSNTIAUL) does not count: it copies tables the
    # generated data does not fill, so the flat file is still the one to
    # upload and load.
    made = {
        dataset_name(name or "")
        for (name,) in _rows(
            con,
            "SELECT DISTINCT dataset FROM dataset_touches WHERE mode = 'write'"
            " AND UPPER(COALESCE(program, '')) NOT IN ('DSNTIAUL', 'DSNUTILB')",
        )
    }
    for job, source, target in _repro_pairs(con, plan.root):
        layout = by_name.get(target)
        if layout is None or layout.load_from or source in by_name or source in made:
            continue
        layout.load_from, layout.load_job = source, job
        # The load is how the generated file gets there, not another writer.
        loader = f"job {job} (IDCAMS)"
        layout.writers = [w for w in layout.writers if w != loader]


def repo_root(con: DbConnection) -> Path:
    rows = _rows(con, "SELECT repo_root FROM scans ORDER BY id DESC LIMIT 1")
    return Path(rows[0][0]) if rows and rows[0][0] else Path()


def load(con: DbConnection, root: Path | None = None) -> Plan:
    """The plan for the scan in *con*; *root* is the repository (default:
    the one the scan recorded)."""
    plan = Plan(root=root or repo_root(con))
    programs = _load_programs(con)
    _layouts(con, programs, plan)
    paths = dict(_rows(con, "SELECT id, path FROM files"))
    plan.copybooks = {
        str(paths[start]): books
        for start, books in _include_books(con).items()
        if start in paths
    }
    _links(programs, plan)
    _digits(programs, plan)
    _loads(con, plan)
    plan.paths = alternate_paths(con)
    for base, span in unique_indexes(con):
        plan.unique.setdefault(base, set()).add(span)
    return plan


def unique_indexes(con: DbConnection) -> list[tuple[str, tuple[int, int]]]:
    """``(base cluster, (offset, length))`` of each alternate index an
    IDCAMS ``DEFINE AIX ... UNIQUEKEY`` defines with ``KEYS``."""
    relations = _relations(con)
    found = []
    for name, raw in _rows(
        con,
        "SELECT target_name, detail_json FROM connections WHERE type = "
        "'names_dataset' AND detail_json LIKE '%\"keys\"%' ORDER BY id",
    ):
        detail = _detail(raw)
        aix, pair = dataset_name(str(name or "")), detail.get("keys")
        base = relations.get(aix or "")
        if base and detail.get("unique") and isinstance(pair, list) and len(pair) == 2:
            length, offset = (int(value) for value in pair)
            found.append((base, (offset, length)))
    return found


def alternate_paths(con: DbConnection) -> list[AlternatePath]:
    """Each path the scan saw defined over an alternate index whose
    ``DEFINE AIX`` gives its keys (``names_dataset`` rows: the PATH's
    ``relate`` is the AIX, the AIX's is the base cluster), by path name."""
    relations = _relations(con)
    keys: dict[str, tuple[int, int, bool]] = {}
    for name, raw in _rows(
        con,
        "SELECT target_name, detail_json FROM connections WHERE type = "
        "'names_dataset' AND detail_json LIKE '%\"keys\"%' ORDER BY id",
    ):
        detail = _detail(raw)
        entry, pair = dataset_name(str(name or "")), detail.get("keys")
        if entry and isinstance(pair, list) and len(pair) == 2:
            length, offset = (int(value) for value in pair)
            keys.setdefault(entry, (offset, length, bool(detail.get("unique"))))
    found = []
    for path, aix in sorted(relations.items()):
        base = relations.get(aix)
        if aix in keys and base and path not in keys:
            offset, length, unique = keys[aix]
            found.append(AlternatePath(path, base, offset, length, unique))
    return found
