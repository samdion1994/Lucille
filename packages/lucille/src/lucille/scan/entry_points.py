"""The batch jobs and online transactions a scan database records.

The rules follow the LandParty backend's ``entry_point_detector``, read from
the rows ``lu scan`` writes rather than from parser output:

- ``batch_job``: a JCL job with a step that executes a program
  (``EXEC PGM=``, directly or through its PROCs and the TSO, IMS and USS
  launchers). Its programs are the application programs and REXX execs it
  runs; a job whose steps only run utilities (IDCAMS, SORT, IEBGENER, ...)
  is one too, its programs then those utilities (the backend leaves it out).
  A TSO step whose commands are in a dataset (``SYSTSIN DD DSN=``) counts
  its TSO program, since what it runs cannot be read.
- ``cics_transaction``: a CSD ``TRANSACTION(t) PROGRAM(p)``.
- ``cics_program``, ``ims_transaction``, ``mq_listener``: a COBOL program
  with the ``cics`` trait (it issues EXEC CICS commands), the ``ims`` trait
  (it converses on its I/O PCB) or the ``mq`` trait (it consumes a queue;
  ``lucille.scan.traits``; PL/I and assembler programs record no traits),
  unless the tree of a job, a CSD transaction or another such entry point
  reaches it (calls, LINKs, XCTLs, EXECs; an ``EXEC CICS LOAD`` does not
  count), as it is in that tree already. (The backend flags every CICS program.) Programs
  that only start each other count once: the first by path of the group.
  The identifier is the program, as the TRANSID lives in a CSD the scan did
  not see; the TRANSIDs its ``RETURN`` / ``START`` name are in ``detail``.
  An IMS program a job runs is a BMP, its job's.
  A CICS program whose opening paragraph has CICS start-up code (an
  ``EIBCALEN`` or ``DFHCOMMAREA`` test, ``RECEIVE``, ``RETURN TRANSID``:
  ``cics.startup``) is a ``cics_program`` even when another
  program starts it, unless a CSD transaction runs it.
- ``program_entry``: an ``ENTRY 'name'`` statement in a COBOL program's
  opening paragraph, named by its program (``detail.entry`` the ENTRY name:
  every DL/I batch program has ``DLITCBL``); ``detail.dli_batch`` for the
  ``DLITCBL`` / ``DLITPLI`` entry IMS gives a DL/I batch program.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from lucille.core.db import DbConnection, table_columns
from lucille.jcl import api as jcl_api
from lucille.scan.model import CALLS, EXECUTES, READS_FILE, RESOLVED, SYSTEM

BATCH_JOB = "batch_job"
CICS_TRANSACTION = "cics_transaction"
CICS_PROGRAM = "cics_program"
IMS_TRANSACTION = "ims_transaction"
MQ_LISTENER = "mq_listener"
PROGRAM_ENTRY = "program_entry"
#: The entry point kinds, in report order.
KINDS = (
    BATCH_JOB,
    CICS_TRANSACTION,
    CICS_PROGRAM,
    IMS_TRANSACTION,
    MQ_LISTENER,
    PROGRAM_ENTRY,
)
#: ENTRY names IMS gives a DL/I batch program (COBOL, PL/I).
DLI_ENTRIES = frozenset({"DLITCBL", "DLITPLI"})
#: The program-trait entry points: trait key, kind.
_TRAIT_KINDS = (("cics", CICS_PROGRAM), ("ims", IMS_TRANSACTION), ("mq", MQ_LISTENER))


@dataclass
class FileRow:
    """One row of ``files``."""

    id: int
    path: str
    language: str
    kind: str
    name: str
    traits: dict[str, Any]


@dataclass
class ConnectionRow:
    """One row of ``connections``."""

    source_file_id: int
    source_name: str
    source_kind: str
    type: str
    target_name: str
    target_kind: str
    target_file_id: int | None
    resolution: str
    line: int | None
    detail: dict[str, Any]


@dataclass
class ScanGraph:
    """A scan database's files and connections, indexed for walking."""

    files: dict[int, FileRow]
    rows: list[ConnectionRow]
    by_source: dict[int, list[ConnectionRow]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for row in self.rows:
            self.by_source.setdefault(row.source_file_id, []).append(row)

    def out(self, file_id: int) -> list[ConnectionRow]:
        """The rows out of file *file_id*."""
        return self.by_source.get(file_id, [])


def _json(text: str | None) -> Any:
    try:
        return json.loads(text) if text else {}
    except ValueError:
        return {}


def load_graph(con: DbConnection) -> ScanGraph:
    """Read a scan database (schema version 3 or later; an older one has no
    ``traits_json`` and is read without traits)."""
    columns = set(table_columns(con, "files"))
    traits = "traits_json" if "traits_json" in columns else "'{}'"
    files = {
        r[0]: FileRow(r[0], r[1], r[2], r[3], r[4], _json(r[5]))
        for r in con.execute(
            f"SELECT id, path, language, kind, name, {traits} FROM files"
        )
    }
    rows = [
        ConnectionRow(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], _json(r[9]))
        for r in con.execute(
            "SELECT source_file_id, source_name, source_kind, type, target_name,"
            " target_kind, target_file_id, resolution, line, detail_json"
            " FROM connections ORDER BY id"
        )
    ]
    return ScanGraph(files, rows)


@dataclass
class EntryPoint:
    """One way into the code: a batch job or an online transaction.

    *name* is the job name, TRANSID or program; *file_id* / *path* the file
    that defines it (the job, the CSD, the program); *programs* the
    application programs it starts directly.
    """

    kind: str
    name: str
    file_id: int
    path: str
    programs: list[str] = field(default_factory=list)
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "name": self.name,
            "path": self.path,
            "programs": self.programs,
            "detail": self.detail,
        }


def _application(row: ConnectionRow) -> bool:
    """A step runs application code: a program or exec that is not the
    system's."""
    return (
        row.type == EXECUTES
        and row.target_kind in ("program", "exec")
        and row.resolution != SYSTEM
    )


def _unread_tso_steps(rows: list[ConnectionRow]) -> list[str]:
    """The TSO programs of the steps whose commands are in a dataset and that
    run nothing else the scan could read."""
    systsin = {
        str(r.detail.get("step_name"))
        for r in rows
        if r.type == READS_FILE and r.detail.get("dd_name") == "SYSTSIN"
    }
    running = {str(r.detail.get("step")) for r in rows if _application(r)}
    return [
        r.target_name
        for r in rows
        if r.type == EXECUTES
        and r.target_name in jcl_api.TSO_LAUNCHERS
        and str(r.detail.get("step")) in systsin - running
    ]


def _unique(names: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(names))


def _jobs(graph: ScanGraph) -> Iterator[EntryPoint]:
    for f in graph.files.values():
        if f.language != "jcl" or f.kind != "job":
            continue
        by_job: dict[str, list[ConnectionRow]] = {}
        for row in graph.out(f.id):
            if row.source_kind == "job":  # not an in-stream CSD's transaction
                by_job.setdefault(row.source_name, []).append(row)
        for job, rows in by_job.items():
            programs = _unique(r.target_name for r in rows if _application(r))
            detail: dict[str, Any] = {}
            unread = _unique(_unread_tso_steps(rows))
            if unread:
                detail["tso_commands_unread"] = unread
            system = [r for r in rows if r.type == EXECUTES and r.resolution == SYSTEM]
            utilities = _unique(
                r.target_name for r in system if r.target_kind in ("program", "exec")
            )
            if not programs and not unread and not utilities:
                continue  # it executes no program (no step, or only a PROC)
            detail["utilities"] = _unique(r.target_name for r in system)
            yield EntryPoint(
                BATCH_JOB, job, f.id, f.path, programs or unread or utilities, detail
            )


def _transactions(graph: ScanGraph) -> Iterator[EntryPoint]:
    seen: set[tuple[int, str, object, str]] = set()
    for row in graph.rows:
        if row.type == EXECUTES and row.source_kind == "transaction":
            key = (
                row.source_file_id,
                row.source_name,
                row.detail.get("group"),
                row.target_name,
            )
            if key in seen:
                continue  # the same definition again
            seen.add(key)
            f = graph.files[row.source_file_id]
            group = row.detail.get("group")
            detail = {"group": group} if group else {}
            yield EntryPoint(
                CICS_TRANSACTION,
                row.source_name,
                f.id,
                f.path,
                [row.target_name],
                detail,
            )


def _runs(row: ConnectionRow) -> bool:
    """A row that starts another scanned file: a call, LINK, XCTL or EXEC
    (an ``EXEC CICS LOAD`` only loads its program)."""
    return (
        row.type in (CALLS, EXECUTES)
        and row.resolution == RESOLVED
        and row.target_file_id is not None
        and row.target_file_id != row.source_file_id
        and row.detail.get("cics_command") != "LOAD"
    )


class _Reach:
    """The files the entry points found so far start, directly or not."""

    def __init__(self, graph: ScanGraph) -> None:
        self.next: dict[int, set[int]] = {}
        for row in graph.rows:
            if _runs(row):
                assert row.target_file_id is not None
                self.next.setdefault(row.source_file_id, set()).add(row.target_file_id)
        self.reached: set[int] = set()

    def closure(self, file_id: int) -> set[int]:
        """*file_id* and every file it starts, directly or not."""
        found: set[int] = set()
        todo = [file_id]
        while todo:
            current = todo.pop()
            if current not in found:
                found.add(current)
                todo.extend(self.next.get(current, ()))
        return found

    def add(self, file_id: int) -> set[int]:
        """Mark *file_id* and what it starts reached; its closure."""
        found = self.closure(file_id)
        self.reached |= found
        return found


def _program_roots(graph: ScanGraph) -> list[FileRow]:
    """The programs with traits that no job, transaction or other such
    program reaches: the ones nothing starts, then, for programs that only
    start each other (``MENU`` and ``SUB1`` XCTL to each other), the first
    by path of each such group."""
    reach = _Reach(graph)
    started = {t for targets in reach.next.values() for t in targets}
    for f in graph.files.values():
        if f.kind == "job" or f.kind == "csd":
            reach.add(f.id)
    traited = sorted(
        (f for f in graph.files.values() if _kind_traits(f)), key=lambda f: f.path
    )
    roots = [f for f in traited if f.id not in started and f.id not in reach.reached]
    for f in roots:
        reach.add(f.id)
    # What is left is started only by programs no entry point reaches. Take
    # them in path order, then drop one a later pick's tree reaches (B, which
    # C starts, is taken before C where C and D start each other).
    picks: list[tuple[FileRow, set[int]]] = []
    for f in traited:
        if f.id not in reach.reached:
            picks.append((f, reach.add(f.id)))
    for f, _ in picks:
        if not any(f.id in tree for other, tree in picks if other is not f):
            roots.append(f)
    return roots


def _kind_traits(f: FileRow) -> list[tuple[str, str]]:
    return [(key, kind) for key, kind in _TRAIT_KINDS if key in f.traits]


def _program_entry(f: FileRow) -> EntryPoint:
    """*f*'s entry point, of its first trait's kind (cics, then ims, then
    mq); its other traits go in ``detail["also"]``."""
    found = _kind_traits(f)
    (key, kind), others = found[0], found[1:]
    detail = dict(f.traits[key])
    if others:
        detail["also"] = {k: f.traits[k] for k, _ in others}
    return EntryPoint(kind, f.name, f.id, f.path, [f.name], detail)


def _program_entries(graph: ScanGraph) -> Iterator[EntryPoint]:
    """One entry point per root program, then one per CICS program whose
    opening code is a transaction's (``cics.startup``) that no CSD
    transaction runs, then one per ``ENTRY 'name'`` in an opening."""
    roots = _program_roots(graph)
    yield from (_program_entry(f) for f in roots)
    taken = {f.id for f in roots} | {
        r.target_file_id
        for r in graph.rows
        if r.type == EXECUTES and r.source_kind == "transaction"
    }
    for f in sorted(graph.files.values(), key=lambda f: f.path):
        if f.id not in taken and f.traits.get("cics", {}).get("startup"):
            yield _program_entry(f)
    # An IMS program a job runs (DFSRRC00 PARM='DLI,PGM') is the job's: its
    # ENTRY 'DLITCBL' is how IMS calls it, not a second way in.
    run_by_job = {
        r.target_file_id
        for r in graph.rows
        if r.type == EXECUTES and r.source_kind == "job"
    }
    for f in sorted(graph.files.values(), key=lambda f: f.path):
        for name in f.traits.get("entries", ()):
            detail: dict[str, Any] = {"entry": name}
            if name in DLI_ENTRIES:
                if f.id in run_by_job:
                    continue
                detail["dli_batch"] = True
            yield EntryPoint(PROGRAM_ENTRY, f.name, f.id, f.path, [f.name], detail)


def find_entry_points(graph: ScanGraph) -> list[EntryPoint]:
    """Every entry point of *graph*, by kind then name then path."""
    found = [*_jobs(graph), *_transactions(graph), *_program_entries(graph)]
    return sorted(found, key=lambda e: (KINDS.index(e.kind), e.name, e.path))
