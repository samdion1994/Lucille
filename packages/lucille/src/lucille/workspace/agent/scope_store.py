"""``change_scope``'s facts, kept in the scan database.

``lu scan`` writes ``.lucille/lucille-connections.db`` in the checkout. When it has
the tables below (``lucille.scan.results``), what ``change_scope`` needs of
each program file is kept there as rows, not in the per-user facts store:

``scope_files``
    One row per program file: the settings key and the stamps it is valid
    for, its unit names, the COPY members it could not expand, whether its
    rows can be used (a file that did not parse is parsed on demand), and
    ``rows``: everything ``change_scope`` reports about each name the file
    declares (JSON, zlib-compressed).
``scope_names``
    Every name each file declares, under every spelling: the index a
    question is answered through (only the files declaring the field are
    read further).
``field_declarations``
    Each declared name of each program unit as a plain row: the file
    declaring it and the item enclosing it.
``field_references``
    The references as plain rows: field, the file and the line of each
    statement that refers to it.

``program_dd_uses``
    Each OPEN of a file by a program unit, under the DD name its SELECT
    assigns: mode, file name, source file and line. ``scope_files.uses``
    holds the same per unit (JSON), which the JCL tools join a step's DDs
    to.
``statements`` and ``statement_operands``
    Every PROCEDURE DIVISION statement (program, file, line, verb,
    paragraph, text) and each operand it names with its roles: what
    ``find_statements`` searches. ``scope_files`` also keeps each file's
    display path, why it failed and its caveats, which every root-wide
    answer reports.

A row is used only while its key is the store's and every stamp still
holds, the rule the facts store applies to its own rows.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import queue
import re
import sqlite3
import threading
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core import db as core_db
from lucille.core import workdir

from . import facts_json
from .envelope import Caveat
from .workspace import _stamp

log = logging.getLogger(__name__)

_TIMEOUT = 30.0


def _caveats(held: Iterable[Any]) -> tuple[Caveat, ...]:
    return tuple(Caveat(kind, detail, effect) for kind, detail, effect in held)


def _encode(row: Any) -> dict[str, Any]:
    """One ``tools.scope.ScopeRow`` as a JSON value."""
    return {
        "name": row.name,
        "names": sorted(row.names),
        "ancestors": list(row.ancestors),
        "ancestor_names": [sorted(names) for names in row.ancestor_names],
        "where": row.where,
        "notes": list(row.notes),
        "references": [[file, list(lines)] for file, lines in row.references],
        "caveats": [[c.kind, c.detail, c.effect] for c in row.caveats],
        "reference_caveats": [
            [c.kind, c.detail, c.effect] for c in row.reference_caveats
        ],
    }


def _decode(held: dict[str, Any]) -> Any:
    from lucille.cobol.api import ScopeRow

    return ScopeRow(
        name=held["name"],
        names=frozenset(held["names"]),
        ancestors=tuple(held["ancestors"]),
        ancestor_names=tuple(frozenset(names) for names in held["ancestor_names"]),
        where=held["where"],
        notes=tuple(held["notes"]),
        references=tuple((file, tuple(lines)) for file, lines in held["references"]),
        caveats=tuple(tuple(caveat) for caveat in held["caveats"]),
        reference_caveats=tuple(tuple(caveat) for caveat in held["reference_caveats"]),
    )


def _blob(value: Any) -> bytes:
    return zlib.compress(json.dumps(value).encode("utf-8"), 6)


def _unblob(blob: bytes) -> Any:
    return json.loads(zlib.decompress(blob).decode("utf-8"))


def _requested_for(requested: list[str], stored: str) -> str | None:
    """The requested spelling of a ``file_facts`` path: the scan database
    spells paths from the root, its readers ask by the absolute path it
    was given. A requested path is the stored one when its components
    end with the stored one's."""
    want = [part.casefold() for part in re.split(r"[\\/]+", stored) if part]
    if not want:
        return None
    for path in requested:
        parts = [part.casefold() for part in re.split(r"[\\/]+", path) if part]
        if len(parts) >= len(want) and parts[-len(want) :] == want:
            return path
    return None


def _packed(rows: list[tuple[str, list[Any]]]) -> bytes:
    value = [[name, [_encode(row) for row in unit_rows]] for name, unit_rows in rows]
    return zlib.compress(json.dumps(value).encode("utf-8"), 6)


@dataclass
class HeldFile:
    """One program file's current row of ``scope_files``."""

    id: int
    path: str
    display: str
    failed: str | None
    caveats: list[Caveat]
    usable: bool
    is_copybook: bool
    units: list[str]
    unresolved: list[tuple[str, str | None]]
    has_statements: bool
    #: ``tools.jcl_common.file_uses`` of the file; None when not kept.
    uses: list[dict[str, Any]] | None = None


@dataclass
class Survey:
    """What a root-wide answer says about the files it covers (the shape
    ``tools.common._carry_index_caveats`` reads)."""

    files: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    file_caveats: dict[str, list[Caveat]] = field(default_factory=dict)


def _verb_words(verb: str) -> str:
    return " ".join(verb.split())


def _open_db(target: Path | str, *, write: bool = False) -> core_db.DbConnection:
    if core_db.is_postgres_url(target):
        from lucille.scan.api import connect_database

        return connect_database(target, readonly=not write, timeout=_TIMEOUT)
    path = Path(target)
    if not write:
        return sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro", uri=True, timeout=_TIMEOUT
        )
    return sqlite3.connect(path, timeout=_TIMEOUT)


class ScopeDatabase:
    """The scope tables of the scan database at *path*, for the facts
    computed under the settings *key*."""

    def __init__(self, path: Path | str, key: str) -> None:
        self.path = path
        #: The database as logs name it: a PostgreSQL URL's password masked.
        self.shown = core_db.redact_db_url(path)
        self.key = key

    def _connect(self, *, write: bool = False) -> core_db.DbConnection:
        return _open_db(self.path, write=write)

    def files(self, paths: list[str]) -> tuple[dict[str, HeldFile], set[str]]:
        """Of *paths*: each file's row when it is current (its key is this
        store's and every stamp holds), and the files without one."""
        stamp_of = functools.cache(_stamp)
        con = self._connect()
        try:
            rows = con.execute(
                "SELECT id, path, stamps, usable, is_copybook, units, unresolved,"
                " display, failed, caveats, has_statements, uses"
                " FROM scope_files WHERE key = ?",
                (self.key,),
            ).fetchall()
        finally:
            con.close()
        wanted = set(paths)
        held: dict[str, HeldFile] = {}
        for row in rows:
            path = row[1]
            if path not in wanted:
                continue
            if any(
                stamp_of(name) != (None if value is None else tuple(value))
                for name, value in json.loads(row[2]).items()
            ):
                continue
            held[path] = HeldFile(
                id=row[0],
                path=path,
                display=row[7],
                failed=row[8],
                caveats=list(_caveats(json.loads(row[9]))),
                usable=bool(row[3]),
                is_copybook=bool(row[4]),
                units=json.loads(row[5]),
                unresolved=[(d, e) for d, e in json.loads(row[6])],
                has_statements=bool(row[10]),
                uses=None if row[11] is None else json.loads(row[11]),
            )
        return held, wanted - set(held)

    def known(
        self, paths: list[str], leaf: str
    ) -> tuple[dict[str, Any], set[str], set[str]]:
        """Of *paths*: the :class:`~.facts.ScopeFacts` of each file whose
        row is current (``declared`` holds *leaf* alone, when the file
        declares it), the files whose current row says to parse them, and
        the files with no current row."""
        from lucille.cobol.api import ScopeFacts

        held, missing = self.files(paths)
        con = self._connect()
        try:
            declaring = {
                row[0]
                for row in con.execute(
                    "SELECT f.path FROM scope_names AS n JOIN scope_files AS f"
                    " ON f.id = n.file WHERE n.name = ?",
                    (leaf,),
                )
            }
        finally:
            con.close()
        usable = {
            path: ScopeFacts(
                is_copybook=file.is_copybook,
                units=file.units,
                declared=frozenset({leaf}) if path in declaring else frozenset(),
                unresolved=file.unresolved,
            )
            for path, file in held.items()
            if file.usable
        }
        return usable, set(held) - set(usable), missing

    def core_facts(self) -> dict[str, Any]:
        """Path -> the ``FileFacts`` (without its heavy fields) of every
        file stored under this key: what the facts store starts from when
        the per-user cache has nothing. A row that cannot be read is left
        out, so that file is computed."""
        try:
            con = self._connect()
        except core_db.DB_ERRORS:
            log.debug("facts not read from %s", self.shown, exc_info=True)
            return {}
        try:
            rows = con.execute(
                "SELECT path, core FROM scope_files WHERE key = ? AND core IS NOT NULL",
                (self.key,),
            ).fetchall()
        except core_db.DB_ERRORS:
            log.debug("facts not read from %s", self.shown, exc_info=True)
            return {}
        finally:
            con.close()
        found: dict[str, Any] = {}
        for path, blob in rows:
            try:
                found[path] = facts_json.decode(_unblob(blob))
            except (zlib.error, KeyError, TypeError, ValueError):
                log.debug(
                    "facts of %s not read from %s", path, self.shown, exc_info=True
                )
        return found

    def stored_core(self) -> dict[str, Any]:
        """Path -> the ``FileFacts`` (without its heavy fields) of every
        file whose extraction derived facts, from ``file_facts.core``: the
        facts store's start from a scan, without unpickling the whole
        facts. A row whose versions are not the current ones, or whose
        blob cannot be read, is left out, so that file is computed.
        Currency is the caller's stamps check."""
        from lucille.cobol.api import FACTS_VERSION
        from lucille.scan.api import EXTRACT_VERSION

        try:
            con = self._connect()
        except core_db.DB_ERRORS:
            log.debug("stored core not read from %s", self.shown, exc_info=True)
            return {}
        try:
            rows = con.execute(
                "SELECT f.path, ff.core FROM file_facts ff"
                " JOIN files f ON f.id = ff.file_id"
                " WHERE ff.extract_version = ? AND ff.facts_version = ?"
                " AND ff.core IS NOT NULL",
                (EXTRACT_VERSION, FACTS_VERSION),
            ).fetchall()
        except core_db.DB_ERRORS:
            log.debug("stored core not read from %s", self.shown, exc_info=True)
            return {}
        finally:
            con.close()
        found: dict[str, Any] = {}
        for path, blob in rows:
            try:
                found[path] = facts_json.decode(_unblob(blob))
            except (zlib.error, KeyError, TypeError, ValueError):
                log.debug(
                    "stored core of %s not read from %s",
                    path,
                    self.shown,
                    exc_info=True,
                )
        return found

    def stored_scope(
        self, paths: list[str]
    ) -> dict[str, tuple[Any, bytes | None, bytes | None]]:
        """Of *paths*: each one's ``file_facts.scope`` payload (with its
        ``core`` and ``heavy`` blobs) whose extraction stamps still hold,
        for the fill to write ``scope_files`` rows from without unpickling
        the whole facts or re-encoding anything. A file without a current
        scope blob is left out, so it is computed."""
        from lucille.cobol.api import FACTS_VERSION, read_scope_payload
        from lucille.scan.api import EXTRACT_VERSION

        try:
            con = self._connect()
        except core_db.DB_ERRORS:
            log.debug("stored scope not read from %s", self.shown, exc_info=True)
            return {}
        try:
            rows = con.execute(
                "SELECT f.path, ff.scope, ff.core, ff.heavy FROM file_facts ff"
                " JOIN files f ON f.id = ff.file_id"
                " WHERE ff.extract_version = ? AND ff.facts_version = ?"
                " AND ff.scope IS NOT NULL",
                (EXTRACT_VERSION, FACTS_VERSION),
            ).fetchall()
        except core_db.DB_ERRORS:
            log.debug("stored scope not read from %s", self.shown, exc_info=True)
            return {}
        finally:
            con.close()
        stamp_of = functools.cache(_stamp)
        found: dict[str, tuple[Any, bytes | None, bytes | None]] = {}
        for path, blob, core, heavy in rows:
            requested = _requested_for(paths, path)
            if requested is None or requested in found:
                continue
            payload = read_scope_payload(blob)
            if payload is None:
                continue
            if any(
                stamp_of(name) != (None if value is None else tuple(value))
                for name, value in payload.stamps.items()
            ):
                continue
            found[requested] = (payload, core, heavy)
        return found

    def heavy_facts(self, paths: list[str]) -> dict[str, dict[str, Any]]:
        """Path -> the heavy fields stored for each of *paths*
        (``lineage``, ``lineage_problems``, ``statements``) with the
        ``stamps`` they are valid for: from ``file_facts.heavy`` when the
        extraction stored it, else from the ``scope_files`` row under this
        key. A row that cannot be read is left out, so that file's are
        computed."""
        from lucille.cobol.api import FACTS_VERSION, read_scope_payload
        from lucille.scan.api import EXTRACT_VERSION

        found: dict[str, dict[str, Any]] = {}
        try:
            con = self._connect()
        except core_db.DB_ERRORS:
            log.debug("heavy facts not read from %s", self.shown, exc_info=True)
            return found
        try:
            rows = con.execute(
                "SELECT f.path, ff.heavy, ff.scope FROM file_facts ff"
                " JOIN files f ON f.id = ff.file_id"
                " WHERE ff.extract_version = ? AND ff.facts_version = ?"
                " AND ff.heavy IS NOT NULL",
                (EXTRACT_VERSION, FACTS_VERSION),
            ).fetchall()
            for path, blob, scope_blob in rows:
                requested = _requested_for(paths, path)
                if requested is None or requested in found or scope_blob is None:
                    continue
                try:
                    held = facts_json.decode_heavy(_unblob(blob))
                except (zlib.error, KeyError, TypeError, ValueError):
                    log.debug("heavy facts of %s not read", path, exc_info=True)
                    continue
                payload = read_scope_payload(scope_blob)
                if payload is None:
                    continue
                held["stamps"] = payload.stamps
                held["scope_rows"] = payload.scope_rows
                found[requested] = held
            remaining = [path for path in paths if path not in found]
            if remaining:
                marks = ", ".join("?" for _ in remaining)
                rows = con.execute(
                    f"SELECT path, stamps, heavy FROM scope_files"  # noqa: S608
                    f" WHERE key = ? AND heavy IS NOT NULL AND path IN ({marks})",
                    (self.key, *remaining),
                ).fetchall()
                for path, stamps, blob in rows:
                    try:
                        held = facts_json.decode_heavy(_unblob(blob))
                    except (zlib.error, KeyError, TypeError, ValueError):
                        log.debug("heavy facts of %s not read", path, exc_info=True)
                        continue
                    held["stamps"] = {
                        name: None if value is None else (value[0], value[1])
                        for name, value in json.loads(stamps).items()
                    }
                    found[path] = held
        except core_db.DB_ERRORS:
            log.debug("heavy facts not read from %s", self.shown, exc_info=True)
        finally:
            con.close()
        return found

    def survey(self, held: dict[str, HeldFile], paths: list[str]) -> Survey:
        """The files of *paths* (in that order), the ones that failed and
        each one's caveats, as the facts store's own survey records them."""
        survey = Survey()
        for path in paths:
            file = held.get(path)
            if file is None:
                continue
            survey.files.append(file.display)
            if file.failed is not None:
                survey.failed[file.display] = file.failed
            for caveat in file.caveats:
                seen = survey.file_caveats.setdefault(file.display, [])
                if caveat not in seen:
                    seen.append(caveat)
        return survey

    def verbs(self, held: dict[str, HeldFile]) -> set[str]:
        """Every verb the statements of the *held* files use."""
        ids = {file.id for file in held.values()}
        con = self._connect()
        try:
            found = con.execute("SELECT DISTINCT file, verb FROM statements").fetchall()
        finally:
            con.close()
        return {verb for file, verb in found if file in ids}

    def statements(
        self,
        held: dict[str, HeldFile],
        paths: list[str],
        *,
        verb: str | None = None,
        operand: str | None = None,
        verbs: tuple[str, ...] = (),
    ) -> list[Any]:
        """The statements of the *held* files, in the order of *paths* then
        of each file, as ``navigation.StatementRow``. *verb* keeps those
        whose verb is it or starts with its words; *operand* those naming
        it (bare, or by the last name of a qualified one); *verbs* those
        whose first verb word is one of them. Each is a first cut only: the
        caller applies its own exact test to what comes back."""
        from lucille.cobol.api import StatementRow

        where, args = ["1 = 1"], []
        if verb:
            asked = _verb_words(verb)
            where.append("(verb_words = ? OR substr(verb_words, 1, ?) = ?)")
            args += [asked, len(asked) + 1, asked + " "]
        if verbs:
            marks = " OR ".join(
                "verb_words = ? OR substr(verb_words, 1, ?) = ?" for _ in verbs
            )
            where.append(f"({marks})")
            for one in verbs:
                args += [one, len(one) + 1, one + " "]
        if operand:
            leaf = operand.split(" OF ")[0].strip()
            where.append(
                "id IN (SELECT statement FROM statement_operands"
                " WHERE name = ? OR leaf = ?)"
            )
            args += [operand, leaf]
        order = {
            held[path].id: index for index, path in enumerate(paths) if path in held
        }
        con = self._connect()
        try:
            found = con.execute(
                "SELECT file, seq, program, source_file, line, verb, paragraph,"
                " section, text, operands FROM statements"
                f" WHERE {' AND '.join(where)}",  # noqa: S608
                args,
            ).fetchall()
        finally:
            con.close()
        kept = sorted(
            (row for row in found if row[0] in order),
            key=lambda row: (order[row[0]], row[1]),
        )
        return [
            StatementRow(
                program=row[2],
                file=row[3],
                line=row[4],
                verb=row[5],
                paragraph=row[6],
                section=row[7],
                text=row[8],
                operands=json.loads(row[9]),
            )
            for row in kept
        ]

    def rows(self, path: str) -> list[tuple[str, list[Any]]]:
        """(unit name, its rows) for each program unit of *path*, as
        ``tools.scope.file_rows`` returned them."""
        con = self._connect()
        try:
            held = con.execute(
                "SELECT rows FROM scope_files WHERE path = ?", (path,)
            ).fetchone()
        finally:
            con.close()
        if held is None or held[0] is None:
            return []
        units = json.loads(zlib.decompress(held[0]).decode("utf-8"))
        return [(name, [_decode(row) for row in rows]) for name, rows in units]

    def write(
        self,
        entries: list[tuple[Any, list[tuple[str, list[Any]]] | None, list[Any] | None]],
    ) -> bool:
        """Store each (file facts, its scope rows, its statements) of
        *entries*; scope rows None marks a file ``change_scope`` parses on
        demand, statements None a file with none stored. Best-effort: a
        failed write costs the next question a parse. Whether they were
        stored."""

        def apply(batch: _Batch) -> None:
            for facts, rows, statements in entries:
                batch.add(facts, rows, statements)

        return self._store(apply)

    def write_stored(
        self,
        entries: list[tuple[str, Any, bytes | None, bytes | None]],
    ) -> bool:
        """Store each (path, scope payload, core blob, heavy blob) of
        *entries* as the ``scope_files`` rows :meth:`stored_scope` read
        them from, copying the core and heavy blobs verbatim. Best-effort,
        as :meth:`write`. Whether they were stored."""

        def apply(batch: _Batch) -> None:
            for path, payload, core, heavy in entries:
                batch.add_stored(path, payload, core, heavy)

        return self._store(apply)

    def _store(self, apply: Callable[[_Batch], None]) -> bool:
        try:
            con = self._connect(write=True)
        except core_db.DB_ERRORS:
            log.debug("scope facts not stored in %s", self.shown, exc_info=True)
            return False
        try:
            if not core_db.is_postgres(con):
                # Rebuilt from the facts if lost: a sync per batch is all it needs.
                con.execute("PRAGMA synchronous = NORMAL")
            with con:
                batch = _Batch(con, self.key)
                apply(batch)
                batch.flush()
        except (sqlite3.Error, core_db.DatabaseError, TypeError, ValueError):
            log.debug("scope facts not stored in %s", self.shown, exc_info=True)
            return False
        finally:
            con.close()
        return True


#: The tables one ``ScopeDatabase.write`` fills, in insert order.
_TABLES = (
    "scope_files",
    "program_dd_uses",
    "scope_names",
    "field_declarations",
    "field_references",
    "statements",
    "statement_operands",
)

#: The tables a rewritten file's rows are deleted from, before its own.
_CHILD_TABLES = (
    "scope_names",
    "field_declarations",
    "field_references",
    "statements",
    "program_dd_uses",
)

_INSERT_FILE = (
    "INSERT INTO scope_files (path, key, stamps, usable, is_copybook,"
    " units, unresolved, rows, display, failed, caveats, has_statements,"
    " uses, core, heavy)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_INSERT_STATEMENT = (
    "INSERT INTO statements (file, seq, program, source_file, line,"
    " verb, verb_words, paragraph, section, text, operands)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_INSERTS = {
    "scope_files": "INSERT INTO scope_files (id, path, key, stamps, usable,"
    " is_copybook, units, unresolved, rows, display, failed, caveats,"
    " has_statements, uses, core, heavy)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
    "program_dd_uses": "INSERT INTO program_dd_uses (file, unit, program,"
    " ddname, mode, file_name, opened_in, line) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
    "scope_names": "INSERT INTO scope_names (file, name) VALUES (?, ?)",
    "field_declarations": "INSERT INTO field_declarations (file, unit, program,"
    " seq, name, declared_in, parent) VALUES (?, ?, ?, ?, ?, ?, ?)",
    "field_references": "INSERT INTO field_references (file, program, field,"
    " referenced_in, line) VALUES (?, ?, ?, ?, ?)",
    "statements": "INSERT INTO statements (id, file, seq, program, source_file,"
    " line, verb, verb_words, paragraph, section, text, operands)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
    "statement_operands": "INSERT INTO statement_operands (statement, name,"
    " leaf, roles) VALUES (?, ?, ?, ?)",
}


def _next_id(con: core_db.DbConnection, table: str) -> int:
    """The id the next row of *table* takes: one past its highest."""
    row = con.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}").fetchone()  # noqa: S608
    return int(row[0]) + 1 if row else 1


class _Batch:
    """The rows of one ``ScopeDatabase.write`` call, collected across its
    files and inserted with one ``executemany`` per table. On SQLite the
    ids of ``scope_files`` and ``statements`` are assigned here, one past
    the table's highest, instead of one ``INSERT ... RETURNING`` per row:
    a cold scan of 1,000 programs writes 200,000 statements."""

    def __init__(self, con: core_db.DbConnection, key: str) -> None:
        self.con = con
        self.key = key
        #: SQLite: ids are assigned here, not by one INSERT per row.
        self.arithmetic = not core_db.is_postgres(con)
        self.existing = {row[0] for row in con.execute("SELECT path FROM scope_files")}
        self.next_file = _next_id(con, "scope_files") if self.arithmetic else 0
        self.next_statement = _next_id(con, "statements") if self.arithmetic else 0
        self.rows: dict[str, list[tuple[Any, ...]]] = {name: [] for name in _TABLES}

    def add(
        self,
        facts: Any,
        rows: list[tuple[str, list[Any]]] | None,
        statements: list[Any] | None,
    ) -> None:
        path = facts.path
        if path in self.existing:
            self._delete(path)
        self.existing.add(path)
        file = self._file(facts, rows, statements is not None)
        if statements is not None:
            self._statements(file, statements)

    def add_stored(
        self,
        path: str,
        payload: Any,
        core: bytes | None,
        heavy: bytes | None,
    ) -> None:
        """One file from a ``file_facts.scope`` payload: the same
        ``scope_files`` row :meth:`add` writes from computed facts, with
        the core and heavy blobs copied verbatim and nothing re-encoded."""
        if path in self.existing:
            self._delete(path)
        self.existing.add(path)
        scope = payload.scope
        usable = payload.scope_rows is not None and scope is not None
        values = (
            path,
            self.key,
            json.dumps(
                {k: (None if v is None else list(v)) for k, v in payload.stamps.items()}
            ),
            1 if usable else 0,
            1 if usable and scope.is_copybook else 0,
            json.dumps(list(scope.units) if usable else []),
            json.dumps([list(pair) for pair in scope.unresolved] if usable else []),
            _packed(payload.scope_rows) if usable else None,
            payload.display,
            None,
            json.dumps(
                [[kind, detail, effect] for kind, detail, effect in payload.caveats]
            ),
            1,
            None if payload.uses is None else json.dumps(payload.uses),
            core,
            heavy,
        )
        file = self._insert_file_row(values)
        self._dd_uses(file, payload.uses)
        if usable:
            self._scope_children(file, scope, payload.scope_rows)
        self._statements(file, payload.statements)

    def flush(self) -> None:
        for table in _TABLES:
            rows = self.rows[table]
            if rows:
                self.con.executemany(_INSERTS[table], rows)

    def _delete(self, path: str) -> None:
        """Drop the rows *path* already has (a file rewritten)."""
        con = self.con
        con.execute(
            "DELETE FROM statement_operands WHERE statement IN (SELECT s.id FROM"
            " statements AS s JOIN scope_files AS f ON f.id = s.file"
            " WHERE f.path = ?)",
            (path,),
        )
        for table in _CHILD_TABLES:
            con.execute(
                f"DELETE FROM {table} WHERE file IN"  # noqa: S608
                " (SELECT id FROM scope_files WHERE path = ?)",
                (path,),
            )
        con.execute("DELETE FROM scope_files WHERE path = ?", (path,))

    def _file(
        self,
        facts: Any,
        rows: list[tuple[str, list[Any]]] | None,
        has_statements: bool,
    ) -> int:
        scope = facts.scope
        uses = facts.uses if facts.failed is None else None
        usable = rows is not None and scope is not None and facts.failed is None
        values = (
            facts.path,
            self.key,
            json.dumps(
                {k: (None if v is None else list(v)) for k, v in facts.stamps.items()}
            ),
            1 if usable else 0,
            1 if usable and scope.is_copybook else 0,
            json.dumps(list(scope.units) if usable else []),
            json.dumps([list(pair) for pair in scope.unresolved] if usable else []),
            _packed(rows) if usable and rows is not None else None,
            facts.display,
            facts.failed,
            json.dumps([[c.kind, c.detail, c.effect] for c in facts.caveats]),
            1 if has_statements else 0,
            None if uses is None else json.dumps(uses),
            _blob(facts_json.encode(facts)),
            _blob(facts_json.encode_heavy(facts)) if facts.heavy else None,
        )
        file = self._insert_file_row(values)
        self._dd_uses(file, uses)
        if usable and rows is not None:
            self._scope_children(file, scope, rows)
        return file

    def _insert_file_row(self, values: tuple[Any, ...]) -> int:
        if self.arithmetic:
            file = self.next_file
            self.next_file += 1
            self.rows["scope_files"].append((file, *values))
            return file
        return core_db.insert_returning_id(self.con, _INSERT_FILE, values)

    def _dd_uses(self, file: int, uses: list[dict[str, Any]] | None) -> None:
        self.rows["program_dd_uses"] += [
            (file, index, unit["program"], ddname, *one)
            for index, unit in enumerate(uses or [])
            for ddname, opens in unit["opens"].items()
            for one in opens
        ]

    def _scope_children(
        self,
        file: int,
        scope: Any,
        rows: list[tuple[str, list[Any]]],
    ) -> None:
        self.rows["scope_names"] += [(file, name) for name in sorted(scope.declared)]
        for index, (program, unit_rows) in enumerate(rows):
            self.rows["field_declarations"] += [
                (
                    file,
                    index,
                    program,
                    seq,
                    row.name,
                    row.where or "",
                    row.ancestors[0] if row.ancestors else "",
                )
                for seq, row in enumerate(unit_rows)
            ]
            self.rows["field_references"] += [
                (file, program, row.name, where, line)
                for row in unit_rows
                for where, lines in row.references
                for line in lines
            ]

    def _statements(self, file: int, statements: list[Any]) -> None:
        for seq, row in enumerate(statements):
            values = (
                file,
                seq,
                row.program,
                row.file,
                row.line,
                row.verb,
                _verb_words(row.verb),
                row.paragraph,
                row.section,
                row.text,
                # sorted: two scans of the same code store the same bytes
                json.dumps(row.operands, sort_keys=True),
            )
            if self.arithmetic:
                statement = self.next_statement
                self.next_statement += 1
                self.rows["statements"].append((statement, *values))
            else:
                statement = core_db.insert_returning_id(
                    self.con, _INSERT_STATEMENT, values
                )
            self.rows["statement_operands"] += [
                (statement, name, name.rsplit(".", 1)[-1], " ".join(roles))
                for name, roles in sorted(row.operands.items())
            ]


def synced(
    workspace: Any, store: Any
) -> tuple[ScopeDatabase, dict[str, HeldFile], list[str]] | None:
    """*workspace*'s scan database with a current row for every program
    file, those rows by path, and the program files in order; None when the
    checkout has no scan database with the tables. The files without a
    current row are taken from the facts *store* (parsed when it has none
    either) and written first."""
    database = open_for(workspace, store.config_key())
    if database is None:
        return None
    paths = [str(p) for p in workspace.program_files()]
    held, missing = database.files(paths)
    if missing and read_only(workspace):
        # a read-only tool (MCP readOnlyHint, or run_command's child) leaves
        # the checkout's database as it is: the facts store answers instead
        return None
    stored: dict[str, tuple[Any, bytes | None, bytes | None]] = {}
    if missing:
        # A scan's extraction already derived these files' scope and
        # statements: write their rows from the stored blobs, and compute
        # only the files without a current one.
        stored = database.stored_scope(list(missing))
        if stored and database.write_stored(
            [
                (path, payload, core, heavy)
                for path, (payload, core, heavy) in stored.items()
            ]
        ):
            missing = missing - set(stored)
            _keep_stored_graph_parts(workspace, database, stored)
    if missing:
        # Each file's rows are written as soon as its facts are computed,
        # beside the workers still computing the rest, not all at the end.
        streamed = _Streamed(workspace, database)
        store.on_computed = (threading.get_ident(), streamed.computed)
        try:
            computed = store.facts([Path(p) for p in paths if p in missing], heavy=True)
        except BaseException:
            # stopped (Ctrl+C) or failed: what is committed stays, the
            # queued rest is dropped rather than written before giving up
            streamed.close(discard=True)
            raise
        finally:
            store.on_computed = None
        streamed.close()
        entries = []
        for facts in computed:
            if facts.transient or facts.path in streamed.written:
                continue
            usable = facts.scope is not None and facts.failed is None
            rows = store.scope_rows(Path(facts.path)) if usable else None
            statements = list(facts.statements) if facts.failed is None else None
            entries.append((facts, rows, statements))
        if entries:
            database.write(entries)
            _keep_graph_parts(workspace, database, [facts for facts, _, _ in entries])
        held, _ = database.files(paths)
    elif stored:
        held, _ = database.files(paths)
    return database, held, paths


#: Files whose rows :class:`_Streamed` writes in one transaction.
_STREAM_BATCH = 64


class _Streamed:
    """Writes the scope rows and call-graph part of each file the facts
    store computes, on a thread of its own, in batches, while the workers
    compute the next files: the database writes no longer wait for the
    last file and then run alone. :attr:`written` holds the files whose
    rows it stored; :func:`synced` writes the rest itself."""

    def __init__(self, workspace: Any, database: ScopeDatabase) -> None:
        self.workspace = workspace
        self.database = database
        self.written: set[str] = set()
        self._queue: queue.SimpleQueue[Any] = queue.SimpleQueue()
        self._discard = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="lucille-scope-writer", daemon=True
        )
        self._thread.start()

    def computed(self, facts: Any) -> None:
        """The facts store's listener: one file's facts, just computed.
        Only facts whose rows are all in memory are taken (their scope
        rows read from nowhere else)."""
        if facts.failed is None and (
            not facts.heavy or (facts.scope is not None and facts.scope_rows is None)
        ):
            return
        self._queue.put(facts)

    def close(self, *, discard: bool = False) -> None:
        """Write what is queued, then stop; with *discard*, stop after the
        batch being written and drop the rest."""
        if discard:
            self._discard.set()
        self._queue.put(None)
        self._thread.join()

    def _run(self) -> None:
        done = False
        while not done:
            batch = [self._queue.get()]
            while len(batch) < _STREAM_BATCH:
                try:
                    batch.append(self._queue.get_nowait())
                except queue.Empty:
                    break
            done = None in batch
            kept = [facts for facts in batch if facts is not None]
            if kept and not self._discard.is_set():
                self._write(kept)

    def _write(self, batch: list[Any]) -> None:
        entries = []
        for facts in batch:
            usable = facts.scope is not None and facts.failed is None
            rows = facts.scope_rows if usable else None
            statements = list(facts.statements) if facts.failed is None else None
            entries.append((facts, rows, statements))
        try:
            if not self.database.write(entries):
                self._discard.set()
                return
            _keep_graph_parts(self.workspace, self.database, batch)
        except Exception:  # noqa: BLE001 -- synced writes these files itself
            log.debug("scope rows not streamed", exc_info=True)
            # e.g. a database another writer keeps locked: no more batches,
            # each waiting its own timeout; synced tries the rest once
            self._discard.set()
            return
        self.written.update(facts.path for facts in batch)
        for facts in batch:
            _release_heavy(facts)


def _release_heavy(facts: Any) -> None:
    """Drop what the database now holds from memory: a checkout's lineage
    and statements, kept for every file until the scan ended, took gigabytes.
    The facts store reads them back from the database when a tool asks."""
    if facts.failed is not None or not facts.heavy:
        return
    facts.heavy = False  # first: FactsStore._row re-checks it after reading
    facts.lineage = []
    facts.lineage_problems = []
    facts.statements = []


def read_only(workspace: Any) -> bool:
    """Whether the tool now running promised to write nothing: the MCP
    server marks *workspace* so for a read-only tool, and ``run_command``
    starts its child with ``LUCILLE_READ_ONLY=1``."""
    return bool(getattr(workspace, "read_only", False)) or (
        os.environ.get("LUCILLE_READ_ONLY") == "1"
    )


def _parses_as_graph_command(config: Any) -> bool:
    """Whether a file's parse here is the one ``lu cobol analyze
    codebase-graph`` (and ``copybook-impact``) makes from the checkout: that
    command takes the copybook paths and nothing else that this config
    could set."""
    return not (
        config.define
        or config.source_format
        or config.debug_lines
        or config.abend_programs
    )


def _keep_graph_parts(
    workspace: Any, database: ScopeDatabase, entries: list[Any]
) -> None:
    """Keep each file's call-graph part where the call-graph commands look
    for it when they are run from the root with the database as their
    ``--cache-dir`` (the scan runs one after the facts are in), so they do
    not parse the file again. Nothing is kept when this process is not at
    the root (the commands spell a file by its path from there) or the
    config makes this parse another one than theirs; they then work the
    part out themselves, as they do for any file that has none."""
    root = Path(workspace.root)
    try:
        at_root = Path.cwd().resolve() == root.resolve()
    except OSError:
        return
    if not at_root or not _parses_as_graph_command(workspace.config):
        return
    from lucille.cobol.api import CodebaseGraphBuilder, batched_cache_writes

    builder = CodebaseGraphBuilder(copybook_paths=list(workspace.config.copybook_path))
    with batched_cache_writes():
        for facts in entries:
            part = facts.graph_part
            if part is None or facts.failed is not None:
                continue
            try:
                spelled = str(Path(facts.path).relative_to(root))
            except ValueError:
                continue
            builder.keep(
                str(database.path),
                part,
                spelled=spelled,
                own=facts.stamps.get(facts.path),
            )


def _keep_stored_graph_parts(
    workspace: Any,
    database: ScopeDatabase,
    stored: dict[str, tuple[Any, bytes | None, bytes | None]],
) -> None:
    """The call-graph parts of files written from stored scope blobs: the
    same :func:`_keep_graph_parts` the computed path keeps, from each
    file's core blob instead of a parse."""
    root = Path(workspace.root)
    try:
        at_root = Path.cwd().resolve() == root.resolve()
    except OSError:
        return
    if not at_root or not _parses_as_graph_command(workspace.config):
        return
    entries = []
    for core in (entry[1] for entry in stored.values()):
        if core is None:
            continue
        try:
            entries.append(facts_json.decode(_unblob(core)))
        except (zlib.error, KeyError, TypeError, ValueError):
            log.debug("stored core not read for graph part", exc_info=True)
    if entries:
        _keep_graph_parts(workspace, database, entries)


def _has_facts_db(
    resolved_root: Path, cache_dir: Path | None
) -> tuple[bool, Path | None]:
    import hashlib

    from .facts import default_cache_dir

    facts_dir: Path | None = None
    has_facts = False
    try:
        facts_dir = cache_dir if cache_dir is not None else default_cache_dir()
        root_hash = hashlib.sha256(str(resolved_root).encode()).hexdigest()[:16]
        has_facts = (facts_dir / f"facts-{root_hash}.sqlite").is_file()
    except OSError:
        facts_dir = None
    has_scan = workdir.default_db(resolved_root, migrate=False).is_file()
    return (has_facts or has_scan), facts_dir


def _resolve_graph_config(
    resolved_root: Path,
    copybook_paths: tuple[str, ...],
    config: Any | None,
    config_explicit: bool,
) -> tuple[Any, tuple[str, ...]] | None:
    from dataclasses import replace

    from lucille.cobol.api import ProjectConfig, load_project_config

    from .workspace import _root_config_file

    ws_config = config if isinstance(config, ProjectConfig) else ProjectConfig()
    if not config_explicit and ws_config.source is None:
        found = _root_config_file(resolved_root)
        if found is not None:
            try:
                ws_config = load_project_config(path=found)
            except Exception:  # noqa: BLE001 -- invalid config falls back to build
                log.debug("ignoring unreadable project config %s", found, exc_info=True)
                return None
    toml_copybook_path = ws_config.copybook_path
    ws_config = replace(ws_config, copybook_path=copybook_paths)
    if not _parses_as_graph_command(ws_config):
        return None
    return ws_config, toml_copybook_path


def _load_stored_facts(
    resolved_root: Path,
    ws_config: Any,
    toml_copybook_path: tuple[str, ...],
    given_copybook_paths: tuple[str, ...],
    facts_dir: Path | None,
) -> dict[str, Any]:
    from dataclasses import replace

    from .envelope import ToolError
    from .facts import FactsStore
    from .workspace import Workspace

    def _load_for(cfg: Any) -> dict[str, Any]:
        try:
            workspace = Workspace(resolved_root, cfg)
        except (ToolError, ValueError):
            return {}
        if workspace.refused_copybook_dirs:
            return {}
        return FactsStore(workspace, workers=1, cache_dir=facts_dir).load_cached()

    loaded = _load_for(ws_config)
    if (
        not loaded
        and given_copybook_paths
        and toml_copybook_path
        and [Path(p).resolve() for p in given_copybook_paths]
        == [Path(p).resolve() for p in toml_copybook_path]
    ):
        loaded = _load_for(replace(ws_config, copybook_path=toml_copybook_path))
    return loaded


def stored_graph_parts(
    root: Path,
    copybook_paths: Iterable[str],
    *,
    cache_dir: Path | None = None,
    config: Any | None = None,
    config_explicit: bool = False,
) -> dict[str, Any]:
    """Current ``GraphPart``s already stored in the ``lu init`` facts cache
    or scan database for *root*, keyed by resolved path, without parsing.

    Returns ``{}`` when no facts database exists for *root*, when the config
    parses differently from ``codebase-graph`` / ``copybook-impact``, or when
    no stored facts match the current config key.
    """
    resolved_root = root.resolve()
    if not resolved_root.is_dir():
        return {}
    exists, facts_dir = _has_facts_db(resolved_root, cache_dir)
    if not exists:
        return {}
    given_copybook_paths = tuple(copybook_paths)
    resolved_cfg = _resolve_graph_config(
        resolved_root, given_copybook_paths, config, config_explicit
    )
    if resolved_cfg is None:
        return {}
    ws_config, toml_copybook_path = resolved_cfg
    loaded = _load_stored_facts(
        resolved_root, ws_config, toml_copybook_path, given_copybook_paths, facts_dir
    )
    if not loaded:
        return {}
    stamp_of = functools.cache(_stamp)
    return {
        path_str: facts.graph_part
        for path_str, facts in loaded.items()
        if facts.graph_part is not None
        and facts.failed is None
        and not any(stamp_of(name) != held for name, held in facts.stamps.items())
    }


def _stays_under(path: Path, root: Path) -> bool:
    """Whether *path*, its links followed, stays under *root*."""
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError):
        return False


def scan_target(workspace: Any) -> Path | str | None:
    """*workspace*'s scan database (a file that exists, or a PostgreSQL
    URL), or None when it has none."""
    custom = getattr(workspace, "scan_db", None)
    target: Path | str
    if custom is not None:
        target = (
            str(custom).strip() if core_db.is_postgres_url(custom) else Path(custom)
        )
    else:
        configured = core_db.configured_db(workspace.root)
        if configured is not None and core_db.is_postgres_url(configured):
            target = configured
        else:
            target = workdir.default_db(workspace.root, migrate=False)
    if isinstance(target, Path):
        if not target.is_file():
            return None
        if custom is None and not _stays_under(target, Path(workspace.root)):
            # a linked .lucille (or database) would take the rows outside
            return None
    return target


def read_scan(workspace: Any) -> core_db.DbConnection | None:
    """A read-only connection to *workspace*'s scan database, or None."""
    target = scan_target(workspace)
    if target is None:
        return None
    try:
        return _open_db(target, write=False)
    except (OSError, sqlite3.Error, core_db.DatabaseError):
        log.debug(
            "scan database %s not read",
            core_db.redact_db_url(str(target)),
            exc_info=True,
        )
        return None


def open_for(workspace: Any, key: str) -> ScopeDatabase | None:
    """The scope tables of *workspace*'s scan database, or None when it has
    no scan database or one from before the tables as they are now."""
    target = scan_target(workspace)
    if target is None:
        return None
    try:
        con = _open_db(target, write=False)
        try:
            # The newest column: a database from before it is not written to.
            found = "heavy" in core_db.table_columns(
                con, "scope_files"
            ) and "scope" in core_db.table_columns(con, "file_facts")
        finally:
            con.close()
    except (OSError, sqlite3.Error, core_db.DatabaseError):
        return None
    return ScopeDatabase(target, key) if found else None
