"""The metrics a scan stores beside the connections (schema version 5).

After the files, connections and flows are written, ``write_metrics``
works these out from them (and from ``ScannedFile.measures``) and stores
them, so the map, a command or an agent reads a number instead of walking
the graph or parsing a program again:

- ``file_metrics``: every file's size (``bytes``, ``lines``,
  ``code_lines``, ``comment_lines``, ``tokens``: ``measures.py``), its
  ``fan_in`` (the files that call, include or execute it) and ``fan_out``
  (what it calls, includes or executes, system names left out), and its
  blast radius: everything that depends on it, directly or through other
  files (``blast_files``; of those ``blast_programs`` and ``blast_jobs``),
  the entry points whose flow reaches it (``blast_entry_points``) and the
  datasets and CICS files it and the programs depending on it write
  (``blast_datasets``).
- ``program_code``: a COBOL program's ``statements``, ``max_nesting``,
  ``gotos``, ``alters``, ``extended_complexity``, ``dead_paragraphs`` and
  ``unused_fields`` (with the first names in ``dead_json`` /
  ``unused_json``) and ``unused_in_copybooks``.
- ``field_metrics``: each field a scanned copybook declares, the programs
  that name it (``programs``), those that only reach it through a group
  they name (``via_group``: a MOVE of the whole record) and what a change
  to it reaches (``blast_programs``, ``blast_jobs``: both kinds of user and
  everything depending on them). ``programs = 0 AND via_group = 0``: no
  scanned program uses it.
- ``dataset_metrics`` and ``dataset_touches``: per dataset, the programs
  reading and writing it and the jobs touching it (plus ``gdg`` and
  ``gdg_limit`` when the dataset is a GDG); and each touch of a job
  step in order (``seq`` within the job), with the program the step runs,
  the GDG ``generation`` it codes (``+1``, ``0``, ``-1``, ``G0001V00``, or
  ``''`` for the whole dataset), and its ``mode``: ``read``, ``write``,
  ``update`` (both), ``delete``, or ``define`` (a GDG base definition, which
  counts toward ``jobs`` but not read/write steps),
  from what the step's program does with the DD where the scan knows it (a
  COBOL program's OPEN modes, a sort's SORTOUT, IEBGENER's SYSUT2, an
  IDCAMS command), else from the DISP. A dataset is named without its
  relative or absolute GDG generation (``X(+1)``, ``X(0)`` and
  ``X.G0001V00`` are ``X``), so the step that writes a generation and the
  one that reads it meet.
- ``mock_needs``: what a test of a program has to stand in for: its CALLs,
  files, SQL tables, CICS commands and files, IMS segments (``kind``,
  ``name``, ``uses``).
- ``test_status``, ``risk``, ``summaries``: ``mock_results.py`` and
  ``summaries.py``.
- ``lint_findings`` and ``unused_code``: ``findings.py``.
- view ``program_overview``: one row per program with the numbers above
  (``lint_issues``: its lint findings of severity error or warning).

Like the flows, the metrics are written inside a savepoint: a failure
stores none of them and costs nothing else of the scan.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from lucille.core.db import (
    DB_ERRORS,
    DbConnection,
    exec_script,
    has_table,
    is_postgres,
    table_columns,
)
from lucille.jcl import api as jcl_api
from lucille.scan import db as scan_db
from lucille.scan import derived, dirty, findings, mock_results, summaries
from lucille.scan.measures import NAMES_KEPT
from lucille.scan.model import (
    CALLS,
    COBOL_DATASET_READS,
    COBOL_DATASET_WRITES,
    CREATES_DATASET,
    DEPENDS_ON_DATASET,
    EXECUTES,
    INCLUDES,
    NAMES_DATASET,
    READS_FILE,
    SYSTEM,
    USES_IMS_SEGMENT,
    WRITES_FILE,
    ScannedFile,
)

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE file_metrics (
    file_id INTEGER PRIMARY KEY REFERENCES files(id),
    bytes INTEGER NOT NULL,
    lines INTEGER NOT NULL,
    code_lines INTEGER NOT NULL,
    comment_lines INTEGER NOT NULL,
    tokens INTEGER NOT NULL,
    fan_in INTEGER NOT NULL,
    fan_out INTEGER NOT NULL,
    blast_files INTEGER NOT NULL,
    blast_programs INTEGER NOT NULL,
    blast_jobs INTEGER NOT NULL,
    blast_entry_points INTEGER NOT NULL,
    blast_datasets INTEGER NOT NULL
);
CREATE TABLE program_code (
    file_id INTEGER PRIMARY KEY REFERENCES files(id),
    statements INTEGER NOT NULL,
    max_nesting INTEGER NOT NULL,
    gotos INTEGER NOT NULL,
    alters INTEGER NOT NULL,
    extended_complexity INTEGER NOT NULL,
    dead_paragraphs INTEGER NOT NULL,
    unused_fields INTEGER NOT NULL,
    unused_in_copybooks INTEGER NOT NULL,
    dead_json TEXT NOT NULL DEFAULT '[]',
    unused_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE field_metrics (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id),
    copybook TEXT NOT NULL,
    field TEXT NOT NULL,
    level INTEGER NOT NULL,
    line INTEGER NOT NULL,
    programs INTEGER NOT NULL,
    via_group INTEGER NOT NULL,
    blast_programs INTEGER NOT NULL,
    blast_jobs INTEGER NOT NULL
);
CREATE TABLE dataset_metrics (
    name TEXT PRIMARY KEY,
    reading_programs INTEGER NOT NULL,
    writing_programs INTEGER NOT NULL,
    jobs INTEGER NOT NULL,
    read_steps INTEGER NOT NULL,
    write_steps INTEGER NOT NULL,
    gdg INTEGER NOT NULL DEFAULT 0,
    gdg_limit INTEGER
);
CREATE TABLE dataset_touches (
    id INTEGER PRIMARY KEY,
    dataset TEXT NOT NULL,
    file_id INTEGER NOT NULL REFERENCES files(id),
    job TEXT NOT NULL,
    step TEXT NOT NULL,
    seq INTEGER NOT NULL,
    ddname TEXT NOT NULL,
    mode TEXT NOT NULL,
    program TEXT NOT NULL DEFAULT '',
    line INTEGER,
    generation TEXT NOT NULL DEFAULT ''
);
CREATE TABLE mock_needs (
    file_id INTEGER NOT NULL REFERENCES files(id),
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    uses INTEGER NOT NULL,
    PRIMARY KEY (file_id, kind, name)
);
CREATE TABLE test_status (
    file_id INTEGER PRIMARY KEY REFERENCES files(id),
    suites INTEGER NOT NULL,
    cases INTEGER NOT NULL,
    result TEXT NOT NULL,
    passed INTEGER NOT NULL,
    failed INTEGER NOT NULL,
    ran_at TEXT NOT NULL DEFAULT '',
    mutation_score REAL,
    suites_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE risk (
    file_id INTEGER PRIMARY KEY REFERENCES files(id),
    score INTEGER NOT NULL,
    level TEXT NOT NULL,
    reasons_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE summaries (
    file_id INTEGER PRIMARY KEY REFERENCES files(id),
    text TEXT NOT NULL,
    tokens INTEGER NOT NULL,
    rules_tokens INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX ix_field_metrics_field ON field_metrics(field);
CREATE INDEX ix_field_metrics_file ON field_metrics(file_id);
CREATE INDEX ix_dataset_touches_dataset ON dataset_touches(dataset);
CREATE INDEX ix_dataset_touches_file ON dataset_touches(file_id);
CREATE INDEX ix_risk_score ON risk(score);
CREATE VIEW program_overview AS
    SELECT f.id AS file_id, f.path, f.name, f.language, f.parse_status,
        fm.lines, fm.code_lines, fm.tokens, pm.paragraphs, pm.max_complexity,
        pm.total_complexity, pc.statements, pc.max_nesting, pc.gotos,
        pc.alters, pc.dead_paragraphs, pc.unused_fields, fm.fan_in,
        fm.fan_out, fm.blast_files, fm.blast_programs, fm.blast_jobs,
        fm.blast_entry_points, fm.blast_datasets,
        COALESCE(t.suites, 0) AS test_suites, COALESCE(t.cases, 0) AS test_cases,
        COALESCE(t.result, 'none') AS test_result, t.mutation_score,
        r.score AS risk, r.level AS risk_level, s.text AS summary,
        (SELECT COUNT(*) FROM lint_findings l WHERE l.file_id = f.id
            AND l.severity IN ('error', 'warning')) AS lint_issues
    FROM files f
    LEFT JOIN file_metrics fm ON fm.file_id = f.id
    LEFT JOIN program_metrics pm ON pm.file_id = f.id
    LEFT JOIN program_code pc ON pc.file_id = f.id
    LEFT JOIN test_status t ON t.file_id = f.id
    LEFT JOIN risk r ON r.file_id = f.id
    LEFT JOIN summaries s ON s.file_id = f.id
    WHERE f.kind IN ('program', 'exec');
"""

#: The tables above, for a reader that checks a database has them.
TABLES = (
    "file_metrics",
    "program_code",
    "field_metrics",
    "dataset_metrics",
    "dataset_touches",
    "mock_needs",
    "test_status",
    "risk",
    "summaries",
)

#: The connection types that make their source depend on their target.
DEPENDS = (CALLS, INCLUDES, EXECUTES)
#: The connection types naming a dataset a job step uses.
_DATASET_TYPES = (DEPENDS_ON_DATASET, CREATES_DATASET, NAMES_DATASET)
_PROGRAM_KINDS = frozenset({"program", "exec"})
_STEP_SOURCES = frozenset({"job"})
_SQL_KINDS = frozenset({"table", "view", "procedure"})


@dataclass
class Graph:
    """What the metrics read back from the database, once."""

    #: file id -> (path, language, kind, name)
    files: dict[int, tuple[str, str, str, str]]
    #: file id -> the files that call, include or execute it
    dependents: dict[int, set[int]] = field(default_factory=lambda: defaultdict(set))
    #: file id -> what it calls, includes or executes (ids, else names)
    targets: dict[int, set[object]] = field(default_factory=lambda: defaultdict(set))
    #: file id -> the datasets and CICS files its own rows write
    writes: dict[int, set[str]] = field(default_factory=lambda: defaultdict(set))
    #: file id -> every transitive dependent, as a bit set over ``bit``
    reach: dict[int, int] = field(default_factory=dict)
    bit: dict[int, int] = field(default_factory=dict)
    #: the file ids in bit order
    ids: list[int] = field(default_factory=list)
    programs_mask: int = 0
    jobs_mask: int = 0


def closure(
    children: dict[int, set[int]], seed: dict[int, int], nodes: list[int]
) -> dict[int, int]:
    """For each node, its seed OR-ed with the result of every child, to a
    fixed point (cycles included). Bit sets as ints: one pass over a tree
    walked children first, a few more where calls loop."""
    order = _post_order(children, nodes)
    out = {n: seed.get(n, 0) for n in nodes}
    changed = True
    while changed:
        changed = False
        for node in order:
            value = out[node]
            for child in children.get(node, ()):
                value |= out.get(child, 0)
            if value != out[node]:
                out[node] = value
                changed = True
    return out


def _post_order(children: dict[int, set[int]], nodes: list[int]) -> list[int]:
    order: list[int] = []
    seen: set[int] = set()
    for start in nodes:
        if start in seen:
            continue
        seen.add(start)
        stack = [(start, iter(sorted(children.get(start, ()))))]
        while stack:
            node, rest = stack[-1]
            for child in rest:
                if child not in seen:
                    seen.add(child)
                    stack.append((child, iter(sorted(children.get(child, ())))))
                    break
            else:
                order.append(node)
                stack.pop()
    return order


class _Connection(NamedTuple):
    """One ``connections`` row, with its ``detail_json`` parsed once.

    Every metrics row builder reads from one snapshot of these instead of
    re-querying and re-parsing the same rows; the snapshot is in
    ``(source_file_id, line IS NULL, line, id)`` order, the order the
    step and touch builders number steps by."""

    id: int
    source_file_id: int
    source_name: str | None
    source_kind: str | None
    type: str
    target_name: str | None
    target_kind: str | None
    target_file_id: int | None
    resolution: str | None
    derived: int | None
    line: int | None
    detail_json: str
    detail: dict[str, Any]


def _load_connections(con: DbConnection) -> list[_Connection]:
    return [
        _Connection(
            row[0],
            row[1],
            row[2],
            row[3],
            row[4],
            row[5],
            row[6],
            row[7],
            row[8],
            row[9],
            row[10],
            row[11],
            json.loads(row[11]),
        )
        for row in con.execute(
            "SELECT id, source_file_id, source_name, source_kind, type,"
            " target_name, target_kind, target_file_id, resolution, derived,"
            " line, detail_json FROM connections"
            " ORDER BY source_file_id, line IS NULL, line, id"
        )
    ]


def _hands_control(detail_json: str) -> bool:
    """Whether a ``calls`` row is an ``EXEC CICS XCTL``: control passes to
    the other program, which runs none of the caller's code, so a change
    to it reaches no caller (as the floorplan's Impact view says). The
    menu's return XCTLs otherwise link every screen to every other one."""
    if '"XCTL"' not in detail_json:
        return False
    try:
        return str(json.loads(detail_json).get("cics_command", "")).upper() == "XCTL"
    except ValueError:
        return False


def load_graph(
    con: DbConnection, connections: list[_Connection] | None = None
) -> Graph:
    """The files and the dependency rows of the database in *con*; from the
    shared *connections* snapshot when one is loaded."""
    files = {
        row[0]: (row[1], row[2], row[3], row[4])
        for row in con.execute("SELECT id, path, language, kind, name FROM files")
    }
    graph = Graph(files)
    if connections is None:
        connections = _load_connections(con)
    for row in connections:
        if row.type in DEPENDS:
            if (
                row.target_file_id is not None
                and row.target_file_id != row.source_file_id
            ):
                if not _hands_control(row.detail_json):
                    graph.dependents[row.target_file_id].add(row.source_file_id)
                graph.targets[row.source_file_id].add(row.target_file_id)
            elif row.target_file_id is None and row.resolution != SYSTEM:
                graph.targets[row.source_file_id].add(row.target_name)
        elif row.type == COBOL_DATASET_WRITES or (
            row.type == WRITES_FILE and row.target_kind == "cics_file"
        ):
            if row.target_name is not None:
                graph.writes[row.source_file_id].add(row.target_name)
    _reach(graph)
    return graph


def _reach(graph: Graph) -> None:
    ids = graph.ids = sorted(graph.files)
    graph.bit = {file_id: 1 << index for index, file_id in enumerate(ids)}
    direct = {
        target: sum(graph.bit[s] for s in sources)
        for target, sources in graph.dependents.items()
    }
    graph.reach = closure(graph.dependents, direct, ids)
    for file_id, (_, _, kind, _) in graph.files.items():
        graph.reach[file_id] &= ~graph.bit[file_id]  # recursion: not itself
        if kind in _PROGRAM_KINDS:
            graph.programs_mask |= graph.bit[file_id]
        elif kind == "job":
            graph.jobs_mask |= graph.bit[file_id]


def _blast_datasets(
    graph: Graph, job_writes: dict[int, set[str]] | None = None
) -> dict[int, int]:
    """Per file, how many datasets it and its dependents write; a job also
    counts the datasets its own steps write (*job_writes*: a utility's
    output, a program's DD), which no program row carries for it."""
    job_writes = job_writes or {}
    names = sorted(
        {n for found in graph.writes.values() for n in found}
        | {n for found in job_writes.values() for n in found}
    )
    index = {name: 1 << i for i, name in enumerate(names)}
    own = {f: sum(index[n] for n in found) for f, found in graph.writes.items()}
    reached = closure(graph.dependents, own, sorted(graph.files))
    for file_id, found in job_writes.items():
        if file_id in reached:
            reached[file_id] |= sum(index[n] for n in found)
    return {file_id: value.bit_count() for file_id, value in reached.items()}


def _job_writes(touches: list[tuple[Any, ...]]) -> dict[int, set[str]]:
    """Per job file, the datasets its steps write or update (`dataset_touches`)."""
    out: dict[int, set[str]] = defaultdict(set)
    for dataset, file_id, _job, _step, _seq, _dd, mode, *_ in touches:
        if mode in ("write", "update"):
            out[file_id].add(dataset)
    return out


def entry_points_reaching(con: DbConnection) -> dict[int, set[int]]:
    """Per file id, the ids of the entry points whose flow reaches it
    without an ``EXEC CICS XCTL`` on the way: control passes there and never
    comes back, so the entry point does not run the file (as
    ``_hands_control`` keeps an XCTL out of the blast radius). A menu
    XCTLing to every screen would otherwise give every screen every
    transaction. The root of a flow counts; ``{}`` without stored flows."""
    if not has_table(con, "flow_nodes"):
        return {}
    return _reaching_for(con, None)


def _reaching_for(
    con: DbConnection, entry_ids: Sequence[int] | None
) -> dict[int, set[int]]:
    """``entry_points_reaching`` restricted to *entry_ids* (all entry
    points when None): the flow rows of one shard of entries, read with
    the same walk, so a worker's answer merges into the serial one."""
    try:
        if entry_ids is None:
            rows = con.execute(
                "SELECT id, entry_point_id, parent_id, file_id, detail_json"
                " FROM flow_nodes ORDER BY id"
            ).fetchall()
        else:
            marks = ", ".join("?" for _ in entry_ids)
            rows = con.execute(
                "SELECT id, entry_point_id, parent_id, file_id, detail_json"
                f" FROM flow_nodes WHERE entry_point_id IN ({marks}) ORDER BY id",
                entry_ids,
            ).fetchall()
    except DB_ERRORS:  # the flows were not stored (``flows.write_flows``)
        return {}
    # The stored flow is a tree whose repeats are childless "seen" nodes, so
    # a subtree first met under an XCTL hides that a LINK reaches it too.
    # Reachability is read off the file graph instead: every call edge of
    # the entry point's flow, the XCTL ones left out, walked from its root.
    files: dict[int, int | None] = {}
    edges: dict[int, dict[int, set[int]]] = defaultdict(lambda: defaultdict(set))
    roots: dict[int, set[int]] = defaultdict(set)
    for node_id, entry_id, parent, file_id, detail in rows:
        files[node_id] = file_id
        if file_id is None:
            continue
        if parent is None:
            roots[entry_id].add(file_id)
        elif not _hands_control(detail or ""):
            caller = files.get(parent)
            if caller is not None:
                edges[entry_id][caller].add(file_id)
    reaching: dict[int, set[int]] = defaultdict(set)
    for entry_id, starts in roots.items():
        for file_id in _reached(starts, edges[entry_id]):
            reaching[file_id].add(entry_id)
    return dict(reaching)


def _reached(starts: set[int], edges: Mapping[int, set[int]]) -> set[int]:
    seen = set(starts)
    queue = list(starts)
    while queue:
        for callee in edges.get(queue.pop(), ()):
            if callee not in seen:
                seen.add(callee)
                queue.append(callee)
    return seen


#: More reaching workers than this stampede the read-only graph load in
#: their warm-ups (the flows tree workers' lesson: 8 jobs beat 12 and 16).
_MAX_REACHING_WORKERS = 8

_reaching_con: Any = None


def _warm_reaching(db_path: str) -> None:
    """A reaching worker's warm-up: its own read-only connection to the
    database being written (files and flows are committed before the
    metrics savepoint, so it sees them)."""
    import sqlite3

    global _reaching_con
    _reaching_con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)


def _reaching_in_worker(entry_ids: tuple[int, ...]) -> dict[int, set[int]]:
    assert _reaching_con is not None
    return _reaching_for(_reaching_con, list(entry_ids))


def _entry_points_reaching(
    con: DbConnection, jobs: int | None = None
) -> dict[int, int]:
    if jobs and jobs > 1:
        reaching = _reaching_parallel(con, jobs)
        if reaching is not None:
            return {f: len(found) for f, found in reaching.items()}
    return {f: len(found) for f, found in entry_points_reaching(con).items()}


def _reaching_parallel(con: DbConnection, jobs: int) -> dict[int, set[int]] | None:
    """``entry_points_reaching`` with the entry points split across
    isolated workers, one contiguous shard each, merged by union. None
    when no worker process could start: the caller derives serially."""
    from lucille.core.isolated import iter_isolated

    db_path = _sqlite_db_path(con)
    if not db_path:  # not SQLite, or in memory
        return None
    if not has_table(con, "flow_nodes"):
        return {}
    shards = _entry_id_shards(con, jobs)
    if shards is None:
        return None
    workers = len(shards)
    reaching: dict[int, set[int]] = defaultdict(set)
    failed: list[int] = []
    finished = None
    try:
        finished = iter_isolated(
            _reaching_in_worker,
            [(shard,) for shard in shards],
            workers=workers,
            failure=lambda i, reason: _reaching_failure(i, reason, failed),
            warmup=_warm_reaching,
            warmup_args=(db_path,),
        )
        for _index, result in finished:
            if result is None:  # a dead worker's shard: retried below
                continue
            for file_id, found in result.items():
                reaching[file_id] |= found
    except (OSError, RuntimeError):
        return None
    finally:
        if finished is not None:
            finished.close()
    for index in failed:  # a dead worker's shard, derived here
        for file_id, found in _reaching_for(con, list(shards[index])).items():
            reaching[file_id] |= found
    return dict(reaching)


def _sqlite_db_path(con: DbConnection) -> str:
    """The file *con* reads and writes, or ``""`` when it is not a file
    database (PostgreSQL, in memory)."""
    if is_postgres(con):
        return ""
    try:
        row = con.execute(
            "SELECT file FROM pragma_database_list WHERE name = 'main'"
        ).fetchone()
    except DB_ERRORS:  # not SQLite
        return ""
    return row[0] if row else ""


def _entry_id_shards(con: DbConnection, jobs: int) -> list[tuple[int, ...]] | None:
    """The distinct flow entry ids split into at most *jobs* contiguous
    shards (None when fewer than two workers are worth starting)."""
    try:
        entry_ids = [
            int(row[0])
            for row in con.execute(
                "SELECT DISTINCT entry_point_id FROM flow_nodes ORDER BY 1"
            ).fetchall()
        ]
    except DB_ERRORS:
        return None
    workers = min(jobs, _MAX_REACHING_WORKERS, len(entry_ids))
    if workers < 2:
        return None
    shards: list[tuple[int, ...]] = []
    step = -(-len(entry_ids) // workers)  # ceil division
    for start in range(0, len(entry_ids), step):
        shards.append(tuple(entry_ids[start : start + step]))
    return shards


def _reaching_failure(index: int, reason: str, failed: list[int]) -> None:
    import logging

    logging.getLogger(__name__).debug(
        "reaching worker failed on shard %d: %s", index, reason
    )
    failed.append(index)
    return None


def _file_rows(
    con: DbConnection,
    graph: Graph,
    measures: dict[int, dict[str, Any]],
    touches: list[tuple[Any, ...]] | None = None,
    jobs: int | None = None,
) -> list[tuple[Any, ...]]:
    entry_points = _entry_points_reaching(con, jobs)
    datasets = _blast_datasets(graph, _job_writes(touches or []))
    rows = []
    for file_id in sorted(graph.files):
        size = measures.get(file_id, {})
        reach = graph.reach[file_id]
        rows.append(
            (
                file_id,
                size.get("bytes", 0),
                size.get("lines", 0),
                size.get("code_lines", 0),
                size.get("comment_lines", 0),
                size.get("tokens", 0),
                len(graph.dependents.get(file_id, ())),
                len(graph.targets.get(file_id, ())),
                reach.bit_count(),
                (reach & graph.programs_mask).bit_count(),
                (reach & graph.jobs_mask).bit_count(),
                entry_points.get(file_id, 0),
                datasets.get(file_id, 0),
            )
        )
    return rows


def _code_rows(measures: dict[int, dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [
        (
            file_id,
            m["statements"],
            m.get("max_nesting", 0),
            m.get("gotos", 0),
            m.get("alters", 0),
            m.get("extended_complexity", 0),
            m.get("dead_paragraphs", 0),
            m.get("unused_fields", 0),
            m.get("unused_in_copybooks", 0),
            json.dumps((m.get("dead") or [])[:NAMES_KEPT]),
            json.dumps((m.get("unused") or [])[:NAMES_KEPT]),
        )
        for file_id, m in sorted(measures.items())
        if "statements" in m
    ]


def _field_users(
    graph: Graph, measures: dict[int, dict[str, Any]], key: str
) -> dict[tuple[str, str], int]:
    """(member, field) -> the programs whose *key* measure lists it, as bits."""
    users: dict[tuple[str, str], int] = defaultdict(int)
    for file_id, m in measures.items():
        for member, names in m.get(key, {}).items():
            for name in names:
                users[(member, name)] |= graph.bit[file_id]
    return users


def _field_rows(
    graph: Graph, measures: dict[int, dict[str, Any]]
) -> list[tuple[Any, ...]]:
    """One row per field of each scanned copybook, with its users. A
    program's use is keyed by the member name its COPY brought, so two
    copybooks of one name share their users."""
    named = _field_users(graph, measures, "copy_fields")
    grouped = _field_users(graph, measures, "copy_groups")
    rows = []
    reached_by: dict[int, int] = {}  # fields of one copybook share their users
    for file_id, m in sorted(measures.items()):
        member = Path(graph.files[file_id][0]).stem.upper()
        for name, level, line in m.get("fields") or ():
            direct = named.get((member, name), 0)
            through = grouped.get((member, name), 0) & ~direct
            users = direct | through
            if users not in reached_by:
                reached_by[users] = users
                for user, _ in _bits(users, graph):
                    reached_by[users] |= graph.reach[user]
            reached = reached_by[users]
            rows.append(
                (
                    file_id,
                    member,
                    name,
                    level,
                    line,
                    direct.bit_count(),
                    through.bit_count(),
                    (reached & graph.programs_mask).bit_count(),
                    (reached & graph.jobs_mask).bit_count(),
                )
            )
    return rows


def _bits(value: int, graph: Graph) -> list[tuple[int, int]]:
    """The (file id, bit) of each bit set in *value*."""
    found = []
    while value:
        low = value & -value
        found.append((graph.ids[low.bit_length() - 1], low))
        value ^= low
    return found


def _step_programs(
    connections: list[_Connection],
) -> tuple[dict[tuple[int, str, str], str], dict[tuple[int, str], dict[str, int]]]:
    """(job file, job, step) -> the program that step runs, and each job's steps
    numbered from 1 in the order the job runs them (steps naming no dataset
    count too, and unexpanded PROC steps with dataset overrides keep their
    source-line order ahead of later steps). Prefers a launched application
    program over its launcher utility (such as ``IKJEFT01``, ``DFSRRC00``, or
    ``BPXBATCH``)."""
    found: dict[tuple[int, str, str], str] = {}
    ranks: dict[tuple[int, str, str], int] = {}
    order: dict[tuple[int, str], dict[str, int]] = defaultdict(dict)
    for row in connections:
        if row.source_kind != "job" or (
            row.type != EXECUTES
            and not (row.type in _DATASET_TYPES and row.target_kind == "dataset")
        ):
            continue
        facts = row.detail
        step = str(facts.get("step", ""))
        job_key = (row.source_file_id, str(row.source_name))
        if row.type == EXECUTES:
            key = (row.source_file_id, str(row.source_name), step)
            rank = 0 if row.resolution != SYSTEM else (1 if "via" in facts else 2)
            if key not in ranks or rank < ranks[key]:
                found[key] = row.target_name  # type: ignore[assignment]
                ranks[key] = rank
            if step:  # an INTRDR submit row names no step: it takes no number
                order[job_key].setdefault(step, len(order[job_key]) + 1)
        elif step and _is_dataset(row.target_name or ""):
            order[job_key].setdefault(step, len(order[job_key]) + 1)
    return found, order


def _open_mode(opens: set[str]) -> str:
    """The mode the program's OPEN modes give a DD."""
    if opens >= {"read", "write"}:
        return "update"
    if "write" in opens:
        return "write"
    return "read"  # a later DISP DELETE does not undo the read


def _touch_mode(
    kind: str, facts: dict[str, Any], opens: set[str], program: str = ""
) -> str:
    """``read``, ``write``, ``update`` (both), ``delete`` (an IDCAMS
    ``DELETE``, or an IEFBR14 DD whose DISP deletes the dataset) or
    ``define`` (a GDG base definition: a catalog entry, no data) for one
    use of a dataset by a step. What
    the step's program does with the DD decides when the scan knows it (its
    OPEN modes, *opens*; a utility's output DD, ``written_by``): a DISP of
    SHR or OLD does not say a dataset is only read, and a VSAM file a
    program writes is nearly always coded SHR. Else the DISP decides."""
    if opens:
        return _open_mode(opens)
    disposition = jcl_api.parse_disposition(facts.get("disp"))
    deletes = (disposition.normal or "").upper() == "DELETE"
    if kind == NAMES_DATASET:
        if facts.get("gdg"):
            return "define"
        use = str(facts.get("use", ""))
        if use == "define" and _defines_gdg(str(facts.get("command", ""))):
            return "define"
        return "write" if use == "define" else use or "read"
    if program.upper() == "IEFBR14" and deletes:
        # IEFBR14 opens nothing: the DD is there to delete the dataset.
        return "delete"
    if facts.get("written_by"):
        return "write"
    status = disposition.status
    if facts.get("scratch") and kind != NAMES_DATASET:
        # used only while the job runs (``scratch_dds``): a work dataset
        # cataloged and deleted in the job, a (NEW,PASS) read next step
        return "scratch"
    if deletes and status == "NEW":
        # (NEW,DELETE): a scratch dataset, gone when the step ends; the
        # JCL lineage counts no lasting use either
        return "scratch"
    if kind == CREATES_DATASET:
        return "write"
    if deletes:
        # (OLD,DELETE) / (SHR,DELETE): read, then deleted at step end
        return "delete"
    return "write" if status == "MOD" else "read"


def _defines_gdg(command: str) -> bool:
    words = command.upper().split()
    return any(word in ("GDG", "GENERATIONDATAGROUP") for word in words)


def _program_opens(
    connections: list[_Connection],
) -> dict[tuple[str, str, str, str], set[str]]:
    """``(job path, job, step, DD)`` -> how the COBOL program the step runs
    opens the file behind the DD (``read``, ``write``)."""
    found: dict[tuple[str, str, str, str], set[str]] = defaultdict(set)
    for row in connections:
        if row.type not in (COBOL_DATASET_READS, COBOL_DATASET_WRITES):
            continue
        if row.derived != 1:
            continue
        facts = row.detail
        key = (
            str(facts.get("jcl_file", "")),
            str(facts.get("job", "")),
            str(facts.get("step", "")),
            str(facts.get("dd_name", "")).upper(),
        )
        found[key].add("read" if row.type == COBOL_DATASET_READS else "write")
    return found


def _is_dataset(name: str) -> bool:
    return bool(name) and not name.startswith("&&") and name != "NULLFILE"


def _touch_rows(
    connections: list[_Connection], paths: Mapping[int, str]
) -> list[tuple[Any, ...]]:
    """Each job step's use of a dataset, in the order the job runs them:
    ``seq`` numbers a job's steps from 1 by their first line."""
    programs, order = _step_programs(connections)
    opens = _program_opens(connections)
    rows = []
    for row in connections:
        if (
            row.type not in _DATASET_TYPES
            or row.target_kind != "dataset"
            or row.source_kind != "job"
            or not _is_dataset(row.target_name or "")
        ):
            continue
        file_id, job, kind, dataset = (
            row.source_file_id,
            row.source_name,
            row.type,
            row.target_name or "",
        )
        facts = row.detail
        generation = str(facts.get("generation") or "")
        if not generation:
            ref = jcl_api.gdg_reference(dataset)
            if ref is not None:
                generation = ref.generation
        dataset = jcl_api.dataset_key(dataset)
        step = str(facts.get("step", ""))
        job_name = str(job)
        seq = order[(file_id, job_name)].setdefault(
            step, len(order[(file_id, job_name)]) + 1
        )
        ddname = str(facts.get("ddname", ""))
        program = programs.get((file_id, job_name, step), "")
        dd_key = ddname.upper()
        path = paths[file_id]
        step_opens = opens.get((path, job_name, step, dd_key)) or opens.get(
            (path, "", step, dd_key), set()
        )
        mode = _touch_mode(kind, facts, step_opens, program)
        if mode == "scratch":
            continue
        rows.append(
            (
                dataset,
                file_id,
                job,
                step,
                seq,
                ddname,
                mode,
                program,
                row.line,
                generation,
            )
        )
    return rows


def _gdg_datasets(
    connections: list[_Connection], paths: Mapping[int, str]
) -> tuple[set[str], dict[str, int | None]]:
    """Every GDG base name seen in the scan (defined by IDCAMS/IEHPROGM or
    referenced with a relative/absolute generation) and its ``LIMIT``/``ENTRIES``.
    When two definitions of the same GDG disagree, the first by ``(path, line)``
    wins."""
    gdg_names: set[str] = set()
    gdg_limits: dict[str, int | None] = {}
    # NULL lines first, as the ``ORDER BY f.path, c.line, c.id`` it replaces
    # sorted them on SQLite.
    ordered = sorted(
        (row for row in connections if row.target_kind == "dataset"),
        key=lambda row: (
            paths[row.source_file_id],
            row.line is not None,
            row.line or 0,
            row.id,
        ),
    )
    for row in ordered:
        kind, target_name, facts = row.type, row.target_name or "", row.detail
        gdg = facts.get("gdg") if kind == NAMES_DATASET else None
        if isinstance(gdg, dict):
            base = jcl_api.dataset_key(target_name)
            gdg_names.add(base)
            limit = gdg.get("limit")
            if base not in gdg_limits or (
                gdg_limits[base] is None and isinstance(limit, int)
            ):
                gdg_limits[base] = limit if isinstance(limit, int) else None
            continue
        ref = jcl_api.gdg_reference(target_name)
        if facts.get("generation") or ref is not None:
            base = str(
                facts.get("gdg_base")
                or (ref.base if ref is not None else jcl_api.dataset_key(target_name))
            )
            gdg_names.add(base)
    return gdg_names, gdg_limits


def _dataset_rows(
    connections: list[_Connection],
    touches: list[tuple[Any, ...]],
    paths: Mapping[int, str],
) -> list[tuple[Any, ...]]:
    readers: dict[str, set[int]] = defaultdict(set)
    writers: dict[str, set[int]] = defaultdict(set)
    for row in connections:
        if row.type not in (COBOL_DATASET_READS, COBOL_DATASET_WRITES):
            continue
        name = jcl_api.dataset_key(row.target_name or "")
        (readers if row.type == COBOL_DATASET_READS else writers)[name].add(
            row.source_file_id
        )
    jobs: dict[str, set[int]] = defaultdict(set)
    steps: dict[tuple[str, str], set[tuple[int, str, str]]] = defaultdict(set)
    for dataset, file_id, job, step, _, _, mode, _, _, _ in touches:
        jobs[dataset].add(file_id)
        for how in ("read", "write") if mode == "update" else (mode,):
            steps[(dataset, how)].add((file_id, str(job), step))
    gdg_names, gdg_limits = _gdg_datasets(connections, paths)
    names = sorted({*readers, *writers, *jobs})
    return [
        (
            name,
            len(readers.get(name, ())),
            len(writers.get(name, ())),
            len(jobs.get(name, ())),
            len(steps.get((name, "read"), ())),
            len(steps.get((name, "write"), ())),
            1 if name in gdg_names else 0,
            gdg_limits.get(name),
        )
        for name in names
        if _is_dataset(name)
    ]


def _need(kind: str, target_kind: str | None, detail: dict[str, Any]) -> str | None:
    """Which kind of stand-in a program's row asks of its test."""
    if kind == CALLS:
        return "cics" if detail.get("cics_command") else "call"
    if kind in (READS_FILE, WRITES_FILE):
        return {"file": "file", "cics_file": "cics_file"}.get(target_kind or "")
    if kind == USES_IMS_SEGMENT:
        return "ims"
    return "sql" if target_kind in _SQL_KINDS else None


def _load_traits(con: DbConnection) -> dict[int, dict[str, Any]]:
    return {
        file_id: json.loads(traits_json)
        for file_id, traits_json in con.execute(
            "SELECT id, traits_json FROM files WHERE traits_json != '{}'"
        )
    }


def _mock_rows(
    connections: list[_Connection],
    graph: Graph,
    traits: dict[int, dict[str, Any]],
) -> list[tuple[Any, ...]]:
    """What each program's test stands in for: one row per kind and name,
    ``uses`` the statements (or rows) naming it. The CICS commands that
    name no program or file (SEND, RECEIVE, RETURN...) come from the
    program's traits."""
    needs: dict[tuple[int, str, str], int] = defaultdict(int)
    for row in connections:
        if row.source_kind != "program" or row.derived != 0:
            continue
        if row.type == CALLS and row.target_file_id == row.source_file_id:
            # a program nested in the same file is compiled with it: no
            # boundary to stand in for
            continue
        need = _need(row.type, row.target_kind, row.detail)
        if need is not None:
            lines = row.detail.get("lines")
            needs[(row.source_file_id, need, row.target_name or "")] += (
                len(lines) if lines else 1
            )
    for file_id, traits_data in traits.items():
        commands = (traits_data.get("cics") or {}).get("commands", [])
        for command in commands:
            needs.setdefault((file_id, "cics_command", str(command)), 1)
    return [
        (file_id, kind, name, uses)
        for (file_id, kind, name), uses in sorted(needs.items())
        if file_id in graph.files
    ]


def _insert(con: DbConnection, table: str, rows: list[tuple[Any, ...]]) -> None:
    """Insert *rows* into *table*: its columns in order, a generated ``id``
    left out."""
    if not rows:
        return
    columns = [col for col in table_columns(con, table) if col != "id"]
    marks = ", ".join("?" for _ in columns)
    con.executemany(
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({marks})", rows
    )


def _insert_rest_tables(
    con: DbConnection,
    graph: Graph,
    measures: dict[int, dict[str, Any]],
    touches: list[tuple[Any, ...]],
    connections: list[_Connection],
    files: list[ScannedFile],
    ids: dict[str, int],
    repo_root: Path | None,
    reached: bool,
) -> dict[str, int]:
    """Every metrics table but ``file_metrics``, in the order
    :func:`_store` writes them: ``risk`` and ``summaries`` read the
    tables just inserted, so ``file_metrics`` must be in already."""
    paths = {file_id: values[0] for file_id, values in graph.files.items()}
    tables: dict[str, list[tuple[Any, ...]]] = {
        "program_code": _code_rows(measures),
        "field_metrics": _field_rows(graph, measures),
        "dataset_touches": touches,
        "dataset_metrics": _dataset_rows(connections, touches, paths),
        "mock_needs": _mock_rows(connections, graph, _load_traits(con)),
        "test_status": mock_results.rows(repo_root, graph.files, files),
    }
    for table, rows in tables.items():
        _insert(con, table, rows)
    tables["risk"] = summaries.risk_rows(con)
    _insert(con, "risk", tables["risk"])
    tables["summaries"] = summaries.summary_rows(con, connections)
    _insert(con, "summaries", tables["summaries"])
    languages = {file_id: f[1] for file_id, f in graph.files.items()}
    tables["lint_findings"] = findings.lint_rows(files, ids, languages)
    _insert(con, "lint_findings", tables["lint_findings"])
    tables["unused_code"] = findings.unused_rows(con, measures, reached)
    _insert(con, "unused_code", tables["unused_code"])
    return {table: len(rows) for table, rows in tables.items()}


def _store(
    con: DbConnection,
    files: list[ScannedFile],
    repo_root: Path | None,
    reached: bool = True,
    jobs: int | None = None,
) -> dict[str, int]:
    connections = _load_connections(con)
    graph = load_graph(con, connections)
    ids = {path: file_id for file_id, (path, _, _, _) in graph.files.items()}
    measures = {ids[f.path]: f.measures for f in files if f.path in ids}
    touches = _touch_rows(connections, {fid: v[0] for fid, v in graph.files.items()})
    file_rows = _file_rows(con, graph, measures, touches, jobs)
    _insert(con, "file_metrics", file_rows)
    return {
        "file_metrics": len(file_rows),
        **_insert_rest_tables(
            con, graph, measures, touches, connections, files, ids, repo_root, reached
        ),
    }


def _dirty_entries(
    con: DbConnection, prev: DbConnection, dirty_set: dirty.DirtySet
) -> tuple[set[int], set[int]]:
    """(new, old) entry point ids whose trees may have changed: new
    entries, vanished old entries, and entries whose root is in
    ``dirty_set.affected`` and whose flow nodes differ. The rest are
    clean: reaching reads only their flow rows, which are identical."""
    prev_entries = dirty.previous_entries(prev)
    new_paths = dict(con.execute("SELECT id, path FROM files"))
    prev_paths = dict(prev.execute("SELECT id, path FROM files"))
    dirty_new: set[int] = set()
    dirty_old: set[int] = set()
    seen: set[tuple[str, str, str, str, str]] = set()
    for new_id, kind, name, file_id, programs, detail in con.execute(
        "SELECT id, kind, name, file_id, programs_json, detail_json"
        " FROM entry_points ORDER BY id"
    ):
        key = dirty.entry_key(
            kind, name, new_paths[file_id], json.loads(programs), json.loads(detail)
        )
        seen.add(key)
        old_id = prev_entries.get(key)
        if old_id is None:
            dirty_new.add(new_id)
        elif file_id in dirty_set.affected and dirty.node_signature(
            con, new_id, new_paths
        ) != dirty.node_signature(prev, old_id, prev_paths):
            dirty_new.add(new_id)
            dirty_old.add(old_id)
    for key, old_id in prev_entries.items():
        if key not in seen:
            dirty_old.add(old_id)
    return dirty_new, dirty_old


def _dirty_files(
    graph: Graph, dirty_set: dirty.DirtySet, con: DbConnection, prev: DbConnection
) -> set[int]:
    """Files whose non-reaching ``file_metrics`` columns can change:
    changed files (sha256/context), dirty sources and targets, plus
    the ``targets`` closure of every dirty source and target. A
    changed edge adds or removes its source from the reach of its
    target and of everything the target depends on, so propagation
    follows ``targets`` edges, not dependents."""
    prev_state = {
        row[0]: (row[1], row[2])
        for row in prev.execute("SELECT path, sha256, context FROM files")
    }
    changed = {
        row[0]
        for row in con.execute("SELECT path, sha256, context FROM files")
        if prev_state.get(row[0]) != (row[1], row[2])
    }
    by_path = {path: fid for fid, (path, _, _, _) in graph.files.items()}
    stack = [
        by_path[path]
        for path in dirty_set.sources | dirty_set.targets | changed
        if path in by_path
    ]
    seen: set[int] = set(stack)
    while stack:
        for target in graph.targets.get(stack.pop(), ()):
            if isinstance(target, int) and target not in seen:
                seen.add(target)
                stack.append(target)
    return seen


def _selective_file_rows(
    graph: Graph,
    measures: dict[int, dict[str, Any]],
    datasets: dict[int, int],
    entry_points: dict[int, int],
    dirty: set[int],
) -> list[tuple[Any, ...]]:
    """``_file_rows`` restricted to *dirty*, using the reaching
    counts already worked out for every file."""
    rows = []
    for file_id in sorted(dirty):
        size = measures.get(file_id, {})
        reach = graph.reach[file_id]
        rows.append(
            (
                file_id,
                size.get("bytes", 0),
                size.get("lines", 0),
                size.get("code_lines", 0),
                size.get("comment_lines", 0),
                size.get("tokens", 0),
                len(graph.dependents.get(file_id, ())),
                len(graph.targets.get(file_id, ())),
                reach.bit_count(),
                (reach & graph.programs_mask).bit_count(),
                (reach & graph.jobs_mask).bit_count(),
                entry_points.get(file_id, 0),
                datasets.get(file_id, 0),
            )
        )
    return rows


def selective_metrics(
    con: DbConnection,
    files: list[ScannedFile],
    repo_root: Path | None,
    *,
    reached: bool,
    jobs: int | None = None,
    previous: Path,
    dirty_set: dirty.DirtySet,
) -> tuple[dict[str, int], str | None]:
    """Store the metrics, carrying clean ``file_metrics`` rows from
    the previous scan and recomputing only what the dirty set can
    reach (see :mod:`lucille.scan.dirty`). Returns the rows stored
    per table and why none could be; on any failure the savepoint is
    rolled back and the caller recomputes with :func:`write_metrics`.
    SQLite only. *jobs* is accepted for symmetry: the reaching work
    left is over dirty entries only, and it is serial."""
    if is_postgres(con):
        return {}, "selective metrics needs SQLite"
    if not derived.attach_previous(con, previous):
        return {}, "previous database not attached"
    try:
        exec_script(con, findings.SCHEMA + SCHEMA)
    except DB_ERRORS as exc:  # everything before is committed
        derived.detach_previous(con)
        return {}, f"{type(exc).__name__}: {exc}"[:500]
    con.execute("SAVEPOINT metrics_selective")
    try:
        with closing(scan_db.connect(previous, readonly=True)) as prev:
            connections = _load_connections(con)
            graph = load_graph(con, connections)
            ids = {path: fid for fid, (path, _, _, _) in graph.files.items()}
            paths = {fid: values[0] for fid, values in graph.files.items()}
            measures = {ids[f.path]: f.measures for f in files if f.path in ids}
            touches = _touch_rows(connections, paths)
            dirty_new, dirty_old = _dirty_entries(con, prev, dirty_set)
            new_reaching = _reaching_for(con, sorted(dirty_new))
            prev_reaching = _reaching_for(prev, sorted(dirty_old))
            prev_paths = dict(prev.execute("SELECT id, path FROM files"))
            prev_counts = {
                prev_paths[row[0]]: row[1]
                for row in prev.execute(
                    "SELECT file_id, blast_entry_points FROM file_metrics"
                )
                if row[0] in prev_paths
            }
            new_counts: dict[str, int] = dict(prev_counts)
            for fid, entries in prev_reaching.items():
                if fid in prev_paths:
                    new_counts[prev_paths[fid]] = new_counts.get(
                        prev_paths[fid], 0
                    ) - len(entries)
            for fid, entries in new_reaching.items():
                if fid in paths:
                    new_counts[paths[fid]] = new_counts.get(paths[fid], 0) + len(
                        entries
                    )
            entry_points = {fid: new_counts.get(paths[fid], 0) for fid in graph.files}
            dirty = _dirty_files(graph, dirty_set, con, prev)
            datasets = _blast_datasets(graph, _job_writes(touches))
            _insert(
                con,
                "file_metrics",
                _selective_file_rows(graph, measures, datasets, entry_points, dirty),
            )
            columns = [col for col in table_columns(con, "file_metrics") if col != "id"]
            con.execute("CREATE TEMP TABLE dirty_files (file_id INTEGER PRIMARY KEY)")
            con.executemany(
                "INSERT INTO dirty_files VALUES (?)", [(fid,) for fid in sorted(dirty)]
            )
            con.execute(
                f"INSERT INTO file_metrics ({', '.join(columns)})"
                " SELECT new.id, p.bytes, p.lines, p.code_lines,"
                " p.comment_lines, p.tokens, p.fan_in, p.fan_out,"
                " p.blast_files, p.blast_programs, p.blast_jobs,"
                " p.blast_entry_points, p.blast_datasets"
                " FROM previous.file_metrics p"
                " JOIN previous.files old ON old.id = p.file_id"
                " JOIN files new ON new.path = old.path"
                " WHERE new.id NOT IN (SELECT file_id FROM dirty_files)"
            )
            updates = [
                (entry_points[fid], fid)
                for fid in graph.files
                if fid not in dirty
                and entry_points.get(fid, 0) != prev_counts.get(paths[fid], 0)
            ]
            if updates:
                con.executemany(
                    "UPDATE file_metrics SET blast_entry_points = ? WHERE file_id = ?",
                    updates,
                )
            con.execute("DROP TABLE dirty_files")
            rest = _insert_rest_tables(
                con,
                graph,
                measures,
                touches,
                connections,
                files,
                ids,
                repo_root,
                reached,
            )
            file_count = con.execute("SELECT COUNT(*) FROM file_metrics").fetchone()[0]
        con.execute("RELEASE SAVEPOINT metrics_selective")
        return {"file_metrics": file_count, **rest}, None
    except Exception as exc:  # the files, connections and flows are kept
        con.execute("ROLLBACK TO SAVEPOINT metrics_selective")
        con.execute("RELEASE SAVEPOINT metrics_selective")
        return {}, f"{type(exc).__name__}: {exc}"[:500]
    finally:
        derived.detach_previous(con)


def write_metrics(
    con: DbConnection,
    files: list[ScannedFile],
    repo_root: Path | None,
    *,
    reached: bool = True,
    jobs: int | None = None,
) -> tuple[dict[str, int], str | None]:
    """Work out and store the metrics of the files, connections and flows
    already in *con*, with the lint findings and unused code
    (``findings.py``): the rows stored per table, and why none could be
    (None when they were). *repo_root* is where the test suites are looked
    for (None: no test status); *reached* says the flows were stored, so
    the programs no entry point reaches can be told."""
    if is_postgres(con):
        con.execute("SAVEPOINT metrics")
        try:
            exec_script(con, findings.SCHEMA + SCHEMA)
            counts = _store(con, files, repo_root, reached, jobs)
        except Exception as exc:  # the files, connections and flows are kept
            if con.in_transaction:
                con.execute("ROLLBACK TO SAVEPOINT metrics")
                con.execute("RELEASE SAVEPOINT metrics")
            return {}, f"{type(exc).__name__}: {exc}"[:500]
        con.execute("RELEASE SAVEPOINT metrics")
        return counts, None
    try:
        exec_script(con, findings.SCHEMA + SCHEMA)
    except DB_ERRORS as exc:  # everything before is committed
        return {}, f"{type(exc).__name__}: {exc}"[:500]
    con.execute("SAVEPOINT metrics")
    try:
        counts = _store(con, files, repo_root, reached, jobs)
    except Exception as exc:  # the files, connections and flows are kept
        if con.in_transaction:
            con.execute("ROLLBACK TO SAVEPOINT metrics")
            con.execute("RELEASE SAVEPOINT metrics")
        return {}, f"{type(exc).__name__}: {exc}"[:500]
    con.execute("RELEASE SAVEPOINT metrics")
    return counts, None


def carry_metrics(con: DbConnection, previous: Path) -> dict[str, int] | None:
    """Copy the metrics tables (and the ``findings`` tables) of the
    database at *previous* into *con*, remapping file ids through the
    previous files' paths. The caller has checked the metrics input
    fingerprint still matches. Returns the rows stored per table, or
    None when the carry failed: the tables it created are dropped, so
    the caller recomputes with :func:`write_metrics`."""
    if not derived.attach_previous(con, previous):
        return None
    try:
        exec_script(con, findings.SCHEMA + SCHEMA)
        con.execute("SAVEPOINT metrics_carry")
        try:
            counts = {
                table: derived.carry_table(con, table)
                for table in (*TABLES, "lint_findings", "unused_code")
            }
        except Exception:
            con.execute("ROLLBACK TO SAVEPOINT metrics_carry")
            con.execute("RELEASE SAVEPOINT metrics_carry")
            raise
        con.execute("RELEASE SAVEPOINT metrics_carry")
        con.commit()
    except Exception:
        logger.debug("metrics not carried from %s", previous, exc_info=True)
        for table in ("lint_findings", "unused_code", *TABLES):
            try:
                con.execute(f"DROP TABLE IF EXISTS {table}")
            except DB_ERRORS:
                pass
        con.commit()
        return None
    finally:
        derived.detach_previous(con)
    return counts
