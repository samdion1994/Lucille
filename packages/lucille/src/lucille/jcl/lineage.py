"""
Cross-job dataset lineage for a set of jobs (a JCL library, a directory).

:func:`load_job_stream` parses every JCL file in a directory, exploding PROC
calls where it can; :func:`build_lineage` then records which job writes and
which job reads each permanent dataset, and from that derives job-to-job
dependencies (a job that reads a dataset another job writes runs after it),
a run order, and the jobs a dependency cycle keeps out of that order.

Datasets are matched by name (:func:`dataset_key`).  A relative GDG
generation is its base (``G.H(+1)`` written by one job is ``G.H(0)`` read by
the next, and both are ``G.H``).  A PDS member keeps its member name: a write
of ``P.L(M1)`` feeds the reads of ``P.L(M1)`` and the whole-library reads of
``P.L`` (a STEPLIB, a BIND of the library), but not a read of ``P.L(M2)``;
a write of the bare ``P.L`` feeds every read of the library or of one of its
members.  A job that writes members of a library and also reads the whole
library (a compile job's PRECOMP writes ``DBRMLIB(PROG)``, its BIND reads
``DBRMLIB``) is taken to read its own members there, so compile jobs that
share a load library or DBRMLIB do not depend on one another (issue #145).  The name as coded is kept on each
:class:`DatasetUse`.

A DD's role comes from its ``DISP`` status: ``NEW`` / ``MOD`` write the
dataset, ``SHR`` / ``OLD`` read it (``OLD`` may also update it in place, which
DISP alone can't tell).  A normal disposition of ``DELETE`` makes any status
but ``NEW`` a read (a delete runs after the dataset's producer and after
every other job that reads or writes it), and a scratch dataset -- one
z/OS deletes before another job can read it -- neither: ``(NEW,DELETE)``,
``DISP=NEW`` and ``(NEW,,DELETE)`` (an omitted normal disposition of a
``NEW`` dataset is ``DELETE``), and ``(NEW,PASS)`` unless a later DD of the
same job keeps or catalogs the dataset (#442).  Temporary datasets
(``&&TEMP``), ``NULLFILE``, ``SYSOUT`` and DDs without a ``DISP`` are left
out; a ``DSN=*.STEP.DD`` backward reference counts as the dataset it points
at.

An IDCAMS step's commands count too: ``DEFINE CLUSTER`` / ``GDG`` / ``AIX`` /
``NONVSAM`` writes the dataset it names, and ``REPRO`` writes its
``OUTFILE`` / ``OUTDATASET`` (a ``DISP=SHR`` DD it loads is a write, not a
read) and reads its ``INFILE`` / ``INDATASET``; ``DELETE`` deletes the
datasets it names, as a ``DISP=(...,DELETE)`` DD does.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any

from .control_members import (
    ControlMemberIndex,
    attach_control_members,
    control_roots,
)
from .dataset_lifecycle import (
    _UNNAMED_STEP,
    DatasetEvent,
    _on_one_path,
    _Path,
    analyze_dataset_lifecycle,
    step_paths,
)
from .deck import is_multiple_jobs_error
from .disposition import disposition_role as _role
from .errors import JCLParseError
from .explosion import _job_proc_loader
from .gdg import gdg_reference
from .include_loader import JCLLIBMemberLoader
from .model import (
    DDStatement,
    Job,
    Procedure,
    Step,
    _dataset_dds,
    iter_execution_steps,
)
from .parser import parse_jcl
from .proc_loader import (
    ChainedProcLoader,
    InlineProcedureLoader,
    ProcedureLoader,
)
from .program_profiles.command_uses import command_label, excluded_by
from .program_profiles.idcams import ON_FAILURE as IDCAMS_ON_FAILURE
from .system_symbols import KeepSymbolProvider
from .utils import ProcBasePath, glob_files, proc_base_paths

#: Normal dispositions that leave a dataset behind when the job ends.
_KEEPING_DISPOSITIONS = frozenset({"KEEP", "CATLG", "CATALOG"})


def dataset_key(dsn: str) -> str:
    """The name lineage matches *dsn* by: uppercased, a relative or absolute
    GDG generation dropped (``G.H(+1)`` and ``G.H.G0001V00`` are ``G.H``),
    a PDS member kept (``P.L(M)`` stays ``P.L(M)``; see :func:`library_of`)."""
    clean = dsn.strip().upper()
    ref = gdg_reference(clean)
    return ref.base if ref else clean


def _new_generation(dsn: str) -> bool:
    """True when *dsn* names a relative GDG generation above 0 (``G.H(+1)``).

    Relative generation numbers are fixed when the job starts, so ``(+1)``
    is a generation this job creates: a job reading it reads its own write,
    never another job's.
    """
    ref = gdg_reference(dsn)
    return ref is not None and ref.generation.startswith("+")


def _names_generation(dsn: str) -> bool:
    """True when *dsn* names one GDG generation (relative or absolute), not
    the whole GDG: deleting it deletes no other job's input."""
    return gdg_reference(dsn.strip().upper()) is not None


def library_of(key: str) -> str:
    """The library part of a :func:`dataset_key`: ``P.L(M)`` -> ``P.L``."""
    return key.split("(", 1)[0]


def _feeds(written: str, read: str) -> bool:
    """True if a write of key *written* feeds a read of key *read*.

    Same key; a member write feeds a whole-library read; a whole-library
    write feeds every read of the library or one of its members.
    """
    if written == read:
        return True
    library = library_of(written)
    if library != library_of(read):
        return False
    return library in (written, read)


@dataclass(frozen=True)
class DatasetUse:
    """One use of a dataset by one job: a DD, or an IDCAMS command.

    For an IDCAMS command (``command`` is set) that names a DD (``REPRO
    INFILE(dd)`` / ``OUTFILE(dd)``), ``dd`` is that DD and ``disp`` the
    status the DD codes.  One that names the dataset itself (``DEFINE ...
    NAME(X)``, ``DELETE X``, ``REPRO INDATASET(X)``) has no DD and no DISP:
    ``dd`` is ``"SYSIN"``, where the command is, and ``disp`` is ``""``.
    """

    job: str
    step: str
    dd: str
    dataset: str
    #: The DISP status the DD codes (``NEW`` when omitted); ``""`` for an
    #: IDCAMS command that names the dataset in SYSIN, which has none.
    disp: str
    line_number: int = 0
    #: The DD deletes the dataset (normal disposition ``DELETE``, any status
    #: but ``NEW``); it is a read that must also follow every other use.
    deletes: bool = False
    #: Position of the DD's step in the job's execution order. A PROC
    #: step's DD keeps the PROC's own line number, so ``line_number`` does
    #: not order a job's uses (#189).
    step_order: int = 0
    #: Position of an IDCAMS command in its step (1 for the first), 0 for a
    #: DD: a step's DDs are allocated before its commands run, and its
    #: commands run in order (#210).
    command_order: int = 0
    #: The IDCAMS command that makes the use and the operand naming the
    #: dataset (``DEFINE CLUSTER``, ``DELETE``, ``REPRO OUTFILE``); ``""``
    #: for a DD, whose DISP alone says what the use is.
    command: str = ""
    #: The use deletes one GDG generation (``G(-2)``, ``G.G0001V00``), not
    #: the whole GDG: it follows the readers of that same generation only.
    deletes_generation: bool = False
    #: The ``IF``/``COND`` branch path of the DD's step (outermost first):
    #: a write on another branch, or on a branch the read is not inside, may
    #: not run before the read.
    path: tuple[tuple[int, bool], ...] = field(default=(), compare=False)
    #: The DD's step runs only when the job fails (``IF (S1.RC > 4) THEN``,
    #: ``COND=ONLY``): a delete there is failure cleanup, so the job does
    #: not delete the dataset on its normal run.
    failure_only: bool = field(default=False, compare=False)
    #: The step runs only after an abend (``COND=ONLY``, ``IF ABEND``): a
    #: recovery step, no producer or consumer of the normal run.
    abend_only: bool = field(default=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job": self.job,
            "step": self.step,
            "dd": self.dd,
            "dataset": self.dataset,
            "disp": self.disp,
            "command": command_label(self.command) if self.command else "",
            "line_number": self.line_number,
            "deletes": self.deletes,
        }


@dataclass
class DatasetLineage:
    """Every use of one dataset (see :func:`dataset_key`) across the jobs."""

    dataset: str
    writers: list[DatasetUse] = field(default_factory=list)
    readers: list[DatasetUse] = field(default_factory=list)

    @property
    def writer_jobs(self) -> list[str]:
        return _unique(u.job for u in self.writers)

    @property
    def reader_jobs(self) -> list[str]:
        return _unique(u.job for u in self.readers)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset": self.dataset,
            "writers": [u.to_dict() for u in self.writers],
            "readers": [u.to_dict() for u in self.readers],
        }


@dataclass(frozen=True)
class JobDependency:
    """*consumer* reads datasets that *producer* writes, or deletes datasets
    that *producer* also reads or writes (it must run after that job)."""

    producer: str
    consumer: str
    datasets: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "producer": self.producer,
            "consumer": self.consumer,
            "datasets": list(self.datasets),
        }


#: The commands that remove a dataset and read nothing of it (IDCAMS and
#: TSO ``DELETE``, IEHPROGM ``SCRATCH`` / ``UNCATLG``), by any word of the
#: command: ``EXPORT`` (deleting the cluster it copies) and ``REPRO INFILE``
#: (a DD coded ``(MOD,DELETE)``) read it first.
_PURE_DELETES = frozenset({"DELETE", "DEL", "SCRATCH", "UNCATLG"})


def _only_deletes(use: DatasetUse) -> bool:
    """*use* deletes the dataset and reads nothing of it: an IDCAMS or TSO
    ``DELETE``, or the IEFBR14 ``(MOD,DELETE)`` idiom (a DD no command
    reads)."""
    if not use.deletes:
        return False
    if use.command:
        words = use.command.replace(IDCAMS_ON_FAILURE, "").upper().split()
        return bool(_PURE_DELETES & set(words[:2]))
    return use.disp.upper().startswith("MOD")


@dataclass
class LineageReport:
    """What :func:`build_lineage` found.

    Attributes:
        jobs: The job ids analysed, in the order given.
        datasets: Lineage per dataset key, sorted by key.
        dependencies: Producer -> consumer edges, sorted.
        run_order: The jobs in an order that runs every producer before its
            consumers (ties broken by the input order); jobs in a cycle are
            left out and listed in :attr:`cycles`.
        cycles: Jobs no order can satisfy: those in a dependency cycle.
        blocked: Jobs that depend, directly or not, on a job in a cycle:
            ordered as if the cycle's jobs had run, and listed here.
    """

    jobs: list[str]
    datasets: dict[str, DatasetLineage]
    dependencies: list[JobDependency]
    run_order: list[str]
    cycles: list[str]
    blocked: list[str] = field(default_factory=list)

    @property
    def external_inputs(self) -> list[str]:
        """Datasets read but written by none of the jobs (one only deleted,
        ``(MOD,DELETE)`` or IDCAMS ``DELETE``, is no input)."""
        written = [k for k, v in self.datasets.items() if v.writers]
        return [
            k
            for k, v in self.datasets.items()
            if any(not _only_deletes(u) for u in v.readers)
            and not any(_feeds(w, k) for w in written)
        ]

    @property
    def final_outputs(self) -> list[str]:
        """Datasets written but read by no other job: a job's own read-back
        of what it wrote, or its IEFBR14 pre-delete before making it again,
        leaves the dataset a final output."""
        out = []
        for key, lineage in self.datasets.items():
            if not lineage.writers:
                continue
            if not any(
                not _reads_own_write(u, lineage)
                for other, fed in self.datasets.items()
                if _feeds(key, other)
                for u in fed.readers
            ):
                out.append(key)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "jobs": list(self.jobs),
            "run_order": list(self.run_order),
            "cycles": list(self.cycles),
            "blocked": list(self.blocked),
            "dependencies": [d.to_dict() for d in self.dependencies],
            "external_inputs": self.external_inputs,
            "final_outputs": self.final_outputs,
            "datasets": [v.to_dict() for v in self.datasets.values()],
        }

    def to_dot(self) -> str:
        """Graphviz DOT: one node per job, one edge per dependency, labelled
        with the datasets that create it."""
        lines = ["digraph lineage {", "  rankdir=LR;", "  node [shape=box];"]
        lines += [f"  {_dot_quote(job)};" for job in self.jobs]
        for dep in self.dependencies:
            label = '"' + "\\n".join(_dot_escape(d) for d in dep.datasets) + '"'
            lines.append(
                f"  {_dot_quote(dep.producer)} -> {_dot_quote(dep.consumer)}"
                f" [label={label}];"
            )
        lines.append("}")
        return "\n".join(lines) + "\n"

    def to_mermaid(self) -> str:
        """Mermaid ``flowchart`` of the same graph as :meth:`to_dot`."""
        ids = {job: f"j{i}" for i, job in enumerate(self.jobs)}
        lines = ["flowchart LR"]
        lines += [f'  {ids[job]}["{_mermaid_text(job)}"]' for job in self.jobs]
        for dep in self.dependencies:
            label = _mermaid_text("<br>".join(dep.datasets))
            lines.append(f'  {ids[dep.producer]} -->|"{label}"| {ids[dep.consumer]}')
        return "\n".join(lines) + "\n"


def _unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _dot_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _dot_quote(text: str) -> str:
    return f'"{_dot_escape(text)}"'


def _mermaid_text(text: str) -> str:
    return text.replace('"', "#quot;")


# ---------------------------------------------------------------------------
# Lineage
# ---------------------------------------------------------------------------


@dataclass
class _StepOrders:
    """Each execution step's position in the job (#189).

    A lifecycle event names its step as :data:`_UNNAMED_STEP` when the EXEC
    has no name, which several steps may share, so an event is found by its
    step name and DD line first and by its step name alone after (#218).
    """

    by_name: dict[str, int] = field(default_factory=dict)
    by_dd: dict[tuple[str, int], int] = field(default_factory=dict)

    @classmethod
    def of_job(cls, job: Job) -> _StepOrders:
        orders = cls()
        for index, step in enumerate(iter_execution_steps(job.steps)):
            name = step.name or _UNNAMED_STEP
            orders.by_name.setdefault(name, index)
            for dd in _dataset_dds(step):
                orders.by_dd.setdefault((name, dd.line_number), index)
        return orders

    def get(self, step_name: str, line_number: int) -> int:
        index = self.by_dd.get((step_name, line_number))
        return self.by_name.get(step_name, 0) if index is None else index


def _failure_only_positions(job: Job) -> set[int]:
    """Positions (in execution order) of the steps that run only when the
    job fails (:func:`~lucille.jcl.rc_analysis.failure_only_steps`)."""
    from .rc_analysis import failure_only_steps

    failing = {id(step) for step in failure_only_steps(job)}
    return {
        i
        for i, step in enumerate(iter_execution_steps(job.steps))
        if id(step) in failing
    }


def _mark_abend_only(
    job_id: str, job: Job, datasets: dict[str, DatasetLineage]
) -> None:
    """Mark *job*'s uses in steps that run only after an abend."""
    from .rc_analysis import abend_only_steps

    abended = {id(step) for step in abend_only_steps(job)}
    if not abended:
        return
    positions = {
        i
        for i, step in enumerate(iter_execution_steps(job.steps))
        if id(step) in abended
    }
    for lineage in datasets.values():
        for uses in (lineage.readers, lineage.writers):
            for i, use in enumerate(uses):
                if use.job == job_id and use.step_order in positions:
                    uses[i] = replace(use, abend_only=True)


def _record_uses(job_id: str, job: Job, datasets: dict[str, DatasetLineage]) -> None:
    orders = _StepOrders.of_job(job)
    outputs = _utility_outputs(job)
    failing = _failure_only_positions(job)
    # each step's IF / COND branch path, for its IDCAMS command and PATH
    # uses: known also for a step with no dataset DD (only SYSIN and SYSPRINT)
    paths = step_paths(job)
    #: dataset name, generation kept -> the steps inside one of its
    #: job-internal lifetimes (``PROD.HIST(+1)`` is not ``PROD.HIST(0)``)
    internal: dict[str, set[int]] = {}
    for dsn, events in analyze_dataset_lifecycle(job).items():
        if dsn.startswith("&&"):
            continue
        key = dataset_key(dsn)
        scratch_indices = _scratch_event_indices(events)
        steps = _internal_steps(events, scratch_indices, paths)
        name = dsn.strip().upper()
        internal[name] = internal[name] & steps if name in internal else steps
        for index, evt in enumerate(events):
            if index in scratch_indices:
                continue
            role = _role(
                evt.disp_status, evt.disp_normal, kept=_kept_later(events, index)
            )
            if role not in ("write", "read"):
                continue
            step_order = (
                evt.step_index
                if evt.step_index >= 0
                else orders.get(evt.step_name, evt.line_number)
            )
            # ``DISP=(OLD,UNCATLG)``: a catalog lookup fails afterwards,
            # so for every later job the dataset is gone, as if deleted.
            clears = (
                evt.disp_normal in ("DELETE", "UNCATLG") and evt.disp_status != "NEW"
            )
            # deleting one generation (G(-2), G.G0001V00) leaves the GDG
            deletes = clears and not _names_generation(dsn)
            if clears:
                # `(MOD,UNCATLG)` clears the dataset as DELETE does: a
                # reader that must run after its writers, never a writer
                role = "read"
            if role == "read" and not clears:
                # A sort's SORTOUT, IEBGENER's SYSUT2 coded SHR / OLD load
                # an existing dataset: a write, whatever DISP says (one it
                # then deletes stays a delete, of the dataset or generation).
                if (step_order, (evt.dd_name or "").upper()) in outputs:
                    role = "write"
            lineage = datasets.setdefault(key, DatasetLineage(key))
            use = DatasetUse(
                job=job_id,
                step=evt.step_name,
                dd=evt.dd_name,
                dataset=dsn,
                disp=evt.disp_status,
                line_number=evt.line_number,
                deletes=deletes,
                step_order=step_order,
                deletes_generation=clears and not deletes,
                path=evt.path,
                failure_only=step_order in failing,
            )
            if role == "write":
                lineage.writers.append(use)
            else:
                lineage.readers.append(use)
    _record_model_uses(job_id, job, datasets, failing, paths)
    _record_path_uses(job_id, job, datasets, failing, paths)
    _record_idcams_uses(job_id, job, datasets, paths, failing, internal)


def _steps_that_may_run(job: Job) -> list[tuple[int, Step]]:
    """``(position, step)`` of each step in execution order, leaving out the
    steps no return code can run (``always_bypassed_steps``)."""
    from .rc_analysis import always_bypassed_steps

    never = {id(step) for step in always_bypassed_steps(job)}
    return [
        (index, step)
        for index, step in enumerate(iter_execution_steps(job.steps))
        if id(step) not in never
    ]


#: A dataset name a ``LIKE=`` or ``DCB=`` names as its model (not a
#: backward reference, not DCB subparameters).
_MODEL_DSN = re.compile(r"^[A-Z@#$][A-Z0-9@#$-]{0,7}(?:\.[A-Z@#$][A-Z0-9@#$-]{0,7})*$")


def _model_names(dd: DDStatement) -> list[str]:
    """The datasets *dd* copies its attributes from: ``LIKE=dsn``, and
    ``DCB=dsn`` (or ``DCB=(dsn,...)``'s first positional): the model is
    read from the catalog when the DD is allocated."""
    found: list[str] = []
    for key in ("LIKE", "DCB"):
        value = dd.parameters.get(key)
        first = value[0] if isinstance(value, list) and value else value
        text = str(first or "").strip().upper()
        if text and "=" not in text and _MODEL_DSN.match(text):
            found.append(text)
    return found


def _record_model_uses(
    job_id: str,
    job: Job,
    datasets: dict[str, DatasetLineage],
    failing: set[int],
    paths: dict[int, tuple[tuple[int, bool], ...]],
) -> None:
    """A DD coded ``LIKE=X.MODEL`` (or ``DCB=X.MODEL``) reads X.MODEL's
    attributes: a read of the model, so the job that makes it runs first."""
    for index, step in _steps_that_may_run(job):
        for dd in step.dd_statements:
            for name in _model_names(dd):
                key = dataset_key(name)
                datasets.setdefault(key, DatasetLineage(key)).readers.append(
                    DatasetUse(
                        job=job_id,
                        step=step.name or _UNNAMED_STEP,
                        dd=dd.name or "",
                        dataset=name,
                        disp="SHR",
                        line_number=dd.line_number,
                        step_order=index,
                        command="",
                        path=paths.get(index, ()),
                        failure_only=index in failing,
                    )
                )


#: ``PATHOPTS`` flags that open a z/OS UNIX file for output.
_PATH_WRITE_OPTIONS = frozenset({"OWRONLY", "ORDWR", "OCREAT", "OAPPEND", "OTRUNC"})


def _record_path_uses(
    job_id: str,
    job: Job,
    datasets: dict[str, DatasetLineage],
    failing: set[int],
    paths: dict[int, tuple[tuple[int, bool], ...]],
) -> None:
    """A z/OS UNIX file DD (``PATH='/u/x'``) is a use of that file, keyed by
    its path: a write when its ``PATHOPTS`` opens it for output
    (``OWRONLY``, ``ORDWR``, ``OCREAT``, ``OAPPEND``, ``OTRUNC``), else a
    read (with no ``PATHOPTS`` the file must exist). Another job's write of
    the same path feeds the read. An ``OAPPEND`` write without ``OTRUNC``
    keeps what was there, like ``DISP=MOD``, and is recorded as ``MOD`` so
    a later read still needs the job that made the file."""
    for index, step in _steps_that_may_run(job):
        for dd in step.dd_statements:
            raw = dd.parameters.get("PATH")
            path = str(raw or "").strip().strip("'")
            if not path.startswith("/") or "&" in path:
                continue
            opts = dd.parameters.get("PATHOPTS")
            flags = {
                str(o).strip().upper()
                for o in (opts if isinstance(opts, list) else [opts])
                if o is not None
            }
            lineage = datasets.setdefault(path, DatasetLineage(path))
            use = DatasetUse(
                job=job_id,
                step=step.name or _UNNAMED_STEP,
                dd=dd.name or "",
                dataset=path,
                disp="MOD" if "OAPPEND" in flags and "OTRUNC" not in flags else "PATH",
                line_number=dd.line_number,
                step_order=index,
                path=paths.get(index, ()),
                failure_only=index in failing,
            )
            pathdisp = dd.parameters.get("PATHDISP")
            normal = (
                pathdisp[0] if isinstance(pathdisp, list) and pathdisp else pathdisp
            )
            if str(normal or "").strip().upper() == "DELETE":
                # ``PATHDISP=(DELETE,...)``: the file is gone after the step
                use = replace(use, deletes=True)
            if flags & _PATH_WRITE_OPTIONS and not use.deletes:
                lineage.writers.append(use)
            else:
                lineage.readers.append(use)


def _utility_outputs(job: Job) -> set[tuple[int, str]]:
    """``(step position, DD name)`` of each DD a sort or copy utility writes
    whatever its DISP (IDCAMS ``REPRO OUTFILE`` is read from its commands
    by :func:`_record_idcams_uses`)."""
    from .program_profiles.command_uses import command_dataset_uses
    from .utility_outputs import utility_output_dds

    found: set[tuple[int, str]] = set()
    for index, step in enumerate(iter_execution_steps(job.steps)):
        if (step.program or "").upper() == "IDCAMS":
            continue
        # a DD a TSO OCOPY or an FTP GET writes is recorded with its command
        by_command = {dd.upper() for _, _, dd, _ in command_dataset_uses(step)}
        found.update(
            (index, name) for name in utility_output_dds(step) if name not in by_command
        )
    return found


def _note_dd_datasets(step: Step, step_name: str, seen: dict[str, str]) -> None:
    """Note the dataset each named DD of *step* names, for a later
    ``DSN=*.STEP.DD`` (``seen``: ``STEP.DD`` -> dataset)."""
    from .backward_refs import counted_dataset_name

    for dd in step.dd_statements:
        dsn = dd.dataset_name
        if dd.name and isinstance(dsn, str) and dsn:
            found = counted_dataset_name(dsn, step_name, seen)
            if found is not None:
                seen[f"{step_name}.{dd.name.upper()}"] = found


def _command_dataset(raw: str, step_name: str, seen: dict[str, str]) -> str | None:
    """The dataset a command use names: a DD coded ``DSN=*.STEP.DD`` names
    the dataset of the DD it points at; a temporary or symbolic name none."""
    from .backward_refs import counted_dataset_name

    dsn = (
        counted_dataset_name(raw, step_name, seen) or "" if raw.startswith("*") else raw
    )
    if not dsn or dsn.startswith("&&") or "&" in dsn:
        return None
    return dsn


def _record_idcams_uses(
    job_id: str,
    job: Job,
    datasets: dict[str, DatasetLineage],
    paths: dict[int, tuple[tuple[int, bool], ...]] | None = None,
    failing: set[int] | None = None,
    internal: Mapping[str, set[int]] | None = None,
) -> None:
    """Record the datasets IDCAMS commands write and read (issue: CardDemo).
    A command in a step where the dataset is the job's own work dataset
    (*internal*: dataset -> step positions) is left out with its DDs.

    ``DEFINE CLUSTER NAME(X)`` writes X; ``REPRO ... OUTFILE(DD)`` writes
    the DD's dataset even though the DD is ``DISP=SHR`` (its DISP use is
    taken back as a read); ``REPRO INFILE(DD)`` / ``INDATASET(X)`` read;
    ``DELETE X`` is a deleting read of X (#210).  Each use carries its
    command's position (``command_order``), so ``DELETE X`` then ``DEFINE
    ... NAME(X)`` in one step ends with the write (#183).
    """
    from .rc_analysis import always_bypassed_steps

    seen: dict[str, str] = {}
    never = {id(step) for step in always_bypassed_steps(job)}
    for index, step in enumerate(iter_execution_steps(job.steps)):
        if id(step) in never:
            continue
        step_name = (step.name or _UNNAMED_STEP).upper()
        _note_dd_datasets(step, step_name, seen)
        uses = _sysin_command_uses(step)
        if not uses:
            continue
        for position, (role, raw, dd_name, command) in enumerate(uses, start=1):
            dsn = _command_dataset(raw, step_name, seen)
            if dsn is None:
                continue
            key = dataset_key(dsn)
            if index in (internal or {}).get(dsn.strip().upper(), ()):
                continue  # created and deleted inside this job
            lineage = datasets.setdefault(key, DatasetLineage(key))
            use = DatasetUse(
                job=job_id,
                step=step.name or _UNNAMED_STEP,
                dd=dd_name,
                dataset=dsn,
                disp=_coded_status(step.get_dd(dd_name), dd_name),
                line_number=step.line_number,
                deletes=role in _REMOVES and not _names_generation(dsn),
                deletes_generation=role in _REMOVES and _names_generation(dsn),
                step_order=index,
                command_order=position,
                command=command,
                path=(paths or {}).get(index, ()),
                failure_only=index in (failing or set())
                or command.endswith(IDCAMS_ON_FAILURE),
            )
            # The step's own DISP use of the DD, found by position: several
            # unnamed steps share one name (#218).
            # A command naming the dataset in SYSIN has no DD of its own:
            # it must not take back the step's earlier commands.
            same_dd = [
                u
                for u in lineage.readers
                if (u.job, u.step_order, u.dd) == (job_id, index, dd_name)
                and dd_name != "SYSIN"
                and u.command_order == 0
            ]
            if role == "write":
                for reader in same_dd:
                    lineage.readers.remove(reader)
                lineage.writers.append(use)
            elif role in _REMOVES or not same_dd:
                lineage.readers.append(use)


#: The command roles that take a dataset away from the jobs after it: a
#: delete, or IEHPROGM UNCATLG (the catalog no longer finds it).
_REMOVES = frozenset({"delete", "uncatalog"})


def _sysin_command_uses(step: Step) -> list[tuple[str, str, str, str]]:
    """``(role, dataset, dd, command)`` of the dataset commands a step's
    control statements run: IDCAMS, TSO batch (DELETE, ALLOC NEW, RENAME,
    REPRO, OCOPY), ADRDSSU (DUMP DELETE, RESTORE, COPY), IEHPROGM
    (SCRATCH, RENAME, UNCATLG), FTP (GET, PUT) and BPXBATCH ``cp``."""
    from .program_profiles.command_uses import command_dataset_uses

    return command_dataset_uses(step)


def _coded_status(dd: DDStatement | None, dd_name: str) -> str:
    """The DISP status of the *dd* an IDCAMS command names (``NEW`` when the
    DD codes none); ``""`` for a dataset the command names in SYSIN."""
    if dd is None or dd_name == "SYSIN":
        return ""
    return dd._disp_status() or "NEW"


def _kept_later(events: Sequence[DatasetEvent], index: int) -> bool:
    """True when a DD after *index* on a compatible path keeps or catalogs the dataset."""
    origin = events[index].path
    return any(
        evt.disp_normal in _KEEPING_DISPOSITIONS and _on_one_path(origin, evt.path)
        for evt in events[index + 1 :]
    )


def scratch_dds(job: Job) -> list[DDStatement]:
    """The DDs of *job* that use a dataset only while the job runs, so no
    other job reads what they write, in source order.

    These are the DD that creates a scratch dataset (a ``NEW`` DD that
    :func:`build_lineage` counts as no lasting use, #442, and a DD that names
    a dataset with no ``DISP``, which z/OS takes as ``(NEW,DELETE)``) and
    the DDs after it in the job that use the dataset before it is deleted:
    ``(NEW,PASS)`` handed to the next step and read there. A dataset that a
    later DD of the job keeps or catalogs is a lasting write, so none of
    its DDs are here. Temporary datasets (``&&TEMP``) are left out; their
    name already says they belong to the job. So are ``DUMMY`` DDs and
    ``DSN=NULLFILE``, which allocate no dataset.

    On a job that is not exploded, a DD coded on the EXEC of a PROC
    (``//S1.O DD DSN=X``) without ``DISP`` keeps the DISP of the PROC's DD it
    overrides, which the job does not show, so it is never counted as a
    DD with no ``DISP``; explode the job to judge it.
    """
    keys = _scratch_event_keys(job)
    found: list[DDStatement] = []
    for step in iter_execution_steps(job.steps):
        step_name = step.name or _UNNAMED_STEP
        owner = ""
        for dd in _dataset_dds(step):
            owner = dd.name or owner
            if dd.is_dummy:
                continue
            if (step_name, owner, dd.line_number) in keys or (
                not step.is_procedure and _new_without_disp(dd)
            ):
                found.append(dd)
    return found


def _dominates(prefix: _Path, path: _Path) -> bool:
    """True when every execution reaching *path* also passed through *prefix*."""
    return len(prefix) <= len(path) and path[: len(prefix)] == prefix


def _closes_scratch(evt: DatasetEvent) -> bool:
    """True when *evt* deletes the dataset by the end of its step."""
    return evt.disp_normal == "DELETE" or (
        evt.disp_status == "NEW" and not evt.disp_normal
    )


def _is_covered_by_scratch(open_paths: set[_Path], path: _Path) -> bool:
    """True when every execution reaching *path* has an open scratch allocation."""
    return any(_dominates(existing, path) for existing in open_paths)


def _open_scratch_path(open_paths: set[_Path], path: _Path) -> None:
    """Record *path* as having an open scratch allocation, collapsing complete
    ``IF``/``ELSE`` sibling pairs into their enclosing path."""
    if _is_covered_by_scratch(open_paths, path):
        return
    open_paths.difference_update(
        {existing for existing in open_paths if _dominates(path, existing)}
    )
    current = path
    while current:
        prefix = current[:-1]
        if_id, is_then = current[-1]
        sibling = (*prefix, (if_id, not is_then))
        if sibling not in open_paths:
            break
        open_paths.remove(sibling)
        open_paths.difference_update(
            {existing for existing in open_paths if _dominates(prefix, existing)}
        )
        current = prefix
    open_paths.add(current)


def _close_scratch_path(open_paths: set[_Path], path: _Path) -> None:
    """Remove *path* from *open_paths*, splitting any dominating open path so
    untouched sibling branches remain open."""
    for existing in list(open_paths):
        if _dominates(path, existing):
            open_paths.remove(existing)
        elif _dominates(existing, path):
            open_paths.remove(existing)
            for idx, (if_id, is_then) in enumerate(path[len(existing) :]):
                open_paths.add((*path[: len(existing) + idx], (if_id, not is_then)))


def _internal_steps(
    events: Sequence[DatasetEvent],
    scratch: set[int],
    paths: Mapping[int, _Path] | None = None,
) -> set[int]:
    """The step positions inside one of the dataset's job-internal
    (*scratch*) lifetimes with no DD use of it outside them: from the step
    that creates it to the step that deletes it, a step between them with
    no DD of the dataset (a command-only ``REPRO INDATASET``) included
    when it runs on the creating step's branch path (*paths*: step
    position -> path)."""
    inside = {events[i].step_index for i in scratch if events[i].step_index >= 0}
    outside = {evt.step_index for i, evt in enumerate(events) if i not in scratch}
    for first, last in _lifetimes(events, sorted(scratch)):
        start, end = events[first].step_index, events[last].step_index
        if start < 0 or end <= start:
            continue
        origin = events[first].path
        inside.update(
            step
            for step in range(start + 1, end)
            if paths is not None and _dominates(origin, paths.get(step, ()))
        )
    return inside - outside


def _lifetimes(
    events: Sequence[DatasetEvent], indices: list[int]
) -> list[tuple[int, int]]:
    """``(first, last)`` of each run of consecutive scratch *indices*
    (sorted) that is one lifetime: a run ends after a delete that runs
    whenever its first event does (on that event's branch path or before
    it), so two lifetimes side by side are not one, while a delete, or a
    NEW, in one IF branch leaves the other branch's lifetime open."""
    runs: list[tuple[int, int]] = []
    closed = False
    for index in indices:
        if runs and runs[-1][1] == index - 1 and not closed:
            runs[-1] = (runs[-1][0], index)
        else:
            runs.append((index, index))
        evt = events[index]
        closed = _closes_scratch(evt) and _dominates(evt.path, events[runs[-1][0]].path)
    return runs


def _job_local_span(events: Sequence[DatasetEvent], index: int) -> range | None:
    """Indices from the ``NEW`` at *index* to the DD that deletes the dataset
    later in the same job on the same branch path (every run that creates
    it deletes it, and every run that deletes it created it), when no DD
    between them creates it
    again: a work dataset cataloged and deleted inside one job (a
    ``(NEW,CATLG,DELETE)`` then ``(OLD,DELETE)``), no lasting write."""
    origin = events[index].path
    for later in range(index + 1, len(events)):
        evt = events[later]
        if evt.disp_status == "NEW":
            return None
        if evt.disp_normal == "DELETE" and evt.path == origin:
            return range(index, later + 1)
    return None


def _scratch_event_indices(events: Sequence[DatasetEvent]) -> set[int]:
    """Indices in *events* that belong to a job-internal scratch lifecycle:
    from a scratch ``NEW`` on, until a ``DELETE`` (or the end of the creating
    step, when z/OS deletes the dataset there), respecting ``IF`` branches."""
    indices: set[int] = set()
    open_paths: set[_Path] = set()
    for index, evt in enumerate(events):
        if evt.disp_status == "NEW":
            kept = _kept_later(events, index)
            span = _job_local_span(events, index) if evt.disp_normal else None
            if span and _role("NEW", evt.disp_normal, kept=kept) == "write":
                # cataloged here, deleted later in the job on every path
                # that created it: nothing outlives the job (#1212-1)
                indices.update(span)
                _close_scratch_path(open_paths, evt.path)
            elif _role("NEW", evt.disp_normal, kept=kept) is None:
                indices.add(index)
                if _closes_scratch(evt):
                    _close_scratch_path(open_paths, evt.path)
                else:
                    _open_scratch_path(open_paths, evt.path)
            else:
                _close_scratch_path(open_paths, evt.path)
        else:
            if _is_covered_by_scratch(open_paths, evt.path):
                indices.add(index)
            if evt.disp_normal == "DELETE":
                _close_scratch_path(open_paths, evt.path)
    return indices


def _scratch_event_keys(job: Job) -> set[tuple[str, str, int]]:
    """``(step, dd, line)`` of the lifecycle events :func:`scratch_dds`
    returns: from a scratch ``NEW`` on, until a ``DELETE`` (or the end of
    the creating step, when z/OS deletes the dataset there)."""
    keys: set[tuple[str, str, int]] = set()
    for dsn, events in analyze_dataset_lifecycle(job).items():
        if dsn.startswith("&&"):
            continue
        for index in _scratch_event_indices(events):
            evt = events[index]
            keys.add((evt.step_name, evt.dd_name, evt.line_number))
    return keys


def _new_without_disp(dd: DDStatement) -> bool:
    """A DD that names a dataset (not ``&&TEMP``) with no ``DISP``."""
    return not dd.disposition and dd.is_output() and not dd.is_temporary()


def _member_writers(datasets: Mapping[str, DatasetLineage]) -> dict[str, set[str]]:
    """Library -> the jobs that write one of its members."""
    writers: dict[str, set[str]] = {}
    for key, lineage in datasets.items():
        if key != library_of(key):
            writers.setdefault(library_of(key), set()).update(lineage.writer_jobs)
    return writers


def _dependencies(datasets: Mapping[str, DatasetLineage]) -> list[JobDependency]:
    by_library: dict[str, list[str]] = {}
    for key in datasets:
        by_library.setdefault(library_of(key), []).append(key)
    member_writers = _member_writers(datasets)
    edges: dict[tuple[str, str], list[str]] = {}
    for library, keys in by_library.items():
        for written, read in ((w, r) for w in keys for r in keys if _feeds(w, r)):
            # Label the edge with the more specific name (the member).
            label = read if written == library else written
            # A read of a new generation (``G(+1)``) is the job's own
            # write read back, not a read of what another job made.
            # A step that runs only after an abend (``COND=ONLY``, ``IF
            # ABEND``: a restore from backup) is not part of the normal run
            # that the run order is about, as producer or as consumer.
            consumers = _unique(
                u.job
                for u in datasets[read].readers
                if not _new_generation(u.dataset)
                and not u.abend_only
                and not _reads_own_write(u, datasets[written])
            )
            if read == library != written:
                # A job that writes members of the library and reads the
                # whole of it (a compile job's BIND of its DBRMLIB) is taken
                # to read its own members, not the ones other jobs write.
                consumers = [c for c in consumers if c not in member_writers[library]]
            producers = _unique(
                u.job for u in datasets[written].writers if not u.abend_only
            )
            for producer in producers:
                for consumer in consumers:
                    if producer != consumer:
                        labels = edges.setdefault((producer, consumer), [])
                        if label not in labels:
                            labels.append(label)
    _add_delete_edges(datasets, edges)
    _add_generation_delete_edges(datasets, edges)
    _add_create_edges(datasets, edges)
    return [
        JobDependency(producer, consumer, tuple(sorted(keys)))
        for (producer, consumer), keys in sorted(edges.items())
    ]


def _reads_own_write(use: DatasetUse, written: DatasetLineage) -> bool:
    """True when *use* reads back what its own job wrote earlier, or
    deletes what its own job then makes again (a work file deleted, made
    again and read in later steps): that use needs no other job's write.

    A read back counts only when the earlier write replaces the dataset
    (not ``MOD``, which keeps what another job made) and runs on every path
    to the read (not in another, or a narrower, ``IF`` branch). A GDG
    generation is never matched to another: ``G(0)`` after ``G(+1)`` is the
    previous generation, made by whoever made it."""
    if _names_generation(use.dataset):
        return False
    position = _use_position(use)
    for w in written.writers:
        if w.job != use.job:
            continue
        if (
            _use_position(w) < position
            and w.disp != "MOD"
            and use.path[: len(w.path)] == w.path
        ):
            return True
        if use.deletes and _use_position(w) > position:
            # clearing its own previous copy before making it again (#183)
            return True
    return False


def _add_delete_edges(
    datasets: Mapping[str, DatasetLineage], edges: dict[tuple[str, str], list[str]]
) -> None:
    """A job that deletes a dataset runs after every other job that uses it.

    The producer edge is already there (a delete is a read); this adds one
    from each other reader of the dataset -- or of its library or a member
    of it -- so the deleter cannot be ordered before a job that still needs
    the dataset (#179). Two jobs that each delete a dataset the other reads
    depend on each other, a cycle. A job that writes the dataset again after
    deleting it is its producer, not a deleter (#183).
    """
    for deleted, lineage in datasets.items():
        deleters = [
            job
            for job in _unique(u.job for u in lineage.readers if u.deletes)
            if _last_use_deletes(lineage, job)
        ]
        if not deleters:
            continue
        for used, other in datasets.items():
            if used != deleted and not _feeds(used, deleted):
                continue
            # Label the edge with the more specific name (the member).
            label = deleted if deleted != library_of(deleted) else used
            for user in _unique([*other.reader_jobs, *other.writer_jobs]):
                for deleter in deleters:
                    if user != deleter:
                        labels = edges.setdefault((user, deleter), [])
                        if label not in labels:
                            labels.append(label)


def _creates(use: DatasetUse) -> bool:
    """True when *use* makes the dataset: an IDCAMS ``DEFINE`` (a cluster, a
    GDG base) or a ``DISP=NEW`` DD of a dataset that is not a generation."""
    if use.command:
        return use.command.startswith("DEFINE")
    return use.disp == "NEW" and not _names_generation(use.dataset)


def _needs_existing(use: DatasetUse, creator: DatasetUse) -> bool:
    """True when write *use* needs the dataset *creator* makes to exist: it
    loads it (``OLD`` / ``SHR`` / ``MOD``, IDCAMS ``REPRO OUTFILE``), or it
    makes a new generation of the GDG base *creator* defines."""
    if use.command.startswith(("DEFINE", "ALTER")):
        return False
    if use.disp in ("OLD", "SHR", "MOD") or use.command:
        return True
    return _new_generation(use.dataset) and creator.command == "DEFINE GDG"


def _add_create_edges(
    datasets: Mapping[str, DatasetLineage], edges: dict[tuple[str, str], list[str]]
) -> None:
    """A job that writes into a dataset another job makes runs after it.

    Lineage links a writer to its readers; a write that needs the dataset
    to exist (``REPRO`` into a cluster another job DEFINEs, a ``(+1)`` of a
    GDG base another job defines, a ``MOD`` append to a dataset another job
    creates) is linked to the job that makes it. A job that makes the
    dataset itself is not ordered after another maker.
    """
    for key, lineage in datasets.items():
        creators = [u for u in lineage.writers if _creates(u)]
        makers = {u.job for u in creators}
        for creator in creators:
            for use in lineage.writers:
                if use.job in makers or not _needs_existing(use, creator):
                    continue
                labels = edges.setdefault((creator.job, use.job), [])
                if key not in labels:
                    labels.append(key)


def _add_generation_delete_edges(
    datasets: Mapping[str, DatasetLineage], edges: dict[tuple[str, str], list[str]]
) -> None:
    """A job that deletes one absolute GDG generation (``G.G0001V00``) runs
    after every other job that reads that same generation; readers of
    other generations are not ordered against it."""
    for lineage in datasets.values():
        for use in lineage.readers:
            if not use.deletes_generation or use.failure_only:
                continue  # failure cleanup: not part of the normal run
            name = use.dataset.strip().upper()
            ref = gdg_reference(name)
            if ref is None or ref.generation[:1] in "+-0":
                continue  # a relative generation names another one per run
            if _recreated_after(lineage, use, name):
                continue  # the job makes this generation again after deleting it
            for other in (*lineage.readers, *lineage.writers):
                if other.job != use.job and other.dataset.strip().upper() == name:
                    labels = edges.setdefault((other.job, use.job), [])
                    if lineage.dataset not in labels:
                        labels.append(lineage.dataset)


def _recreated_after(lineage: DatasetLineage, delete: DatasetUse, name: str) -> bool:
    """True when *delete*'s job writes the absolute generation *name* again
    after deleting it, on every path that runs the delete: a later
    ``NEW,CATLG`` in the same branch or outside it, or one in each branch of
    an IF below it. A later read, or a write in one branch only, does not
    make the generation again."""
    after = _use_position(delete)
    paths = [
        w.path
        for w in lineage.writers
        if w.job == delete.job
        and w.dataset.strip().upper() == name
        and not w.deletes_generation
        and _use_position(w) > after
    ]
    return _covers(delete.path, paths)


def _covers(path: _Path, writes: list[_Path]) -> bool:
    """Whether every run through *path* passes one of *writes*: one sits on
    *path* or above it, or below it an IF has both its branches covered (a
    ``COND`` step, a THEN with no ELSE, covers nothing alone)."""
    if any(path[: len(w)] == w for w in writes):
        return True
    depth = len(path)
    below = {w[depth][0] for w in writes if len(w) > depth and w[:depth] == path}
    return any(
        _covers((*path, (branch, True)), writes)
        and _covers((*path, (branch, False)), writes)
        for branch in below
    )


def _last_use_deletes(lineage: DatasetLineage, job: str) -> bool:
    """True when *job*'s last DD on the dataset deletes it.

    A job that deletes a dataset and then creates it again in a later step
    (IEFBR14 ``MOD,DELETE`` then ``NEW,CATLG``) only clears its own previous
    copy: the other jobs read its new one and run after it, not before (#183).

    A delete in a step that runs only when the job fails (cleanup under
    ``IF (S1.RC > 4)`` or ``COND=ONLY``) is not counted: on its normal run
    the job leaves the dataset for the jobs that read it.
    """
    uses = [
        u
        for u in (*lineage.readers, *lineage.writers)
        if u.job == job and not (u.failure_only and u.deletes)
    ]
    if not uses:
        return False
    # Execution order first: a PROC step's DD carries the PROC's line
    # number, which may sit above the steps that run before it (#189).
    last = max(_use_position(u) for u in uses)
    return any(u.deletes for u in uses if _use_position(u) == last)


def _use_position(use: DatasetUse) -> tuple[int, int, int]:
    """Where *use* falls in its job's execution: step, then the step's DDs
    before its IDCAMS commands (in command order), then line."""
    return (use.step_order, use.command_order, use.line_number)


#: The label of a SUBMIT -> CHILD edge (no dataset joins them).
SUBMITTED = "(submitted through INTRDR)"


def _with_submissions(
    dependencies: list[JobDependency],
    submitted_by: Mapping[str, str],
    jobs: Mapping[str, Job],
    more_submitters: Mapping[str, Sequence[str]] | None = None,
) -> list[JobDependency]:
    """*dependencies* plus a submitting job -> submitted job edge each
    (*more_submitters*: the other jobs that submit one child too)."""
    pairs = [(child, parent) for child, parent in submitted_by.items()]
    pairs += [
        (child, parent)
        for child, parents in (more_submitters or {}).items()
        for parent in parents
    ]
    if not pairs:
        return dependencies
    edges = {(d.producer, d.consumer): d for d in dependencies}
    for child, parent in pairs:
        if child in jobs and parent in jobs:
            known = edges.get((parent, child))
            datasets = (*known.datasets, SUBMITTED) if known else (SUBMITTED,)
            edges[(parent, child)] = JobDependency(parent, child, datasets)
    return [edges[key] for key in sorted(edges)]


_INTRDR = re.compile(r"\bINTRDR\b", re.IGNORECASE)
_INSTREAM_JOB = re.compile(r"^//[A-Z@#$][A-Z0-9@#$]{0,7}\s+JOB\b", re.I | re.M)


def submitted_jobs(job: Job) -> list[tuple[int, str]]:
    """The in-stream jobs *job* writes to the internal reader, as
    ``(line of the DD statement, text)``: each in-stream DD holding a JOB
    card in a step with a ``SYSOUT=(c,INTRDR)`` DD (IEBGENER's SYSUT1 to
    SYSUT2, most often). A step no return code lets run (``COND=(0,LE)``
    after a step) submits nothing. Pass the exploded job to see a
    submission made inside a PROC."""
    from .rc_analysis import always_bypassed_steps

    never = {id(step) for step in always_bypassed_steps(job)}
    found: list[tuple[int, str]] = []
    for step in iter_execution_steps(job.steps):
        if id(step) in never or not any(
            _INTRDR.search(str(dd.parameters.get("SYSOUT") or ""))
            for dd in step.dd_statements
        ):
            continue
        for dd in step.dd_statements:
            data = dd.inline_data
            if data and _INSTREAM_JOB.search(data):
                found.append((dd.line_number, data))
    return found


def submitted_members(job: Job) -> list[str]:
    """The library members *job* copies to the internal reader
    (``SYSUT1 DD DSN=PROD.JCL(CHILD)`` beside ``SYSUT2 DD
    SYSOUT=(A,INTRDR)``): the member names, upper case, in order."""
    from .control_members import member_of
    from .rc_analysis import always_bypassed_steps

    never = {id(step) for step in always_bypassed_steps(job)}
    found: list[str] = []
    for step in iter_execution_steps(job.steps):
        if id(step) in never or not any(
            _INTRDR.search(str(dd.parameters.get("SYSOUT") or ""))
            for dd in step.dd_statements
        ):
            continue
        for dd in _submitted_input(step):
            if dd.inline_data is not None or (dd.name or "").upper() in _NOT_JOBS:
                continue
            member = member_of(dd.dataset_name)
            if member and member not in found:
                found.append(member)
    return found


#: The DDs a copy program reads its input from.
_INPUT_DDS = ("SYSUT1", "SORTIN")


def _submitted_input(step: Step) -> list[Any]:
    """The DDs whose records a step copies to the internal reader: its
    ``SYSUT1`` (or ``SORTIN``) and the unnamed DDs concatenated to it;
    every DD where it has neither (a program whose input is unknown)."""
    dds = list(step.dd_statements)
    for wanted in _INPUT_DDS:
        for start, dd in enumerate(dds):
            if (dd.name or "").upper() != wanted:
                continue
            end = start + 1
            while end < len(dds) and not dds[end].name:
                end += 1
            return dds[start:end]
    return dds


#: The DDs of a copy step that hold no job to submit.
_NOT_JOBS = frozenset({"SYSIN", "SYSPRINT", "SYSUDUMP", "SYSABEND", "STEPLIB"})


def _link_member_submissions(stream: JobStream) -> None:
    """Record in :attr:`JobStream.submitted_by` each job of the stream that
    another copies to the internal reader from a library member, found by
    the member name (its file's stem, else its JOB name)."""
    by_name: dict[str, str] = {}
    for job_id in stream.jobs:
        if ">" in job_id or "#" in job_id:
            continue
        by_name.setdefault(PurePosixPath(job_id).stem.upper(), job_id)
    for job_id, job in stream.jobs.items():
        if ">" in job_id or "#" in job_id:
            continue
        by_name.setdefault((job.name or "").upper(), job_id)
    for job_id, job in list(stream.jobs.items()):
        for member in submitted_members(job):
            child = by_name.get(member)
            if not child or child == job_id:
                continue
            first = stream.submitted_by.setdefault(child, job_id)
            if first != job_id:  # a second job submits it too
                stream.more_submitters.setdefault(child, []).append(job_id)


def submitted_job_texts(job: Job) -> list[str]:
    """The text of each job :func:`submitted_jobs` finds."""
    return [text for _line, text in submitted_jobs(job)]


def _submitted_children(
    stream: JobStream,
    job_id: str,
    job: Job,
    proc_base_path: ProcBasePath,
    includes: JCLLIBMemberLoader,
) -> list[tuple[str, Job]]:
    """The jobs *job* submits through INTRDR, keyed ``FILE>JOB`` (a DD
    holding several jobs is read as a deck), each remembered in
    :attr:`JobStream.submitted_by`."""
    from .deck import parse_deck

    children: list[tuple[str, Job]] = []
    for _line, text in submitted_jobs(job):
        try:
            entries = parse_deck(
                text,
                proc_base_path=proc_base_path,
                enable_external_procs=proc_base_path is not None,
                include_loader=includes,
            )
        except (JCLParseError, UnicodeError, ValueError) as exc:
            stream.warnings[job_id] = (
                f"submitted job not parsed: {_first_line(str(exc))}"
            )
            continue
        for entry in entries:
            if entry.job is None:
                message = entry.errors[0].message if entry.errors else "does not parse"
                stream.warnings[job_id] = (
                    f"submitted job not parsed: {_first_line(message)}"
                )
                continue
            name = (entry.job.name or "JOB").upper()
            if job_id.count(">") >= _SUBMIT_DEPTH:
                # a PROC that submits a job calling the same PROC again
                stream.warnings[job_id] = (
                    f"submitted job {name} not followed: jobs submit jobs "
                    f"{_SUBMIT_DEPTH} deep (a job that submits itself again?)"
                )
                continue
            key = _free_key(f"{job_id}>{name}", stream)
            stream.submitted_by[key] = job_id
            children.append((key, entry.job))
    return children


#: The deepest chain of jobs submitting jobs that is followed.
_SUBMIT_DEPTH = 16


def _free_key(key: str, stream: JobStream) -> str:
    """*key*, or ``KEY#2``, ``KEY#3``... for a second job of the same name
    in one submission (the first keeps the plain key)."""

    def taken(name: str) -> bool:
        return name in stream.submitted_by or name in stream.jobs

    if not taken(key):
        return key
    count = 2
    while taken(f"{key}#{count}"):
        count += 1
    return f"{key}#{count}"


def _cyclic_jobs(jobs: list[str], producers: dict[str, set[str]]) -> set[str]:
    """The jobs in a dependency cycle: strongly connected components of two
    or more jobs, or a job feeding itself (Tarjan's algorithm, iterative)."""
    consumers: dict[str, list[str]] = {job: [] for job in jobs}
    for job, feeding in producers.items():
        for producer in feeding:
            consumers[producer].append(job)
    walk = _Tarjan(consumers)
    for root in jobs:
        if root not in walk.index:
            walk.run(root)
    return {
        job
        for component in walk.components
        for job in component
        if len(component) > 1 or component[0] in producers[component[0]]
    }


class _Tarjan:
    """Tarjan's strongly connected components over *consumers*, iterative."""

    def __init__(self, consumers: dict[str, list[str]]) -> None:
        self.consumers = consumers
        self.index: dict[str, int] = {}
        self.low: dict[str, int] = {}
        self.stack: list[str] = []
        self.on_stack: set[str] = set()
        self.components: list[list[str]] = []

    def _enter(self, job: str) -> tuple[str, Iterator[str]]:
        self.index[job] = self.low[job] = len(self.index)
        self.stack.append(job)
        self.on_stack.add(job)
        return job, iter(self.consumers[job])

    def run(self, root: str) -> None:
        work = [self._enter(root)]
        while work:
            job, children = work[-1]
            child = next(children, None)
            if child is not None:
                if child not in self.index:
                    work.append(self._enter(child))
                elif child in self.on_stack:
                    self.low[job] = min(self.low[job], self.index[child])
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                self.low[parent] = min(self.low[parent], self.low[job])
            if self.low[job] == self.index[job]:
                self._pop(job)

    def _pop(self, job: str) -> None:
        component = []
        while True:
            member = self.stack.pop()
            self.on_stack.discard(member)
            component.append(member)
            if member == job:
                break
        # the job that closed the component first: a single job's own loop
        component.reverse()
        self.components.append(component)


def _run_order(
    jobs: list[str], dependencies: list[JobDependency]
) -> tuple[list[str], list[str]]:
    """Kahn's algorithm, taking ready jobs in input order. Only the jobs of a
    real cycle are left out (and returned second); a job waiting behind one
    is ordered after the jobs it needs that are not in it."""
    producers: dict[str, set[str]] = {job: set() for job in jobs}
    for dep in dependencies:
        producers[dep.consumer].add(dep.producer)
    cyclic = _cyclic_jobs(jobs, producers)
    order: list[str] = []
    done: set[str] = set(cyclic)
    progress = True
    while progress:
        progress = False
        for job in jobs:
            if job not in done and producers[job] <= done:
                order.append(job)
                done.add(job)
                progress = True
    return order, [job for job in jobs if job in cyclic]


def _blocked(
    jobs: list[str], dependencies: list[JobDependency], cycles: list[str]
) -> list[str]:
    """The jobs outside a cycle that depend, directly or not, on one in it."""
    consumers: dict[str, set[str]] = {job: set() for job in jobs}
    for dep in dependencies:
        consumers[dep.producer].add(dep.consumer)
    found: set[str] = set()
    frontier = list(cycles)
    while frontier:
        job = frontier.pop()
        for consumer in consumers.get(job, ()):
            if consumer not in found and consumer not in cycles:
                found.add(consumer)
                frontier.append(consumer)
    return [job for job in jobs if job in found]


def generic_name_pattern(name: str) -> re.Pattern[str] | None:
    """The names an IDCAMS generic name (``PROD.WORK.*``) stands for, or
    None for a plain name: ``*`` is any one qualifier (or the rest of one),
    ``**`` any number of qualifiers, ``%`` one character."""
    if "*" not in name and "%" not in name:
        return None
    if len(name) > _DSN_MAX:
        return None  # no dataset name is longer: nothing to match, no cost
    parts = []
    for token in re.split(r"(\*\*|\*|%)", name.upper()):
        if token == "**":
            parts.append(r".*")
        elif token == "*":
            parts.append(r"[^.]*")
        elif token == "%":
            parts.append(r"[^.]")
        else:
            parts.append(re.escape(token))
    return re.compile("".join(parts) + r"\Z")


#: The longest dataset name z/OS allows.
_DSN_MAX = 44


def _generic_match(
    pattern: re.Pattern[str], other: DatasetLineage
) -> tuple[str, ...] | None:
    """How *pattern* matches *other*: ``()`` by its lineage name; the
    generation names a use codes that it matches (``G000%V00`` matches
    ``PROD.HIST.G0001V00``, kept as ``PROD.HIST``); else None."""
    if len(other.dataset) <= _DSN_MAX and pattern.match(other.dataset):
        return ()
    names = {u.dataset.strip().upper() for u in (*other.writers, *other.readers)}
    matched = sorted(n for n in names if len(n) <= _DSN_MAX and pattern.match(n))
    return tuple(matched) if matched else None


def _generation_uses(uses: list[DatasetUse], name: str) -> list[DatasetUse]:
    """*uses* of a generic name, as uses of the one generation *name* it
    matched: a delete deletes that generation (ordered after its readers),
    never the whole GDG."""
    return [
        replace(u, dataset=name, deletes=False, deletes_generation=u.deletes)
        for u in uses
    ]


def _expand_generic_deletes(datasets: dict[str, DatasetLineage]) -> None:
    """A generic ``DELETE PROD.WORK.*`` deletes each dataset the other jobs
    name that matches it: its uses move onto those datasets (the generic
    name stays only when it matches none), less a dataset the use's
    ``EXCLUDE`` leaves out. Matched only through one of a
    GDG's generations, the uses delete that generation, not the GDG, as a
    named generation's delete does."""
    for key in [k for k in datasets if generic_name_pattern(k) is not None]:
        pattern = generic_name_pattern(key)
        assert pattern is not None
        generic = datasets[key]
        matches = [
            (other, how)
            for other in datasets.values()
            if other is not generic and generic_name_pattern(other.dataset) is None
            for how in [_generic_match(pattern, other)]
            if how is not None
        ]
        if not matches:
            continue
        for other, generations in matches:
            if not generations:
                other.writers.extend(_kept(generic.writers, other.dataset))
                other.readers.extend(_kept(generic.readers, other.dataset))
            for name in generations:
                other.writers.extend(
                    _generation_uses(_kept(generic.writers, name), name)
                )
                other.readers.extend(
                    _generation_uses(_kept(generic.readers, name), name)
                )
        del datasets[key]


def _kept(uses: list[DatasetUse], name: str) -> list[DatasetUse]:
    """*uses* of a generic name that reach the dataset *name*: a RESTORE
    ``INCLUDE(PROD.**) EXCLUDE(PROD.KEEP)`` does not write PROD.KEEP."""
    return [u for u in uses if not excluded_by(u.command, name)]


def build_lineage(
    jobs: Mapping[str, Job],
    submitted_by: Mapping[str, str] | None = None,
    more_submitters: Mapping[str, Sequence[str]] | None = None,
) -> LineageReport:
    """Cross-job dataset lineage of *jobs*, keyed by a job id of your choice
    (a file name, a job name).

    Pass exploded jobs (:meth:`Job.explode`) to see the datasets of PROC
    steps; on an unexploded job only the PROC call's ``//PROCSTEP.DD``
    overrides are seen.
    """
    datasets: dict[str, DatasetLineage] = {}
    for job_id, job in jobs.items():
        _record_uses(job_id, job, datasets)
        _mark_abend_only(job_id, job, datasets)
    _expand_generic_deletes(datasets)
    datasets = dict(sorted(datasets.items()))
    dependencies = _dependencies(datasets)
    dependencies = _with_submissions(
        dependencies, submitted_by or {}, jobs, more_submitters
    )
    job_ids = list(jobs)
    run_order, cycles = _run_order(job_ids, dependencies)
    blocked = _blocked(job_ids, dependencies, cycles)
    return LineageReport(job_ids, datasets, dependencies, run_order, cycles, blocked)


# ---------------------------------------------------------------------------
# Loading a directory
# ---------------------------------------------------------------------------


@dataclass
class JobStream:
    """The jobs :func:`load_job_stream` read from a directory.

    Attributes:
        root: The directory.
        jobs: Job id (path relative to *root*, ``/``-separated) -> job,
            exploded when that succeeded.
        procedures: Ids of the JOB-less PROC members found (not jobs).
            The jobs are exploded with them (see :func:`load_job_stream`).
        errors: Id -> message for each file that could not be parsed.
        warnings: Id -> message for each job that parsed but could not be
            exploded; it is kept unexploded.
    """

    root: Path
    jobs: dict[str, Job] = field(default_factory=dict)
    procedures: list[str] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    warnings: dict[str, str] = field(default_factory=dict)
    #: Ids of the INCLUDE members found (JOB-less files a job includes);
    #: last, so positional constructor calls keep their meaning.
    includes: list[str] = field(default_factory=list)
    #: Deck job key (``FILE#JOB``) -> the file it came from, for each job
    #: of a multi-job deck (a ``#`` in a file name alone marks none).
    deck_jobs: dict[str, str] = field(default_factory=dict)
    #: Deck job key -> the names (upper case) of the PROCs coded before the
    #: deck's first JOB card that the job was given: their lines are the
    #: deck's, and the first job lints them.
    deck_preambles: dict[str, list[str]] = field(default_factory=dict)
    #: Submitted job key (``FILE>JOB``) -> the job that submits it through
    #: the internal reader (an in-stream job copied to ``SYSOUT=(A,INTRDR)``).
    submitted_by: dict[str, str] = field(default_factory=dict)
    #: Submitted job -> the jobs past the first (:attr:`submitted_by`) that
    #: copy the same library member to the internal reader.
    more_submitters: dict[str, list[str]] = field(default_factory=dict)

    def lineage(self) -> LineageReport:
        """:func:`build_lineage` over :attr:`jobs`."""
        return build_lineage(self.jobs, self.submitted_by, self.more_submitters)

    def to_dict(self) -> dict[str, Any]:
        return {
            "root": str(self.root),
            "job_names": {k: job.name for k, job in self.jobs.items()},
            "submitted_by": dict(self.submitted_by),
            "procedures": list(self.procedures),
            "includes": list(self.includes),
            "errors": dict(self.errors),
            "warnings": dict(self.warnings),
            **(
                {
                    "more_submitters": {
                        k: list(v) for k, v in self.more_submitters.items()
                    }
                }
                if self.more_submitters
                else {}
            ),
        }


def _job_file(job_id: str) -> str:
    """The file a job id names (``FILE#JOB`` and ``FILE>JOB`` keys too)."""
    return re.split(r"[#>]", job_id, maxsplit=1)[0]


def _first_line(message: str, limit: int = 200) -> str:
    """A one-line, bounded error message (a binary file's text is noise)."""
    line = message.splitlines()[0] if message else ""
    return line if len(line) <= limit else line[: limit - 3] + "..."


def _explode(job: Job, job_id: str, stream: JobStream, members: ProcedureLoader) -> Job:
    # In-stream PROCs first, then the directory's PROC members, then the
    # usual chain (--proc-path libraries, built-in PROCs).
    loader = ChainedProcLoader(
        [
            ("instream", InlineProcedureLoader(job.procedures)),
            ("members", members),
            ("default", _job_proc_loader(job)),
        ]
    )
    try:
        # Undefined and system symbols stay as written (&SYSUID is no user,
        # an undefined &HLQ is not blank): see KeepSymbolProvider.
        exploded = job.explode(
            audit=False, loader=loader, system_provider=KeepSymbolProvider()
        )
    except JCLParseError as exc:
        _warn(stream, job_id, f"not exploded: {exc}")
        return job
    kept = sorted(
        {
            m.group(0).rstrip(".").upper()
            for step in iter_execution_steps(exploded.steps)
            for dd in step.dd_statements
            if isinstance(dd.dataset_name, str)
            for m in _KEPT_SYMBOL.finditer(dd.dataset_name)
        }
    )
    if kept:
        _warn(
            stream,
            job_id,
            f"dataset names keep the unresolved symbols {', '.join(kept)} "
            "(defined at run time or nowhere)",
        )
    return exploded


_KEPT_SYMBOL = re.compile(r"(?<!&)&[A-Z@#$][A-Z0-9@#$]{0,7}", re.IGNORECASE)


def _warn(stream: JobStream, job_id: str, note: str) -> None:
    earlier = stream.warnings.get(job_id)
    stream.warnings[job_id] = f"{earlier}; {note}" if earlier else note


class _MemberLoader(ProcedureLoader):
    """The PROC members of a directory, by member name."""

    def __init__(self, procedures: dict[str, Procedure]) -> None:
        self._procedures = procedures

    def load_procedure(
        self, name: str, libraries: Sequence[str] | None = None
    ) -> Procedure | None:
        return self._procedures.get(name.upper())


def _member_procedures(path: Path, member: Job) -> dict[str, Procedure]:
    """The procedures of PROC member *member* read from *path*, by name.

    A member is called by its member name -- the file name without its
    suffix (``.prc``, ``.proc``, ``.jcl`` or none) -- whatever its PROC
    statement's label says; each PROC in it is also known by that label.
    """
    procs: dict[str, Procedure] = {}
    for proc in member.procedures:
        if proc.name:
            procs.setdefault(proc.name.upper(), proc)
    if member.procedures:
        procs[path.stem.upper()] = member.procedures[0]
    return procs


def _bare_procedure_member(path: Path) -> Procedure | None:
    """*path* read as a cataloged PROC member with no ``PROC`` statement.

    On z/OS the PROC statement of a cataloged procedure is optional (it only
    gives symbolic parameters defaults), so a member may start at its first
    ``EXEC``.  :func:`parse_jcl` rejects such a JOB-less file ("EXEC
    statement before JOB statement"); the file-based PROC loader reads it as
    the body of a procedure named after the member, and so does this
    (issue #147).  None when *path* is not such a member.
    """
    from .jcl_file_type import FileType, detect_file_type_from_content
    from .proc_loader import _build_procedure_from_content
    from .utils import _read_file_with_fallback

    try:
        content = _read_file_with_fallback(path)
        if detect_file_type_from_content(content) != FileType.PROC:
            return None
        return _build_procedure_from_content(content, path.stem.upper())
    except (JCLParseError, OSError, UnicodeError, ValueError):
        return None


def _deck_jobs(
    path: Path,
    job_id: str,
    stream: JobStream,
    includes: JCLLIBMemberLoader,
    proc_base_path: ProcBasePath = None,
) -> dict[str, Job]:
    """Each job of the multi-job deck *path*, keyed ``FILE#JOBNAME`` (a
    second job of the same name gets ``#2``...); a job that does not parse
    is an error under its own key. Parsed as :func:`~lucille.jcl.deck.
    parse_deck` does: a PROC coded before the first JOB serves every job
    (a job's own PROC of that name wins)."""
    from .deck import JOB_CARD, parse_deck
    from .utils import _read_file_with_fallback

    found: dict[str, Job] = {}
    try:
        text = _read_file_with_fallback(path)
    except (OSError, UnicodeError, ValueError):
        return found
    entries = parse_deck(
        text,
        proc_base_path=proc_base_path,
        enable_external_procs=proc_base_path is not None,
        include_loader=includes,
    )
    if len(entries) <= 1:
        return found
    for entry in entries:
        match = JOB_CARD.search(entry.text)
        # upper case, as `deck.deck_parts` names the job (the job keeps
        # its name as coded, for validation to report)
        name = (match.group(1) or "").upper() if match else ""
        key = f"{job_id}#{name or entry.offset + 1}"
        if key in found or key in stream.errors:
            key = f"{key}@{entry.offset + 1}"
        stream.deck_jobs[key] = job_id
        if entry.preamble:
            stream.deck_preambles[key] = [p.name.upper() for p in entry.preamble]
        if entry.job is not None:
            found[key] = entry.job
        else:
            message = entry.errors[0].message if entry.errors else "does not parse"
            stream.errors[key] = _first_line(message)
    return found


def _move_included_members(stream: JobStream, loaded: set[Path]) -> None:
    """A file that fails to parse as a job because it is the INCLUDE member
    a job read (*loaded*: the resolved files the INCLUDE loader returned) is
    listed in :attr:`JobStream.includes`. Another file with the member's
    name that no INCLUDE read keeps its error."""
    for job_id in _included(stream, loaded, list(stream.errors)):
        del stream.errors[job_id]
        stream.includes.append(job_id)


def _included(stream: JobStream, loaded: set[Path], job_ids: list[str]) -> list[str]:
    """The files of *job_ids* that are an INCLUDE member a job read."""
    found: list[str] = []
    for job_id in job_ids:
        try:
            resolved = (stream.root / job_id).resolve()
        except OSError:
            continue
        if resolved in loaded:
            found.append(job_id)
    return found


def _unparsed(
    path: Path,
    job_id: str,
    exc: Exception,
    stream: JobStream,
    includes: JCLLIBMemberLoader,
    parsed: dict[str, Job],
    members: dict[str, Procedure],
    bare_members: dict[str, str],
    proc_base_path: ProcBasePath = None,
) -> None:
    """A member `parse_jcl` refused: a deck of several jobs (each kept,
    parsed with the same PROC search as a one-job file), a PROC member with
    no PROC statement, else an error of the stream."""
    deck = (
        _deck_jobs(path, job_id, stream, includes, proc_base_path)
        if is_multiple_jobs_error(exc)
        else None
    )
    if deck:
        parsed.update(deck)
        return
    bare = _bare_procedure_member(path)
    if bare is None:
        stream.errors[job_id] = _first_line(str(exc))
        return
    stream.procedures.append(job_id)
    if path.stem.upper() not in members:
        members[path.stem.upper()] = bare
        bare_members[job_id] = path.stem.upper()


def load_job_stream(
    directory: str | Path,
    pattern: str | Sequence[str] = "*",
    *,
    explode: bool = True,
    proc_base_path: ProcBasePath = None,
    exclude: Sequence[str] = (),
    extensions: Sequence[str] | None = None,
) -> JobStream:
    """Parse every file matching *pattern* under *directory*.

    *pattern* is a :meth:`pathlib.Path.glob` pattern (``"**/*.jcl"`` recurses)
    or several; *exclude* and *extensions* narrow them (see
    :func:`~lucille.jcl.utils.glob_files`). Hidden files are skipped.  A file that fails to parse is recorded in
    :attr:`JobStream.errors` rather than raised; a JOB-less PROC member is
    listed in :attr:`JobStream.procedures`, and so is a member with no
    ``PROC`` statement that starts at its first ``EXEC`` (issue #147).  With
    *explode* (the default) each job's PROC calls are expanded: a PROC is looked up in the job
    itself, then among the PROC members of the directory (by member name,
    see :func:`_member_procedures`; issue #144), then in *proc_base_path* as
    :func:`parse_jcl` does, then among the built-in PROCs.  A job whose
    explosion fails is kept as parsed, with a :attr:`JobStream.warnings`
    entry.
    """
    root = Path(directory)
    if not root.is_dir():
        raise NotADirectoryError(f"not a directory: {root}")
    stream = JobStream(root)
    parsed: dict[str, Job] = {}
    members: dict[str, Procedure] = {}
    bare_members: dict[str, str] = {}
    labels: dict[str, Procedure] = {}
    # INCLUDE members are found in the directory too, as PROC members are.
    # The checkout is searched only because it is analysed: a member found
    # through it must stay inside it (a library link there cannot leave it).
    includes = JCLLIBMemberLoader(
        base_path=[*proc_base_paths(proc_base_path), root], contained=[root]
    )
    for path in glob_files(root, pattern, exclude=exclude, extensions=extensions):
        job_id = path.relative_to(root).as_posix()
        try:
            job = parse_jcl(
                path,
                proc_base_path=proc_base_path,
                enable_external_procs=proc_base_path is not None,
                include_loader=includes,
            )
        # OSError too: one unreadable or vanished file is a per-file error,
        # not the end of the directory (#81).
        except (JCLParseError, UnicodeError, ValueError, OSError) as exc:
            _unparsed(
                path,
                job_id,
                exc,
                stream,
                includes,
                parsed,
                members,
                bare_members,
                proc_base_path,
            )
            continue
        if job.is_procedure_member:
            stream.procedures.append(job_id)
            for name, proc in _member_procedures(path, job).items():
                # A member name wins over another member's PROC label.
                if name == path.stem.upper():
                    members.setdefault(name, proc)
                else:
                    labels.setdefault(name, proc)
            continue
        parsed[job_id] = job
        missing = [w for w in job.warnings if "INCLUDE member" in w]
        if missing:
            stream.warnings[job_id] = "; ".join(_first_line(w) for w in missing)
    # A JOB-less member a job INCLUDEd is an INCLUDE member, even when it
    # opens with an EXEC (it then also reads as a PROC with no PROC
    # statement): it is no PROC member to call.
    for job_id in _included(stream, includes.loaded, list(bare_members)):
        stream.procedures.remove(job_id)
        stream.includes.append(job_id)
        members.pop(bare_members[job_id], None)
    member_loader = _MemberLoader({**labels, **members})
    controls = ControlMemberIndex(control_roots(root))
    pending = list(parsed.items())
    while pending:
        job_id, job = pending.pop(0)
        exploded = _explode(job, job_id, stream, member_loader) if explode else job
        # control cards kept in a library member (SYSIN DD DSN=CTL(SORTC))
        attach_control_members(exploded, controls.near(root / _job_file(job_id)))
        stream.jobs[job_id] = exploded
        # submissions are found after explosion: an IEBGENER to INTRDR may
        # sit in a PROC; a submitted job is exploded (and searched) in turn
        pending += _submitted_children(
            stream, job_id, exploded, proc_base_path, includes
        )
    # after explosion: a cataloged PROC's INCLUDE is read only then
    _move_included_members(stream, includes.loaded)
    _link_member_submissions(stream)
    return stream
