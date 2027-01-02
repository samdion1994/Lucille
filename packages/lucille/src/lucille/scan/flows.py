"""The entry points and their flows, stored in the scan database.

After the files and connections are written, the scan reads them back
(``entry_points.load_graph``), finds every entry point and walks its call
tree (``call_tree.build_tree``), and stores both, so a reader of the
database needs neither lucille nor a second pass:

- ``entry_points(id, kind, name, file_id, programs_json, detail_json)``: one
  row per batch job, CSD transaction, CICS program, IMS message program, MQ
  listener and ENTRY statement (``program_entry``; ``entry_points.KINDS``);
  ``file_id`` the job, CSD or program file that defines it.
- ``flow_nodes(id, entry_point_id, parent_id, depth, name, kind, via,
  file_id, resolution, seen, category, detail_json)``: each entry point's
  call tree, one row per node in depth-first order (the root at depth 0 with
  no parent). ``file_id`` is the scanned file a node stands for (None for a
  leaf: a dataset, table, file, utility, unresolved name...), ``via`` the
  connection type that reached it, ``seen`` 1 for a file walked earlier in
  the same tree, ``category`` its ``CallTree.summary()`` group.
- view ``entry_point_members``: the distinct (entry point, category, name,
  file) each tree reaches, the root and its mentions left out: what an entry
  point uses, and (by ``file_id``) which entry points reach a file.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any

from lucille.core.db import (
    DB_ERRORS,
    DbConnection,
    exec_script,
    insert_returning_id,
    is_postgres,
)
from lucille.core.isolated import iter_isolated
from lucille.scan import db as scan_db
from lucille.scan import derived, dirty
from lucille.scan.call_tree import CallTree, Node, build_tree, category
from lucille.scan.db import bulk_cache
from lucille.scan.entry_points import find_entry_points, load_graph
from lucille.scan.gc import no_gc

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE entry_points (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    file_id INTEGER NOT NULL REFERENCES files(id),
    programs_json TEXT NOT NULL,
    detail_json TEXT NOT NULL
);
CREATE TABLE flow_nodes (
    id INTEGER PRIMARY KEY,
    entry_point_id INTEGER NOT NULL REFERENCES entry_points(id),
    parent_id INTEGER REFERENCES flow_nodes(id),
    depth INTEGER NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    via TEXT,
    file_id INTEGER REFERENCES files(id),
    resolution TEXT NOT NULL,
    seen INTEGER NOT NULL,
    category TEXT,
    detail_json TEXT NOT NULL
);
CREATE INDEX ix_entry_points_name ON entry_points(name);
CREATE INDEX ix_flow_nodes_entry ON flow_nodes(entry_point_id);
CREATE INDEX ix_flow_nodes_file ON flow_nodes(file_id);
CREATE VIEW entry_point_members AS
    SELECT DISTINCT n.entry_point_id, n.category, n.name, n.file_id
    FROM flow_nodes n JOIN entry_points e ON e.id = n.entry_point_id
    WHERE n.depth > 0 AND NOT (n.seen = 1 AND n.file_id IS e.file_id);
"""


def _statements(script: str) -> list[str]:
    return [part.strip() for part in script.split(";") if part.strip()]


#: The ``flow_nodes``/``entry_points`` indexes, built only once the rows
#: are in: an index built over the rows in one go is several times faster
#: than one kept up row by row during the bulk insert.
DEFERRED_INDEXES = tuple(
    part for part in _statements(SCHEMA) if part.upper().startswith("CREATE INDEX")
)

#: :data:`SCHEMA` without :data:`DEFERRED_INDEXES`.
SCHEMA_FIRST = ";\n".join(
    part for part in _statements(SCHEMA) if part not in DEFERRED_INDEXES
)


def create_deferred_indexes(con: DbConnection) -> None:
    """Build :data:`DEFERRED_INDEXES` (a database written with
    :data:`SCHEMA_FIRST`, once its rows are in)."""
    for statement in DEFERRED_INDEXES:
        con.execute(statement)


def _tree_rows(
    entry_id: int, tree: CallTree, first_id: int
) -> list[tuple[object, ...]]:
    """The ``flow_nodes`` rows of *tree* in depth-first order, numbered from
    *first_id* (ids given here, so the rows go in one ``executemany``)."""
    rows: list[tuple[object, ...]] = []
    stack: list[tuple[Node, int | None, int]] = [(tree.root, None, 0)]
    # Most nodes share one of a handful of detail dicts (empty for files and
    # programs, a few JCL/CICS keys for leaves): serialize each once.
    details: dict[tuple[tuple[str, object], ...], str] = {}
    while stack:
        node, parent, depth = stack.pop()
        node_id = first_id + len(rows)
        detail = node.detail
        if detail:
            try:
                key = tuple(sorted(detail.items()))
                text = details.get(key)
            except TypeError:  # an unhashable value: serialize it as it is
                text = json.dumps(detail, sort_keys=True)
            else:
                if text is None:
                    text = json.dumps(detail, sort_keys=True)
                    details[key] = text
        else:
            text = "{}"
        rows.append(
            (
                node_id,
                entry_id,
                parent,
                depth,
                node.name,
                node.kind,
                node.via,
                node.file_id,
                node.resolution,
                int(node.seen),
                None if depth == 0 else category(node),
                text,
            )
        )
        # Reversed onto the stack, so the rows come out in depth-first order.
        stack.extend((child, node_id, depth + 1) for child in reversed(node.children))
    return rows


#: Fewer entry points than this and the tree workers do not pay for
#: themselves: spawn time and one ``ScanGraph`` load per worker against a
#: few shallow trees.
_MIN_ENTRY_POINTS_FOR_WORKERS = 16
#: More tree workers than this stampede the graph load in their warm-ups
#: (measured on the examples corpus: 4 jobs beat 8, which now loses to
#: walking serially with the collector off).
_MAX_TREE_WORKERS = 4


def write_flows(
    con: DbConnection, jobs: int | None = None
) -> tuple[Counter[str], str | None]:
    """Find, walk and store every entry point of the files and connections
    already in *con*: the number stored of each kind, and why none could be
    (None when they were). A failure stores no flow and costs nothing else
    of the scan. *jobs* walks the trees in that many isolated worker
    processes (``None``: serial, as before)."""
    if is_postgres(con):
        con.execute("SAVEPOINT flows")
        try:
            exec_script(con, SCHEMA_FIRST)
            with bulk_cache(con):
                counts = _store(con, jobs)
                create_deferred_indexes(con)
        except Exception as exc:  # the files and connections are kept
            _undo(con)
            return Counter(), f"{type(exc).__name__}: {exc}"[:500]
        con.execute("RELEASE SAVEPOINT flows")
        return counts, None
    try:
        exec_script(con, SCHEMA_FIRST)
    except DB_ERRORS as exc:  # the files and connections are committed
        return Counter(), f"{type(exc).__name__}: {exc}"[:500]
    con.execute("SAVEPOINT flows")
    try:
        with bulk_cache(con):
            counts = _store(con, jobs)
            create_deferred_indexes(con)
    except Exception as exc:  # the files and connections are kept
        _undo(con)
        return Counter(), f"{type(exc).__name__}: {exc}"[:500]
    con.execute("RELEASE SAVEPOINT flows")
    return counts, None


def carry_flows(con: DbConnection, previous: Path) -> Counter[str] | None:
    """Copy the ``entry_points`` and ``flow_nodes`` of the database at
    *previous* into *con*, remapping entry point, parent and file ids
    through the previous files' paths. The caller has checked the input
    fingerprint still matches. Returns the counts stored, or None when
    the carry failed: the tables it created are dropped, so the caller
    recomputes with :func:`write_flows`."""
    if not derived.attach_previous(con, previous):
        return None
    try:
        exec_script(con, SCHEMA_FIRST)
        con.execute("SAVEPOINT flows_carry")
        try:
            counts = _carry_rows(con)
            create_deferred_indexes(con)
        except Exception:
            con.execute("ROLLBACK TO SAVEPOINT flows_carry")
            con.execute("RELEASE SAVEPOINT flows_carry")
            raise
        con.execute("RELEASE SAVEPOINT flows_carry")
        con.commit()
    except Exception:
        logger.debug("flows not carried from %s", previous, exc_info=True)
        for statement in (
            "DROP VIEW IF EXISTS entry_point_members",
            "DROP TABLE IF EXISTS flow_nodes",
            "DROP TABLE IF EXISTS entry_points",
        ):
            try:
                con.execute(statement)
            except DB_ERRORS:
                pass
        con.commit()
        return None
    finally:
        derived.detach_previous(con)
    return counts


def selective_flows(
    con: DbConnection, previous: Path, jobs: int | None = None
) -> tuple[Counter[str], str | None, dirty.DirtySet | None]:
    """Store the flows, carrying the previous scan's clean entry
    points instead of walking them (see :mod:`lucille.scan.dirty`).

    Returns the counts stored, why none could be, and the dirty set
    when selective (for the metrics stage to share), else
    ``(Counter(), error, None)``: the caller recomputes with
    :func:`write_flows`. SQLite only; a previous database without
    flows, or a dirty fraction over ``dirty.DIRTY_LIMIT``, falls
    back the same way. A failure inside the savepoint rolls back
    and stores no flow. *jobs* is accepted for symmetry with
    :func:`write_flows`: only the walked entries (few, by the
    dirty-fraction guard) need walking, and they walk serially."""
    if is_postgres(con):
        return Counter(), "selective flows needs SQLite", None
    if not derived.attach_previous(con, previous):
        return Counter(), "previous database not attached", None
    try:
        dirty_set = dirty.compute_dirty(con, previous)
        if dirty_set is None or dirty_set.fraction > dirty.DIRTY_LIMIT:
            return (
                Counter(),
                "selective flows: previous database unusable or too dirty",
                None,
            )
        exec_script(con, SCHEMA_FIRST)
        con.execute("SAVEPOINT flows_selective")
        try:
            counts = _selective_store(con, previous, dirty_set)
            create_deferred_indexes(con)
        except Exception as exc:  # the files and connections are kept
            _undo_selective(con)
            return Counter(), f"{type(exc).__name__}: {exc}"[:500], None
        con.execute("RELEASE SAVEPOINT flows_selective")
        return counts, None, dirty_set
    except Exception as exc:
        logger.debug("selective flows not attempted from %s", previous, exc_info=True)
        return Counter(), f"{type(exc).__name__}: {exc}"[:500], None
    finally:
        derived.detach_previous(con)


def _undo_selective(con: DbConnection) -> None:
    """Roll the selective flows savepoint back, as :func:`_undo` does
    for :func:`write_flows`."""
    if not con.in_transaction:
        return
    try:
        con.execute("ROLLBACK TO SAVEPOINT flows_selective")
        con.execute("RELEASE SAVEPOINT flows_selective")
    except DB_ERRORS:
        con.rollback()


def _selective_store(
    con: DbConnection, previous: Path, dirty_set: dirty.DirtySet
) -> Counter[str]:
    """Walk only the entries whose trees may have changed and copy
    the rest from the attached ``previous`` database: entry points
    by one ``INSERT … SELECT``, flow nodes by one with a
    ``ROW_NUMBER()`` id remap over (entry order, old id) and a
    parent remap through a temp node map. Carried nodes take ids
    1..C in entry order, walked entries C+1…; only parent-before-
    child order within an entry is load-bearing for readers, and it
    is preserved."""
    graph = load_graph(con)
    entries = find_entry_points(graph)
    with closing(scan_db.connect(previous, readonly=True)) as prev:
        prev_entries = dirty.previous_entries(prev)
    carried: list[tuple[int, Any, int]] = []
    walked: list[tuple[int, Any]] = []
    for index, entry in enumerate(entries):
        old_id = prev_entries.get(
            dirty.entry_key(
                entry.kind, entry.name, entry.path, entry.programs, entry.detail
            )
        )
        if old_id is not None and entry.file_id not in dirty_set.affected:
            carried.append((index + 1, entry, old_id))
        else:
            walked.append((index + 1, entry))
    con.execute("CREATE TEMP TABLE entry_order (new_id INTEGER, old_id INTEGER)")
    con.executemany(
        "INSERT INTO entry_order VALUES (?, ?)",
        [(new_id, old_id) for new_id, _entry, old_id in carried],
    )
    con.execute(
        "INSERT INTO entry_points (id, kind, name, file_id, programs_json,"
        " detail_json) SELECT e.new_id, p.kind, p.name, new.id,"
        " p.programs_json, p.detail_json FROM previous.entry_points p"
        " JOIN entry_order e ON e.old_id = p.id"
        " JOIN previous.files old ON old.id = p.file_id"
        " JOIN files new ON new.path = old.path"
    )
    con.executemany(
        "INSERT INTO entry_points (id, kind, name, file_id, programs_json,"
        " detail_json) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (
                new_id,
                entry.kind,
                entry.name,
                entry.file_id,
                json.dumps(entry.programs),
                json.dumps(entry.detail, sort_keys=True),
            )
            for new_id, entry in walked
        ],
    )
    con.execute(
        "CREATE TEMP TABLE node_map AS"
        " SELECT n.id AS old_id,"
        " ROW_NUMBER() OVER (ORDER BY e.new_id, n.id) AS new_id"
        " FROM previous.flow_nodes n"
        " JOIN entry_order e ON e.old_id = n.entry_point_id"
    )
    con.execute(
        "INSERT INTO flow_nodes (id, entry_point_id, parent_id, depth,"
        " name, kind, via, file_id, resolution, seen, category,"
        " detail_json) SELECT m.new_id, e.new_id, pm.new_id, n.depth,"
        " n.name, n.kind, n.via, new.id, n.resolution, n.seen,"
        " n.category, n.detail_json FROM previous.flow_nodes n"
        " JOIN entry_order e ON e.old_id = n.entry_point_id"
        " JOIN node_map m ON m.old_id = n.id"
        " LEFT JOIN node_map pm ON pm.old_id = n.parent_id"
        " LEFT JOIN previous.files old ON old.id = n.file_id"
        " LEFT JOIN files new ON new.path = old.path"
        " WHERE n.file_id IS NULL OR new.id IS NOT NULL"
    )
    first = con.execute("SELECT COUNT(*) FROM node_map").fetchone()[0] + 1
    node_values: list[tuple[object, ...]] = []
    for new_id, entry in walked:
        node_values.extend(
            _offset_rows(_walk_entry(graph, entry), new_id, first + len(node_values))
        )
    if node_values:
        con.executemany(
            "INSERT INTO flow_nodes (id, entry_point_id, parent_id, depth, name,"
            " kind, via, file_id, resolution, seen, category, detail_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            node_values,
        )
    con.execute("DROP TABLE entry_order")
    con.execute("DROP TABLE node_map")
    return Counter(entry.kind for _new_id, entry, _old_id in carried) + Counter(
        entry.kind for _new_id, entry in walked
    )


def _carry_rows(con: DbConnection) -> Counter[str]:
    new_by_path = {
        path: file_id for file_id, path in con.execute("SELECT id, path FROM files")
    }
    old_path_by_id = dict(con.execute("SELECT id, path FROM previous.files"))
    entry_map: dict[int, int] = {}
    counts: Counter[str] = Counter()
    entry_rows = con.execute(
        "SELECT id, kind, name, file_id, programs_json, detail_json"
        " FROM previous.entry_points ORDER BY id"
    ).fetchall()
    # one executemany for the entry points, then one for the flow nodes:
    # the ids are the block's, consecutive from the first, so the parent
    # map is arithmetic instead of a lastrowid read per row (2.69M rows on
    # the examples corpus)
    entry_values: list[tuple[Any, ...]] = []
    for old_id, kind, name, old_file_id, programs, detail in entry_rows:
        new_file_id = new_by_path.get(old_path_by_id.get(old_file_id, ""))
        if new_file_id is None:
            continue
        entry_map[old_id] = len(entry_values) + 1
        entry_values.append((kind, name, new_file_id, programs, detail))
        counts[kind] += 1
    if entry_values:
        con.executemany(
            "INSERT INTO entry_points (kind, name, file_id, programs_json,"
            " detail_json) VALUES (?, ?, ?, ?, ?)",
            entry_values,
        )
    parent_map: dict[int, int] = {}
    node_values: list[tuple[Any, ...]] = []
    node_rows = con.execute(
        "SELECT id, entry_point_id, parent_id, depth, name, kind, via, file_id,"
        " resolution, seen, category, detail_json FROM previous.flow_nodes"
        " ORDER BY id"
    ).fetchall()
    for row in node_rows:
        entry_id = entry_map.get(row[1])
        if entry_id is None:
            continue
        parent_id = None
        if row[2] is not None:
            parent_id = parent_map.get(row[2])
            if parent_id is None:
                continue
        file_id = (
            new_by_path.get(old_path_by_id.get(row[7], ""))
            if row[7] is not None
            else None
        )
        parent_map[row[0]] = len(node_values) + 1
        node_values.append((entry_id, parent_id, *row[3:7], file_id, *row[8:]))
    if node_values:
        con.executemany(
            "INSERT INTO flow_nodes (entry_point_id, parent_id, depth, name,"
            " kind, via, file_id, resolution, seen, category, detail_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            node_values,
        )
    return counts


def _undo(con: DbConnection) -> None:
    """Drop what the flows wrote. The files and connections were committed
    before the savepoint (``executescript`` commits on SQLite), so an error
    answered by rolling back the transaction itself (a full disk) has
    already dropped the savepoint and nothing else."""
    if not con.in_transaction:
        return
    try:
        con.execute("ROLLBACK TO SAVEPOINT flows")
        con.execute("RELEASE SAVEPOINT flows")
    except DB_ERRORS:
        con.rollback()


def _insert_entry_point(con: DbConnection, entry: Any) -> int:
    return insert_returning_id(
        con,
        "INSERT INTO entry_points (kind, name, file_id, programs_json,"
        " detail_json) VALUES (?, ?, ?, ?, ?)",
        (
            entry.kind,
            entry.name,
            entry.file_id,
            json.dumps(entry.programs),
            json.dumps(entry.detail, sort_keys=True),
        ),
    )


def _walk_entry(graph: Any, entry: Any) -> list[tuple[object, ...]]:
    """One entry point's ``flow_nodes`` rows, walked with the cyclic
    collector off (see :func:`lucille.scan.gc.no_gc`)."""
    with no_gc():
        return _tree_rows(0, build_tree(graph, entry), 0)


def _store(con: DbConnection, jobs: int | None = None) -> Counter[str]:
    graph = load_graph(con)
    entries = find_entry_points(graph)
    if jobs and jobs > 1 and len(entries) >= _MIN_ENTRY_POINTS_FOR_WORKERS:
        all_rows = _build_trees_parallel(con, graph, entries, jobs)
    else:
        all_rows = [_walk_entry(graph, entry) for entry in entries]
    counts: Counter[str] = Counter()
    next_id = 1
    for entry, rows in zip(entries, all_rows, strict=True):
        entry_id = _insert_entry_point(con, entry)
        rows = _offset_rows(rows, entry_id, next_id)
        con.executemany(
            "INSERT INTO flow_nodes (id, entry_point_id, parent_id, depth, name,"
            " kind, via, file_id, resolution, seen, category, detail_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        next_id += len(rows)
        counts[entry.kind] += 1
    return counts


class _ParallelTrees:
    """A worker's ``ScanGraph``, loaded once in its warm-up: the trees are
    pure reads over it, so it is sent once per worker, not once per entry."""

    def __init__(self, graph: Any) -> None:
        self.graph = graph


def _warm_trees(db_path: str) -> None:
    """A tree worker's warm-up: load the ``ScanGraph`` from the database
    being written, read-only, so each worker reads it once and walks its
    entry points from memory. The files and connections are committed
    before the flows' savepoint (``executescript`` commits), so a second
    connection sees them."""
    import sqlite3
    from contextlib import closing

    global _trees
    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as con:
        _trees = _ParallelTrees(load_graph(con))


_trees: _ParallelTrees | None = None


def _build_tree_in_worker(entry: Any) -> list[tuple[object, ...]]:
    """A tree's ``flow_nodes`` rows with ``entry_id`` 0 and ids numbered
    from 0 (the parent, which inserts in entry order, offsets them):
    serializing the rows in the worker keeps the parent from unpickling
    2.7M nested nodes."""
    assert _trees is not None
    return _walk_entry(_trees.graph, entry)


def _offset_rows(
    rows: list[tuple[object, ...]], entry_id: int, first_id: int
) -> list[tuple[object, ...]]:
    """Give a worker's relative ``flow_nodes`` rows their entry id and
    global ids (the row layout is ``(id, entry_id, parent_id, ...)``)."""
    return [
        (
            first_id + row[0],  # type: ignore[operator]
            entry_id,
            first_id + row[2] if row[2] is not None else None,  # type: ignore[operator]
            *row[3:],
        )
        for row in rows
    ]


def _build_trees_parallel(
    con: DbConnection, graph: Any, entries: list[Any], jobs: int
) -> list[list[tuple[object, ...]]]:
    """``build_tree`` of each *entry*, in up to *jobs* isolated worker
    processes, returned in entry order. A worker that dies or raises
    costs that tree alone: the walk is retried here, so a bad entry point
    still fails the store (the savepoint rolls it back) instead of being
    silently dropped. Workers load the graph themselves from ``con``'s
    file in their warm-up (sending it to each worker would pickle the
    whole graph once per worker, in the parent)."""
    if is_postgres(con):
        return [_walk_entry(graph, entry) for entry in entries]
    try:
        row = con.execute(
            "SELECT file FROM pragma_database_list WHERE name = 'main'"
        ).fetchone()
    except DB_ERRORS:  # not SQLite
        return [_walk_entry(graph, entry) for entry in entries]
    db_path = row[0] if row else ""
    if not db_path:  # in memory
        return [_walk_entry(graph, entry) for entry in entries]
    rows_by_entry: list[list[tuple[object, ...]] | None] = [None] * len(entries)
    failed: list[int] = []
    finished = None
    try:
        finished = iter_isolated(
            _build_tree_in_worker,
            [(entry,) for entry in entries],
            workers=max(1, min(jobs, _MAX_TREE_WORKERS)),
            failure=lambda i, reason: _tree_failure(i, reason, failed),
            warmup=_warm_trees,
            warmup_args=(db_path,),
        )
        for index, rows in finished:
            rows_by_entry[index] = rows
    except (OSError, RuntimeError):
        # No usable worker process (none could start, or they kept dying
        # while starting up): walk here. The trees are pure reads, so
        # redoing the ones already walked costs only their time.
        logger.debug("tree workers unavailable; walking here", exc_info=True)
        return [_walk_entry(graph, entry) for entry in entries]
    finally:
        if finished is not None:
            finished.close()
    for index in failed:
        rows_by_entry[index] = _walk_entry(graph, entries[index])
    return [rows for rows in rows_by_entry if rows is not None]


def _tree_failure(
    index: int, reason: str, failed: list[int]
) -> list[tuple[object, ...]] | None:
    logger.debug("tree worker failed on entry %d: %s", index, reason)
    failed.append(index)
    return None
