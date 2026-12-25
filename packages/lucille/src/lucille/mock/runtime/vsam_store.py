"""SQLite-backed VSAM KSDS & duplicate-key AIX store (`lucille.mock.runtime`).

Provides key-ordered storage for indexed VSAM KSDS datasets and alternate
indexes (including non-unique duplicate-key AIX paths) using stdlib ``sqlite3``.
Supports staging from fixed-length record files (``FROM``), unloading in
primary-key or AIX-key order (``EXPECT FILE`` / ``SAVE FILE``), authentic
COBOL/VSAM two-character ``FILE STATUS`` codes (``"00"``, ``"02"``, ``"10"``,
``"22"``, ``"23"``, ``"41"``-``"49"``), and Phase 2 broker dispatch via
:class:`VsamBrokerHandler`.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lucille.mock.runtime._ebcdic import EBCDIC_TABLE
from lucille.mock.runtime.broker import BrokerRequest, BrokerResponse

_READ_MODES = frozenset({"INPUT", "I-O"})
_WRITE_MODES = frozenset({"OUTPUT", "I-O", "EXTEND"})
_START_OPS = frozenset({"=", ">=", ">", "<=", "<"})
_DESC_OPS = frozenset({"<=", "<"})


@dataclass(frozen=True)
class VsamKeySpec:
    """One primary or alternate key slice inside a fixed-length VSAM record."""

    name: str
    offset: int
    length: int
    duplicates: bool = False

    def extract(self, record: bytes) -> bytes:
        return record[self.offset : self.offset + self.length]


@dataclass(frozen=True)
class VsamFileSpec:
    """Definition of one VSAM KSDS file and its alternate indexes."""

    name: str
    record_length: int
    primary_key: VsamKeySpec
    alternate_keys: tuple[VsamKeySpec, ...] = ()

    def key_spec(self, key_name: str | None) -> VsamKeySpec | None:
        if key_name is None:
            return self.primary_key
        upper = key_name.upper()
        if upper == self.primary_key.name.upper():
            return self.primary_key
        for alt in self.alternate_keys:
            if alt.name.upper() == upper:
                return alt
        return None


@dataclass(frozen=True)
class VsamResult:
    """Outcome of one VSAM operation (COBOL FILE STATUS + optional record)."""

    status: str
    record: bytes | None = None
    message: str = ""


#: One record in a key's order: (key value, primary key, arrival sequence).
_Entry = tuple[bytes, bytes, int]


@dataclass
class _CursorPos:
    """Active sequential browse position for one open VSAM file.

    The position is a place in the key's order, not an index into a list
    read when the browse began: each read looks the next record up among
    the rows as they are now, so a record written, rewritten or deleted
    during the browse is met (or not) where its key puts it."""

    key_name: str | None  # None -> primary key, else uppercase AIX key name
    #: Where the browse stands in the key's order; None is before the first.
    at: tuple[bytes, int] | None = None
    #: True after OPEN / START: the next read returns the record at `at`
    #: itself (or the nearest one that way), not the one beyond it.
    inclusive: bool = True


_PRINTABLE = frozenset(range(0x20, 0x7F))


def _reads_as_text(key: bytes) -> bool:
    """*key* reads as text: printable ASCII, then at most one trailing run
    of LOW-VALUES or of HIGH-VALUES (``'B'`` + LOW-VALUES, a generic start).
    A key whose type is unknown cannot be told apart from a binary one that
    happens to look like this; LOW or HIGH-VALUES anywhere else make it
    binary."""
    body = key.rstrip(b"\x00")
    if len(body) == len(key):
        body = key.rstrip(b"\xff")
    return all(byte in _PRINTABLE for byte in body)


def ebcdic_order(key: bytes, *, text: bool = False) -> bytes:
    """*key* as it sorts under CICS: the records hold the program's text in
    ASCII, but a KSDS on z/OS is in EBCDIC (code page 037) order, where
    letters come before digits. A key that reads as text (*text* when its
    field is known to be character, else :func:`_reads_as_text`) is turned
    into its EBCDIC bytes (X'00' and X'FF' stay lowest and highest); any
    other key (packed or binary, whose bytes are the same on both) keeps its
    bytes. It orders keys only: a text key and a binary key can sort alike
    (``A`` and ``\\xC1``), so key equality is always tested on the raw
    bytes."""
    if text or _reads_as_text(key):
        return key.translate(EBCDIC_TABLE)
    return key


def ebcdic_text(text: str) -> bytes:
    """*text* (a Python string of the program's Latin-1 characters, as the
    SQL engine holds it) as EBCDIC bytes, HIGH-VALUES (U+00FF) kept X'FF'."""
    return text.encode("latin-1", errors="replace").translate(EBCDIC_TABLE)


def _order_key(key: bytes) -> bytes:
    """*key*'s place in a KSDS: its EBCDIC order, then its raw bytes, so two
    keys that sort alike (text ``A`` and a staged ``\\xC1``) stay two keys.
    A generic search compares the first bytes only, the EBCDIC part."""
    return ebcdic_order(key) + b"\x00" + key


def _fit_record(record: bytes, length: int) -> bytes:
    if len(record) == length:
        return record
    if len(record) < length:
        return record + b" " * (length - len(record))
    return record[:length]


class VsamStore:
    """SQLite-backed KSDS & duplicate-key AIX store."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._conn = sqlite3.connect(str(db_path))
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS vsam_records (
                file TEXT NOT NULL,
                pk BLOB NOT NULL,
                order_key BLOB NOT NULL,
                seq INTEGER NOT NULL,
                payload BLOB NOT NULL,
                PRIMARY KEY (file, pk)
            )
            """
        )
        self._conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_vsam_records_order
            ON vsam_records (file, order_key)
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS vsam_aix (
                file TEXT NOT NULL,
                key_name TEXT NOT NULL,
                aix_key BLOB NOT NULL,
                order_key BLOB NOT NULL,
                pk BLOB NOT NULL,
                seq INTEGER NOT NULL
            )
            """
        )
        self._conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_vsam_aix_lookup
            ON vsam_aix (file, key_name, aix_key, seq)
            """
        )
        self._conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_vsam_aix_order
            ON vsam_aix (file, key_name, order_key, seq)
            """
        )
        self._conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_vsam_aix_pk
            ON vsam_aix (file, pk)
            """
        )
        self._specs: dict[str, VsamFileSpec] = {}
        self._open_modes: dict[str, str] = {}
        # One browse position per (file, browse): CICS files over one
        # dataset (a base cluster and a path over it) browse it apart.
        self._cursors: dict[tuple[str, str], _CursorPos] = {}
        # The record a keyless DELETE takes, per (file, browse) too.
        self._last_pk: dict[tuple[str, str], bytes | None] = {}
        #: How often each ``(file, primary key)`` was deleted: a new record
        #: that reuses a deleted key is not the record a hold was taken on.
        self._deletions: dict[tuple[str, bytes], int] = {}
        self._seq = 0

    def __enter__(self) -> VsamStore:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close_store()

    def close_store(self) -> None:
        self._conn.close()

    def define_file(self, spec: VsamFileSpec) -> None:
        """Register *spec* (replacing any prior definition and clearing rows)."""
        name = spec.name.upper()
        self._specs[name] = VsamFileSpec(
            name=name,
            record_length=spec.record_length,
            primary_key=VsamKeySpec(
                name=spec.primary_key.name.upper(),
                offset=spec.primary_key.offset,
                length=spec.primary_key.length,
                duplicates=False,
            ),
            alternate_keys=tuple(
                VsamKeySpec(
                    name=alt.name.upper(),
                    offset=alt.offset,
                    length=alt.length,
                    duplicates=alt.duplicates,
                )
                for alt in spec.alternate_keys
            ),
        )
        self._clear_rows(name)

    def _clear_rows(self, name: str) -> None:
        self._conn.execute("DELETE FROM vsam_records WHERE file = ?", (name,))
        self._conn.execute("DELETE FROM vsam_aix WHERE file = ?", (name,))
        self._conn.commit()
        self._drop_cursors(name)
        self._drop_last(name)

    def save_rows(
        self, file: str
    ) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
        """Every stored row of *file*, records and alternate index entries,
        as :meth:`restore_rows` puts them back (a CICS backout)."""
        name = self._spec(file).name
        records = self._conn.execute(
            "SELECT pk, order_key, seq, payload FROM vsam_records WHERE file = ?",
            (name,),
        ).fetchall()
        entries = self._conn.execute(
            "SELECT key_name, aix_key, order_key, pk, seq FROM vsam_aix WHERE file = ?",
            (name,),
        ).fetchall()
        return records, entries

    def restore_rows(
        self, file: str, saved: tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]
    ) -> None:
        """Put *file* back as :meth:`save_rows` found it, the order of
        records under one alternate key included; a browse is ended."""
        name = self._spec(file).name
        records, entries = saved
        # One transaction: a failure part way leaves the file as it was,
        # never emptied.
        try:
            self._conn.execute("DELETE FROM vsam_records WHERE file = ?", (name,))
            self._conn.execute("DELETE FROM vsam_aix WHERE file = ?", (name,))
            self._conn.executemany(
                "INSERT INTO vsam_records (file, pk, order_key, seq, payload) "
                "VALUES (?, ?, ?, ?, ?)",
                [(name, *row) for row in records],
            )
            self._conn.executemany(
                "INSERT INTO vsam_aix (file, key_name, aix_key, order_key, pk, seq) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(name, *row) for row in entries],
            )
        except BaseException:
            self._conn.rollback()
            raise
        self._conn.commit()
        self._drop_cursors(name)
        self._drop_last(name)

    def _spec(self, file: str) -> VsamFileSpec:
        name = file.upper()
        spec = self._specs.get(name)
        if spec is None:
            raise KeyError(f"VSAM file {name!r} is not defined")
        return spec

    def current_key(self, file: str, browse: str | None = None) -> bytes | None:
        """The primary key of the record last read through *browse* (a
        keyless DELETE's target); None when there is none, or it was
        deleted since."""
        found = self._last_pk.get(self._cursor_id(self._spec(file), browse))
        return None if found is None else bytes(found)

    def generation(self, file: str, pk: bytes) -> int:
        """How many times the record with primary key *pk* in *file* was
        deleted: a hold names a record by its key and this number."""
        return self._deletions.get((self._spec(file).name, bytes(pk)), 0)

    def key_of(self, file: str, record: bytes) -> bytes | None:
        """*record*'s primary key in *file*, None for a file not defined."""
        spec = self._specs.get(file.upper())
        return None if spec is None else spec.primary_key.extract(record)

    def stage_records(self, file: str, records: Sequence[bytes]) -> int:
        """Clear *file* and load *records* (enforcing PK & unique AIX rules).

        The records go in by primary key, whatever order they come in: a
        KSDS holds them that way, so an alternate index built over the
        loaded file lists the records sharing a key in primary-key order.
        A record written later joins the end of its key's list, as VSAM
        adds its pointer."""
        spec = self._spec(file)
        self._clear_rows(spec.name)
        fitted = [
            (number, _fit_record(raw, spec.record_length))
            for number, raw in enumerate(records, start=1)
        ]
        # in KSDS (EBCDIC) order, so a shared AIX key lists them as a browse
        fitted.sort(key=lambda item: _order_key(spec.primary_key.extract(item[1])))
        for number, record in fitted:
            res = self._insert_record(spec, record)
            if res.status not in ("00", "02"):
                raise ValueError(
                    f"failed staging {spec.name} record {number}: "
                    f"status {res.status} ({res.message})"
                )
        return len(fitted)

    def stage_from_file(self, file: str, path: Path) -> int:
        """Load fixed-length records of *file* from *path*."""
        spec = self._spec(file)
        data = path.read_bytes()
        size = spec.record_length
        records = [data[i : i + size] for i in range(0, len(data), size)]
        return self.stage_records(spec.name, records)

    def unload_records(self, file: str, *, key_name: str | None = None) -> list[bytes]:
        """Return all records of *file* in primary-key or AIX-key order."""
        spec = self._spec(file)
        key_spec = spec.key_spec(key_name)
        if key_spec is None:
            raise KeyError(f"unknown key {key_name!r} on VSAM file {spec.name}")
        if key_spec.name == spec.primary_key.name:
            cur = self._conn.execute(
                "SELECT payload FROM vsam_records WHERE file = ? ORDER BY order_key ASC",
                (spec.name,),
            )
            return [bytes(row[0]) for row in cur.fetchall()]
        cur = self._conn.execute(
            """
            SELECT r.payload
            FROM vsam_aix a
            JOIN vsam_records r ON r.file = a.file AND r.pk = a.pk
            WHERE a.file = ? AND a.key_name = ?
            ORDER BY a.order_key ASC, a.seq ASC
            """,
            (spec.name, key_spec.name),
        )
        return [bytes(row[0]) for row in cur.fetchall()]

    def unload_to_file(
        self, file: str, path: Path, *, key_name: str | None = None
    ) -> int:
        """Write all records of *file* in key order to *path*."""
        records = self.unload_records(file, key_name=key_name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"".join(records))
        return len(records)

    # -- COBOL / VSAM file operations ----------------------------------------

    def open(self, file: str, mode: str = "I-O") -> VsamResult:
        spec = self._spec(file)
        norm_mode = mode.upper()
        if spec.name in self._open_modes:
            return VsamResult("41", message=f"{spec.name} is already open")
        if norm_mode == "OUTPUT":
            self._clear_rows(spec.name)
        self._open_modes[spec.name] = norm_mode
        self._last_pk[(spec.name, spec.name)] = None
        if norm_mode in _READ_MODES:
            self._cursors[(spec.name, spec.name)] = _CursorPos(key_name=None)
        return VsamResult("00")

    def close(self, file: str) -> VsamResult:
        name = file.upper()
        if name not in self._open_modes:
            return VsamResult("42", message=f"{name} is not open")
        del self._open_modes[name]
        self._drop_cursors(name)
        self._drop_last(name)
        return VsamResult("00")

    def write(self, file: str, record: bytes) -> VsamResult:
        spec = self._spec(file)
        mode = self._open_modes.get(spec.name)
        if mode not in _WRITE_MODES:
            return VsamResult("48", message=f"{spec.name} not open for write")
        return self._insert_record(spec, _fit_record(record, spec.record_length))

    def _insert_record(self, spec: VsamFileSpec, fitted: bytes) -> VsamResult:
        pk = spec.primary_key.extract(fitted)
        dup = self._conn.execute(
            "SELECT 1 FROM vsam_records WHERE file = ? AND pk = ?",
            (spec.name, pk),
        ).fetchone()
        if dup is not None:
            return VsamResult("22", message="duplicate primary key")
        has_dup_aix = False
        for alt in spec.alternate_keys:
            alt_val = alt.extract(fitted)
            exists = self._conn.execute(
                "SELECT 1 FROM vsam_aix WHERE file = ? AND key_name = ? AND aix_key = ?",
                (spec.name, alt.name, alt_val),
            ).fetchone()
            if exists is not None:
                if not alt.duplicates:
                    return VsamResult(
                        "22", message=f"duplicate unique alternate key {alt.name}"
                    )
                has_dup_aix = True
        self._seq += 1
        self._conn.execute(
            "INSERT INTO vsam_records (file, pk, order_key, seq, payload) "
            "VALUES (?, ?, ?, ?, ?)",
            (spec.name, pk, _order_key(pk), self._seq, fitted),
        )
        for alt in spec.alternate_keys:
            alt_val = alt.extract(fitted)
            self._conn.execute(
                "INSERT INTO vsam_aix (file, key_name, aix_key, order_key, pk, seq) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (spec.name, alt.name, alt_val, _order_key(alt_val), pk, self._seq),
            )
        self._conn.commit()
        return VsamResult("02" if has_dup_aix else "00", record=fitted)

    def _drop_cursors(self, name: str) -> None:
        for cursor_id in [cid for cid in self._cursors if cid[0] == name]:
            del self._cursors[cursor_id]

    def _drop_last(self, name: str) -> None:
        for last_id in [lid for lid in self._last_pk if lid[0] == name]:
            del self._last_pk[last_id]

    @staticmethod
    def _cursor_id(spec: VsamFileSpec, browse: str | None) -> tuple[str, str]:
        """The browse position a request moves: `browse` names it (a CICS
        file), else the file's own."""
        return (spec.name, (browse or spec.name).upper())

    def end_browse(self, file: str, *, browse: str | None = None) -> None:
        """Release cursor and last-read tracking for *browse* on *file*."""
        spec = self._spec(file)
        cid = self._cursor_id(spec, browse)
        self._cursors.pop(cid, None)
        self._last_pk.pop(cid, None)

    def read_key(
        self,
        file: str,
        key_value: bytes,
        *,
        key_name: str | None = None,
        browse: str | None = None,
        gteq: bool = False,
        generic: int | None = None,
    ) -> VsamResult:
        """Read the record of key `key_value`: with `gteq` the first one at
        or after it, with `generic` (a length) the first whose key starts
        with that many bytes of it (CICS READ GTEQ / GENERIC KEYLENGTH)."""
        spec = self._spec(file)
        if self._open_modes.get(spec.name) not in _READ_MODES:
            return VsamResult("47", message=f"{spec.name} not open for read")
        key_spec = spec.key_spec(key_name)
        if key_spec is None:
            return VsamResult("23", message=f"unknown key {key_name}")
        is_pk = key_spec.name == spec.primary_key.name
        rows = self._locate_entries(
            spec,
            key_spec,
            key_value,
            ">=" if gteq else "=",
            generic,
            limit=1 if is_pk else 2,
        )
        if not rows:
            self._last_pk[self._cursor_id(spec, browse)] = None
            return VsamResult("23", message="record not found")
        cursor = _CursorPos(key_name=_cursor_key(spec, key_spec))
        self._cursors[self._cursor_id(spec, browse)] = cursor
        return self._fetch_row(spec, cursor, rows, browse=browse)

    def start(
        self,
        file: str,
        key_value: bytes,
        *,
        op: str = ">=",
        key_name: str | None = None,
        browse: str | None = None,
        generic: int | None = None,
    ) -> VsamResult:
        """Position a browse at the first record whose key compares `op`
        with `key_value`; with `generic` (a length) only that many leading
        bytes of each key are compared (CICS STARTBR GENERIC KEYLENGTH)."""
        spec = self._spec(file)
        if self._open_modes.get(spec.name) not in _READ_MODES:
            return VsamResult("47", message=f"{spec.name} not open for start")
        if op not in _START_OPS:
            raise ValueError(f"unsupported START operator {op!r}")
        key_spec = spec.key_spec(key_name)
        if key_spec is None:
            return VsamResult("23", message=f"unknown key {key_name}")
        rows = self._locate_entries(spec, key_spec, key_value, op, generic, limit=1)
        if not rows:
            self._cursors.pop(self._cursor_id(spec, browse), None)
            return VsamResult("23", message="no matching key for START")
        sort_key, _pk, seq = rows[0]
        self._cursors[self._cursor_id(spec, browse)] = _CursorPos(
            key_name=_cursor_key(spec, key_spec),
            at=(sort_key, seq),
            inclusive=True,
        )
        return VsamResult("00")

    def has_records(self, file: str) -> bool:
        spec = self._spec(file)
        row = self._conn.execute(
            "SELECT 1 FROM vsam_records WHERE file = ? LIMIT 1", (spec.name,)
        ).fetchone()
        return row is not None

    def start_at_end(
        self, file: str, *, key_name: str | None = None, browse: str | None = None
    ) -> VsamResult:
        """Places the browse past the last record, so a read backwards
        returns the last one (CICS STARTBR with a key of all X'FF')."""
        spec = self._spec(file)
        if self._open_modes.get(spec.name) not in _READ_MODES:
            return VsamResult("47", message=f"{spec.name} not open for start")
        key_spec = spec.key_spec(key_name)
        if key_spec is None:
            return VsamResult("23", message=f"unknown key {key_name}")
        self._cursors[self._cursor_id(spec, browse)] = _CursorPos(
            key_name=_cursor_key(spec, key_spec),
            at=(b"\xff" * (key_spec.length + 1), 0),
            inclusive=False,
        )
        return VsamResult("00")

    def read_next(self, file: str, *, browse: str | None = None) -> VsamResult:
        return self._read_sequential(file, direction=1, browse=browse)

    def read_previous(self, file: str, *, browse: str | None = None) -> VsamResult:
        return self._read_sequential(file, direction=-1, browse=browse)

    def turn(self, file: str, *, browse: str | None = None) -> None:
        """The next sequential read returns the record the last one read
        again: CICS READPREV after READNEXT (or READNEXT after READPREV)
        returns the same record."""
        spec = self._spec(file)
        cursor = self._cursors.get(self._cursor_id(spec, browse))
        if cursor is not None and cursor.at is not None:
            cursor.inclusive = True

    def _read_sequential(
        self, file: str, *, direction: int, browse: str | None = None
    ) -> VsamResult:
        spec = self._spec(file)
        if self._open_modes.get(spec.name) not in _READ_MODES:
            return VsamResult("47", message=f"{spec.name} not open for read")
        cursor = self._cursors.get(self._cursor_id(spec, browse))
        if cursor is None:
            which = "NEXT" if direction > 0 else "PREVIOUS"
            return VsamResult("46", message=f"no valid position for READ {which}")
        key_spec = spec.key_spec(cursor.key_name) or spec.primary_key
        rows = self._step_entries(spec, key_spec, cursor, direction)
        if not rows:
            self._last_pk[self._cursor_id(spec, browse)] = None
            return VsamResult("10", message="end of file")
        return self._fetch_row(spec, cursor, rows, browse=browse)

    def rewrite(self, file: str, record: bytes) -> VsamResult:
        spec = self._spec(file)
        if self._open_modes.get(spec.name) != "I-O":
            return VsamResult("49", message=f"{spec.name} not open for I-O")
        fitted = _fit_record(record, spec.record_length)
        pk = spec.primary_key.extract(fitted)
        row = self._conn.execute(
            "SELECT seq FROM vsam_records WHERE file = ? AND pk = ?",
            (spec.name, pk),
        ).fetchone()
        if row is None:
            return VsamResult("23", message="record not found for REWRITE")
        orig_seq = int(row[0])
        has_dup_aix = False
        for alt in spec.alternate_keys:
            alt_val = alt.extract(fitted)
            other = self._conn.execute(
                """
                SELECT 1 FROM vsam_aix
                WHERE file = ? AND key_name = ? AND aix_key = ? AND pk != ?
                """,
                (spec.name, alt.name, alt_val, pk),
            ).fetchone()
            if other is not None:
                if not alt.duplicates:
                    return VsamResult(
                        "22", message=f"duplicate unique alternate key {alt.name}"
                    )
                has_dup_aix = True
        self._conn.execute(
            "UPDATE vsam_records SET payload = ? WHERE file = ? AND pk = ?",
            (fitted, spec.name, pk),
        )
        self._conn.execute(
            "DELETE FROM vsam_aix WHERE file = ? AND pk = ?",
            (spec.name, pk),
        )
        for alt in spec.alternate_keys:
            alt_val = alt.extract(fitted)
            self._conn.execute(
                "INSERT INTO vsam_aix (file, key_name, aix_key, order_key, pk, seq) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (spec.name, alt.name, alt_val, _order_key(alt_val), pk, orig_seq),
            )
        self._conn.commit()
        return VsamResult("02" if has_dup_aix else "00", record=fitted)

    def delete(
        self,
        file: str,
        key_value: bytes | None = None,
        *,
        key_name: str | None = None,
        browse: str | None = None,
    ) -> VsamResult:
        """Delete the record `key_value` names by the key `key_name` (the
        primary key when None), or with no key the record last read through
        `browse`. By a non-unique alternate key the first record of that key goes, as a
        READ would return it, and status 02 (CICS DUPKEY) says another
        record of the key follows."""
        spec = self._spec(file)
        if self._open_modes.get(spec.name) != "I-O":
            return VsamResult("49", message=f"{spec.name} not open for I-O")
        status = "00"
        if key_value is None:
            pk = self._last_pk.get(self._cursor_id(spec, browse))
        else:
            key_spec = spec.key_spec(key_name)
            if key_spec is None:
                return VsamResult("23", message=f"unknown key {key_name}")
            found = self._pk_by_key(spec, key_spec, key_value)
            if found is None:
                return VsamResult("23", message="record not found for DELETE")
            pk, more = found
            status = "02" if more else "00"
        if pk is None:
            return VsamResult("43", message="no current record for DELETE")
        cur = self._conn.execute(
            "DELETE FROM vsam_records WHERE file = ? AND pk = ?",
            (spec.name, pk),
        )
        if cur.rowcount == 0:
            return VsamResult("23", message="record not found for DELETE")
        self._conn.execute(
            "DELETE FROM vsam_aix WHERE file = ? AND pk = ?",
            (spec.name, pk),
        )
        self._conn.commit()
        deleted = (spec.name, bytes(pk))
        self._deletions[deleted] = self._deletions.get(deleted, 0) + 1
        # No CICS file over this store may take the record again with a
        # keyless DELETE, even after a new record reuses its key.
        for last_id, last in list(self._last_pk.items()):
            if last_id[0] == spec.name and last == pk:
                self._last_pk[last_id] = None
        self._last_pk[self._cursor_id(spec, browse)] = None
        return VsamResult(status)

    def _pk_by_key(
        self, spec: VsamFileSpec, key_spec: VsamKeySpec, key_value: bytes
    ) -> tuple[bytes, bool] | None:
        """The primary key of the first record `key_value` names by
        `key_spec`, and whether another record of that key follows."""
        target = _fit_record(key_value, key_spec.length)
        if key_spec.name == spec.primary_key.name:
            return target, False
        # the raw key, not its EBCDIC order: a key staged as hex C1 and the
        # text key 'A' sort alike but are two keys
        cur = self._conn.execute(
            "SELECT pk FROM vsam_aix WHERE file = ? AND key_name = ?"
            " AND aix_key = ? ORDER BY seq ASC",
            (spec.name, key_spec.name, target),
        )
        matches = [bytes(row[0]) for row in cur.fetchall()]
        return (matches[0], len(matches) > 1) if matches else None

    def delete_generic(
        self,
        file: str,
        key_value: bytes,
        length: int,
        *,
        key_name: str | None = None,
    ) -> tuple[VsamResult, int]:
        """Delete every record in *file* whose key starts with the first
        *length* bytes of *key_value*, in one indexed query and transaction."""
        spec = self._spec(file)
        if self._open_modes.get(spec.name) != "I-O":
            return VsamResult("49", message=f"{spec.name} not open for I-O"), 0
        key_spec = spec.key_spec(key_name)
        if key_spec is None:
            return VsamResult("23", message=f"unknown key {key_name}"), 0
        pks = self._generic_matching_pks(spec, key_spec, key_value, length)
        if not pks:
            return VsamResult("23", message="no record has the generic key"), 0
        params = [(spec.name, pk) for pk in pks]
        self._conn.executemany(
            "DELETE FROM vsam_records WHERE file = ? AND pk = ?", params
        )
        self._conn.executemany("DELETE FROM vsam_aix WHERE file = ? AND pk = ?", params)
        self._conn.commit()
        pk_set = set(pks)
        for pk in pks:
            deleted = (spec.name, pk)
            self._deletions[deleted] = self._deletions.get(deleted, 0) + 1
        for last_id, last in list(self._last_pk.items()):
            if last_id[0] == spec.name and last in pk_set:
                self._last_pk[last_id] = None
        return VsamResult("00"), len(pks)

    def _generic_matching_pks(
        self,
        spec: VsamFileSpec,
        key_spec: VsamKeySpec,
        key_value: bytes,
        length: int,
    ) -> list[bytes]:
        is_pk = key_spec.name == spec.primary_key.name
        if 0 <= length < key_spec.length:
            if length == 0:
                cur = self._conn.execute(
                    "SELECT pk FROM vsam_records WHERE file = ?", (spec.name,)
                )
            else:
                prefix = key_value[:length].ljust(length, b" ")
                pad = key_spec.length - length
                lo = prefix + b"\x00" * pad
                hi = prefix + b"\xff" * pad
                if is_pk:
                    cur = self._conn.execute(
                        "SELECT pk FROM vsam_records "
                        "WHERE file = ? AND pk >= ? AND pk <= ?",
                        (spec.name, lo, hi),
                    )
                else:
                    cur = self._conn.execute(
                        "SELECT DISTINCT pk FROM vsam_aix "
                        "WHERE file = ? AND key_name = ? "
                        "AND aix_key >= ? AND aix_key <= ?",
                        (spec.name, key_spec.name, lo, hi),
                    )
        else:
            exact = _fit_record(key_value, key_spec.length)
            if is_pk:
                cur = self._conn.execute(
                    "SELECT pk FROM vsam_records WHERE file = ? AND pk = ?",
                    (spec.name, exact),
                )
            else:
                cur = self._conn.execute(
                    "SELECT DISTINCT pk FROM vsam_aix "
                    "WHERE file = ? AND key_name = ? AND aix_key = ?",
                    (spec.name, key_spec.name, exact),
                )
        return [bytes(row[0]) for row in cur.fetchall()]

    # -- internal helpers ----------------------------------------------------

    def _locate_entries(
        self,
        spec: VsamFileSpec,
        key_spec: VsamKeySpec,
        key_value: bytes,
        op: str,
        generic: int | None,
        *,
        limit: int,
    ) -> list[_Entry]:
        target, width = _search_key(key_value, key_spec.length, generic)
        if width is None:
            return self._locate_exact_order(spec, key_spec, target, op, limit)
        if width == 0:
            return self._locate_generic_zero(spec, key_spec, op, limit)
        if op == "=":
            prefix = key_value[:width].ljust(width, b" ")
            return self._locate_generic_eq(spec, key_spec, prefix, limit)
        return self._locate_generic_range(spec, key_spec, target, op, width, limit)

    def _locate_exact_order(
        self,
        spec: VsamFileSpec,
        key_spec: VsamKeySpec,
        target: bytes,
        op: str,
        limit: int,
    ) -> list[_Entry]:
        order_dir = "DESC" if op in _DESC_OPS else "ASC"
        if key_spec.name == spec.primary_key.name:
            cur = self._conn.execute(
                f"SELECT order_key, pk, seq FROM vsam_records "
                f"WHERE file = ? AND order_key {op} ? "
                f"ORDER BY order_key {order_dir} LIMIT ?",
                (spec.name, target, limit),
            )
        else:
            cur = self._conn.execute(
                f"SELECT order_key, pk, seq FROM vsam_aix "
                f"WHERE file = ? AND key_name = ? AND order_key {op} ? "
                f"ORDER BY order_key {order_dir}, seq {order_dir} LIMIT ?",
                (spec.name, key_spec.name, target, limit),
            )
        return [(bytes(r[0]), bytes(r[1]), int(r[2])) for r in cur.fetchall()]

    def _locate_generic_zero(
        self,
        spec: VsamFileSpec,
        key_spec: VsamKeySpec,
        op: str,
        limit: int,
    ) -> list[_Entry]:
        if op in (">", "<"):
            return []
        order_dir = "DESC" if op == "<=" else "ASC"
        if key_spec.name == spec.primary_key.name:
            cur = self._conn.execute(
                f"SELECT order_key, pk, seq FROM vsam_records "
                f"WHERE file = ? ORDER BY order_key {order_dir} LIMIT ?",
                (spec.name, limit),
            )
        else:
            cur = self._conn.execute(
                f"SELECT order_key, pk, seq FROM vsam_aix "
                f"WHERE file = ? AND key_name = ? "
                f"ORDER BY order_key {order_dir}, seq {order_dir} LIMIT ?",
                (spec.name, key_spec.name, limit),
            )
        return [(bytes(r[0]), bytes(r[1]), int(r[2])) for r in cur.fetchall()]

    def _locate_generic_eq(
        self,
        spec: VsamFileSpec,
        key_spec: VsamKeySpec,
        prefix: bytes,
        limit: int,
    ) -> list[_Entry]:
        pad = key_spec.length - len(prefix)
        lo = prefix + b"\x00" * pad
        hi = prefix + b"\xff" * pad
        if key_spec.name == spec.primary_key.name:
            cur = self._conn.execute(
                "SELECT order_key, pk, seq FROM vsam_records "
                "WHERE file = ? AND pk >= ? AND pk <= ? "
                "ORDER BY order_key ASC LIMIT ?",
                (spec.name, lo, hi, limit),
            )
        else:
            cur = self._conn.execute(
                "SELECT order_key, pk, seq FROM vsam_aix "
                "WHERE file = ? AND key_name = ? AND aix_key >= ? AND aix_key <= ? "
                "ORDER BY order_key ASC, seq ASC LIMIT ?",
                (spec.name, key_spec.name, lo, hi, limit),
            )
        return [(bytes(r[0]), bytes(r[1]), int(r[2])) for r in cur.fetchall()]

    def _locate_generic_range(
        self,
        spec: VsamFileSpec,
        key_spec: VsamKeySpec,
        target: bytes,
        op: str,
        width: int,
        limit: int,
    ) -> list[_Entry]:
        order_dir = "DESC" if op in _DESC_OPS else "ASC"
        if key_spec.name == spec.primary_key.name:
            cur = self._conn.execute(
                f"SELECT order_key, pk, seq, pk FROM vsam_records "
                f"WHERE file = ? ORDER BY order_key {order_dir}",
                (spec.name,),
            )
        else:
            cur = self._conn.execute(
                f"SELECT order_key, pk, seq, aix_key FROM vsam_aix "
                f"WHERE file = ? AND key_name = ? "
                f"ORDER BY order_key {order_dir}, seq {order_dir}",
                (spec.name, key_spec.name),
            )
        for row in cur:
            if _compare_op(_order_key(bytes(row[3])[:width]), target, op):
                matched: _Entry = (bytes(row[0]), bytes(row[1]), int(row[2]))
                if limit > 1:
                    nxt = cur.fetchone()
                    if nxt is not None:
                        return [matched, (bytes(nxt[0]), bytes(nxt[1]), int(nxt[2]))]
                return [matched]
        return []

    def _step_entries(
        self,
        spec: VsamFileSpec,
        key_spec: VsamKeySpec,
        cursor: _CursorPos,
        direction: int,
    ) -> list[_Entry]:
        is_pk = key_spec.name == spec.primary_key.name
        limit = 1 if is_pk else 2
        if cursor.at is None:
            if not cursor.inclusive or direction < 0:
                return []
            if is_pk:
                cur = self._conn.execute(
                    "SELECT order_key, pk, seq FROM vsam_records "
                    "WHERE file = ? ORDER BY order_key ASC LIMIT 1",
                    (spec.name,),
                )
            else:
                cur = self._conn.execute(
                    "SELECT order_key, pk, seq FROM vsam_aix "
                    "WHERE file = ? AND key_name = ? "
                    "ORDER BY order_key ASC, seq ASC LIMIT 2",
                    (spec.name, key_spec.name),
                )
            return [(bytes(r[0]), bytes(r[1]), int(r[2])) for r in cur.fetchall()]
        at_ok, at_seq = cursor.at
        if direction > 0:
            op = ">=" if cursor.inclusive else ">"
            order_dir = "ASC"
        else:
            op = "<=" if cursor.inclusive else "<"
            order_dir = "DESC"
        if is_pk:
            cur = self._conn.execute(
                f"SELECT order_key, pk, seq FROM vsam_records "
                f"WHERE file = ? AND order_key {op} ? "
                f"ORDER BY order_key {order_dir} LIMIT 1",
                (spec.name, at_ok),
            )
        else:
            cur = self._conn.execute(
                f"SELECT order_key, pk, seq FROM vsam_aix "
                f"WHERE file = ? AND key_name = ? AND (order_key, seq) {op} (?, ?) "
                f"ORDER BY order_key {order_dir}, seq {order_dir} LIMIT ?",
                (spec.name, key_spec.name, at_ok, at_seq, limit),
            )
        return [(bytes(r[0]), bytes(r[1]), int(r[2])) for r in cur.fetchall()]

    def _fetch_row(
        self,
        spec: VsamFileSpec,
        cursor: _CursorPos,
        rows: Sequence[_Entry],
        *,
        browse: str | None = None,
    ) -> VsamResult:
        sort_key, pk, seq = rows[0]
        cursor.at = (sort_key, seq)
        cursor.inclusive = False
        row = self._conn.execute(
            "SELECT payload FROM vsam_records WHERE file = ? AND pk = ?",
            (spec.name, pk),
        ).fetchone()
        if row is None:
            return VsamResult("23", message="record deleted since browse started")
        self._last_pk[self._cursor_id(spec, browse)] = pk
        status = (
            "02"
            if cursor.key_name is not None and len(rows) > 1 and rows[1][0] == sort_key
            else "00"
        )
        return VsamResult(status, record=bytes(row[0]))


def _cursor_key(spec: VsamFileSpec, key_spec: VsamKeySpec) -> str | None:
    return None if key_spec.name == spec.primary_key.name else key_spec.name


def _search_key(
    key_value: bytes, length: int, generic: int | None
) -> tuple[bytes, int | None]:
    """The key to search for and how many leading bytes of each key to
    compare (None: all of it). A KEYLENGTH(0) GTEQ compares no bytes, so it
    finds the first record, as CICS does."""
    if generic is not None and 0 <= generic < length:
        return _order_key(key_value[:generic].ljust(generic, b" ")), generic
    return _order_key(_fit_record(key_value, length)), None


def _compare_op(lhs: bytes, rhs: bytes, op: str) -> bool:
    if op == "=":
        return lhs == rhs
    if op == ">=":
        return lhs >= rhs
    if op == ">":
        return lhs > rhs
    if op == "<=":
        return lhs <= rhs
    if op == "<":
        return lhs < rhs
    return False


def _decode_bytes_field(fields: dict[str, str], base: str) -> bytes:
    if f"{base}_HEX" in fields:
        return bytes.fromhex(fields[f"{base}_HEX"])
    return fields.get(base, "").encode("latin-1")


class VsamBrokerHandler:
    """Phase 2 broker handler for VSAM KSDS/AIX file operations."""

    def __init__(self, store: VsamStore) -> None:
        self.store = store

    def handle(self, request: BrokerRequest) -> BrokerResponse:
        cat = request.category.upper()
        op = request.fields.get("OP", cat).upper()
        file_name = request.fields.get("FILE") or request.key
        res = self._dispatch(op, file_name, request.fields)
        out: dict[str, str] = {"FILE_STATUS": res.status}
        if res.record is not None:
            out["RECORD"] = res.record.decode("latin-1")
            out["RECORD_HEX"] = res.record.hex()
        if res.message:
            out["MESSAGE"] = res.message
        return BrokerResponse(seq=request.seq, status=res.status, fields=out)

    def _dispatch(self, op: str, file_name: str, fields: dict[str, str]) -> VsamResult:
        if op == "OPEN":
            return self.store.open(file_name, fields.get("MODE", "I-O"))
        if op == "CLOSE":
            return self.store.close(file_name)
        if op == "WRITE":
            return self.store.write(file_name, _decode_bytes_field(fields, "RECORD"))
        if op == "REWRITE":
            return self.store.rewrite(file_name, _decode_bytes_field(fields, "RECORD"))
        if op == "DELETE":
            key = (
                _decode_bytes_field(fields, "KEY")
                if ("KEY" in fields or "KEY_HEX" in fields)
                else None
            )
            return self.store.delete(file_name, key)
        if op == "START":
            return self.store.start(
                file_name,
                _decode_bytes_field(fields, "KEY"),
                op=fields.get("REL", ">="),
                key_name=fields.get("KEY_NAME") or None,
            )
        if op == "READ":
            form = fields.get("FORM", "KEY").upper()
            if form == "NEXT":
                return self.store.read_next(file_name)
            if form == "PREVIOUS":
                return self.store.read_previous(file_name)
            return self.store.read_key(
                file_name,
                _decode_bytes_field(fields, "KEY"),
                key_name=fields.get("KEY_NAME") or None,
            )
        if op == "UNLOCK":
            return VsamResult("00")
        return VsamResult("99", message=f"unsupported VSAM op {op!r}")
