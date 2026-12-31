"""Reachability of scanned programs from stored entry points.

Reads the ``entry_points``, ``flow_nodes`` and ``entry_point_members``
relations written by ``lucille.scan.flows`` without walking the call graph,
so call cycles are inherently safe. Program files are identified by
``files.kind IN ('program', 'exec')``, matching ``program_overview`` in
``lucille.scan.metrics``.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass

from lucille.core.db import DbConnection, is_postgres, list_relations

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


def has_flow_tables(con: DbConnection) -> bool:
    """Whether *con* holds the flow tables (``entry_points``, ``flow_nodes``
    and ``entry_point_members``), empty or not."""
    return _FLOW_OBJECTS <= list_relations(con)


#: An ``ENTRY 'name'`` statement is a way in for a CALL, not a root: a
#: program reached only by its own ENTRY is reached by nothing.
_ROOT_KINDS = "kind != 'program_entry'"
#: The connections a call tree walks (``lucille.scan.call_tree``).
_WALKED = ("calls", "executes", "includes")


def has_flows(con: DbConnection) -> bool:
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


def _reached_file_ids_postgres(con: DbConnection) -> set[int]:
    """Read-only recursive CTE equivalent of :func:`reached_file_ids` for
    PostgreSQL (no ``CREATE TEMP TABLE``, so it works in read-only sessions)."""
    walked = ", ".join("?" for _ in _WALKED)
    rows = con.execute(
        "WITH RECURSIVE"
        " programs(id, name) AS ("
        "  SELECT id, UPPER(name) FROM files WHERE kind IN ('program', 'exec')"
        " ),"
        " firsts(id, name) AS (SELECT MIN(id), name FROM programs GROUP BY name),"
        " edges(src, dst) AS MATERIALIZED ("
        "  SELECT source_file_id, target_file_id FROM connections"
        f"  WHERE type IN ({walked}) AND target_file_id IS NOT NULL"  # noqa: S608
        "  UNION ALL SELECT p.id, f.id FROM programs p JOIN firsts f"
        "   ON f.name = p.name AND f.id != p.id"
        "  UNION ALL SELECT f.id, p.id FROM programs p JOIN firsts f"
        "   ON f.name = p.name AND f.id != p.id"
        " ),"
        " reached(id) AS ("
        "  SELECT n.file_id FROM flow_nodes n"
        "  JOIN entry_points e ON e.id = n.entry_point_id"
        f"  WHERE n.file_id IS NOT NULL AND e.{_ROOT_KINDS}"
        "  UNION SELECT file_id FROM entry_points"
        f"  WHERE {_ROOT_KINDS} AND file_id IS NOT NULL"
        "  UNION SELECT e.dst FROM edges e JOIN reached r ON e.src = r.id"
        " ) SELECT id FROM reached",
        _WALKED,
    ).fetchall()
    return {int(row[0]) for row in rows}


def reached_file_ids(con: DbConnection) -> set[int]:
    """Every file an entry point (an ENTRY statement left out) reaches: its
    flow, walked on over the stored connections past the call trees' depth
    limit. A program sharing its name with a reached one counts as reached:
    which copy a step loads is not known (bug hunt 1212). The one answer
    ``unreachable`` and the ``unused_code`` table both read."""
    if is_postgres(con):
        return _reached_file_ids_postgres(con)
    _walked_edges(con)
    try:
        # the entry ids are read once into a subquery: joining flow_nodes
        # (2.7M rows) to entry_points made SQLite probe the join per row
        # (2.4s vs 0.7s for the IN form)
        seeds = {
            int(row[0])
            for row in con.execute(
                "SELECT n.file_id FROM flow_nodes n"
                " WHERE n.file_id IS NOT NULL AND n.entry_point_id IN"
                f" (SELECT id FROM entry_points WHERE {_ROOT_KINDS})"
                " UNION SELECT file_id FROM entry_points"
                f" WHERE {_ROOT_KINDS} AND file_id IS NOT NULL"
            ).fetchall()
        }
        edges: dict[int, list[int]] = defaultdict(list)
        for src, dst in con.execute("SELECT src, dst FROM temp._lu_edges"):
            edges[int(src)].append(int(dst))
    finally:
        con.execute("DROP TABLE IF EXISTS temp._lu_edges")
    # A breadth-first walk over the loaded edges: the recursive CTE over
    # the same edges cost ~25x this on a real scan (3.1s vs 0.13s).
    seen = set(seeds)
    queue = deque(seeds)
    while queue:
        for dst in edges.get(queue.popleft(), ()):
            if dst not in seen:
                seen.add(dst)
                queue.append(dst)
    return seen


def _walked_edges(con: DbConnection) -> None:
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


def unreachable(con: DbConnection) -> list[Unreachable]:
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


def reached_by(con: DbConnection, file_id: int) -> list[EntryRef]:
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
