"""``change_scope``'s facts, kept in the scan database.

``lu scan`` writes ``lucille-connections.db`` in the checkout. When it has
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

A row is used only while its key is the store's and every stamp still
holds, the rule the facts store applies to its own rows.
"""

from __future__ import annotations

import functools
import json
import logging
import sqlite3
import zlib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from lucille.scan.api import DEFAULT_DB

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
    from .tools.scope import ScopeRow

    return ScopeRow(
        name=held["name"],
        names=frozenset(held["names"]),
        ancestors=tuple(held["ancestors"]),
        ancestor_names=tuple(frozenset(names) for names in held["ancestor_names"]),
        where=held["where"],
        notes=tuple(held["notes"]),
        references=tuple((file, tuple(lines)) for file, lines in held["references"]),
        caveats=_caveats(held["caveats"]),
        reference_caveats=_caveats(held["reference_caveats"]),
    )


def _packed(rows: list[tuple[str, list[Any]]]) -> bytes:
    value = [[name, [_encode(row) for row in unit_rows]] for name, unit_rows in rows]
    return zlib.compress(json.dumps(value).encode("utf-8"), 6)


class ScopeDatabase:
    """The scope tables of the scan database at *path*, for the facts
    computed under the settings *key*."""

    def __init__(self, path: Path, key: str) -> None:
        self.path = path
        self.key = key

    def _connect(self, *, write: bool = False) -> sqlite3.Connection:
        if write:
            return sqlite3.connect(self.path, timeout=_TIMEOUT)
        return sqlite3.connect(
            self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=_TIMEOUT
        )

    def known(
        self, paths: list[str], leaf: str
    ) -> tuple[dict[str, Any], set[str], set[str]]:
        """Of *paths*: the :class:`~.facts.ScopeFacts` of each file whose
        row is current (``declared`` holds *leaf* alone, when the file
        declares it), the files whose current row says to parse them, and
        the files with no current row."""
        from .facts import ScopeFacts

        stamp_of = functools.cache(_stamp)
        usable: dict[str, Any] = {}
        parse: set[str] = set()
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
            rows = con.execute(
                "SELECT path, stamps, usable, is_copybook, units, unresolved"
                " FROM scope_files WHERE key = ?",
                (self.key,),
            ).fetchall()
        finally:
            con.close()
        wanted = set(paths)
        for path, stamps, ok, is_copybook, units, unresolved in rows:
            if path not in wanted:
                continue
            held = json.loads(stamps)
            if any(
                stamp_of(name) != (None if value is None else tuple(value))
                for name, value in held.items()
            ):
                continue
            if not ok:
                parse.add(path)
                continue
            usable[path] = ScopeFacts(
                is_copybook=bool(is_copybook),
                units=json.loads(units),
                declared=frozenset({leaf}) if path in declaring else frozenset(),
                unresolved=[
                    (detail, effect) for detail, effect in json.loads(unresolved)
                ],
            )
        return usable, parse, wanted - set(usable) - parse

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
        self, entries: list[tuple[Any, list[tuple[str, list[Any]]] | None]]
    ) -> None:
        """Store each (file facts, its rows) of *entries*; rows None marks a
        file to parse on demand. Best-effort: a failed write costs the next
        question a parse."""
        try:
            con = self._connect(write=True)
        except sqlite3.Error:
            log.debug("scope facts not stored in %s", self.path, exc_info=True)
            return
        try:
            with con:
                for facts, rows in entries:
                    self._write_file(con, facts, rows)
        except (sqlite3.Error, TypeError, ValueError):
            log.debug("scope facts not stored in %s", self.path, exc_info=True)
        finally:
            con.close()

    def _write_file(
        self,
        con: sqlite3.Connection,
        facts: Any,
        rows: list[tuple[str, list[Any]]] | None,
    ) -> None:
        path = facts.path
        for table in ("scope_names", "field_declarations", "field_references"):
            con.execute(
                f"DELETE FROM {table} WHERE file IN"  # noqa: S608
                " (SELECT id FROM scope_files WHERE path = ?)",
                (path,),
            )
        con.execute("DELETE FROM scope_files WHERE path = ?", (path,))
        scope = facts.scope
        usable = rows is not None and scope is not None and facts.failed is None
        file = con.execute(
            "INSERT INTO scope_files (path, key, stamps, usable, is_copybook,"
            " units, unresolved, rows) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                path,
                self.key,
                json.dumps(
                    {
                        k: (None if v is None else list(v))
                        for k, v in facts.stamps.items()
                    }
                ),
                1 if usable else 0,
                1 if usable and scope.is_copybook else 0,
                json.dumps(list(scope.units) if usable else []),
                json.dumps([list(pair) for pair in scope.unresolved] if usable else []),
                _packed(rows) if usable and rows is not None else None,
            ),
        ).lastrowid
        if not usable or rows is None:
            return
        con.executemany(
            "INSERT INTO scope_names (file, name) VALUES (?, ?)",
            [(file, name) for name in sorted(scope.declared)],
        )
        for index, (program, unit_rows) in enumerate(rows):
            con.executemany(
                "INSERT INTO field_declarations (file, unit, program, seq, name,"
                " declared_in, parent) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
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
                ],
            )
            con.executemany(
                "INSERT INTO field_references (file, program, field, referenced_in,"
                " line) VALUES (?, ?, ?, ?, ?)",
                [
                    (file, program, row.name, where, line)
                    for row in unit_rows
                    for where, lines in row.references
                    for line in lines
                ],
            )


def open_for(workspace: Any, key: str) -> ScopeDatabase | None:
    """The scope tables of *workspace*'s scan database, or None when it has
    no scan database or one from before the tables."""
    path = Path(workspace.root) / DEFAULT_DB
    if not path.is_file():
        return None
    try:
        con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            found = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table'"
                " AND name = 'scope_files'"
            ).fetchone()
        finally:
            con.close()
    except (OSError, sqlite3.Error):
        return None
    return ScopeDatabase(path, key) if found else None
