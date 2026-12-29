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
from collections import Counter

from lucille.core.db import (
    DB_ERRORS,
    DbConnection,
    exec_script,
    insert_returning_id,
    is_postgres,
)
from lucille.scan.call_tree import CallTree, Node, build_tree, category
from lucille.scan.entry_points import find_entry_points, load_graph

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


def write_flows(con: DbConnection) -> tuple[Counter[str], str | None]:
    """Find, walk and store every entry point of the files and connections
    already in *con*: the number stored of each kind, and why none could be
    (None when they were). A failure stores no flow and costs nothing else
    of the scan."""
    if is_postgres(con):
        con.execute("SAVEPOINT flows")
        try:
            exec_script(con, SCHEMA_FIRST)
            counts = _store(con)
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
        counts = _store(con)
        create_deferred_indexes(con)
    except Exception as exc:  # the files and connections are kept
        _undo(con)
        return Counter(), f"{type(exc).__name__}: {exc}"[:500]
    con.execute("RELEASE SAVEPOINT flows")
    return counts, None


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


def _store(con: DbConnection) -> Counter[str]:
    graph = load_graph(con)
    counts: Counter[str] = Counter()
    next_id = 1
    for entry in find_entry_points(graph):
        entry_id = insert_returning_id(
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
        rows = _tree_rows(entry_id, build_tree(graph, entry), next_id)
        con.executemany(
            "INSERT INTO flow_nodes (id, entry_point_id, parent_id, depth, name,"
            " kind, via, file_id, resolution, seen, category, detail_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        next_id += len(rows)
        counts[entry.kind] += 1
    return counts
