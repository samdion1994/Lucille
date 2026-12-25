"""
JCL job, step, and dataset extraction for :class:`~.codebase.CodebaseGraph`.

Reads JCL decks strictly through :mod:`lucille.cobol.jcl` (the COBOL package's
own JCL adapter) and produces deterministic :class:`JobNode`, :class:`StepNode`,
:class:`DatasetNode`, and :class:`JclEdge` records:

- ``executes`` -- ``step -> program`` (from ``EXEC PGM=`` and launcher steps
  such as ``IKJEFT01`` ``RUN PROGRAM(...)`` / ``DFSRRC00`` ``PARM=...`` via
  :meth:`~lucille.cobol.jcl.JobStep.effective_programs`).
- ``reads_dataset`` -- ``step -> dataset`` for DDs allocated ``DISP=SHR`` or
  ``DISP=OLD``.
- ``writes_dataset`` -- ``step -> dataset`` for DDs allocated ``DISP=NEW`` or
  ``DISP=MOD`` (including an omitted status, which defaults to ``NEW`` in z/OS).
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core.lines import split_source_lines
from lucille.core.source_io import read_source

from ..jcl import DDStatement, JclJob, JclParser, JobStep

__all__ = [
    "DEFAULT_JCL_EXTENSIONS",
    "JCL_EDGE_EXECUTES",
    "JCL_EDGE_READS_DATASET",
    "JCL_EDGE_WRITES_DATASET",
    "DatasetNode",
    "JclEdge",
    "JclGraphData",
    "JobNode",
    "StepNode",
    "collect_jcl_graph",
    "discover_jcl_files",
]

#: :attr:`JclEdge.kind` values.
JCL_EDGE_EXECUTES = "executes"
JCL_EDGE_READS_DATASET = "reads_dataset"
JCL_EDGE_WRITES_DATASET = "writes_dataset"

#: Suffixes matched when a directory is passed to :func:`collect_jcl_graph`.
DEFAULT_JCL_EXTENSIONS: tuple[str, ...] = (".jcl", ".job", ".jcljob", "")

_WRITE_STATUSES = frozenset({"NEW", "MOD"})
_READ_STATUSES = frozenset({"SHR", "OLD"})


@dataclass
class JobNode:
    """One JCL ``JOB`` in the codebase graph."""

    job_name: str
    path: str
    steps: list[str] = field(default_factory=list)
    line: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_name": self.job_name,
            "path": self.path,
            "steps": list(self.steps),
            "line": self.line,
        }

    def _sort_key(self) -> tuple[str, str, int]:
        return (self.job_name, self.path, self.line)


@dataclass
class StepNode:
    """One executable (or unexpanded procedure) JCL ``EXEC`` step."""

    step_id: str
    job_name: str
    step_name: str
    path: str
    program: str | None = None
    programs: list[str] = field(default_factory=list)
    procedure: str | None = None
    line: int = 0

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "step_id": self.step_id,
            "job_name": self.job_name,
            "step_name": self.step_name,
            "path": self.path,
            "program": self.program,
            "programs": list(self.programs),
            "line": self.line,
        }
        if self.procedure is not None:
            out["procedure"] = self.procedure
        return out

    def _sort_key(self) -> tuple[str, str, int]:
        return (self.step_id, self.path, self.line)


@dataclass
class DatasetNode:
    """One z/OS dataset referenced by at least one JCL step DD."""

    name: str
    is_temporary: bool = False
    readers: list[str] = field(default_factory=list)
    writers: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "is_temporary": self.is_temporary,
            "readers": list(self.readers),
            "writers": list(self.writers),
        }

    def _sort_key(self) -> tuple[str, bool]:
        return (self.name, self.is_temporary)


@dataclass(frozen=True)
class JclEdge:
    """A directed edge originating from a JCL step.

    * ``executes``: ``source`` is ``step_id``, ``target`` is ``program_id``.
    * ``reads_dataset`` / ``writes_dataset``: ``source`` is ``step_id``,
      ``target`` is the dataset name.
    """

    source: str
    target: str
    kind: str
    ddname: str | None = None
    disposition: str | None = None
    launcher: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "source": self.source,
            "target": self.target,
            "kind": self.kind,
        }
        if self.ddname is not None:
            out["ddname"] = self.ddname
        if self.disposition is not None:
            out["disposition"] = self.disposition
        if self.launcher is not None:
            out["launcher"] = self.launcher
        return out

    def _sort_key(self) -> tuple[str, str, str, str, str, str]:
        return (
            self.kind,
            self.source,
            self.target,
            self.ddname or "",
            self.disposition or "",
            self.launcher or "",
        )


@dataclass
class JclGraphData:
    """Aggregated JCL graph nodes, edges, and diagnostics."""

    jobs: list[JobNode] = field(default_factory=list)
    steps: list[StepNode] = field(default_factory=list)
    datasets: list[DatasetNode] = field(default_factory=list)
    edges: list[JclEdge] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)


def _classify_disposition(disposition: str | None) -> tuple[str, bool]:
    """Return ``(edge_kind, recognized)`` from a raw JCL ``DISP=`` string.

    ``NEW`` and ``MOD`` (and omitted status) map to ``writes_dataset``;
    ``SHR`` and ``OLD`` map to ``reads_dataset``.
    """
    if not disposition or not disposition.strip():
        return JCL_EDGE_WRITES_DATASET, True
    tokens = [
        token.strip().upper() for token in disposition.strip().strip("()").split(",")
    ]
    status = tokens[0] if tokens and tokens[0] else "NEW"
    if status in _WRITE_STATUSES:
        return JCL_EDGE_WRITES_DATASET, True
    if status in _READ_STATUSES:
        return JCL_EDGE_READS_DATASET, True
    return JCL_EDGE_READS_DATASET, False


def _looks_like_jcl_file(path: Path) -> bool:
    """True when an extensionless file begins with a JCL ``//`` card."""
    try:
        with path.open("rb") as fh:
            head = fh.read(4096)
    except OSError:
        return False
    if not head or b"\x00" in head:
        return False
    text = head.decode("utf-8", errors="replace")
    for raw_line in split_source_lines(text):
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith("/*"):
            continue
        return raw_line.startswith("//")
    return False


def discover_jcl_files(
    paths: Iterable[str | os.PathLike[str]],
    *,
    extensions: tuple[str, ...] = DEFAULT_JCL_EXTENSIONS,
) -> list[str]:
    """Expand files and directories into a sorted, deduplicated JCL file list."""
    wanted = {ext.lower() for ext in extensions}
    raw_files: list[str] = []
    for entry in paths:
        text = str(entry)
        if os.path.isdir(text):
            for dirpath, dirnames, filenames in os.walk(text):
                dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
                for name in sorted(filenames):
                    if name.startswith("."):
                        continue
                    suffix = Path(name).suffix.lower()
                    if suffix not in wanted:
                        continue
                    candidate = Path(dirpath) / name
                    if suffix == "" and not _looks_like_jcl_file(candidate):
                        continue
                    raw_files.append(str(candidate))
        else:
            raw_files.append(str(Path(text)))

    seen: set[str] = set()
    unique: list[str] = []
    for path in sorted(raw_files):
        key = os.path.abspath(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def _has_expanded_children(step: JobStep, job_steps: Sequence[JobStep]) -> bool:
    """True when a procedure-invocation step was expanded into child steps."""
    if step.program is not None or not step.procedure:
        return False
    prefix = f"{step.name.upper()}." if step.name else ""
    proc_upper = step.procedure.upper()
    for candidate in job_steps:
        if candidate is step:
            continue
        if prefix and candidate.name.upper().startswith(prefix):
            return True
        if (
            not prefix
            and candidate.program is not None
            and (candidate.procedure or "").upper() == proc_upper
        ):
            return True
    return False


def _collect_step_dds(
    step_id: str,
    step: JobStep,
    path: str,
    edges: list[JclEdge],
    readers: dict[str, set[str]],
    writers: dict[str, set[str]],
    unresolved: list[str],
) -> None:
    for top in step.dd_statements:
        for dd in top.flatten():
            _collect_one_dd(step_id, dd, path, edges, readers, writers, unresolved)


def _collect_one_dd(
    step_id: str,
    dd: DDStatement,
    path: str,
    edges: list[JclEdge],
    readers: dict[str, set[str]],
    writers: dict[str, set[str]],
    unresolved: list[str],
) -> None:
    if dd.is_dummy or dd.dataset is None:
        return
    dataset = dd.dataset.strip().upper()
    if not dataset or dataset.startswith("*."):
        return
    kind, recognized = _classify_disposition(dd.disposition)
    if not recognized:
        unresolved.append(
            f"{path}: {step_id} DD {dd.name}: unrecognized DISP={dd.disposition!r}; "
            "treated as reads_dataset"
        )
    if kind == JCL_EDGE_WRITES_DATASET:
        writers.setdefault(dataset, set()).add(step_id)
    else:
        readers.setdefault(dataset, set()).add(step_id)
    edges.append(
        JclEdge(
            source=step_id,
            target=dataset,
            kind=kind,
            ddname=dd.name.upper() if dd.name else None,
            disposition=dd.disposition,
        )
    )


def _collect_job(
    job: JclJob,
    path: str,
    jobs: list[JobNode],
    steps: list[StepNode],
    edges: list[JclEdge],
    readers: dict[str, set[str]],
    writers: dict[str, set[str]],
    unresolved: list[str],
) -> None:
    job_name = (job.name or Path(path).stem or "UNNAMED_JOB").upper()
    step_ids: list[str] = []
    unnamed_counter = 0

    for step in job.steps:
        if _has_expanded_children(step, job.steps):
            continue
        if step.name:
            step_name = step.name.upper()
        else:
            unnamed_counter += 1
            step_name = f"STEP_{unnamed_counter}"
        step_id = f"{job_name}.{step_name}"
        step_ids.append(step_id)

        raw_program = step.program.upper() if step.program else None
        effective = sorted({p.upper() for p in step.effective_programs() if p})
        steps.append(
            StepNode(
                step_id=step_id,
                job_name=job_name,
                step_name=step_name,
                path=path,
                program=raw_program,
                programs=effective,
                procedure=step.procedure.upper() if step.procedure else None,
                line=step.line,
            )
        )
        for prog in effective:
            launcher = raw_program if raw_program and raw_program != prog else None
            edges.append(
                JclEdge(
                    source=step_id,
                    target=prog,
                    kind=JCL_EDGE_EXECUTES,
                    launcher=launcher,
                )
            )
        _collect_step_dds(step_id, step, path, edges, readers, writers, unresolved)

    jobs.append(JobNode(job_name=job_name, path=path, steps=step_ids, line=job.line))


def _parse_jcl_file(
    parser: JclParser,
    path: str,
    jobs: list[JobNode],
    steps: list[StepNode],
    edges: list[JclEdge],
    readers: dict[str, set[str]],
    writers: dict[str, set[str]],
    unresolved: list[str],
    errors: list[dict[str, Any]],
) -> None:
    if not os.path.exists(path):
        errors.append({"path": path, "error": "no such file or directory"})
        unresolved.append(
            f"{path}: no such file or directory; its JCL jobs are not in the graph"
        )
        return
    try:
        text = read_source(path)
    except (OSError, ValueError) as exc:
        errors.append({"path": path, "error": str(exc)})
        unresolved.append(f"{path}: could not be read as JCL ({exc})")
        return

    result = parser.parse(text, filename=path)
    for err in result.errors:
        errors.append(
            {
                "path": path,
                "error": f"line {err.get('line', 0)}: {err.get('message', '')}",
            }
        )
    for note in result.unresolved:
        unresolved.append(f"{path}: {note}")
    for job in result.jobs:
        _collect_job(job, path, jobs, steps, edges, readers, writers, unresolved)


def collect_jcl_graph(
    jcl_paths: Iterable[str | os.PathLike[str]],
    *,
    proc_paths: Sequence[str | os.PathLike[str]] = (),
) -> JclGraphData:
    """Parse *jcl_paths* (files or directories) into JCL graph nodes and edges."""
    files = discover_jcl_files(jcl_paths)
    parser = JclParser(list(proc_paths))

    jobs: list[JobNode] = []
    steps: list[StepNode] = []
    edges: list[JclEdge] = []
    readers: dict[str, set[str]] = {}
    writers: dict[str, set[str]] = {}
    unresolved: list[str] = []
    errors: list[dict[str, Any]] = []

    for path in files:
        _parse_jcl_file(
            parser, path, jobs, steps, edges, readers, writers, unresolved, errors
        )

    dataset_names = sorted(set(readers) | set(writers))
    datasets = [
        DatasetNode(
            name=name,
            is_temporary=name.startswith("&&"),
            readers=sorted(readers.get(name, ())),
            writers=sorted(writers.get(name, ())),
        )
        for name in dataset_names
    ]

    return JclGraphData(
        jobs=sorted(jobs, key=JobNode._sort_key),
        steps=sorted(steps, key=StepNode._sort_key),
        datasets=sorted(datasets, key=DatasetNode._sort_key),
        edges=sorted(set(edges), key=JclEdge._sort_key),
        unresolved=sorted(set(unresolved)),
        errors=sorted(errors, key=lambda e: (str(e["path"]), str(e["error"]))),
    )
