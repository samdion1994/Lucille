"""Everything an entry point reaches: the call tree of a job or transaction.

As the LandParty backend's load module builder walks a module: from the entry
point, ``executes``, ``calls`` and ``includes`` rows that resolve to a scanned
file are followed (programs, REXX execs, copybooks); a PROC an EXEC names is
listed but not walked, since the job's own rows already hold its expanded
steps. Every other row (datasets, files, tables, IMS segments, CICS files,
MQ and DL/I calls, utilities) is a leaf. A file reached twice is walked once
(the second mention is marked ``seen``), so cycles end; the walk stops at
:data:`MAX_DEPTH` levels below the entry point (a file the limit cut short is
walked again where it is reached higher up).

A COBOL program's datasets bound by a job's DD statements
(``COBOL_DATASET_*`` rows naming a ``job``) belong to that job: a job's tree
keeps only its own, a transaction's tree none.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from lucille.jcl import api as jcl_api
from lucille.scan.entry_points import (
    BATCH_JOB,
    CICS_TRANSACTION,
    ConnectionRow,
    EntryPoint,
    ScanGraph,
)
from lucille.scan.model import (
    ACCESSES_FILE,
    CALLS,
    COBOL_DATASET_READS,
    COBOL_DATASET_WRITES,
    CREATES_DATASET,
    CREATES_FILE,
    DECLARES_CURSOR,
    DEPENDS_ON_DATASET,
    EXECUTES,
    EXECUTES_SQL,
    EXECUTES_STATEMENT,
    FETCHES_CURSOR,
    FILE_IO_MANIFEST,
    INCLUDES,
    INTERNAL,
    PREPARES_STATEMENT,
    RECEIVES_MAP,
    RESOLVED,
    SENDS_MAP,
    STARTS_TRANSACTION,
    SUBROUTINE,
    SYSTEM,
    UNRESOLVED,
)

#: How deep the walk goes (the backend's ``max_depth``).
MAX_DEPTH = 50
#: The rows walked into the file they resolve to.
_WALKED = frozenset({CALLS, EXECUTES, INCLUDES})
#: The rows left out of a tree: a unit's own names and statements, and its
#: screens and next transactions (no call: a transaction is an entry point of
#: its own, and a pseudo-conversational program names its own every turn).
_SKIPPED = frozenset(
    {
        SENDS_MAP,
        RECEIVES_MAP,
        STARTS_TRANSACTION,
        SUBROUTINE,
        DECLARES_CURSOR,
        FETCHES_CURSOR,
        PREPARES_STATEMENT,
        EXECUTES_STATEMENT,
        EXECUTES_SQL,
        FILE_IO_MANIFEST,
    }
)
_JOB_DATASETS = frozenset({COBOL_DATASET_READS, COBOL_DATASET_WRITES})
#: The DD dataset-name heuristic's rows (``jcl_datasets.heuristic_file_rows``).
_HEURISTIC = frozenset({ACCESSES_FILE, CREATES_FILE})
#: Target kinds that name code: unresolved, they are gaps in the tree.
_CODE_KINDS = frozenset({"program", "copybook", "proc", "exec", "variable"})


@dataclass
class Node:
    """One node of a call tree: a scanned file, or a leaf a row names.

    *via* is the connection type that reached it (``None`` for the root),
    *kind* the file kind or the row's target kind, *resolution* how the row
    resolved (``resolved`` for a scanned file).
    """

    name: str
    kind: str
    via: str | None = None
    path: str | None = None
    resolution: str = RESOLVED
    seen: bool = False
    detail: dict[str, Any] = field(default_factory=dict)
    children: list[Node] = field(default_factory=list)
    #: The scanned file (``files.id``) the node stands for; None for a leaf.
    file_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "kind": self.kind}
        for key, value in (
            ("via", self.via),
            ("path", self.path),
            ("resolution", self.resolution),
            ("seen", self.seen or None),
            ("detail", self.detail or None),
        ):
            if value is not None:
                out[key] = value
        if self.children:
            out["children"] = [c.to_dict() for c in self.children]
        return out

    def walk(self) -> Iterator[Node]:
        """This node and every node under it, depth first."""
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass
class CallTree:
    """An entry point and the tree under it."""

    entry: EntryPoint
    root: Node

    def summary(self) -> dict[str, list[str]]:
        """The distinct names in the tree, by category (the root, and a
        mention of it further down, left out)."""
        found: dict[str, list[str]] = {}
        for node in self.root.walk():
            if node is self.root or (node.seen and node.path == self.root.path):
                continue
            key = category(node)
            names = found.setdefault(key, [])
            if node.name not in names:
                names.append(node.name)
        return {k: sorted(v) for k, v in sorted(found.items())}

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry": self.entry.to_dict(),
            "summary": self.summary(),
            "tree": self.root.to_dict(),
        }


def category(node: Node) -> str:
    """The ``summary()`` group of a node below the root."""
    if node.resolution == UNRESOLVED and node.kind in _CODE_KINDS:
        return "unresolved"
    if node.resolution == SYSTEM:
        return "utilities" if node.via == EXECUTES else "system"
    if node.kind == "program" and node.detail.get("cics_command") == "XCTL":
        return "transfers"
    if node.kind == "dataset" and str(
        node.detail.get("ddname") or node.detail.get("dd_name") or ""
    ).upper() in ("STEPLIB", "JOBLIB"):
        return "load_libraries"
    plural = {
        "program": "programs",
        "copybook": "copybooks",
        "proc": "procs",
        "exec": "execs",
        "dataset": "datasets",
        "table": "tables",
        "view": "tables",
        "file": "files",
        "cics_file": "cics_files",
        "ims_segment": "ims_segments",
    }
    return plural.get(node.kind, node.kind)


class _Walk:
    """One walk from an entry point."""

    def __init__(
        self, graph: ScanGraph, job: str | None, depth: int, job_path: str | None = None
    ) -> None:
        self.graph = graph
        self.job = job
        self.job_path = job_path
        self.depth = depth
        #: The level each file was walked at.
        self.visited: dict[int, int] = {}
        #: The files whose walk the depth limit cut short somewhere below.
        self.truncated: set[int] = set()
        self.cuts = 0
        #: The files being walked: the path from the root to the current node.
        self.ancestors: set[int] = set()

    def _seen(self, file_id: int, level: int) -> bool:
        """Whether *file_id* was walked already: at this level or above, or
        completely (a walk the depth limit cut is redone from higher up)."""
        if file_id not in self.visited:
            return False
        return self.visited[file_id] <= level or file_id not in self.truncated

    def file_node(self, file_id: int, via: str | None, level: int) -> Node:
        f = self.graph.files[file_id]
        kind = f.kind
        node = Node(f.name, kind, via, f.path, file_id=file_id)
        if self._seen(file_id, level):
            node.seen = True
            if file_id in self.truncated and file_id not in self.ancestors:
                self.cuts += 1  # its walk is incomplete, so is the parent's
            return node
        if kind in ("proc", "member"):
            self.visited[file_id] = level
            return node
        if level >= self.depth:
            self.cuts += 1  # listed, not walked, and not marked visited
            return node
        self.visited[file_id] = level
        self.truncated.discard(file_id)  # walked again, from higher up
        before = self.cuts
        self.ancestors.add(file_id)
        # only this job's DD-bound rows reach ``keep``
        rows = self.graph.out_for_job(file_id, self.job, _JOB_DATASETS)
        if kind == "job":  # its steps, not an in-stream CSD deck's transactions
            rows = [r for r in rows if r.source_kind == "job"]
        node.children = self.children(rows, level)
        self.ancestors.discard(file_id)
        if self.cuts > before:
            self.truncated.add(file_id)
        else:
            self.truncated.discard(file_id)
        return node

    def keep(self, row: ConnectionRow) -> bool:
        if row.type in _SKIPPED:
            return False
        if row.type == CALLS and row.resolution == INTERNAL:
            return False  # a program contained in the same file
        if row.type in _JOB_DATASETS and row.detail.get("job"):
            # Bound by a job's DD statements: only that job's (by name and
            # file: two members may hold jobs of one name).
            jcl_file = row.detail.get("jcl_file")
            return row.detail.get("job") == self.job and (
                not jcl_file or jcl_file == self.job_path
            )
        return True

    def _is_walkable(self, row: ConnectionRow) -> bool:
        target = row.target_file_id
        if row.type not in _WALKED or target is None or row.resolution != RESOLVED:
            return False
        if target != row.source_file_id:
            return True
        # Walk true self-recursion (records seen=True and path), while keeping
        # in-stream PROCs and secondary CSECTs in the same file as leaves.
        f = self.graph.files[target]
        return row.target_kind == f.kind and row.target_name.upper() == f.name.upper()

    def children(self, rows: list[ConnectionRow], level: int) -> list[Node]:
        nodes: list[Node] = []
        leaves: set[tuple[str, str, str]] = set()
        walked: set[tuple[str, int, bool]] = set()
        # The DD rows name these datasets already: the heuristic rows add none.
        bound = {
            r.target_name
            for r in rows
            if r.type in (DEPENDS_ON_DATASET, CREATES_DATASET)
        }
        for row in rows:
            if not self.keep(row):
                continue
            if row.type in _HEURISTIC and row.target_name in bound:
                continue
            target = row.target_file_id
            if self._is_walkable(row) and target is not None:
                xctl = str(row.detail.get("cics_command", "")).upper() == "XCTL"
                if (row.type, target, xctl) not in walked:
                    walked.add((row.type, target, xctl))
                    node = self.file_node(target, row.type, level + 1)
                    if xctl:
                        # control passes on: no call, the caller's code
                        # never runs again (``category``: transfers)
                        node.detail["cics_command"] = "XCTL"
                    nodes.append(node)
                continue
            key = (row.type, row.target_kind, row.target_name)
            if key in leaves:
                continue
            leaves.add(key)
            nodes.append(_leaf(row))
        return nodes


def _leaf(row: ConnectionRow) -> Node:
    detail = {
        k: row.detail[k]
        for k in ("system_type", "step", "ddname", "dd_name", "cics_command")
        if row.detail.get(k)
    }
    name = row.target_name
    if row.target_kind == "dataset":
        # a GDG generation is the GDG: G.H(+1) is G.H
        name = jcl_api.dataset_key(name) or name
    return Node(name, row.target_kind, row.type, None, row.resolution, False, detail)


def build_tree(graph: ScanGraph, entry: EntryPoint, depth: int = MAX_DEPTH) -> CallTree:
    """The call tree of *entry*."""
    f = graph.files[entry.file_id]
    is_job = entry.kind == BATCH_JOB
    walk = _Walk(graph, entry.name if is_job else None, depth, f.path)
    if entry.kind == BATCH_JOB:
        rows = [
            r
            for r in graph.out(f.id)
            if r.source_name == entry.name and r.source_kind == "job"
        ]
        walk.visited[f.id] = 0
        root = Node(entry.name, "job", None, f.path, file_id=f.id)
        if depth > 0:
            root.children = walk.children(rows, 0)
    elif entry.kind == CICS_TRANSACTION:
        group = entry.detail.get("group")
        rows = [
            r
            for r in graph.out(f.id)
            if r.source_kind == "transaction"
            and r.source_name == entry.name
            and r.type == EXECUTES
            and r.target_name in entry.programs
            and (r.detail.get("group") or None) == (group or None)
        ]
        root = Node(entry.name, "transaction", None, f.path, file_id=f.id)
        if depth > 0:
            root.children = walk.children(rows, 0)
    elif f.kind == "imsgen":  # an IMS system definition's transaction code
        rows = [
            r
            for r in graph.out(f.id)
            if r.source_kind == "ims_transaction"
            and r.source_name == entry.name
            and r.type == EXECUTES
            and r.target_name in entry.programs
        ]
        root = Node(entry.name, "transaction", None, f.path, file_id=f.id)
        if depth > 0:
            root.children = walk.children(rows, 0)
    else:
        root = walk.file_node(f.id, None, 0)
    return CallTree(entry, root)
