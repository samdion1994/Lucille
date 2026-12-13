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
    _walked_edges(con)
    rows = con.execute(
        "WITH RECURSIVE reached(id) AS ("
        "  SELECT n.file_id FROM flow_nodes n"
        "  JOIN entry_points e ON e.id = n.entry_point_id"
        f"  WHERE n.file_id IS NOT NULL AND e.{_ROOT_KINDS}"
        "  UNION SELECT file_id FROM entry_points"
        f"  WHERE {_ROOT_KINDS} AND file_id IS NOT NULL"
        # one recursive term (SQLite before 3.34 takes no second one)
        "  UNION SELECT e.dst FROM temp._lu_edges e JOIN reached r ON e.src = r.id"
        ") SELECT id FROM reached"
    ).fetchall()
    con.execute("DROP TABLE IF EXISTS temp._lu_edges")
    return {int(row[0]) for row in rows}


def _walked_edges(con: sqlite3.Connection) -> None:
    """``temp._lu_edges(src, dst)``, indexed by ``src``: the connections a
    call tree walks, and edges joining the program files of one name
    through one of them (each copy of a reached program's name may be the one loaded, so
    its own calls are walked too)."""
    walked = ", ".join("?" for _ in _WALKED)
    con.execute("DROP TABLE IF EXISTS temp._lu_edges")
    con.execute(
        "CREATE TEMP TABLE _lu_edges AS"
        " SELECT source_file_id AS src, target_file_id AS dst FROM connections"
        f" WHERE type IN ({walked}) AND target_file_id IS NOT NULL",
        _WALKED,
    )
    # each copy linked both ways to one copy of its name (the lowest id):
    # every copy is reached from any other, with edges linear in the copies
    con.execute(
        "INSERT INTO temp._lu_edges"
        " WITH programs(id, name) AS ("
        "  SELECT id, UPPER(name) FROM files WHERE kind IN ('program', 'exec')),"
        " firsts(id, name) AS (SELECT MIN(id), name FROM programs GROUP BY name)"
        " SELECT p.id, f.id FROM programs p JOIN firsts f"
        " ON f.name = p.name AND f.id != p.id"
        " UNION ALL SELECT f.id, p.id FROM programs p JOIN firsts f"
        " ON f.name = p.name AND f.id != p.id"
    )
    con.execute("CREATE INDEX temp._lu_edges_src ON _lu_edges(src)")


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
