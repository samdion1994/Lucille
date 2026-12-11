"""Reachability of scanned programs from stored entry points.

Reads the ``entry_points``, ``flow_nodes`` and ``entry_point_members``
relations written by ``lucille.scan.flows`` without walking the call graph,
so call cycles are inherently safe. Program files are identified by
``files.kind IN ('program', 'exec')``, matching ``program_overview`` in
``lucille.scan.metrics``.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

#: Schema objects created by ``lucille.scan.flows.SCHEMA``.
_FLOW_OBJECTS: frozenset[str] = frozenset(
    {"entry_points", "flow_nodes", "entry_point_members"}
)

#: ``files.kind`` values treated as program files (matches ``program_overview``).
PROGRAM_KINDS: tuple[str, ...] = ("program", "exec")


@dataclass(frozen=True)
class EntryRef:
    """An entry point that reaches a file: its kind, name and defining file path."""

    kind: str
    name: str
    path: str


@dataclass(frozen=True)
class Unreachable:
    """A program file reached by no stored entry point."""

    file_id: int
    name: str
    path: str


def has_flow_tables(con: sqlite3.Connection) -> bool:
    """Whether *con* holds the flow tables (``entry_points``, ``flow_nodes``
    and ``entry_point_members``), empty or not."""
    found = {
        row[0]
        for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
        )
    }
    return _FLOW_OBJECTS <= found


def has_flows(con: sqlite3.Connection) -> bool:
    """Whether *con* has populated flow tables (``entry_points``,
    ``flow_nodes`` and ``entry_point_members``) with at least one entry point.
    Empty tables are False: a scan that found no entry point and one whose
    flows write failed (rolled back) look the same in the database.
    """
    if not has_flow_tables(con):
        return False
    return con.execute("SELECT 1 FROM entry_points LIMIT 1").fetchone() is not None


def unreachable(con: sqlite3.Connection) -> list[Unreachable]:
    """Program files that appear in no ``entry_point_members`` row and are not
    an entry point's own file, sorted by ``path`` then ``name``. Returns ``[]``
    when :func:`has_flows` is ``False``."""
    if not has_flows(con):
        return []
    marks = ", ".join("?" for _ in PROGRAM_KINDS)
    rows = con.execute(
        "SELECT f.id, f.name, f.path FROM files f"
        f" WHERE f.kind IN ({marks})"
        " AND NOT EXISTS ("
        "     SELECT 1 FROM entry_point_members m WHERE m.file_id = f.id"
        " )"
        " AND NOT EXISTS ("
        "     SELECT 1 FROM entry_points e WHERE e.file_id = f.id"
        " )"
        " ORDER BY f.path, f.name",
        PROGRAM_KINDS,
    ).fetchall()
    return [
        Unreachable(file_id=int(file_id), name=str(name), path=str(path))
        for file_id, name, path in rows
    ]


def reached_by(con: sqlite3.Connection, file_id: int) -> list[EntryRef]:
    """Every entry point whose ``entry_point_members`` include *file_id* or
    whose own file is *file_id*, deduplicated and sorted by ``kind``,
    ``name``, ``path``. Returns ``[]`` when :func:`has_flows` is ``False``."""
    if not has_flows(con):
        return []
    rows = con.execute(
        "SELECT DISTINCT e.kind, e.name, f.path"
        " FROM entry_points e"
        " JOIN files f ON f.id = e.file_id"
        " WHERE e.file_id = ?"
        "    OR EXISTS ("
        "        SELECT 1 FROM entry_point_members m"
        "        WHERE m.entry_point_id = e.id AND m.file_id = ?"
        "    )"
        " ORDER BY e.kind, e.name, f.path",
        (file_id, file_id),
    ).fetchall()
    return [
        EntryRef(kind=str(kind), name=str(name), path=str(path))
        for kind, name, path in rows
    ]
