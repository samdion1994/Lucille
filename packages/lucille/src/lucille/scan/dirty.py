"""The dirty set shared by the selective flows and metrics stages.

An incremental scan whose input fingerprint changed cannot carry the
derived stages wholesale, but most of the scan is unchanged: the
selective stages rebuild only what a changed connection can reach
and carry the rest from the previous database (see
``design/scan/flows-incremental.md``). Both stages share one dirty
set, computed once by :func:`compute_dirty` when the flows run, so
the diff is paid once for both.
"""

from __future__ import annotations

import json
import logging
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from lucille.core.db import DB_ERRORS, DbConnection, has_table
from lucille.scan import db as scan_db
from lucille.scan.entry_points import ScanGraph, _runs, load_graph

logger = logging.getLogger(__name__)

#: Above this fraction of source files with a changed connection set,
#: rebuilding selectively costs no less than recomputing: the caller
#: falls back to the full stage.
DIRTY_LIMIT = 0.5


@dataclass(frozen=True)
class DirtySet:
    """What changed between the previous scan and the one being written."""

    #: Paths whose connection rows (as a multiset) differ.
    sources: frozenset[str]
    #: Target paths of the dirty sources' connections, in either scan.
    targets: frozenset[str]
    #: New-scan file ids whose flow trees may have changed: the dirty
    #: sources and every file that starts them through a ``_runs`` edge.
    affected: frozenset[int]
    #: ``len(sources)`` over every source path seen in either scan.
    fraction: float


def entry_key(
    kind: str,
    name: str,
    path: str,
    programs: list[str],
    detail: dict[str, object],
) -> tuple[str, str, str, str, str]:
    """An entry point's identity across scans: kind, name and file by
    path, plus its programs and detail, canonicalized."""
    return (
        kind,
        name,
        path,
        json.dumps(programs, sort_keys=True),
        json.dumps(detail, sort_keys=True),
    )


def previous_entries(con: DbConnection) -> dict[tuple[str, str, str, str, str], int]:
    """The previous database's entry points by :func:`entry_key`, in id
    order (``con`` opened on that database)."""
    paths = dict(con.execute("SELECT id, path FROM files"))
    out: dict[tuple[str, str, str, str, str], int] = {}
    for old_id, kind, name, file_id, programs, detail in con.execute(
        "SELECT id, kind, name, file_id, programs_json, detail_json"
        " FROM entry_points ORDER BY id"
    ):
        out[
            entry_key(
                kind,
                name,
                paths[file_id],
                json.loads(programs),
                json.loads(detail),
            )
        ] = old_id
    return out


def connection_signatures(
    con: DbConnection,
) -> dict[str, frozenset[tuple[object, ...]]]:
    """Source path -> multiset signature of its connection rows: type,
    names, kinds, target by path, resolution, derived, line and
    detail, everything a flow walk or metric reads of the row."""
    paths = dict(con.execute("SELECT id, path FROM files"))
    by_source: dict[str, Counter[tuple[object, ...]]] = defaultdict(Counter)
    for row in con.execute(
        "SELECT source_file_id, source_name, source_kind, type, target_name,"
        " target_kind, target_file_id, resolution, derived, line, detail_json"
        " FROM connections"
    ):
        key = (
            row[3],
            row[1],
            row[2],
            row[4],
            row[5],
            paths.get(row[6]) if row[6] is not None else None,
            row[7],
            row[8],
            row[9],
            row[10],
        )
        by_source[paths[row[0]]][key] += 1
    return {path: frozenset(counter.items()) for path, counter in by_source.items()}


def dirty_sources(new_con: DbConnection, prev_con: DbConnection) -> set[str]:
    """Source paths whose connection signature differs between scans."""
    new_sig = connection_signatures(new_con)
    prev_sig = connection_signatures(prev_con)
    return {
        path
        for path in set(new_sig) | set(prev_sig)
        if new_sig.get(path) != prev_sig.get(path)
    }


def dirty_target_paths(
    new_con: DbConnection, prev_con: DbConnection, dirty: set[str]
) -> set[str]:
    """Target paths of the dirty sources' connections, in either scan.

    A changed edge changes the blast of its target and of everything
    the target depends on, so the dirty set seeds from targets as
    well as sources: a deleted file's callers are dirty sources, but
    the files it included are dirty targets."""
    if not dirty:
        return set()
    marks = ", ".join("?" for _ in sorted(dirty))
    targets: set[str] = set()
    for db in (new_con, prev_con):
        targets |= {
            row[0]
            for row in db.execute(
                "SELECT f.path FROM connections c"
                " JOIN files s ON s.id = c.source_file_id"
                " JOIN files f ON f.id = c.target_file_id"
                f" WHERE s.path IN ({marks})",
                tuple(sorted(dirty)),
            )
        }
    return targets


def reverse_reach(graph: ScanGraph, dirty_ids: set[int]) -> set[int]:
    """Files whose flow tree may contain a dirty source: the dirty
    ids and every caller of them through a ``_runs`` edge."""
    incoming: dict[int, set[int]] = defaultdict(set)
    for row in graph.rows:
        if _runs(row):
            assert row.target_file_id is not None
            incoming[row.target_file_id].add(row.source_file_id)
    seen = set(dirty_ids)
    stack = list(dirty_ids)
    while stack:
        for caller in incoming.get(stack.pop(), ()):
            if caller not in seen:
                seen.add(caller)
                stack.append(caller)
    return seen


def node_signature(
    con: DbConnection, entry_id: int, paths: dict[int, str]
) -> Counter[tuple[object, ...]]:
    """One entry point's flow nodes as a multiset, by file path: the
    tree's shape and leaves, ignoring ids, so two scans' trees
    compare equal when they walk the same files the same way."""
    signature: Counter[tuple[object, ...]] = Counter()
    for row in con.execute(
        "SELECT parent_id, depth, name, kind, via, file_id, resolution,"
        " seen, category, detail_json FROM flow_nodes"
        " WHERE entry_point_id = ? ORDER BY id",
        (entry_id,),
    ):
        parent, depth, name, kind, via, file_id, resolution, seen, category, detail = (
            row
        )
        signature[
            (
                paths.get(parent) if parent is not None else None,
                depth,
                name,
                kind,
                via,
                paths.get(file_id) if file_id is not None else None,
                resolution,
                seen,
                category,
                detail,
            )
        ] += 1
    return signature


def compute_dirty(con: DbConnection, previous: Path) -> DirtySet | None:
    """The dirty set between *con* (the scan being written) and the
    database at *previous*: None when the previous database cannot be
    read or has no flows to carry from."""
    if not previous.is_file():
        return None
    try:
        with closing(scan_db.connect(previous, readonly=True)) as prev:
            if not all(
                has_table(prev, table)
                for table in ("files", "connections", "entry_points", "flow_nodes")
            ):
                return None
            new_sig = connection_signatures(con)
            prev_sig = connection_signatures(prev)
            sources = {
                path
                for path in set(new_sig) | set(prev_sig)
                if new_sig.get(path) != prev_sig.get(path)
            }
            total = len(set(new_sig) | set(prev_sig))
            targets = dirty_target_paths(con, prev, sources)
        graph = load_graph(con)
        affected = reverse_reach(
            graph, {fid for fid, fr in graph.files.items() if fr.path in sources}
        )
    except DB_ERRORS:
        logger.debug("dirty set not computed from %s", previous, exc_info=True)
        return None
    return DirtySet(
        sources=frozenset(sources),
        targets=frozenset(targets),
        affected=frozenset(affected),
        fraction=len(sources) / total if total else 0.0,
    )
