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

from lucille.mock.runtime.broker import BrokerRequest, BrokerResponse

_READ_MODES = frozenset({"INPUT", "I-O"})
_WRITE_MODES = frozenset({"OUTPUT", "I-O", "EXTEND"})
_START_OPS = frozenset({"=", ">=", ">", "<=", "<"})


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


@dataclass
class _CursorPos:
    """Active sequential browse position for one open VSAM file."""

    key_name: str | None  # None -> primary key, else uppercase AIX key name
    entries: list[tuple[bytes, bytes, int]]  # (sort_key, pk, seq)
    index: int = -1  # points to last returned item; next read is index + 1
    pending_first: bool = False  # True right after START before first READ NEXT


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
                seq INTEGER NOT NULL,
                payload BLOB NOT NULL,
                PRIMARY KEY (file, pk)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS vsam_aix (
                file TEXT NOT NULL,
                key_name TEXT NOT NULL,
                aix_key BLOB NOT NULL,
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
        self._specs: dict[str, VsamFileSpec] = {}
        self._open_modes: dict[str, str] = {}
        self._cursors: dict[str, _CursorPos] = {}
        self._last_pk: dict[str, bytes | None] = {}
        self._seq = 0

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
        self._cursors.pop(name, None)
        self._last_pk.pop(name, None)

    def _spec(self, file: str) -> VsamFileSpec:
        name = file.upper()
        spec = self._specs.get(name)
        if spec is None:
            raise KeyError(f"VSAM file {name!r} is not defined")
        return spec

    def stage_records(self, file: str, records: Sequence[bytes]) -> int:
        """Clear *file* and load *records* (enforcing PK & unique AIX rules)."""
        spec = self._spec(file)
        self._clear_rows(spec.name)
        loaded = 0
        for raw in records:
            res = self._insert_record(spec, _fit_record(raw, spec.record_length))
            if res.status not in ("00", "02"):
                raise ValueError(
                    f"failed staging {spec.name} record {loaded + 1}: "
                    f"status {res.status} ({res.message})"
                )
            loaded += 1
        return loaded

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
                "SELECT payload FROM vsam_records WHERE file = ? ORDER BY pk ASC",
                (spec.name,),
            )
            return [bytes(row[0]) for row in cur.fetchall()]
        cur = self._conn.execute(
            """
            SELECT r.payload
            FROM vsam_aix a
            JOIN vsam_records r ON r.file = a.file AND r.pk = a.pk
            WHERE a.file = ? AND a.key_name = ?
            ORDER BY a.aix_key ASC, a.seq ASC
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
        self._last_pk[spec.name] = None
        if norm_mode in _READ_MODES:
            self._cursors[spec.name] = self._build_cursor(spec, None, start_index=0)
        return VsamResult("00")

    def close(self, file: str) -> VsamResult:
        name = file.upper()
        if name not in self._open_modes:
            return VsamResult("42", message=f"{name} is not open")
        del self._open_modes[name]
        self._cursors.pop(name, None)
        self._last_pk.pop(name, None)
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
            "INSERT INTO vsam_records (file, pk, seq, payload) VALUES (?, ?, ?, ?)",
            (spec.name, pk, self._seq, fitted),
        )
        for alt in spec.alternate_keys:
            self._conn.execute(
                "INSERT INTO vsam_aix (file, key_name, aix_key, pk, seq) VALUES (?, ?, ?, ?, ?)",
                (spec.name, alt.name, alt.extract(fitted), pk, self._seq),
            )
        self._conn.commit()
        return VsamResult("02" if has_dup_aix else "00", record=fitted)

    def read_key(
        self, file: str, key_value: bytes, *, key_name: str | None = None
    ) -> VsamResult:
        spec = self._spec(file)
        if self._open_modes.get(spec.name) not in _READ_MODES:
            return VsamResult("47", message=f"{spec.name} not open for read")
        key_spec = spec.key_spec(key_name)
        if key_spec is None:
            return VsamResult("23", message=f"unknown key {key_name}")
        target = _fit_record(key_value, key_spec.length)
        entries = self._entries_for_key(spec, key_spec)
        pos = next((i for i, item in enumerate(entries) if item[0] == target), None)
        if pos is None:
            self._last_pk[spec.name] = None
            return VsamResult("23", message="record not found")
        cursor = _CursorPos(
            key_name=(
                None if key_spec.name == spec.primary_key.name else key_spec.name
            ),
            entries=entries,
            index=pos,
            pending_first=False,
        )
        self._cursors[spec.name] = cursor
        return self._fetch_entry(spec, cursor, pos, direction=1)

    def start(
        self,
        file: str,
        key_value: bytes,
        *,
        op: str = ">=",
        key_name: str | None = None,
    ) -> VsamResult:
        spec = self._spec(file)
        if self._open_modes.get(spec.name) not in _READ_MODES:
            return VsamResult("47", message=f"{spec.name} not open for start")
        if op not in _START_OPS:
            raise ValueError(f"unsupported START operator {op!r}")
        key_spec = spec.key_spec(key_name)
        if key_spec is None:
            return VsamResult("23", message=f"unknown key {key_name}")
        target = _fit_record(key_value, key_spec.length)
        entries = self._entries_for_key(spec, key_spec)
        pos = _find_start_position(entries, target, op)
        if pos is None:
            self._cursors.pop(spec.name, None)
            return VsamResult("23", message="no matching key for START")
        self._cursors[spec.name] = _CursorPos(
            key_name=(
                None if key_spec.name == spec.primary_key.name else key_spec.name
            ),
            entries=entries,
            index=pos,
            pending_first=True,
        )
        return VsamResult("00")

    def read_next(self, file: str) -> VsamResult:
        spec = self._spec(file)
        if self._open_modes.get(spec.name) not in _READ_MODES:
            return VsamResult("47", message=f"{spec.name} not open for read")
        cursor = self._cursors.get(spec.name)
        if cursor is None:
            return VsamResult("46", message="no valid position for READ NEXT")
        if cursor.pending_first:
            next_idx = cursor.index
            cursor.pending_first = False
        else:
            next_idx = cursor.index + 1
        if next_idx < 0 or next_idx >= len(cursor.entries):
            self._last_pk[spec.name] = None
            return VsamResult("10", message="end of file")
        cursor.index = next_idx
        return self._fetch_entry(spec, cursor, next_idx, direction=1)

    def read_previous(self, file: str) -> VsamResult:
        spec = self._spec(file)
        if self._open_modes.get(spec.name) not in _READ_MODES:
            return VsamResult("47", message=f"{spec.name} not open for read")
        cursor = self._cursors.get(spec.name)
        if cursor is None:
            return VsamResult("46", message="no valid position for READ PREVIOUS")
        if cursor.pending_first:
            prev_idx = cursor.index
            cursor.pending_first = False
        else:
            prev_idx = cursor.index - 1
        if prev_idx < 0 or prev_idx >= len(cursor.entries):
            self._last_pk[spec.name] = None
            return VsamResult("10", message="end of file")
        cursor.index = prev_idx
        return self._fetch_entry(spec, cursor, prev_idx, direction=-1)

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
            self._conn.execute(
                "INSERT INTO vsam_aix (file, key_name, aix_key, pk, seq) VALUES (?, ?, ?, ?, ?)",
                (spec.name, alt.name, alt.extract(fitted), pk, orig_seq),
            )
        self._conn.commit()
        return VsamResult("02" if has_dup_aix else "00", record=fitted)

    def delete(self, file: str, key_value: bytes | None = None) -> VsamResult:
        spec = self._spec(file)
        if self._open_modes.get(spec.name) != "I-O":
            return VsamResult("49", message=f"{spec.name} not open for I-O")
        pk = (
            _fit_record(key_value, spec.primary_key.length)
            if key_value is not None
            else self._last_pk.get(spec.name)
        )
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
        self._last_pk[spec.name] = None
        return VsamResult("00")

    # -- internal helpers ----------------------------------------------------

    def _entries_for_key(
        self, spec: VsamFileSpec, key_spec: VsamKeySpec
    ) -> list[tuple[bytes, bytes, int]]:
        if key_spec.name == spec.primary_key.name:
            cur = self._conn.execute(
                "SELECT pk, pk, seq FROM vsam_records WHERE file = ? ORDER BY pk ASC",
                (spec.name,),
            )
        else:
            cur = self._conn.execute(
                """
                SELECT aix_key, pk, seq FROM vsam_aix
                WHERE file = ? AND key_name = ?
                ORDER BY aix_key ASC, seq ASC
                """,
                (spec.name, key_spec.name),
            )
        return [(bytes(r[0]), bytes(r[1]), int(r[2])) for r in cur.fetchall()]

    def _build_cursor(
        self, spec: VsamFileSpec, key_name: str | None, *, start_index: int
    ) -> _CursorPos:
        key_spec = spec.key_spec(key_name) or spec.primary_key
        entries = self._entries_for_key(spec, key_spec)
        return _CursorPos(
            key_name=None if key_spec.name == spec.primary_key.name else key_spec.name,
            entries=entries,
            index=start_index,
            pending_first=bool(entries),
        )

    def _fetch_entry(
        self, spec: VsamFileSpec, cursor: _CursorPos, idx: int, *, direction: int
    ) -> VsamResult:
        sort_key, pk, _ = cursor.entries[idx]
        row = self._conn.execute(
            "SELECT payload FROM vsam_records WHERE file = ? AND pk = ?",
            (spec.name, pk),
        ).fetchone()
        if row is None:
            return VsamResult("23", message="record deleted since browse started")
        self._last_pk[spec.name] = pk
        status = "00"
        if cursor.key_name is not None:
            neighbor = idx + direction
            if (
                0 <= neighbor < len(cursor.entries)
                and cursor.entries[neighbor][0] == sort_key
            ):
                status = "02"
        return VsamResult(status, record=bytes(row[0]))


def _find_start_position(
    entries: Sequence[tuple[bytes, bytes, int]], target: bytes, op: str
) -> int | None:
    if op == "=":
        return next((i for i, e in enumerate(entries) if e[0] == target), None)
    if op == ">=":
        return next((i for i, e in enumerate(entries) if e[0] >= target), None)
    if op == ">":
        return next((i for i, e in enumerate(entries) if e[0] > target), None)
    if op == "<=":
        matches = [i for i, e in enumerate(entries) if e[0] <= target]
        return matches[-1] if matches else None
    if op == "<":
        matches = [i for i, e in enumerate(entries) if e[0] < target]
        return matches[-1] if matches else None
    return None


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
