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


#: An ``ENTRY 'name'`` statement is a way in for a CALL, not a root: a
#: program reached only by its own ENTRY is reached by nothing.
_ROOT_KINDS = "kind != 'program_entry'"
#: The connections a call tree walks (``lucille.scan.call_tree``).
_WALKED = ("calls", "executes", "includes")


def has_flows(con: sqlite3.Connection) -> bool:
    """Whether *con* has populated flow tables (``entry_points``,
    ``flow_nodes`` and ``entry_point_members``) with at least one entry point
    other than an ENTRY statement. Empty tables are False: a scan that found
    no entry point and one whose flows write failed (rolled back) look the
    same in the database.
    """
    if not has_flow_tables(con):
        return False
    found = con.execute(f"SELECT 1 FROM entry_points WHERE {_ROOT_KINDS} LIMIT 1")
    return found.fetchone() is not None


def reached_file_ids(con: sqlite3.Connection) -> set[int]:
    """Every file an entry point (an ENTRY statement left out) reaches: its
    flow, walked on over the stored connections past the call trees' depth
    limit. A program sharing its name with a reached one counts as reached:
    which copy a step loads is not known (bug hunt 1212). The one answer
    ``unreachable`` and the ``unused_code`` table both read."""
    walked = ", ".join("?" for _ in _WALKED)
    _program_names(con)
    rows = con.execute(
        "WITH RECURSIVE reached(id) AS ("
        "  SELECT n.file_id FROM flow_nodes n"
        "  JOIN entry_points e ON e.id = n.entry_point_id"
        f"  WHERE n.file_id IS NOT NULL AND e.{_ROOT_KINDS}"
        "  UNION SELECT file_id FROM entry_points"
        f"  WHERE {_ROOT_KINDS} AND file_id IS NOT NULL"
        "  UNION SELECT c.target_file_id FROM connections c"
        "  JOIN reached r ON c.source_file_id = r.id"
        f"  WHERE c.type IN ({walked}) AND c.target_file_id IS NOT NULL"
        # each copy of a reached program's name may be the one loaded: its
        # own calls are walked too (SQLite 3.34+ takes two recursive terms)
        "  UNION SELECT g.id FROM reached r JOIN temp._lu_programs f ON f.id = r.id"
        "  JOIN temp._lu_programs g ON g.name = f.name"
        ") SELECT id FROM reached",
        _WALKED,
    ).fetchall()
    con.execute("DROP TABLE IF EXISTS temp._lu_programs")
    return {int(row[0]) for row in rows}


def _program_names(con: sqlite3.Connection) -> None:
    """``temp._lu_programs``: each program file's id and upper-case name,
    indexed by name (the same-name step of :func:`reached_file_ids`)."""
    con.execute("DROP TABLE IF EXISTS temp._lu_programs")
    con.execute(
        "CREATE TEMP TABLE _lu_programs AS SELECT id, UPPER(name) AS name"
        " FROM files WHERE kind IN ('program', 'exec')"
    )
    con.execute("CREATE INDEX temp._lu_programs_name ON _lu_programs(name)")


def unreachable(con: sqlite3.Connection) -> list[Unreachable]:
    """Program files no entry point reaches (:func:`reached_file_ids`),
    sorted by ``path`` then ``name``. Returns ``[]`` when :func:`has_flows`
    is ``False``."""
    if not has_flows(con):
        return []
    reached = reached_file_ids(con)
    marks = ", ".join("?" for _ in PROGRAM_KINDS)
    rows = con.execute(
        f"SELECT f.id, f.name, f.path FROM files f WHERE f.kind IN ({marks})"
        " ORDER BY f.path, f.name",
        PROGRAM_KINDS,
    ).fetchall()
    return [
        Unreachable(file_id=int(file_id), name=str(name), path=str(path))
        for file_id, name, path in rows
        if int(file_id) not in reached
    ]


def reached_by(con: sqlite3.Connection, file_id: int) -> list[EntryRef]:
    """Every entry point (an ENTRY statement left out) whose flow runs
    *file_id* without an ``EXEC CICS XCTL`` on the way, or whose own file is
    *file_id*, deduplicated and sorted by ``kind``, ``name``, ``path``: a
    menu XCTLing to every screen does not make every transaction run every
    screen (bug hunt 1212), as the risk line already counts. Returns ``[]``
    when :func:`has_flows` is ``False``."""
    if not has_flows(con):
        return []
    from lucille.scan.metrics import entry_points_reaching

    ids = sorted(entry_points_reaching(con).get(file_id, set()))
    marks = ", ".join("?" for _ in ids) or "NULL"
    rows = con.execute(
        "SELECT DISTINCT e.kind, e.name, f.path"
        " FROM entry_points e"
        " JOIN files f ON f.id = e.file_id"
        f" WHERE e.{_ROOT_KINDS} AND (e.file_id = ? OR e.id IN ({marks}))"
        " ORDER BY e.kind, e.name, f.path",
        (file_id, *ids),
    ).fetchall()
    return [
        EntryRef(kind=str(kind), name=str(name), path=str(path))
        for kind, name, path in rows
    ]
