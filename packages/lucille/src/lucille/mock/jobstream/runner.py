"""`lu mock job`: run a whole JCL job end to end (integration tests level 3).

design/mock/2026-11-06-real-files-and-job-runs-design.md. The job's steps run in
order through one shared set of datasets:

* the JCL is read by lu jcl (through `lucille.cobol.api.parse_jcl`), PROCs expanded;
* a COBOL step runs its program as a one-case level-2 suite
  (`lu mock run`): each sequential file the step's DDs bind is a real
  file, staged from the job's datasets and saved back after the step;
  subprograms with source in `--src` run for real (USE REAL CALL); DB2,
  CICS, MQ, IMS and calls without source stay mocked with the generated
  placeholders. The step's RETURN-CODE is read from the case;
* IEFBR14, IEBGENER / ICEGENER and simple SORTs are emulated
  (`jobstream.utilities`); DUMMY, in-stream `DD *`, SYSOUT, `&&`
  temporaries, DISP=MOD and concatenations are handled;
* `COND=` and `IF` conditions are evaluated on the real return codes
  (`jobstream.conditions`).

A step that cannot be run exactly (another utility, a program with no
source, a condition it cannot read) stops the job and is reported as a gap.

At the end every dataset the job wrote (temporaries excluded, SYSOUT
included as `SYSOUT.<step>.<dd>`) is compared with the file of that name in
`--expected`; `--record` writes them there instead.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import re
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from lucille.cobol.api import (
    SOURCE_SUFFIXES,
    indicator_and_code_area,
    is_fixed_comment_line,
)
from lucille.core import atomic_write
from lucille.core.discovery import iter_sources
from lucille.core.paths import is_within_directory
from lucille.core.source_io import read_source
from lucille.jcl.api import IMS_LAUNCHERS, TSO_LAUNCHERS, effective_disposition
from lucille.mock.engine.generate_suite import GenerateSuiteRequest
from lucille.mock.engine.run_suite import RunSuiteRequest, RunSuiteResult
from lucille.mock.engine.suite_engine import SuiteEngine
from lucille.mock.jobstream.conditions import ConditionError, step_runs
from lucille.mock.jobstream.db_state import (
    CARRY_DB2_FILE,
    JobDbState,
    StepDbContext,
    ims_step_info,
    is_ims_mock_header,
    is_sql_mock_header,
)
from lucille.mock.jobstream.gdg import GdgGenerations, Generation, split_generation
from lucille.mock.jobstream.idcams import (
    IDCAMS_PROGRAMS,
    Idcams,
    VsamCluster,
)
from lucille.mock.jobstream.signs import MAINFRAME, to_mainframe
from lucille.mock.jobstream.sort_tasks import (
    generate_records,
    iebgener_plan,
    join_plan,
    join_records,
    main_task,
    outfil_names,
    outfil_plan,
    sort_outputs,
)
from lucille.mock.jobstream.utilities import (
    COPY_PROGRAMS,
    NOOP_PROGRAMS,
    SORT_PROGRAMS,
    SortTerminated,
    UtilityGap,
    apply_symnames,
    control_statements,
    line_framed,
    outrec_plan,
    outrec_width,
    refit_records,
    sort_data,
    split_records,
)

logger = logging.getLogger(__name__)

JOB_REPORT_VERSION = 1


@dataclass
class StepResult:
    name: str
    program: str | None
    kind: str  # cobol | utility | stub | none
    status: str  # ran | bypassed | gap | abended | failed
    rc: int | None = None
    detail: str | None = None
    reads: list[str] = field(default_factory=list)
    writes: list[str] = field(default_factory=list)
    log: str = ""
    #: `--trace`: the step's execution trace and coverage files.
    trace: str | None = None
    coverage: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "program": self.program,
            "kind": self.kind,
            "status": self.status,
            "rc": self.rc,
            "reads": self.reads,
            "writes": self.writes,
        }
        if self.detail:
            out["detail"] = self.detail
        if self.log:
            out["log"] = self.log[-8000:]
        if self.trace:
            out["trace"] = self.trace
        if self.coverage:
            out["coverage"] = self.coverage
        return out


@dataclass
class DatasetResult:
    name: str
    status: str  # same | differs | recorded | missing | new
    detail: str | None = None
    records: int | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "status": self.status}
        if self.detail:
            out["detail"] = self.detail
        if self.records is not None:
            out["records"] = self.records
        return out


@dataclass
class StubSpec:
    """What a step whose program has no source does instead: it ends with
    `rc` and writes each output DD from `outputs` -- `copy DD [DD ...]`
    (the records the step reads through those DDs, one after the other),
    `empty`, or `file PATH` (a file's bytes). An output dataset (NEW or
    MOD) it does not name is written empty; SYSOUT only when named."""

    rc: int = 0
    outputs: dict[str, str] = field(default_factory=dict)
    #: `JOB.STEP` names: when set, the stub stands for these steps only,
    #: and for them even if the program is a utility the run emulates or
    #: has a source; when empty, for every step of a program with no source.
    steps: frozenset[str] = frozenset()


@dataclass
class JobOptions:
    jcl: Path
    sources: list[Path]
    data: Path
    expected: Path | None = None
    copybook_paths: list[str] = field(default_factory=list)
    proc_paths: list[str] = field(default_factory=list)
    record: bool = False
    generate_inputs: bool = False
    input_rows: int = 10
    seed: int = 0
    work_dir: Path | None = None
    keep: bool = False
    timeout: int = 60
    #: `--trace DIR`: each COBOL step also writes what it executed there,
    #: `<STEP>.<PROGRAM>.trace.json` (`lu mock run --trace-json`) and
    #: `<STEP>.<PROGRAM>.coverage.json` (`--branch-coverage`).
    trace_dir: Path | None = None
    #: `native` or `mainframe`: how a signed DISPLAY field keeps its sign
    #: in the job's data (`jobstream.signs`); each COBOL step is run with
    #: `lu mock run --signs` of the same.
    signs: str = "native"
    #: A folder the job's datasets are written back to when it ends (the
    #: datasets an application run hands to the next job): every
    #: non-temporary dataset is copied there under its name, and one the
    #: job deleted is removed. SYSOUT is not a dataset and stays out.
    carry: Path | None = None
    #: Program (upper case) -> the step it stands for when it has no source
    #: (`lu mock app`'s `[[stub]]`): see `StubSpec`.
    stubs: dict[str, StubSpec] = field(default_factory=dict)
    #: Program (upper case) -> MOCK header (`SQL "SELECT ..."`, `CALL "X"`)
    #: -> the body to use instead of the generated one (`lu mock app`'s
    #: `[[program.mock]]`).
    mocks: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    #: Program (upper case) -> DD -> a file of records appended to what the
    #: step reads through that DD (`lu mock app`'s probes: lu cobol
    #: scenario records for the program itself, so a guard in a later stage
    #: sees values the module's own data flow may never hand it).
    probes: dict[str, dict[str, Path]] = field(default_factory=dict)
    #: What scaffolds and runs each COBOL step's suite, in process: a job
    #: step IS a `lu mock run`. `engine.suite_engine.ENGINE` is the real
    #: one; None runs no COBOL step (a job that has one is refused).
    engine: SuiteEngine | None = None
    #: Pre-built PROGRAM-ID -> source path index (avoids re-scanning
    #: large source trees once per job in run_application).
    source_index: dict[str, Path] | None = None
    #: Explicit onboarding escape hatch (`--allow-degraded`): copy input
    #: through on unsupported SORT/IEBGENER control cards while downgrading
    #: `trust_verdict` to `"degraded"` and naming every degraded step.
    allow_degraded: bool = False
    #: DB2 DDL files or folders (`.sql`/`.ddl`) for real SQLite-backed DB2.
    ddl: list[Path] = field(default_factory=list)
    #: DB2 initial seed files or folders (`.json`/`.csv`).
    db_seed: list[Path] = field(default_factory=list)
    #: IMS DBD files or folders (`.dbd`) for real DL/I batch execution.
    dbd: list[Path] = field(default_factory=list)
    #: IMS PSB files or folders (`.psb`) for real DL/I batch execution.
    psb: list[Path] = field(default_factory=list)
    #: IMS initial database segment files or folders (`.seg`).
    ims_data: list[Path] = field(default_factory=list)


_GDG_RE = re.compile(r"^(?P<base>[^(]+)\((?P<generation>[+-]?\d+)\)$")


def _coded_lrecl(cards: list[Any]) -> int | None:
    """The LRECL a DD (or the first of a concatenation coding one) codes."""
    return next((dd.record_length for dd in cards if dd.record_length), None)


def gdg_generation(dsn: str) -> int | None:
    """The relative generation *dsn* names (`G.H(+1)` is 1), or None."""
    match = _GDG_RE.match(dsn.strip().upper())
    return int(match.group("generation")) if match else None


def dataset_key(dsn: str) -> str:
    """The name a dataset is kept under: upper case, a relative GDG
    generation dropped (`G.H(+1)` and `G.H(0)` are both `G.H`, as
    lucille jcl's lineage matches them), a PDS member kept. The run keeps
    one generation: a `(+1)` written replaces it, and a `(-1)` reads the
    same records as `(0)`."""
    text = dsn.strip().upper()
    match = _GDG_RE.match(text)
    return match.group("base") if match else text


def _is_temporary(dataset: str | None) -> bool:
    return bool(dataset) and dataset.startswith("&&")  # type: ignore[union-attr]


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9.#@$+()-]", "_", name)


def catalog_file(folder: Path, key: str) -> Path | None:
    """`folder / key`, or None when the dataset name would put the file
    anywhere but directly inside `folder`: a z/OS name never holds a `/`,
    a `\\`, a `:` or a NUL, and is never `.` or `..`, so such a name (an
    absolute path included) is a mistake in the JCL, not a dataset."""
    if key in ("", ".", "..") or any(c in key for c in "/\\:\0"):
        return None
    target = folder / key
    if target.parent != folder or not is_within_directory(target, folder):
        return None
    return target


def _disposition(dd: Any) -> tuple[str, str, str]:
    """(status, normal, abnormal), DISP's defaults filled in."""
    return effective_disposition(dd.disposition, temporary=_is_temporary(dd.dataset))


class JobRun:
    """One run of one job."""

    def __init__(self, options: JobOptions) -> None:
        self.options = options
        if options.work_dir is not None:
            options.work_dir.mkdir(parents=True, exist_ok=True)
        self.work = Path(
            tempfile.mkdtemp(prefix="lucille-mock-job-", dir=options.work_dir)
        )
        self.datasets_dir = self.work / "datasets"
        self.datasets_dir.mkdir()
        self.steps_dir = self.work / "steps"
        self.steps_dir.mkdir()
        #: Dataset name (as coded, `&&` included) -> its file.
        self.datasets: dict[str, Path] = {}
        #: Datasets a step wrote (compared at the end), in first-write order.
        self.written: dict[str, None] = {}
        self.deleted: set[str] = set()
        #: GDG base -> the generation that was (0) when the job started,
        #: kept once a step writes a new one: z/OS fixes relative numbers
        #: at job start, so a later `(0)` still reads it (the new one is
        #: `(+1)` until the job ends).
        self.gdg_previous: dict[str, list[bytes]] = {}
        #: The layout (line sequential, LRECL) that generation had then.
        self.gdg_previous_layout: dict[str, tuple[bool | None, int | None]] = {}
        #: GDG base -> why its job-start generation is not available (there
        #: was none, or its records could not be read) once a step wrote
        #: (+1): a later `(0)` read says so instead of reading the new one.
        self.gdg_unavailable: dict[str, str] = {}
        #: The other generations: the data folder's BASE(-n) files and each
        #: (+n) this job wrote (`jobstream.gdg`).
        self.gdg = GdgGenerations()
        #: Bases whose job-start generation is kept as one unsplit record.
        self.gdg_previous_unsplit: set[str] = set()
        self.rcs: dict[str, int | None] = {}
        #: Steps a condition bypassed: a COND test naming one is ignored.
        self.bypassed: set[str] = set()
        self.abended = False
        self.gaps: list[str] = []
        self.notes: list[str] = []
        self.generated_inputs: list[str] = []
        #: Dataset names already reported as unusable as a file name.
        self._bad_names: set[str] = set()
        #: Utility steps that ran as degraded copy-through under `--allow-degraded`.
        self.degraded_steps: list[dict[str, str]] = []
        #: Dataset -> whether its records are newline-framed, when the step
        #: that last wrote it knew (absent: tell from the data).
        self.layouts: dict[str, bool] = {}
        #: Dataset -> whether its records are variable-length RDW-framed (RECFM=V*).
        self.variable_datasets: dict[str, bool] = {}
        #: Dataset -> the LRECL a DD that wrote it coded.
        self.lrecls: dict[str, int] = {}
        #: Dataset -> byte-complete FieldSpec tuple of the writing COBOL FD.
        self.field_specs: dict[str, tuple[Any, ...]] = {}
        #: VSAM clusters IDCAMS defined, by dataset (carried job to job).
        self.vsam: dict[str, VsamCluster] = {}
        #: Alternate index or path -> the dataset it stands for (its base
        #: cluster, or the alternate index a path enters), carried job to job.
        self.paths: dict[str, str] = {}
        #: Datasets whose metadata was replaced without writing records
        #: (e.g. IEFBR14 DISP=NEW empty allocation) and must refresh carry sidecars.
        self._metadata_dirty: set[str] = set()
        self._source_index = (
            self.options.source_index
            if self.options.source_index is not None
            else self._index_sources()
        )
        self.job_name = ""
        #: Shared persistent DB2 SQLite + IMS DL/I state across the job's steps.
        self.db_state: JobDbState | None = None

    # -- sources ---------------------------------------------------------

    def _index_sources(self) -> dict[str, Path]:
        return index_sources(self.options.sources)

    def source_of(self, program: str) -> Path | None:
        return self._source_index.get(program.upper())

    # -- datasets --------------------------------------------------------

    def _load_inputs(self) -> None:
        if not self.options.data.is_dir():
            return
        for path in sorted(self.options.data.iterdir()):
            if path.name == CARRY_LAYOUTS:
                self._load_layouts(path)
                continue
            if path.name == CARRY_DB2_FILE:
                continue
            if path.is_file():
                target = self.datasets_dir / _safe(path.name)
                shutil.copyfile(path, target)
                self.datasets[path.name.upper()] = target
                self._note_given_generation(path.name, target)

    def _open_db_state(self) -> bool:
        """Open shared DB2/IMS state when configured; True if init gapped."""
        opts = self.options
        if not (opts.ddl or opts.db_seed or opts.dbd or opts.psb or opts.ims_data):
            return False
        self.db_state = JobDbState.open(
            self.work,
            opts.data,
            ddl_paths=opts.ddl,
            db_seed_paths=opts.db_seed,
            dbd_paths=opts.dbd,
            psb_paths=opts.psb,
            ims_data_paths=opts.ims_data,
        )
        if self.db_state.gaps:
            self.gaps.extend(self.db_state.gaps)
            return True
        return False

    def _note_given_generation(self, name: str, target: Path) -> None:
        """A data-folder file named `BASE(0)` is the GDG's current
        generation, read under the base name too when no `BASE` file was
        given (it sorts first); `BASE(-n)` files are kept for `(-n)`."""
        parsed = self.gdg.note_given(name, target)
        if parsed is None or parsed[1] != 0 or parsed[0] in self.datasets:
            return
        current = self.datasets_dir / _safe(parsed[0])
        shutil.copyfile(target, current)
        self.datasets[parsed[0]] = current

    def _load_layouts(self, path: Path) -> None:
        """What an earlier job of the application knew of each dataset it
        wrote: its framing, its LRECL, and whether it is a VSAM cluster."""
        try:
            layouts = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(layouts, dict):
            return
        for key, entry in layouts.items():
            if not isinstance(entry, dict):
                continue
            if isinstance(entry.get("line_sequential"), bool):
                self.layouts[key] = entry["line_sequential"]
            if isinstance(entry.get("variable"), bool):
                self.variable_datasets[key] = entry["variable"]
            if isinstance(entry.get("lrecl"), int):
                self.lrecls[key] = entry["lrecl"]
            if isinstance(entry.get("vsam"), dict):
                self.vsam[key] = VsamCluster.from_dict(entry["vsam"])
            if isinstance(entry.get("path_of"), str):
                self.paths[key] = entry["path_of"]

    def base_of(self, key: str) -> str:
        """The dataset whose records `key` names: itself, or the base
        cluster of the alternate index or path it is (`Idcams._relate`).
        A file given under the path's own name is read as it is."""
        seen = {key}
        while not self.live(key) and self.paths.get(key) not in (None, *seen):
            key = self.paths[key]
            seen.add(key)
        return key

    def _folder_file(self, folder: Path, key: str) -> Path | None:
        """`catalog_file`, reporting a refused name as a gap (once)."""
        target = catalog_file(folder, key)
        if target is None and key not in self._bad_names:
            self._bad_names.add(key)
            self.gaps.append(
                f"dataset {key!r} is not a dataset name: it was not written to,"
                f" or removed from, {folder}"
            )
        return target

    def _dataset_path(self, name: str) -> Path:
        key = name.upper()
        if key not in self.datasets:
            self.datasets[key] = self.datasets_dir / _safe(key)
        return self.datasets[key]

    # -- the run ---------------------------------------------------------

    def run(self) -> dict[str, Any]:
        try:
            return self._run()
        finally:
            if self.db_state is not None:
                self.db_state.close()
            if not self.options.keep:
                shutil.rmtree(self.work, ignore_errors=True)

    def _require_engine_for_cobol(self, job: Any) -> None:
        if self.options.engine is not None:
            return
        cobol = [
            launched_program(step)
            for step in job.steps
            if step.program
            and launched_program(step)
            not in NOOP_PROGRAMS | COPY_PROGRAMS | SORT_PROGRAMS
            and self.source_of(launched_program(step)) is not None
        ]
        if cobol:
            # Before any step runs, not in the middle of the job.
            raise ValueError(
                f"JobOptions.engine is required to run COBOL step program {cobol[0]}"
            )

    def _evaluate_step_conditions(
        self, name: str, step: Any
    ) -> tuple[bool, StepResult | None, bool]:
        """Evaluate COND/IF for *step*; return ``(runs, early_result, stopped)``."""
        runs = True
        deciding = step.condition
        try:
            for deciding in _conditions(step):
                runs = step_runs(
                    deciding,
                    self.rcs,
                    self.abended,
                    bypassed=self.bypassed,
                    step=name,
                )
                if not runs:
                    break
        except ConditionError as exc:
            self.gaps.append(f"step {name}: condition {deciding!r}: {exc}")
            return (
                False,
                StepResult(name, step.program, "none", "gap", detail=str(exc)),
                True,
            )
        if not runs:
            self.bypassed.add(name)
            return (
                False,
                StepResult(
                    name,
                    step.program,
                    "none",
                    "bypassed",
                    detail=f"condition {deciding} bypasses it",
                ),
                False,
            )
        return True, None, False

    def _execute_job_steps(self, job: Any, stopped: bool) -> list[StepResult]:
        steps: list[StepResult] = []
        for index, step in enumerate(job.steps):
            if step.program is None:
                if not _expanded_after(job.steps, index):
                    # A PROC that was not found: its steps would silently
                    # vanish and the job "pass" with nothing run.
                    name = (step.name or f"STEP{len(steps) + 1}").upper()
                    detail = f"PROC {step.procedure} was not found, so its steps cannot run (pass --proclib)"
                    steps.append(StepResult(name, None, "none", "gap", detail=detail))
                    self.gaps.append(f"step {name}: {detail}")
                    stopped = True
                continue  # an EXEC PROC: its expanded steps follow
            name = (step.name or f"STEP{len(steps) + 1}").upper()
            if stopped:
                steps.append(
                    StepResult(
                        name,
                        step.program,
                        "none",
                        "bypassed",
                        detail="the job stopped earlier",
                    )
                )
                continue
            runs, early, stopped = self._evaluate_step_conditions(name, step)
            if not runs:
                assert early is not None
                steps.append(early)
                continue
            result = self._run_step(name, step)
            steps.append(result)
            if result.status == "gap":
                self.gaps.append(f"step {name} ({step.program}): {result.detail}")
                stopped = True
            elif result.status in ("abended", "failed"):
                self.rcs[name] = None
                self.abended = True
            else:
                self.rcs[name] = result.rc
        return steps

    def _run(self) -> dict[str, Any]:
        from lucille.cobol.api import parse_jcl

        text = read_source(self.options.jcl)
        parsed = parse_jcl(
            text,
            filename=self.options.jcl.name,
            proc_paths=[str(p) for p in self.options.proc_paths] or None,
        )
        report: dict[str, Any] = {
            "version": JOB_REPORT_VERSION,
            "jcl": str(self.options.jcl),
            "job": None,
            "steps": [],
            "datasets": [],
            "gaps": self.gaps,
            "notes": self.notes,
        }
        if parsed.errors or not parsed.jobs:
            self.gaps.extend(
                (
                    f"JCL line {e.get('line')}: {e.get('message')}"
                    if isinstance(e, dict)
                    else str(e)
                )
                for e in parsed.errors
            )
            if not parsed.jobs:
                self.gaps.append("no JOB in the JCL")
            report["verdict"] = "incomplete"
            return report
        if parsed.unresolved:
            self.notes.extend(f"unresolved: {item}" for item in parsed.unresolved)
        job = parsed.jobs[0]
        report["job"] = job.name
        self.job_name = (job.name or "").upper()
        if len(parsed.jobs) > 1:
            self.notes.append(
                f"{len(parsed.jobs)} jobs in the deck: only {job.name} runs"
            )
        self._require_engine_for_cobol(job)
        self._load_inputs()
        stopped = self._open_db_state()
        steps = self._execute_job_steps(job, stopped)
        report["steps"] = [s.to_dict() for s in steps]
        report["datasets"] = [d.to_dict() for d in self._finish()]
        if self.options.carry is not None:
            self._carry(self.options.carry)
        if self.generated_inputs:
            report["generated_inputs"] = self.generated_inputs
        report["verdict"] = _verdict(
            steps, report["datasets"], self.gaps, self.options.record
        )
        self._finalize_trust(report)
        return report

    def _finalize_trust(self, report: dict[str, Any]) -> None:
        if self.degraded_steps:
            report["degraded_steps"] = list(self.degraded_steps)
            report["trust_verdict"] = "degraded"
            return
        verdict = report["verdict"]
        report["trust_verdict"] = (
            "verified" if verdict in ("passed", "recorded") else verdict
        )

    # -- steps -------------------------------------------------------------

    def _bindings(self, name: str, step: Any) -> tuple[dict[str, list[Any]], list[str]]:
        """DD name -> its card plus concatenated members."""
        out: dict[str, list[Any]] = {}
        for dd in step.dd_statements:
            if not dd.name:
                continue
            out[dd.name.upper()] = list(dd.flatten())
        return out, []

    def _input_file(
        self,
        step_name: str,
        ddname: str,
        cards: list[Any],
        line_sequential: bool,
        record_length: int | None = None,
    ) -> tuple[Path | None, str | None]:
        """The file a step reads through DD `ddname` (a concatenation is
        joined into one file), or (None, why) when it cannot be staged.

        A newline-framed dataset read by a fixed-length (RECORD SEQUENTIAL)
        file is handed over as records of the program's length: on z/OS a
        dataset has no newlines, and a text file given with `--inputs`
        (CardDemo's DALYTRAN.PS) would otherwise shift a byte per record."""
        parts: list[bytes] = []
        names: list[str] = []
        for dd in cards:
            if dd.is_dummy:
                continue
            if dd.is_instream:
                lines = list(dd.instream_lines or [])
                if line_sequential:
                    parts.append(
                        b"".join(
                            line.rstrip().encode("latin-1") + b"\n" for line in lines
                        )
                    )
                else:
                    parts.append(
                        b"".join(
                            line[:80].ljust(80).encode("latin-1") for line in lines
                        )
                    )
                names.append("DD *")
                continue
            if dd.sysout is not None:
                return None, f"DD {ddname} is SYSOUT but the program reads it"
            if not dd.dataset:
                return None, f"DD {ddname} names no dataset"
            key = self.base_of(dataset_key(dd.dataset))
            gap = self.previous_generation_gap(dd.dataset, key)
            if gap is not None:
                return None, gap
            kept = self.previous_generation(
                dd.dataset, key, record_length, bool(line_sequential)
            )
            if kept is not None:
                parts.append(kept)
                names.append(dd.dataset)
                continue
            gen = gdg_generation(dd.dataset)
            if gen is not None and gen > 0:
                return (
                    None,
                    f"{dd.dataset}: generation (+{gen}) was not written in this job",
                )
            path = self.datasets.get(key)
            if path is None or not path.exists() or key in self.deleted:
                return None, f"input dataset {dd.dataset} (DD {ddname}) does not exist"
            data = path.read_bytes()
            if (
                not line_sequential
                and record_length
                and self._newline_framed(key, data, record_length)
            ):
                data = b"".join(
                    r[:record_length].ljust(record_length, b" ")
                    for r in self.records_of(key)
                )
            parts.append(data)
            names.append(dd.dataset)
        target = self.steps_dir / f"{step_name}.{ddname}.in"
        target.write_bytes(b"".join(parts))
        return target, None

    def _keyed_input(
        self,
        step_name: str,
        ddname: str,
        cards: list[Any],
        record_length: int | None,
    ) -> tuple[Path | None, str | None]:
        """A VSAM file's records for an INDEXED file of the program, as
        fixed-length records of the program's record length (the loader
        `splicer.real_files` writes them through the program's keys)."""
        if len(cards) != 1 or not cards[0].dataset or cards[0].is_dummy:
            return None, f"DD {ddname} of an indexed file names no single dataset"
        if not record_length:
            return None, f"the record length of the file on DD {ddname} is unknown"
        key = self.base_of(dataset_key(cards[0].dataset))
        path = self.datasets.get(key)
        if path is None or not path.exists() or key in self.deleted:
            return (
                None,
                f"input dataset {cards[0].dataset} (DD {ddname}) does not exist",
            )
        try:
            records = self.records_of(key, record_length)
        except UtilityGap as exc:
            return None, f"dataset {cards[0].dataset} (DD {ddname}): {exc}"
        target = self.steps_dir / f"{step_name}.{ddname}.keyed"
        target.write_bytes(
            b"".join(r[:record_length].ljust(record_length, b" ") for r in records)
        )
        return target, None

    def _newline_framed(self, key: str, data: bytes, record_length: int) -> bool:
        """Whether dataset *key* holds newline-framed records rather than
        *record_length*-byte ones: what an earlier step recorded, else lines
        that are not a whole number of fixed records."""
        known = self.layouts.get(key)
        if known is not None:
            return known
        return line_framed(data, record_length) and len(data) % record_length != 0

    def records_of(self, key: str, reader_lrecl: int | None = None) -> list[bytes]:
        """Dataset *key*'s records, newlines off: its lines when it is
        newline-framed, else chunks of its LRECL.

        `reader_lrecl` is the record length of what reads it (the program's
        file, the VSAM cluster a REPRO loads). A dataset with no newlines
        and no LRECL of its own that is a whole number of such records is
        read as them, and keeps that length: a real file given as it is on
        z/OS (`app init --data`) carries no length, and its reader's is the
        one the mainframe would require of it."""
        key = self.base_of(key)
        path = self.datasets[key]
        data = path.read_bytes()
        lrecl = self.lrecls.get(key)
        framed = self.layouts.get(key)
        if framed is None:
            framed = line_framed(data, lrecl)
        if framed:
            return [
                r[:-1] if r.endswith(b"\n") else r for r in split_records(data, None)
            ]
        if not lrecl and reader_lrecl and _whole_records(data, reader_lrecl):
            lrecl = self.lrecls[key] = reader_lrecl
        return split_records(data, lrecl)

    @staticmethod
    def _dd_cards(dd: Any) -> list[Any]:
        return list(dd.flatten()) if hasattr(dd, "flatten") else [dd]

    def _apply_dispositions(self, step: Any, normal: bool) -> None:
        for dd in step.dd_statements:
            for card in self._dd_cards(dd):
                if not card.dataset or card.is_dummy:
                    continue
                key = dataset_key(card.dataset)
                _, ok, failed = _disposition(card)
                disposition = ok if normal else failed
                if disposition == "DELETE":
                    self.delete_dataset(key)

    def live(self, key: str) -> bool:
        """Whether `key` is a dataset the run holds and has not deleted."""
        path = self.datasets.get(key)
        return path is not None and path.exists() and key not in self.deleted

    def members(self, key: str) -> list[str]:
        """The live ``KEY(member)`` datasets of library `key`. The run keeps
        each PDS member as its own dataset, with no entry for the library."""
        if "(" in key:
            return []
        prefix = key + "("
        return [k for k in self.datasets if k.startswith(prefix) and self.live(k)]

    def delete_dataset(self, key: str) -> None:
        """Delete `key`, and with a library every member of it, as z/OS
        deletes a PDS with its members."""
        for name in [key, *self.members(key)]:
            path = self.datasets.get(name)
            if path is not None and path.exists():
                path.unlink()
            self.deleted.add(name)

    def _allocate_empty_dataset(self, key: str, record_length: int | None) -> None:
        path = self._dataset_path(key)
        path.write_bytes(b"")
        self.deleted.discard(key)
        self.lrecls.pop(key, None)
        self.layouts.pop(key, None)
        self.variable_datasets.pop(key, None)
        self.field_specs.pop(key, None)
        self.vsam.pop(key, None)
        if record_length:
            self.lrecls[key] = record_length
        self._metadata_dirty.add(key)

    def _reset_recreated_datasets(
        self, step: Any, *, allocate_empty: bool = False
    ) -> None:
        for dd in step.dd_statements:
            for card in self._dd_cards(dd):
                if not card.dataset or card.is_dummy:
                    continue
                status, _, _ = _disposition(card)
                if status != "NEW":
                    continue
                key = dataset_key(card.dataset)
                if allocate_empty:
                    gen = gdg_generation(card.dataset)
                    if gen is not None and gen > 0:
                        base_key = self.base_of(key)
                        self._keep_previous_generation(
                            card.dataset,
                            base_key,
                            self._dataset_path(base_key),
                            card.record_length,
                        )
                        self._allocate_empty_dataset(base_key, card.record_length)
                        self._keep_written_generation(
                            card.dataset, base_key, card.record_length
                        )
                    else:
                        self._allocate_empty_dataset(key, card.record_length)
                    continue
                if key in self.deleted or _is_temporary(card.dataset):
                    existing = self.datasets.get(key)
                    if existing is not None and existing.exists():
                        existing.unlink()
                    self.deleted.discard(key)
                    self.lrecls.pop(key, None)
                    self.layouts.pop(key, None)
                    self.variable_datasets.pop(key, None)
                    self.field_specs.pop(key, None)

    def _clear_unwritten_new_temps(self, step: Any, written: set[str]) -> None:
        for dd in step.dd_statements:
            for card in self._dd_cards(dd):
                if not card.dataset or card.is_dummy:
                    continue
                if _disposition(card)[0] != "NEW" or not _is_temporary(card.dataset):
                    continue
                key = dataset_key(card.dataset)
                if key in written:
                    continue
                existing = self.datasets.get(key)
                if existing is not None and existing.exists():
                    existing.unlink()
                self.deleted.discard(key)
                self.lrecls.pop(key, None)
                self.layouts.pop(key, None)
                self.variable_datasets.pop(key, None)
                self.field_specs.pop(key, None)

    def _run_step(self, name: str, step: Any) -> StepResult:
        program = launched_program(step)
        bindings, _ = self._bindings(name, step)
        stub = self.options.stubs.get(program)
        if stub is not None and stub.steps and f"{self.job_name}.{name}" in stub.steps:
            # A stub that names the step stands for it even when the
            # program is a utility the run emulates or has a source.
            return self._execute_stub(name, program, step, bindings, stub)
        if program in NOOP_PROGRAMS:
            self._reset_recreated_datasets(step, allocate_empty=True)
            self._apply_dispositions(step, True)
            return StepResult(name, program, "utility", "ran", rc=0)
        if program in IDCAMS_PROGRAMS:
            try:
                result = self._run_idcams(name, program, step, bindings)
            except UtilityGap as exc:
                return StepResult(name, program, "utility", "gap", detail=str(exc))
            self._apply_dispositions(step, True)
            return result
        if program in COPY_PROGRAMS or program in SORT_PROGRAMS:
            try:
                result = self._run_utility(name, program, step, bindings)
            except UtilityGap as exc:
                return self._handle_utility_gap(name, program, step, bindings, str(exc))
            except SortTerminated as exc:
                # Nothing is written to SORTOUT; later steps see RC 16.
                self._reset_recreated_datasets(step)
                self._apply_dispositions(step, True)
                return StepResult(
                    name,
                    program,
                    "utility",
                    "ran",
                    rc=exc.return_code,
                    detail=str(exc),
                )
            self._apply_dispositions(step, True)
            return result
        source = self.source_of(program)
        if source is None and stub is not None and not stub.steps:
            return self._execute_stub(name, program, step, bindings, stub)
        if source is None:
            return StepResult(
                name,
                program,
                "cobol",
                "gap",
                detail=f"no source for program {program} in --src, and it is not a utility the run emulates",
            )
        result = self._run_cobol(name, program, source, step, bindings)
        if result.status != "gap":
            self._apply_dispositions(step, result.status == "ran")
        return result

    def _handle_utility_gap(
        self,
        name: str,
        program: str,
        step: Any,
        bindings: dict[str, list[Any]],
        reason: str,
    ) -> StepResult:
        """Fail closed by default; under ``--allow-degraded`` copy input
        through while downgrading trust verdict and naming the degraded step."""
        if not self.options.allow_degraded:
            return StepResult(
                name,
                program,
                "utility",
                "gap",
                detail=(
                    f"{reason} (pass --allow-degraded to copy input through "
                    "and downgrade the trust verdict)"
                ),
            )
        source_dd = "SYSUT1" if program in COPY_PROGRAMS else "SORTIN"
        target_dd = "SYSUT2" if program in COPY_PROGRAMS else "SORTOUT"
        if source_dd not in bindings or target_dd not in bindings:
            return StepResult(name, program, "utility", "gap", detail=reason)
        source, why = self._input_file(name, source_dd, bindings[source_dd], False)
        if source is None:
            return StepResult(name, program, "utility", "gap", detail=why or reason)
        data = source.read_bytes()
        reads = [dd.dataset for dd in bindings[source_dd] if dd.dataset]
        # A copy keeps its input's framing, as `_run_utility` keeps it:
        # dropped, a newline-framed input whose size happens to divide by
        # the next reader's LRECL is read with the newlines inside records.
        layouts = self._framings(bindings[source_dd])
        self._reset_recreated_datasets(step)
        written = self._write_output(
            name,
            target_dd,
            bindings[target_dd],
            data,
            line_sequential=layouts.pop() if len(layouts) == 1 else None,
            lrecl=self._sortin_lrecl(bindings[source_dd]),
            variable=self._cards_variable(bindings[source_dd]),
        )
        self._apply_dispositions(step, True)
        self.degraded_steps.append({"step": name, "program": program, "reason": reason})
        self.notes.append(
            f"DEGRADED STEP {name} ({program}): {reason} -- copied {source_dd} "
            f"through to {target_dd} under --allow-degraded"
        )
        return StepResult(
            name,
            program,
            "utility",
            "degraded",
            rc=0,
            detail=f"degraded copy-through (--allow-degraded): {reason}",
            reads=reads,
            writes=[written] if written else [],
        )

    def _framings(self, cards: list[Any]) -> set[bool | None]:
        """How the datasets of one DD concatenation are framed (True:
        newline-framed, False: fixed-length, None: not known). One value
        means the whole input is framed that way."""
        return {
            self._layout_of(dd.dataset)[0] if dd.dataset else False
            for dd in cards
            if not dd.is_dummy
        }

    def _cards_variable(self, cards: list[Any]) -> bool | None:
        """Whether every non-dummy dataset in *cards* is known to be VB/RDW."""
        values = {
            self.variable_datasets.get(dataset_key(dd.dataset)) if dd.dataset else False
            for dd in cards
            if not dd.is_dummy
        }
        return values.pop() if len(values) == 1 else None

    def _layout_of(self, dataset: str) -> tuple[bool | None, int | None]:
        """``(framing, LRECL)`` of the dataset a DD names: for the job-start
        generation of a GDG this job wrote anew, the layout that generation
        was kept with (newline framing when that is unknown, as
        :meth:`previous_generation` reads it), not the new generation's."""
        key = dataset_key(dataset)
        generation = gdg_generation(dataset)
        written = self.gdg.written_generation(key, generation or 0)
        if generation is not None and generation > 0 and written is not None:
            return written.layout
        if generation is not None and generation <= 0 and key in self.gdg_previous:
            lines, lrecl = self.gdg_previous_layout.get(key, (None, None))
            if lines is None and lrecl is None:
                return True, None
            return bool(lines), lrecl
        return self.layouts.get(key), self.lrecls.get(key)

    def _write_output(
        self,
        step_name: str,
        ddname: str,
        cards: list[Any],
        data: bytes,
        *,
        holds_existing: bool = False,
        line_sequential: bool | None = None,
        lrecl: int | None = None,
        variable: bool | None = None,
    ) -> str | None:
        """Store what a step wrote through DD `ddname`; the dataset name (or
        None for DUMMY). `holds_existing`: `data` already starts with the
        dataset's records (the step was staged with them and opened the file
        EXTEND or I-O), so DISP=MOD does not prepend them a second time.
        `line_sequential`: how the records are framed, when the writer
        knows (the COBOL file's ORGANIZATION); None leaves it to the
        end-of-job comparison to tell from the data and the LRECL."""
        dd = cards[0]
        if dd.is_dummy:
            return None
        if dd.sysout is not None:
            key = f"SYSOUT.{step_name}.{ddname}"
        elif dd.dataset:
            key = self.base_of(dataset_key(dd.dataset))
        else:
            return None
        path = self._dataset_path(key)
        status = _disposition(dd)[0] if dd.dataset else "NEW"
        gen = gdg_generation(dd.dataset or "")
        if status == "MOD" and not holds_existing:
            if gen is not None and gen > 0:
                prev_gen = self.gdg.written_generation(key, gen)
                if prev_gen is not None:
                    data = (
                        prev_gen.framed(
                            bool(line_sequential), lrecl or dd.record_length
                        )
                        + data
                    )
            elif path.exists() and key not in self.deleted:
                data = path.read_bytes() + data
        self._keep_previous_generation(dd.dataset, key, path, dd.record_length)
        written_gens = self.gdg.written.get(key, {})
        is_newest_gen = (
            gen is None or gen <= 0 or not written_gens or gen >= max(written_gens)
        )
        if is_newest_gen:
            path.write_bytes(data)
            self.deleted.discard(key)
            self.written[key] = None
            # Whoever writes the dataset sets its layout: a COBOL step names it
            # again after this call, a utility (a SORT with OUTREC) cannot.
            self.field_specs.pop(key, None)
            self._record_output_metadata(
                key,
                status,
                dd.record_length,
                lrecl,
                line_sequential,
                _resolve_variable(dd, variable),
            )
            self._keep_written_generation(dd.dataset, key, dd.record_length)
        else:
            assert gen is not None
            eff_lrecl = dd.record_length or lrecl or self.lrecls.get(key)
            try:
                recs = [
                    r[:-1] if r.endswith(b"\n") else r
                    for r in split_records(data, eff_lrecl)
                ]
                kept = Generation(recs, (line_sequential, eff_lrecl))
            except UtilityGap:
                kept = Generation.unsplit(data)
            self.gdg.note_written(key, gen, kept)
        return key

    def _keep_written_generation(
        self, dataset: str | None, key: str, lrecl: int | None
    ) -> None:
        """Keep generation `(+n)` as written: a later `(+m)` replaces what
        the base name holds, and `(+n)` must still read its own records."""
        generation = gdg_generation(dataset or "")
        if generation is None or generation <= 0:
            return
        try:
            kept = Generation(
                self.records_of(key, lrecl),
                (self.layouts.get(key), self.lrecls.get(key)),
            )
        except UtilityGap:
            logger.debug("generation (+%d) of %s kept unsplit", generation, key)
            kept = Generation.unsplit(self.datasets[key].read_bytes())
        self.gdg.note_written(key, generation, kept)

    def _keep_previous_generation(
        self, dataset: str | None, key: str, path: Path, lrecl: int | None = None
    ) -> None:
        """Before a step writes a new generation (`G.H(+1)`) of a GDG that
        has one, keep the old one for the rest of the job (`gdg_previous`).
        `lrecl`: the writing DD's, which a generation of no known record
        length is cut by (a GDG's generations share their DCB)."""
        generation = gdg_generation(dataset or "")
        if (
            generation is None
            or generation <= 0
            or key in self.gdg_previous
            or key in self.gdg_unavailable
        ):
            return
        if key in self.deleted or not path.exists():
            self.gdg_unavailable[key] = "the GDG had no generation when the job started"
            return
        try:
            self.gdg_previous[key] = self.records_of(key, lrecl)
        except UtilityGap:
            # No record length fits (the generation's DCB is not the new
            # one's): keep its bytes whole, read as they are.
            logger.debug("generation 0 of %s kept unsplit", key, exc_info=True)
            self.gdg_previous[key] = [path.read_bytes()]
            self.gdg_previous_unsplit.add(key)
            self.gdg_previous_layout[key] = (
                self.layouts.get(key),
                self.lrecls.get(key),
            )
            return
        prev_layout = self.layouts.get(key)
        if prev_layout is None and lrecl:
            prev_layout = line_framed(path.read_bytes(), lrecl)
        self.gdg_previous_layout[key] = (prev_layout, self.lrecls.get(key) or lrecl)

    def previous_generation(
        self, dataset: str, key: str, record_length: int | None, line_sequential: bool
    ) -> bytes | None:
        """What a step reading *dataset* (as coded) reads when it names a
        generation other than the one the base name holds: a `(+n)` this
        job wrote before a later one, the job-start `(0)` once a new one was
        written, or a `(-n)` the data folder gave as a `BASE(-n)` file.
        None: the base name's records are the ones."""
        generation = gdg_generation(dataset)
        if generation is None:
            return None
        if generation > 0:
            kept = self.gdg.written_generation(key, generation)
            return None if kept is None else kept.framed(line_sequential, record_length)
        older = self.gdg.given_file(key, generation) if generation < 0 else None
        if older is not None:
            return self._given_generation(older, record_length, line_sequential)
        kept = self._job_start_generation(key)
        return None if kept is None else kept.framed(line_sequential, record_length)

    def _job_start_generation(self, key: str) -> Generation | None:
        """The generation that was `(0)` when the job started, once a step
        wrote a new one; None before that."""
        records = self.gdg_previous.get(key)
        if records is None:
            return None
        if key in self.gdg_previous_unsplit:
            return Generation.unsplit(b"".join(records))
        return Generation(records, self.gdg_previous_layout.get(key, (None, None)))

    @staticmethod
    def _given_generation(
        path: Path, record_length: int | None, line_sequential: bool
    ) -> bytes:
        """An older generation's file, its newline-framed records cut to
        the reader's fixed length when the reader has one."""
        data = path.read_bytes()
        if not line_sequential and record_length and line_framed(data, record_length):
            return b"".join(
                line.ljust(record_length)[:record_length]
                for line in data[:-1].split(b"\n")
            )
        return data

    def previous_generation_gap(self, dataset: str, key: str) -> str | None:
        """Why the job-start generation *dataset* names cannot be read, or
        None: a step wrote (+1) and generation 0 was absent or unreadable."""
        generation = gdg_generation(dataset)
        if generation is None or generation > 0 or key in self.gdg_previous:
            return None
        if generation < 0 and self.gdg.given_file(key, generation) is not None:
            return None
        why = self.gdg_unavailable.get(key)
        return f"{dataset}: {why}" if why else None

    def _record_output_metadata(
        self,
        key: str,
        status: str,
        dd_lrecl: int | None,
        lrecl: int | None,
        line_sequential: bool | None,
        variable: bool | None = None,
    ) -> None:
        if line_sequential is None:
            self.layouts.pop(key, None)
            self.field_specs.pop(key, None)
        else:
            self.layouts[key] = line_sequential
        if variable is None:
            self.variable_datasets.pop(key, None)
        else:
            self.variable_datasets[key] = variable
        if dd_lrecl:
            self.lrecls[key] = dd_lrecl
        elif lrecl:
            # No LRECL coded (a temporary passed to a SORT): the writing
            # program's record length is the dataset's.
            self.lrecls[key] = lrecl
        elif status == "NEW":
            self.lrecls.pop(key, None)

    def _run_utility(
        self, name: str, program: str, step: Any, bindings: dict[str, list[Any]]
    ) -> StepResult:
        if program in COPY_PROGRAMS:
            return self._run_copy(name, program, step, bindings)
        # Control statements in-stream or in a dataset (a control-library
        # member), DFSORT symbols from SYMNAMES replaced first.
        lines = self._control_lines(name, bindings)
        if "SYMNAMES" in bindings:
            lines = apply_symnames(
                lines, self._control_lines(name, bindings, "SYMNAMES")
            )
        statements = control_statements(lines)
        joined = self._joined_input(name, bindings, statements)
        in_lrecl: int | None
        if joined is not None:
            data, in_lrecl, reads = joined
            statements = main_task(statements)
            input_dds: list[Any] = []
        else:
            if "SORTIN" not in bindings:
                raise UtilityGap(f"{program} needs DD SORTIN and DD SORTOUT")
            data, in_lrecl, reads = self._staged(name, "SORTIN", bindings)
            input_dds = bindings["SORTIN"]
        if outfil_names(statements):
            return self._run_outfil(
                name,
                program,
                step,
                bindings,
                (data, in_lrecl, reads, input_dds),
                statements,
            )
        if "SORTOUT" not in bindings:
            raise UtilityGap(f"{program} needs DD SORTIN and DD SORTOUT")
        out_lrecl = _coded_lrecl(bindings["SORTOUT"])
        read_bytes = len(data)
        out_written: int | None = None
        # SORTIN's records are split by SORTIN's own length, then fitted
        # to SORTOUT's (DFSORT's PAD=RC0 / TRUNC=RC0 defaults), not
        # re-split by SORTOUT's LRECL (#460). An OUTREC builds records
        # of their own length, fitted to SORTOUT's LRECL there.
        if outrec_plan(statements) is not None:
            data = sort_data(data, statements, in_lrecl or out_lrecl, out_lrecl)
            out_written = out_lrecl or outrec_width(statements)
        else:
            inrec_w = outrec_width(statements, "INREC")
            data = sort_data(data, statements, in_lrecl or out_lrecl)
            src_lrecl = inrec_w or in_lrecl
            if src_lrecl and out_lrecl and src_lrecl != out_lrecl:
                data = refit_records(data, src_lrecl, out_lrecl)
            out_written = out_lrecl or inrec_w
        # A copy or a sort keeps its input's framing (a join's is fixed).
        layouts = self._framings(input_dds) if input_dds else {False}
        self._reset_recreated_datasets(step)
        written = self._write_output(
            name,
            "SORTOUT",
            bindings["SORTOUT"],
            data,
            line_sequential=layouts.pop() if len(layouts) == 1 else None,
            lrecl=out_written or in_lrecl,
        )
        self._note_sort_empty(name, program, bindings, read_bytes, written, data)
        return StepResult(
            name,
            program,
            "utility",
            "ran",
            rc=0,
            reads=reads,
            writes=[written] if written else [],
        )

    def _staged(
        self, name: str, ddname: str, bindings: dict[str, list[Any]]
    ) -> tuple[bytes, int | None, list[str]]:
        """An input DD's bytes, record length and dataset names."""
        source, why = self._input_file(name, ddname, bindings[ddname], False)
        if source is None:
            raise UtilityGap(why or f"cannot stage DD {ddname}")
        reads = [dd.dataset for dd in bindings[ddname] if dd.dataset]
        return source.read_bytes(), self._sortin_lrecl(bindings[ddname]), reads

    def _run_copy(
        self, name: str, program: str, step: Any, bindings: dict[str, list[Any]]
    ) -> StepResult:
        """IEBGENER: SYSUT1 copied to SYSUT2, or rebuilt record by record
        by its `RECORD FIELD=` control statements (`sort_tasks`)."""
        if "SYSUT1" not in bindings or "SYSUT2" not in bindings:
            raise UtilityGap(f"{program} needs DD SYSUT1 and DD SYSUT2")
        fields = iebgener_plan(self._control_lines(name, bindings))
        data, in_lrecl, reads = self._staged(name, "SYSUT1", bindings)
        out_lrecl = _coded_lrecl(bindings["SYSUT2"])
        layouts = self._framings(bindings["SYSUT1"])
        lrecl = in_lrecl
        variable = self._cards_variable(bindings["SYSUT1"])
        if fields is not None:
            data = generate_records(fields, data, in_lrecl, out_lrecl)
            layouts = {False}
            lrecl = out_lrecl or max(f.output - 1 + f.length for f in fields)
            variable = False
        self._reset_recreated_datasets(step)
        written = self._write_output(
            name,
            "SYSUT2",
            bindings["SYSUT2"],
            data,
            line_sequential=layouts.pop() if len(layouts) == 1 else None,
            lrecl=lrecl,
            variable=variable,
        )
        return StepResult(
            name,
            program,
            "utility",
            "ran",
            rc=0,
            reads=reads,
            writes=[written] if written else [],
        )

    def _joined_input(
        self,
        name: str,
        bindings: dict[str, list[Any]],
        statements: list[tuple[str, str]],
    ) -> tuple[bytes, int, list[str]] | None:
        """A JOINKEYS application's joined records (what the main task
        reads), their length and the datasets read; None without one."""
        plan = join_plan(statements)
        if plan is None:
            return None
        sides: list[tuple[bytes, int | None, list[str]]] = []
        for side in ("F1", "F2"):
            ddname = plan.ddnames[side]
            if ddname not in bindings:
                raise UtilityGap(f"JOINKEYS {side} needs DD {ddname}")
            sides.append(self._staged(name, ddname, bindings))
        data = join_records(plan, sides[0][0], sides[1][0], (sides[0][1], sides[1][1]))
        return data, plan.width, sides[0][2] + sides[1][2]

    def _run_outfil(
        self,
        name: str,
        program: str,
        step: Any,
        bindings: dict[str, list[Any]],
        staged: tuple[bytes, int | None, list[str], list[Any]],
        statements: list[tuple[str, str]],
    ) -> StepResult:
        """A sort whose OUTFIL statements write several DDs."""
        data, in_lrecl, reads, input_dds = staged
        names = outfil_names(statements)
        missing = [dd for dd in names if dd not in bindings]
        if missing:
            raise UtilityGap(f"OUTFIL names DD {', '.join(missing)}, not in the step")
        lengths = {dd: _coded_lrecl(bindings[dd]) for dd in names}
        outputs = sort_outputs(data, statements, in_lrecl, lengths)
        main_width = outrec_width(statements) or outrec_width(statements, "INREC")
        outfil_widths: dict[str, int] = {}
        for spec in outfil_plan(statements):
            if spec.width is not None:
                for dd in spec.fnames:
                    outfil_widths[dd] = spec.width
        if "SORTOUT" in bindings and "SORTOUT" not in outputs:
            # SORTOUT no OUTFIL names still gets the main task's records.
            sortout_lrecl = _coded_lrecl(bindings["SORTOUT"])
            lengths["SORTOUT"] = sortout_lrecl
            if outrec_plan(statements) is not None:
                sortout_data = sort_data(
                    data, statements, in_lrecl or sortout_lrecl, sortout_lrecl
                )
            else:
                sortout_data = sort_data(data, statements, in_lrecl or sortout_lrecl)
                src_lrecl = main_width or in_lrecl
                if src_lrecl and sortout_lrecl and src_lrecl != sortout_lrecl:
                    sortout_data = refit_records(sortout_data, src_lrecl, sortout_lrecl)
            outputs = {"SORTOUT": sortout_data, **outputs}
        layouts = self._framings(input_dds) if input_dds else {False}
        framed = layouts.pop() if len(layouts) == 1 else None
        self._reset_recreated_datasets(step)
        writes: list[str] = []
        for ddname, records in outputs.items():
            eff_lrecl = (
                lengths[ddname] or outfil_widths.get(ddname) or main_width or in_lrecl
            )
            written = self._write_output(
                name,
                ddname,
                bindings[ddname],
                records,
                line_sequential=framed,
                lrecl=eff_lrecl,
            )
            if written:
                writes.append(written)
        return StepResult(
            name, program, "utility", "ran", rc=0, reads=reads, writes=writes
        )

    def _note_sort_empty(
        self,
        name: str,
        program: str,
        bindings: dict[str, list[Any]],
        read_bytes: int,
        written: str | None,
        data: bytes,
    ) -> None:
        """Note a SORT that read `read_bytes` (datasets and `DD *` records
        alike) and wrote nothing while a date condition filters it."""
        if program not in SORT_PROGRAMS or not written or data:
            return
        from lucille.mock.jobstream.diagnostics import clock_filter_notes

        try:
            sort_lines = self._control_lines(name, bindings)
        except Exception:  # noqa: BLE001 - diagnostic-only check must not fail step
            logger.debug("cannot read sort lines for diagnostics", exc_info=True)
            sort_lines = []
        self.notes.extend(
            clock_filter_notes(
                name,
                program,
                input_bytes=read_bytes,
                empty_outputs=[written],
                sort_lines=sort_lines,
            )
        )

    def _control_lines(
        self, step_name: str, bindings: dict[str, list[Any]], ddname: str = "SYSIN"
    ) -> list[str]:
        """A utility's control statements: in-stream lines, or the records of
        the dataset (a PDS member such as ``X.CNTL(REPROCT)``) DD *ddname*
        names."""
        lines: list[str] = []
        for dd in bindings.get(ddname) or []:
            if dd.is_dummy:
                continue
            if dd.is_instream:
                lines.extend(dd.instream_lines or [])
                continue
            if not dd.dataset:
                continue
            key = dataset_key(dd.dataset)
            path = self.datasets.get(key)
            if path is None or not path.exists() or key in self.deleted:
                raise UtilityGap(
                    f"control statements dataset {dd.dataset} (DD {ddname}) does not exist"
                )
            lines.extend(
                path.read_bytes().decode("latin-1").replace("\r\n", "\n").split("\n")
            )
        return lines

    def _run_idcams(
        self, name: str, program: str, step: Any, bindings: dict[str, list[Any]]
    ) -> StepResult:
        lines = self._control_lines(name, bindings)
        snapshot = _CatalogSnapshot(self, name)
        restored_ok = True
        try:
            snapshot.backup_recreated(step)
            self._reset_recreated_datasets(step)
            catalog = _StepCatalog(self, name, bindings, on_mutate=snapshot.backup_key)
            rc = Idcams(catalog).run(lines)
        except BaseException:
            restored_ok = False
            snapshot.restore()
            restored_ok = True
            raise
        finally:
            if restored_ok:
                snapshot.cleanup()
        return StepResult(
            name,
            program,
            "utility",
            "ran",
            rc=rc,
            reads=sorted(catalog.reads),
            writes=sorted(catalog.writes),
        )

    def _execute_stub(
        self,
        name: str,
        program: str,
        step: Any,
        bindings: dict[str, list[Any]],
        stub: StubSpec,
    ) -> StepResult:
        snapshot = _CatalogSnapshot(self, name)
        restored_ok = True
        try:
            snapshot.backup_recreated(step)
            self._reset_recreated_datasets(step)
            result = self._run_stub(
                name, program, step, bindings, stub, on_mutate=snapshot.backup_key
            )
        except BaseException:
            restored_ok = False
            snapshot.restore()
            restored_ok = True
            raise
        else:
            if result.status == "gap":
                restored_ok = False
                snapshot.restore()
                restored_ok = True
        finally:
            if restored_ok:
                snapshot.cleanup()
        if result.status != "gap":
            self._apply_dispositions(step, result.status == "ran")
        return result

    def _backup_output_target(
        self,
        on_mutate: Callable[[str], None] | None,
        step_name: str,
        ddname: str,
        cards: list[Any],
    ) -> None:
        if on_mutate is None or not cards or cards[0].is_dummy:
            return
        dd = cards[0]
        if dd.sysout is not None:
            on_mutate(f"SYSOUT.{step_name}.{ddname}")
        elif dd.dataset:
            on_mutate(self.base_of(dataset_key(dd.dataset)))

    def _stage_stub_inputs(
        self,
        name: str,
        bindings: dict[str, list[Any]],
        outputs: dict[str, str],
        result: StepResult,
    ) -> tuple[dict[str, bytes], dict[str, str]]:
        staged: dict[str, bytes] = {}
        unread: dict[str, str] = {}
        for ddname, cards in bindings.items():
            if ddname in outputs or not is_input_dd(cards[0]):
                continue
            path, why = self._input_file(name, ddname, cards, False)
            if path is not None:
                staged[ddname] = path.read_bytes()
                result.reads.extend(dd.dataset for dd in cards if dd.dataset)
            elif why:
                unread[ddname] = why
        return staged, unread

    def _resolve_stub_output_data(
        self,
        program: str,
        ddname: str,
        action: str | None,
        verb: str,
        argument: str,
        staged: dict[str, bytes],
        unread: dict[str, str],
    ) -> tuple[bytes | None, str | None]:
        """Resolve bytes for one stub output action; return ``(data, gap_detail)``."""
        if verb == "copy":
            sources = argument.upper().split()
            missing = [dd for dd in sources if dd not in staged]
            if not sources or missing:
                detail = f"stub {program}: {ddname} = copy {argument}: " + (
                    "; ".join(
                        unread.get(dd, f"the step has no input DD {dd}")
                        for dd in missing
                    )
                    or "no DD named"
                )
                return None, detail
            return b"".join(staged[dd] for dd in sources), None
        if verb == "file":
            path = Path(argument)
            if not path.is_file():
                return (
                    None,
                    f"stub {program}: {ddname} = file {argument}: no such file",
                )
            return path.read_bytes(), None
        if verb == "empty":
            return b"", None
        return (
            None,
            f"stub {program}: {ddname} = {action!r} (use copy DD, empty or file PATH)",
        )

    def _run_stub(
        self,
        name: str,
        program: str,
        step: Any,
        bindings: dict[str, list[Any]],
        stub: StubSpec,
        *,
        on_mutate: Callable[[str], None] | None = None,
    ) -> StepResult:
        """A program with no source, standing in as `stub` says."""
        result = StepResult(
            name, program, "stub", "ran", rc=stub.rc, detail="stubbed (no source)"
        )
        outputs = {dd.upper(): action for dd, action in stub.outputs.items()}
        staged, unread = self._stage_stub_inputs(name, bindings, outputs, result)
        for ddname, cards in bindings.items():
            action = outputs.get(ddname)
            if action is None and (
                cards[0].sysout is not None or not is_output_dd(cards[0])
            ):
                continue
            verb, _, argument = (action or "empty").strip().partition(" ")
            verb, argument = verb.lower(), argument.strip()
            data, gap_detail = self._resolve_stub_output_data(
                program, ddname, action, verb, argument, staged, unread
            )
            if data is None:
                return StepResult(name, program, "stub", "gap", detail=gap_detail)
            self._backup_output_target(on_mutate, name, ddname, cards)
            written = self._write_output(name, ddname, cards, data)
            if written:
                result.writes.append(written)
            if verb == "copy":
                source_cards = bindings[argument.upper().split()[0]]
                if source_cards[0].dataset:
                    key = dataset_key(source_cards[0].dataset)
                    if written and key in self.lrecls and not cards[0].record_length:
                        self.lrecls[written] = self.lrecls[key]
        return result

    def _sortin_lrecl(self, dds: list[Any]) -> int | None:
        """SORTIN's record length: coded on a DD, recorded for its dataset
        by an earlier step, or 80 for in-stream card images (#460)."""
        for dd in dds:
            if dd.record_length:
                return int(dd.record_length)
        for dd in dds:
            lrecl = self._layout_of(dd.dataset)[1] if dd.dataset else None
            if lrecl:
                return lrecl
        staged = [dd for dd in dds if not dd.is_dummy]
        if staged and all(dd.is_instream for dd in staged):
            # In-stream data is always 80-byte card images.
            return 80
        return None

    # -- COBOL steps -------------------------------------------------------

    def _parm(self, source: Path, step: Any) -> list[str] | None:
        """The MOVEs passing the step's `PARM=` to `source`, when it takes
        the one record z/OS passes a main program (`parm_moves`)."""
        if ims_step_info(step) is not None:
            return None
        from lucille.mock.dsl.entry_parameters import entry_parameter_fields

        fields = entry_parameter_fields(
            str(source), [str(p) for p in self.options.copybook_paths]
        )
        if not fields:
            return None
        parm = getattr(step, "parm", None)
        return parm_moves(fields, None if parm is None else str(parm))

    def _plan_step_db(self, name: str, step: Any, raw_cut: str) -> StepDbContext:
        if self.db_state is None:
            return StepDbContext()
        return self.db_state.plan_step(name, step, raw_cut)

    def _apply_step_overrides(
        self,
        name: str,
        program: str,
        text: str,
        db_ctx: StepDbContext,
    ) -> str:
        """Apply explicit `app.toml` mocks, injecting SQL/IMS overrides into real steps."""
        overrides = self.options.mocks.get(program.upper())
        if not overrides:
            return text
        injected: list[tuple[str, list[str]]] = []
        remaining: dict[str, list[str]] = {}
        for header, body in overrides.items():
            if (db_ctx.use_db2 and is_sql_mock_header(header)) or (
                db_ctx.use_ims and is_ims_mock_header(header)
            ):
                injected.append((header, body))
            else:
                remaining[header] = body
        if injected:
            text = _inject_case_mocks(text, injected)
        if remaining:
            text, unused = apply_mocks(text, remaining)
            self.notes.extend(
                f"step {name}: mock {header} is not in {program}'s generated suite; not used"
                for header in unused
            )
        return text

    def _run_cobol(
        self,
        name: str,
        program: str,
        source: Path,
        step: Any,
        bindings: dict[str, list[Any]],
    ) -> StepResult:
        engine = self.options.engine
        if engine is None:
            raise ValueError("JobOptions.engine is required to run a COBOL step")

        step_dir = self.steps_dir / name
        step_dir.mkdir(parents=True, exist_ok=True)
        cut = step_dir / f"{program}.cut"
        log = io.StringIO()
        reals = self._real_subprograms(source)
        generated = engine.generate(
            GenerateSuiteRequest(
                program=str(source),
                output=str(cut),
                force=True,
                seed=self.options.seed,
                copybook_path=[str(path) for path in self.options.copybook_paths],
                real=[str(real) for real in reals],
            ),
            out=log,
        )
        if generated.exit_code != 0 or not cut.is_file():
            return StepResult(
                name,
                program,
                "cobol",
                "gap",
                detail="lu mock generate could not scaffold the step's suite",
                log=log.getvalue(),
            )
        files, problem = self._step_files(name, source, bindings, program, reals)
        if problem is not None:
            return StepResult(
                name, program, "cobol", "gap", detail=problem, log=log.getvalue()
            )
        raw_cut = cut.read_text(encoding="utf-8")
        db_ctx = self._plan_step_db(name, step, raw_cut)
        if db_ctx.gap is not None:
            return StepResult(
                name, program, "cobol", "gap", detail=db_ctx.gap, log=log.getvalue()
            )
        staged_files = _stage_step_inputs(step_dir, files)
        text = step_suite(
            raw_cut,
            staged_files,
            name,
            self._parm(source, step),
            real_sql=db_ctx.use_db2,
            real_ims=db_ctx.use_ims,
        )
        text = self._apply_step_overrides(name, program, text, db_ctx)
        atomic_write.write_text(cut, text, newline="\n")
        trace, coverage = self._trace_files(name, program)
        request = _step_run_request(source, cut, self.options, name, (trace, coverage))
        if (db_ctx.use_db2 or db_ctx.use_ims) and self.db_state is not None:
            request.real_ims = db_ctx.use_ims
            request.prepare_broker = self.db_state.make_prepare_broker(program, db_ctx)
        ran = engine.run(request, out=log)
        result = StepResult(
            name, program, "cobol", "ran", log=_without_trace(log.getvalue())
        )
        _note_trace(result, trace, coverage)
        result.reads = sorted(
            {dd.dataset for f in files if f.reads for dd in f.cards if dd.dataset}
        )
        return self._step_outcome(
            name, step, step_dir, files, source, result, ran, db_ctx
        )

    def _step_outcome(
        self,
        name: str,
        step: Any,
        step_dir: Path,
        files: list[Any],
        source: Path,
        result: StepResult,
        ran: RunSuiteResult,
        db_ctx: StepDbContext | None = None,
    ) -> StepResult:
        """The step's status from its suite's one case: abended, failed
        (a check of the program's own failed), or ran with its return
        code, its outputs saved."""
        outcome = self._classify_step_outcome(name, result, ran, db_ctx)
        if (
            self.db_state is not None
            and db_ctx is not None
            and (db_ctx.use_db2 or db_ctx.use_ims)
        ):
            self.db_state.finalize_step(db_ctx, outcome)
        if outcome.status == "ran":
            self._save_cobol_outputs(name, step, step_dir, files, source, outcome)
        return outcome

    def _classify_step_outcome(
        self,
        name: str,
        result: StepResult,
        ran: RunSuiteResult,
        db_ctx: StepDbContext | None,
    ) -> StepResult:
        ims_task = db_ctx.ims_task if db_ctx is not None else None
        if ims_task is not None and ims_task.abend_code:
            result.status = "abended"
            detail = f"IMS abend {ims_task.abend_code}"
            if ims_task.abend_detail:
                detail += f" ({ims_task.abend_detail})"
            result.detail = detail
            return result
        cases = (ran.report or {}).get("cases") or []
        if ran.report is None:
            result.status = "gap"
            result.detail = _refusal_detail(result.log) or (
                "the step's suite did not run (refused or did not compile; see its log)"
            )
            return result
        if not cases or not ran.cases:
            result.status = "gap"
            result.detail = "the step's suite has no case"
            return result
        case = cases[0]
        if case.get("status") == "crashed":
            result.status = "abended"
            result.detail = str(
                case.get("crashDetail") or "the program ended abnormally"
            )
            return result
        result.rc = _return_code(ran.cases[0].return_code)
        failures = [f.get("message") for f in case.get("failures") or []]
        if failures:
            result.status = "failed"
            result.detail = "; ".join(str(m) for m in failures)[:500]
            return result
        result.log = _log_with_return_code(result.log, name, result.rc)
        return result

    def _save_cobol_outputs(
        self,
        name: str,
        step: Any,
        step_dir: Path,
        files: list[StepFile],
        source: Path,
        result: StepResult,
    ) -> None:
        from lucille.mock.jobstream.diagnostics import clock_filter_notes

        input_bytes = sum(
            f.source.stat().st_size
            for f in files
            if f.reads and f.source is not None and f.source.is_file()
        )
        empty_outputs: list[str] = []
        for spec in files:
            if not spec.writes:
                continue
            saved = step_dir / "out" / spec.file
            if not saved.exists():
                continue
            payload = saved.read_bytes()
            earlier = self._earlier_layout(spec)
            key = self._write_output(
                name,
                spec.ddname,
                spec.cards,
                payload,
                holds_existing=spec.holds_existing,
                line_sequential=spec.line_sequential,
                lrecl=spec.record_length,
                variable=spec.variable,
            )
            if key:
                result.writes.append(key)
                # Appended to records another layout wrote (DISP=MOD, OPEN
                # EXTEND): no one layout names the fields of them all.
                if spec.specs and earlier in (None, spec.specs):
                    self.field_specs[key] = spec.specs
                if not payload:
                    empty_outputs.append(key)
        self._clear_unwritten_new_temps(step, set(result.writes))
        if result.rc == 0:
            self.notes.extend(
                clock_filter_notes(
                    name,
                    result.program or "",
                    input_bytes=input_bytes,
                    empty_outputs=empty_outputs,
                    source_path=source,
                )
            )

    def _earlier_layout(self, spec: StepFile) -> tuple[Any, ...] | None:
        """The field specs of the records a step's output keeps in front of
        its own (DISP=MOD, or a file opened EXTEND or I-O on a dataset that
        holds records): empty when they have no known layout. None when the
        step's records are all the dataset will hold."""
        dd = spec.cards[0]
        if dd.is_dummy or not dd.dataset:
            return None
        key = self.base_of(dataset_key(dd.dataset))
        if not (spec.holds_existing or _disposition(dd)[0] == "MOD"):
            return None
        path = self._dataset_path(key)
        if key in self.deleted or not path.exists() or not path.stat().st_size:
            return None
        return self.field_specs.get(key, ())

    def _trace_files(self, name: str, program: str) -> tuple[Path | None, Path | None]:
        """Where `--trace` puts the step's trace and coverage, or no path."""
        folder = self.options.trace_dir
        if folder is None:
            return None, None
        folder.mkdir(parents=True, exist_ok=True)
        stem = f"{_safe(name)}.{_safe(program)}"
        return folder / f"{stem}.trace.json", folder / f"{stem}.coverage.json"

    def _real_subprograms(self, source: Path) -> list[Path]:
        return real_subprograms(source, self._source_index)

    def _step_files(
        self,
        name: str,
        source: Path,
        bindings: dict[str, list[Any]],
        program: str = "",
        reals: list[Path] | None = None,
    ) -> tuple[list[StepFile], str | None]:
        """The step's real files: every sequential file whose ASSIGN names a
        DD of the step, its input staged. The files of the `reals` (the
        programs it CALLs that run for real) are the step's too: AWS
        CardDemo's CBSTM03A reads its four VSAM files through CBSTM03B."""
        from lucille.cobol import parse_cobol
        from lucille.cobol.api import ProgramLayoutIndex
        from lucille.mock.analysis.dependencies import ddname_of_assign, select_assigns
        from lucille.mock.analysis.mock_surface import analyze
        from lucille.mock.dsl.real_file_suite import plan_real_files
        from lucille.mock.splicer.real_files import diff_specs

        planned: list[tuple[Any, dict[str, Any], Any]] = []
        seen: set[str] = set()
        for index, path in enumerate([source, *(reals or [])]):
            text = read_source(path)
            expanded = _expanded(text, path, self.options.copybook_paths)
            ast = parse_cobol(expanded, filename=path.name).ast
            if ast is None:
                if index == 0:
                    return [], f"step {name}: {path.name} does not parse"
                continue
            plans, _ = plan_real_files(ast, analyze(ast), keyed=True)
            assigns = select_assigns(ast)
            layouts = ProgramLayoutIndex.build(ast)
            for plan in plans:
                # Two programs declaring one file name cannot both be
                # real: a USE REAL FILE names a file, not a program's.
                if plan.file in seen:
                    continue
                seen.add(plan.file)
                planned.append((plan, assigns, layouts))
        files: list[StepFile] = []
        for plan, assigns, layouts in planned:
            ddname = ddname_of_assign(assigns.get(plan.file))
            if ddname is None or ddname not in bindings:
                self.notes.append(
                    f"step {name}: {plan.file} (ASSIGN {assigns.get(plan.file)}) has no DD in the step and stays mocked"
                )
                continue
            spec = StepFile(
                plan.file,
                ddname,
                bindings[ddname],
                plan.reads,
                plan.writes,
                names=set(plan.names),
                opens_existing=plan.opens_existing,
                opens_output=plan.opens_output,
                line_sequential=plan.line_sequential,
                record_length=_record_length(plan),
                keyed=plan.keyed,
                variable=plan.variable,
                # A file with several 01 records or a REDEFINES is planned on
                # its largest record; a difference is named by field only
                # where the record has one fixed layout.
                specs=()
                if plan.variable
                else diff_specs(layouts, plan.file, _record_length(plan)),
            )
            problem = self._stage_step_file(name, program, plan, spec)
            if problem is not None:
                return [], problem
            files.append(spec)
        return files, None

    def _stage_step_file(
        self, name: str, program: str, plan: Any, spec: StepFile
    ) -> str | None:
        # OPEN EXTEND appends after the records already there, whatever
        # the DISP, and OPEN I-O rewrites them: both start from the
        # dataset's current contents, READ or not -- except DISP=NEW, which
        # allocates a fresh dataset and must never stage stale pre-step bytes.
        cards = spec.cards
        if _is_new_dataset_dd(cards):
            if plan.writes:
                return None
            if _has_temp_dataset(cards):
                return f"input dataset {cards[0].dataset} (DD {spec.ddname}) does not exist"
        if plan.keyed and not plan.reads and not plan.opens_existing:
            # A VSAM file the step only loads (OPEN OUTPUT): it starts
            # from the records already there when the cluster has some.
            spec.source, _ = self._keyed_input(
                name, spec.ddname, cards, spec.record_length
            )
            return None
        if plan.reads or plan.opens_existing:
            return self._stage_existing_input(name, program, plan, spec)
        return None

    def _stage_existing_input(
        self, name: str, program: str, plan: Any, spec: StepFile
    ) -> str | None:
        cards = spec.cards
        ddname = spec.ddname
        if plan.keyed:
            staged, why = self._keyed_input(name, ddname, cards, spec.record_length)
        else:
            staged, why = self._input_file(
                name, ddname, cards, plan.line_sequential, spec.record_length
            )
        # Only a file the program reads gets generated records: an
        # EXTEND / I-O file with no dataset yet starts empty.
        if staged is None and self._can_generate_input(plan, cards):
            staged = self._generate_input(dataset_key(cards[0].dataset), plan)
            why = None
        if staged is None and not plan.writes:
            return why
        spec.source = self._with_probe(name, program, ddname, plan, staged)
        return None

    def _can_generate_input(self, plan: Any, cards: list[Any]) -> bool:
        return (
            bool(plan.reads)
            and self.options.generate_inputs
            and len(cards) == 1
            and bool(cards[0].dataset)
            and not _is_temporary(cards[0].dataset)
        )

    def _with_probe(
        self,
        name: str,
        program: str,
        ddname: str,
        plan: Any,
        staged: Path | None,
    ) -> Path | None:
        probe = self.options.probes.get(program.upper(), {}).get(ddname)
        if staged is not None and plan.reads and probe is not None and probe.is_file():
            probed = self.steps_dir / f"{name}.{ddname}.probed"
            probed.write_bytes(staged.read_bytes() + probe.read_bytes())
            return probed
        return staged

    def _generate_input(self, dataset: str, plan: Any) -> Path:
        from lucille.mock.dsl.real_file_suite import encode_rows

        data = encode_rows(
            plan, [{} for _ in range(self.options.input_rows)], self.options.seed
        )
        if self.options.signs == MAINFRAME:
            data = to_mainframe(data, plan.specs, plan.line_sequential)
        kept = self._folder_file(self.options.data, dataset)
        if kept is not None:
            self.options.data.mkdir(parents=True, exist_ok=True)
            kept.write_bytes(data)
        target = self._dataset_path(dataset)
        target.write_bytes(data)
        # A refused name (a gap) kept nothing in the data folder to report.
        if kept is not None:
            self.generated_inputs.append(dataset)
        return target

    # -- the end ------------------------------------------------------------

    def _finish(self) -> list[DatasetResult]:
        results: list[DatasetResult] = []
        expected = self.options.expected
        for key in self.written:
            if _is_temporary(key) or key in self.deleted:
                continue
            path = self.datasets.get(key)
            if path is None or not path.exists():
                continue
            data = path.read_bytes()
            if expected is None:
                results.append(DatasetResult(key, "new"))
                continue
            golden = self._folder_file(expected, key)
            if golden is None:
                continue
            if self.options.record:
                expected.mkdir(parents=True, exist_ok=True)
                golden.write_bytes(data)
                results.append(DatasetResult(key, "recorded"))
                continue
            if not golden.is_file():
                results.append(
                    DatasetResult(
                        key,
                        "missing",
                        detail=f"no expected file {golden.name} (run with --record)",
                    )
                )
                continue
            from lucille.mock.splicer.real_files import compare_file

            difference = compare_file(
                data,
                golden.read_bytes(),
                self._compare_layout(key, data),
            )
            results.append(
                DatasetResult(
                    key, "same" if difference is None else "differs", detail=difference
                )
            )
        if self.db_state is not None:
            results.extend(
                self.db_state.finish_snapshots(
                    expected, self.options.record, DatasetResult
                )
            )
        if expected is not None and expected.is_dir() and not self.options.record:
            produced = {r.name.upper() for r in results}
            for golden in sorted(expected.iterdir()):
                if golden.is_file() and golden.name.upper() not in produced:
                    results.append(
                        DatasetResult(
                            golden.name,
                            "missing",
                            detail="the job did not write it this time",
                        )
                    )
        return results

    def _compare_layout(self, key: str, data: bytes) -> Any:
        """The :class:`FileLayout` for comparing output dataset *key*."""
        from lucille.mock.splicer.real_files import FileLayout

        if self.variable_datasets.get(key) and not self.layouts.get(key):
            return FileLayout("SEQUENTIAL", self.lrecls.get(key), variable=True)
        specs = self.field_specs.get(key, ())
        if self.layouts.get(key, line_framed(data, self.lrecls.get(key))):
            return FileLayout("LINE SEQUENTIAL", None, specs=specs)
        return FileLayout("SEQUENTIAL", self.lrecls.get(key), specs=specs)

    def _carry(self, folder: Path) -> None:
        """Write the job's datasets back to `folder` (see `JobOptions.carry`)."""
        folder.mkdir(parents=True, exist_ok=True)
        existing = {p.name.upper(): p for p in folder.iterdir() if p.is_file()}
        layouts: dict[str, Any] = {}
        meta = folder / CARRY_LAYOUTS
        if meta.is_file():
            with contextlib.suppress(ValueError, OSError):
                layouts = json.loads(meta.read_text(encoding="utf-8"))
        rolled = self._carry_generations(folder, existing)
        for key, path in self.datasets.items():
            if _is_temporary(key) or key.startswith("SYSOUT."):
                continue
            parsed = split_generation(key)
            if parsed is not None and parsed[0] in rolled:
                continue  # written above, moved down a generation
            known = existing.get(key)
            target = known if known is not None else self._folder_file(folder, key)
            if target is None:
                continue
            if key in self.deleted or not path.exists():
                if key in self.deleted:
                    if target.exists():
                        target.unlink()
                    layouts.pop(key, None)
                continue
            if path.resolve() != target.resolve():
                shutil.copyfile(path, target)
            self._update_carried_layout(layouts, key)
        _carry_paths(layouts, self.paths)
        meta.write_text(json.dumps(layouts, indent=1, sort_keys=True), encoding="utf-8")
        if self.db_state is not None:
            self.db_state.carry(folder)

    def _carry_generations(self, folder: Path, existing: dict[str, Path]) -> set[str]:
        """For every GDG this job wrote a generation of, write its
        generations to `folder` as the next job numbers them (`BASE(0)`
        the newest, `BASE(-1)` the one before, ...); the GDG bases done."""
        rolled: set[str] = set()
        for base in self.gdg.written:
            start = self._job_start_generation(base)
            job_start = None if start is None else start.framed(False, None)
            for name, data in self.gdg.carry_files(base, job_start).items():
                target = existing.get(name) or self._folder_file(folder, name)
                if target is not None:
                    target.write_bytes(data)
            rolled.add(base)
        return rolled

    def _update_carried_layout(self, layouts: dict[str, Any], key: str) -> None:
        if key not in self.written and key not in self._metadata_dirty:
            return
        entry: dict[str, Any] = {}
        if key in self.layouts:
            entry["line_sequential"] = self.layouts[key]
        if key in self.variable_datasets:
            entry["variable"] = self.variable_datasets[key]
        if key in self.lrecls:
            entry["lrecl"] = self.lrecls[key]
        if key in self.vsam:
            entry["vsam"] = self.vsam[key].to_dict()
        if entry:
            layouts[key] = entry
        else:
            layouts.pop(key, None)


def _carry_paths(layouts: dict[str, Any], paths: dict[str, str]) -> None:
    """`layouts` with the alternate indexes and paths the job leaves
    (`JobRun.paths`): one it deleted goes."""
    for key in [k for k, entry in layouts.items() if "path_of" in entry]:
        if key not in paths:
            del layouts[key]["path_of"]
            if not layouts[key]:
                del layouts[key]
    for key, target in paths.items():
        layouts.setdefault(key, {})["path_of"] = target


#: The file in a carry folder that keeps, per dataset, how its records are
#: framed and its LRECL, for the next job that reads it.
CARRY_LAYOUTS = ".lucille-mock-layouts.json"


class _CatalogSnapshot:
    """Transactional snapshot of `JobRun` catalog state for a mutating step.

    Backs up files before mutation or reset and restores all pre-step dataset
    bytes and metadata if execution fails or returns a gap.
    """

    def __init__(self, run: JobRun, step_name: str) -> None:
        self._run = run
        self._backup_dir = Path(
            tempfile.mkdtemp(prefix=f"step-backup-{_safe(step_name)}-", dir=run.work)
        )
        self._datasets = dict(run.datasets)
        self._written = dict(run.written)
        self._deleted = set(run.deleted)
        self._layouts = dict(run.layouts)
        self._variable_datasets = dict(getattr(run, "variable_datasets", {}))
        self._lrecls = dict(run.lrecls)
        self._field_specs = dict(run.field_specs)
        self._vsam = dict(run.vsam)
        self._paths = dict(run.paths)
        self._metadata_dirty = set(run._metadata_dirty)
        self._saved: dict[str, Path | None] = {}

    def backup_key(self, key: str) -> None:
        if key in self._saved:
            return
        orig = self._datasets.get(key)
        if orig is not None and orig.exists():
            backup = self._backup_dir / f"{len(self._saved)}.bak"
            shutil.copyfile(orig, backup)
            self._saved[key] = backup
        else:
            self._saved[key] = None

    def backup_recreated(self, step: Any) -> None:
        for dd in step.dd_statements:
            for card in self._run._dd_cards(dd):
                if not card.dataset or card.is_dummy:
                    continue
                if _disposition(card)[0] != "NEW":
                    continue
                key = dataset_key(card.dataset)
                if key in self._deleted or _is_temporary(card.dataset):
                    self.backup_key(key)

    def restore(self) -> None:
        for key, path in self._run.datasets.items():
            if key not in self._datasets and path.exists():
                path.unlink()
        for key, backup in self._saved.items():
            orig = self._datasets.get(key)
            if orig is None:
                continue
            if backup is not None:
                backup.replace(orig)
            elif orig.exists():
                orig.unlink()
        self._run.datasets = self._datasets
        self._run.written = self._written
        self._run.deleted = self._deleted
        self._run.layouts = self._layouts
        self._run.variable_datasets = self._variable_datasets
        self._run.lrecls = self._lrecls
        self._run.field_specs = self._field_specs
        self._run.vsam = self._vsam
        self._run.paths = self._paths
        self._run._metadata_dirty = self._metadata_dirty

    def cleanup(self) -> None:
        shutil.rmtree(self._backup_dir, ignore_errors=True)


class _StepCatalog:
    """`idcams.Catalog` over one IDCAMS step of a `JobRun`."""

    def __init__(
        self,
        run: JobRun,
        step: str,
        bindings: dict[str, list[Any]],
        *,
        on_mutate: Callable[[str], None] | None = None,
    ) -> None:
        self.run = run
        self.step = step
        self.bindings = bindings
        self.vsam = run.vsam
        self.reads: set[str] = set()
        #: See `idcams.Catalog.input_lrecl`.
        self.input_lrecl: int | None = None
        self.writes: set[str] = set()
        self._on_mutate = on_mutate

    def exists(self, dataset: str) -> bool:
        key = dataset_key(dataset)
        return (
            self.run.live(key) or bool(self.run.members(key)) or key in self.run.paths
        )

    def names(self) -> list[str]:
        """Every live dataset, and each library with live members once."""
        live = [key for key in self.run.datasets if self.run.live(key)]
        libraries = {key.split("(", 1)[0] for key in live if "(" in key}
        return live + sorted(libraries - set(live))

    def delete(self, dataset: str) -> None:
        key = dataset_key(dataset)
        if self._on_mutate is not None:
            for name in [key, *self.run.members(key)]:
                self._on_mutate(name)
        self.run.delete_dataset(key)
        self.run.vsam.pop(key, None)
        self.run.paths.pop(key, None)

    def relate(self, name: str, target: str) -> None:
        """See `Idcams._relate`."""
        self.run.paths[dataset_key(name)] = dataset_key(target)

    def metadata_changed(self, dataset: str) -> None:
        """A cluster's definition changed with no record written (an
        alternate index or a path defined over it): the carry still has to
        write the dataset's `vsam` entry, or the next job sees the cluster
        as it was."""
        self.run._metadata_dirty.add(self.run.base_of(dataset_key(dataset)))

    def read_records(self, dataset: str) -> list[bytes]:
        key = self.run.base_of(dataset_key(dataset))
        if not self.run.live(key):
            raise UtilityGap(f"input dataset {dataset} does not exist")
        self.reads.add(key)
        if key in self.run.vsam and self.run.vsam[key].lrecl:
            data = self.run.datasets[key].read_bytes()
            size = self.run.vsam[key].lrecl or 1
            return [data[i : i + size] for i in range(0, len(data), size)]
        return self.run.records_of(key, self.input_lrecl)

    def store(self, dataset: str, records: list[bytes], cluster: VsamCluster) -> None:
        key = dataset_key(dataset)
        if self._on_mutate is not None:
            self._on_mutate(key)
        path = self.run._dataset_path(key)
        path.write_bytes(b"".join(records))
        self.run.deleted.discard(key)
        # the records are no longer the COBOL writer's: compare them by bytes
        self.run.field_specs.pop(key, None)
        self.run.vsam[key] = cluster
        self.run.layouts[key] = False
        if cluster.lrecl:
            self.run.lrecls[key] = cluster.lrecl
        self.run.written[key] = None
        self.writes.add(key)

    def _cards(self, ddname: str) -> list[Any]:
        cards = self.bindings.get(ddname.upper())
        if not cards:
            raise UtilityGap(f"IDCAMS names DD {ddname}, which the step does not code")
        return cards

    def dd_dataset(self, ddname: str) -> str:
        cards = self._cards(ddname)
        if len(cards) != 1 or not cards[0].dataset:
            raise UtilityGap(f"IDCAMS output DD {ddname} names no single dataset")
        return self.run.base_of(dataset_key(cards[0].dataset))

    def dd_records(self, ddname: str) -> tuple[str, list[bytes]]:
        records: list[bytes] = []
        names: list[str] = []
        for dd in self._cards(ddname):
            if dd.is_dummy:
                continue
            if dd.is_instream:
                records += [
                    line.rstrip("\n").encode("latin-1")
                    for line in dd.instream_lines or []
                ]
                continue
            if not dd.dataset:
                raise UtilityGap(f"IDCAMS input DD {ddname} names no dataset")
            if not self.exists(dd.dataset):
                raise UtilityGap(
                    f"input dataset {dd.dataset} (DD {ddname}) does not exist"
                )
            records += self.read_records(dd.dataset)
            names.append(dataset_key(dd.dataset))
        return (names[0] if names else ddname), records

    def dd_exists(self, ddname: str) -> bool:
        """Whether every dataset the DD names exists; a DUMMY or instream
        card names none."""
        for dd in self._cards(ddname):
            if dd.is_dummy or dd.is_instream:
                continue
            if not dd.dataset:
                raise UtilityGap(f"IDCAMS input DD {ddname} names no dataset")
            if not self.exists(dd.dataset):
                return False
        return True

    def dd_write(self, ddname: str, records: list[bytes], replace: bool) -> str:
        cards = self._cards(ddname)
        if self._on_mutate is not None and not cards[0].is_dummy and cards[0].dataset:
            self._on_mutate(self.run.base_of(dataset_key(cards[0].dataset)))
        lrecl = cards[0].record_length
        if not lrecl:
            lengths = {len(r) for r in records}
            lrecl = lengths.pop() if len(lengths) == 1 else None
        if lrecl:
            data = b"".join(r[:lrecl].ljust(lrecl, b" ") for r in records)
            framed = False
        else:
            data = b"".join(r.rstrip(b" ") + b"\n" for r in records)
            framed = True
        key = self.run._write_output(
            self.step,
            ddname.upper(),
            cards,
            data,
            line_sequential=framed,
            lrecl=lrecl,
            variable=False,
        )
        if key:
            self.writes.add(key)
        return key or ""


def _dd_recfm_variable(dd: Any) -> bool | None:
    """True when *dd* codes ``RECFM=V*`` (VB/V/VBA/VBS/...), False for
    ``F*``/``U*``, None when no RECFM is coded."""
    dcb = getattr(dd, "dcb", None)
    recfm = getattr(dcb, "recfm", None) if dcb is not None else None
    if not recfm:
        return None
    text = str(recfm).strip().upper()
    if text.startswith("V"):
        return True
    if text.startswith(("F", "U")):
        return False
    return None


def _resolve_variable(dd: Any, variable: bool | None) -> bool | None:
    """Combine writer-reported *variable* with *dd*'s ``RECFM``."""
    dd_var = _dd_recfm_variable(dd)
    if variable is True or dd_var is True:
        return True
    if variable is False or dd_var is False:
        return False
    return None


def _is_new_dataset_dd(cards: list[Any]) -> bool:
    """Whether `cards` allocates a new dataset (DISP=NEW)."""
    return bool(cards) and all(
        bool(card.dataset) and not card.is_dummy and _disposition(card)[0] == "NEW"
        for card in cards
    )


def _has_temp_dataset(cards: list[Any]) -> bool:
    return any(_is_temporary(card.dataset) for card in cards if card.dataset)


def is_output_dd(dd: Any) -> bool:
    """A DD a step writes: a dataset coded NEW or MOD, or SYSOUT."""
    if dd.is_dummy or dd.is_instream:
        return False
    if dd.sysout is not None:
        return True
    if not dd.dataset:
        return False
    return _disposition(dd)[0] in ("NEW", "MOD")


def is_input_dd(dd: Any) -> bool:
    """A DD a step reads: in-stream data, or a dataset coded OLD or SHR."""
    if dd.is_dummy or dd.sysout is not None:
        return False
    if dd.is_instream:
        return True
    return bool(dd.dataset) and _disposition(dd)[0] in ("OLD", "SHR")


#: The launchers whose program is mocked away: TSO batch (a DB2 program runs
#: under one, named by its commands) and the IMS region controller (a batch
#: region's PARM names the program; DL/I is mocked like DB2). The launcher
#: rules themselves are lucille.jcl's (`launched_programs`).
LAUNCHERS = TSO_LAUNCHERS | IMS_LAUNCHERS


def launched_program(step: Any) -> str:
    """The program a step runs: `PGM=`, or for a TSO launcher whose SYSTSIN
    runs exactly one program (`DSN SYSTEM(..)` / `RUN PROGRAM(X)`), or an IMS
    batch region (`PGM=DFSRRC00,PARM='DLI,X,PSB'`), that program -- DB2 and
    DL/I are mocked, so the launcher itself has nothing to do."""
    program = (step.program or "").upper()
    if program not in LAUNCHERS:
        return program
    launched: list[str] = []
    if hasattr(step, "launched"):
        # The program a DB2 or DL/I mock stands behind: a TSO `RUN
        # PROGRAM(X)` or an IMS region's PARM program, not a TSO `CALL`
        # of a utility beside it.
        launched = [p.name for p in step.launched() if p.via in ("RUN PROGRAM", "PARM")]
    elif hasattr(step, "effective_programs"):
        launched = [p.upper() for p in step.effective_programs() if p]
    if len(launched) == 1:
        return launched[0]
    return program


def _expanded_after(steps: list[Any], index: int) -> bool:
    """Whether the EXEC PROC at `index` was expanded: the steps it produced
    follow it, named `invocation.procstep`."""
    if index + 1 >= len(steps):
        return False
    prefix = f"{(steps[index].name or '').upper()}."
    return (steps[index + 1].name or "").upper().startswith(prefix)


_MOCK_HEADER_RE = re.compile(r"^MOCK\s+(?P<header>.+?)\s*$", re.IGNORECASE)


def mock_header(text: str) -> str:
    """A MOCK's identity, spaces collapsed: `SQL "SELECT A"` for the line
    `MOCK SQL "SELECT A"`."""
    return re.sub(r"\s+", " ", text.strip())


def apply_mocks(
    cut_text: str, overrides: dict[str, list[str]]
) -> tuple[str, list[str]]:
    """`cut_text` with the body of each MOCK named in `overrides` replaced;
    the override headers no MOCK matched."""
    wanted = {mock_header(h).upper(): body for h, body in overrides.items()}
    used: set[str] = set()
    out: list[str] = []
    replacing = False
    for line in cut_text.split("\n"):
        stripped = line.strip()
        if replacing:
            if re.match(r"^END-MOCK\.?$", stripped, re.IGNORECASE):
                replacing = False
                out.append(line)
            continue
        match = _MOCK_HEADER_RE.match(stripped)
        if match is not None:
            key = mock_header(match.group("header")).upper()
            if key in wanted:
                indent = line[: len(line) - len(line.lstrip())]
                out.append(line)
                out.extend(f"{indent}    {body}" for body in wanted[key])
                used.add(key)
                replacing = True
                continue
        out.append(line)
    unused = [h for h in overrides if mock_header(h).upper() not in used]
    return "\n".join(out), unused


@dataclass
class StepFile:
    file: str
    ddname: str
    cards: list[Any]
    reads: bool
    writes: bool
    source: Path | None = None
    #: The file and its record names (upper case): the MOCK keys to drop.
    names: set[str] = field(default_factory=set)
    #: Opened EXTEND or I-O: what the step saves already holds the staged
    #: records, so DISP=MOD must not prepend them again.
    opens_existing: bool = False
    #: Also opened OUTPUT, which truncates the staged records: under
    #: DISP=MOD (where OPEN OUTPUT appends on z/OS) they are prepended again.
    opens_output: bool = False
    #: The program's ORGANIZATION is LINE SEQUENTIAL.
    line_sequential: bool = False
    #: The record's length from the program's FD (None: line sequential,
    #: or the layout could not be measured).
    record_length: int | None = None

    #: An INDEXED file on a VSAM dataset: staged and saved whole, as
    #: fixed-length records in key order.
    keyed: bool = False
    #: A variable-length sequential (VB/RDW) FD.
    variable: bool = False
    #: Byte-complete FieldSpec layout of the file's record (for semantic diffs).
    specs: tuple[Any, ...] = ()

    @property
    def holds_existing(self) -> bool:
        """What the step saves already starts with the dataset's records."""
        if self.keyed:
            return True
        return self.opens_existing and not self.opens_output and self.source is not None


_BINARY_USAGES = ("COMP", "COMP-4", "COMP-5", "BINARY", "COMPUTATIONAL")
_MOVE_TO_RE = re.compile(r"MOVE\s+.+\s+TO\s+([A-Za-z0-9-]+)", re.IGNORECASE)


def _literal(text: str) -> str | None:
    """`text` as a suite literal, or None when it holds both quote marks."""
    if '"' not in text:
        return f'"{text}"'
    return f"'{text}'" if "'" not in text else None


def _parm_slice(spec: Any, text: str) -> str | None:
    """The MOVE operand giving `spec` its part of the PARM text."""
    if str(getattr(spec.category, "value", spec.category)) == "numeric":
        return text.strip() if text.strip().isdigit() else "0"
    return _literal(text.ljust(spec.size)[: spec.size])


def parm_moves(fields: list[Any], parm: str | None) -> list[str] | None:
    """The MOVEs that give a main program the step's `PARM=` the way z/OS
    passes it: one USING record, a halfword binary length then the text
    (`fields`: its elementary items in order). A step with no PARM passes
    length 0. None when the record is not of that shape or the text cannot
    be written as a literal: the generated values stay."""
    if len(fields) < 2 or len({spec.path[0] for spec in fields}) != 1:
        return None
    length, rest = fields[0], fields[1:]
    if (
        str(length.usage).upper() not in _BINARY_USAGES
        or (length.total_digits or 0) > 4
        or any(spec.subscripts or spec.redefines for spec in fields)
    ):
        return None
    text = parm or ""
    moves = [f"    MOVE {len(text)} TO {length.name}"]
    at = 0
    for spec in rest:
        value = _parm_slice(spec, text[at : at + spec.size])
        if value is None:
            return None
        moves.append(f"    MOVE {value} TO {spec.name}")
        at += spec.size
    return moves


def _left_out(line: str, parm: list[str] | None) -> bool:
    """A line of the generated suite the step's suite drops: a check, or a
    generated value of an item `parm` sets."""
    stripped = line.strip()
    if stripped.upper().startswith(("VERIFY", "EXPECT", "*> STUB", "*> VERIFY")):
        return True
    match = _MOVE_TO_RE.match(stripped)
    if match is None or not parm:
        return False
    names = {move.rsplit(" ", 1)[1].upper() for move in parm}
    return match.group(1).upper() in names


def _stage_step_inputs(step_dir: Path, files: list[StepFile]) -> list[StepFile]:
    """Copy step input fixtures into ``step_dir/in/`` so the generated suite
    references only paths inside ``cut_path.parent``."""
    in_dir = step_dir / "in"
    staged: list[StepFile] = []
    for spec in files:
        if spec.source is None:
            staged.append(spec)
            continue
        in_dir.mkdir(parents=True, exist_ok=True)
        dest = in_dir / spec.file
        if spec.source.is_dir():
            shutil.copytree(spec.source, dest, dirs_exist_ok=True)
        else:
            shutil.copy2(spec.source, dest)
        staged.append(replace(spec, source=Path("in") / spec.file))
    return staged


def _drop_generated_mock(stripped: str, real_sql: bool, real_ims: bool) -> bool:
    """Whether a generated non-file MOCK block is replaced by real DB2 or IMS."""
    header = stripped[len("MOCK ") :].strip()
    return (real_sql and is_sql_mock_header(header)) or (
        real_ims and is_ims_mock_header(header)
    )


def _perform_directives(
    files: list[StepFile],
    parm: list[str] | None,
    perform_line: str,
    real_sql: bool,
) -> list[str]:
    """Emit PARM moves, USE REAL SQL/FILE, PERFORM, and SAVE FILE lines."""
    block: list[str] = list(parm or [])
    if real_sql:
        block.append("    USE REAL SQL")
    for spec in files:
        if spec.source is not None:
            block.append(
                f'    USE REAL FILE {spec.file} FROM "{spec.source.as_posix()}"'
            )
        else:
            block.append(f"    USE REAL FILE {spec.file}")
    block.append(perform_line)
    for spec in files:
        if spec.writes:
            block.append(f'    SAVE FILE {spec.file} TO "out/{spec.file}"')
    return block


def _inject_case_mocks(cut_text: str, mocks: list[tuple[str, list[str]]]) -> str:
    """Insert explicit `MOCK <header> ... END-MOCK` blocks into the step's case
    right before its first `PERFORM` (so hybrid SQL/IMS overrides win)."""
    block: list[str] = []
    for header, body in mocks:
        block.append(f"    MOCK {mock_header(header)}")
        block.extend(f"        {line}" for line in body)
        block.append("    END-MOCK")
    out: list[str] = []
    inserted = False
    for line in cut_text.split("\n"):
        if not inserted and line.strip().upper().startswith("PERFORM "):
            out.extend(block)
            inserted = True
        out.append(line)
    if not inserted:
        out.extend(block)
    return "\n".join(out)


def _refusal_detail(log: str) -> str | None:
    """First `refused (...)` diagnostic in a step suite log, if any."""
    for line in log.split("\n"):
        stripped = line.strip()
        if "refused (" in stripped:
            return stripped[:500]
    return None


def _step_suite_mock_open(
    stripped: str,
    names: set[str],
    real_sql: bool,
    real_ims: bool,
    mock_re: re.Pattern[str],
) -> tuple[bool, bool]:
    """Return ``(opened_mock, should_skip)`` for *stripped*."""
    match = mock_re.match(stripped)
    if match is not None:
        return True, match.group("key").upper() in names
    if stripped.upper().startswith("MOCK "):
        return True, _drop_generated_mock(stripped, real_sql, real_ims)
    return False, False


def _step_suite_in_mock(
    line: str,
    stripped: str,
    in_case: int,
    skipping: bool,
    end_mock_re: re.Pattern[str],
    out: list[str],
) -> tuple[bool, bool]:
    """Process one line while inside a MOCK block; return ``(in_mock, skipping)``."""
    in_mock = True
    if end_mock_re.match(stripped):
        in_mock = False
        if skipping:
            return False, False
    if not skipping and in_case <= 1:
        out.append(line)
    return in_mock, skipping


def step_suite(
    cut_text: str,
    files: list[StepFile],
    step: str,
    parm: list[str] | None = None,
    *,
    real_sql: bool = False,
    real_ims: bool = False,
) -> str:
    """The generated suite reduced to the step's run: its first case, the
    mocks of its non-file boundaries kept, every real file declared, the
    outputs saved, and the RETURN-CODE read back through an EXPECT. `parm`
    (`parm_moves`) replaces the generated values of the USING record.
    When *real_sql* or *real_ims* is True, generated placeholder SQL or
    IMS CALL mocks are dropped and `USE REAL SQL` is emitted when needed."""
    from lucille.mock.dsl.real_file_suite import _END_MOCK_RE, _MOCK_RE, _TESTCASE_RE

    names = {name for f in files for name in (f.names or {f.file})}

    out: list[str] = []
    in_case = 0
    skipping = False
    in_mock = False
    perform_seen = False
    for line in cut_text.split("\n"):
        stripped = line.strip()
        if in_mock:
            in_mock, skipping = _step_suite_in_mock(
                line, stripped, in_case, skipping, _END_MOCK_RE, out
            )
            continue
        if _TESTCASE_RE.match(stripped):
            in_case += 1
            if in_case == 1:
                out.append(f'TESTCASE "step {step}"')
            continue
        if in_case > 1:
            continue
        opened, skip_mock = _step_suite_mock_open(
            stripped, names, real_sql, real_ims, _MOCK_RE
        )
        if opened:
            in_mock, skipping = True, skip_mock
            if not skipping:
                out.append(line)
            continue
        if _left_out(line, None if perform_seen or in_case != 1 else parm):
            continue
        if (
            stripped.upper().startswith("PERFORM ")
            and in_case == 1
            and not perform_seen
        ):
            perform_seen = True
            out.extend(_perform_directives(files, parm, line, real_sql))
            continue
        out.append(line)
    return "\n".join(out).rstrip("\n") + "\n"


def _record_length(plan: Any) -> int | None:
    """The length of a fixed-length file's record, measured by encoding one
    record of the plan's layout."""
    if plan.line_sequential or not plan.specs:
        return None
    from lucille.mock.dsl.real_file_suite import encode_rows

    try:
        return len(encode_rows(plan, [{}], 0)) or None
    except Exception:  # noqa: BLE001 - an unmeasurable layout leaves it unknown
        logger.debug("cannot measure a record layout", exc_info=True)
        return None


def index_sources(folders: list[Path]) -> dict[str, Path]:
    """PROGRAM-ID (and file stem), upper case -> source, over `folders`
    (each a folder searched recursively, or one file). An earlier folder
    wins a name."""
    index: dict[str, Path] = {}
    for folder in folders:
        for path in iter_sources([folder], SOURCE_SUFFIXES):
            if path.suffix.lower() not in SOURCE_SUFFIXES or not path.is_file():
                continue
            index.setdefault(path.stem.upper(), path)
            program_id = _program_id(path)
            if program_id:
                index.setdefault(program_id.upper(), path)
    return index


def real_subprograms(source: Path, index: dict[str, Path]) -> list[Path]:
    """Sources of the programs `source` CALLs statically that `index`
    holds (they run for real), transitively."""
    found: dict[str, Path] = {}
    pending = [source]
    while pending:
        current = pending.pop()
        for target in _static_calls(current):
            path = index.get(target.upper())
            if path is None or path == source or target in found:
                continue
            found[target] = path
            pending.append(path)
    return list(found.values())


def _return_code(displayed: str | None) -> int:
    """The step's return code from its case's `RC` marker (the
    RETURN-CODE as DISPLAYed, e.g. `+000000004`); 0 when it printed
    none."""
    digits = re.sub(r"[^0-9-]", "", displayed or "")
    try:
        return int(digits) if digits not in ("", "-") else 0
    except ValueError:
        return 0


def _log_with_return_code(log: str, step: str, rc: int | None) -> str:
    """The step's log saying what return code the program ended with, in
    place of its suite's pass line: the job's COND and IF decide what a
    return code means, so 4 is neither a pass nor a failure."""
    if not rc:
        return log
    case_line = re.compile(rf"^\[(PASS|FAIL)\] step {re.escape(step)}(\s|$)")
    out: list[str] = []
    for line in log.split("\n"):
        stripped = line.strip()
        if case_line.match(stripped):
            out.append(f"  [RC {rc}] step {step}")
        elif stripped.startswith("expected RETURN-CODE = 0, got"):
            continue
        elif re.match(r"^1 run, [01] failed\b", stripped):
            out.append(f"1 run, return code {rc}")
        else:
            out.append(line)
    return "\n".join(out)


def _step_run_request(
    source: Path,
    cut: Path,
    options: JobOptions,
    name: str,
    traced: tuple[Path | None, Path | None],
) -> RunSuiteRequest:
    """The `lu mock run` a COBOL step is: its one case (`step_suite`),
    its return code reported, and with `--trace` that case's trace and
    branch coverage written to `traced`."""
    trace, coverage = traced
    request = RunSuiteRequest(
        program=str(source),
        cut=str(cut),
        timeout=options.timeout,
        copybook_path=[str(path) for path in options.copybook_paths],
        signs=options.signs,
        return_codes=True,
    )
    if trace is not None and coverage is not None:
        request.case = [f"step {name}"]
        request.trace_json = str(trace)
        request.branch_coverage = str(coverage)
    return request


def _whole_records(data: bytes, length: int) -> bool:
    """Whether `data` is unframed records of `length` bytes."""
    return bool(data) and b"\n" not in data and len(data) % length == 0


def _note_trace(result: StepResult, trace: Path | None, coverage: Path | None) -> None:
    if trace is not None and trace.is_file():
        result.trace = str(trace)
    if coverage is not None and coverage.is_file():
        result.coverage = str(coverage)


_TRACE_HEADING = "Execution trace for case:"


def _without_trace(log: str) -> str:
    """The step's log without the trace `lu mock run --trace-json` also
    prints: the file holds it, and the log keeps its last lines only."""
    at = log.find(_TRACE_HEADING)
    return log if at < 0 else log[:at] + "(execution trace: see the trace file)\n"


def _program_id(path: Path) -> str | None:
    try:
        text = read_source(path)
    except OSError:
        return None
    match = re.search(
        r"PROGRAM-ID\.?\s+['\"]?([A-Za-z0-9][A-Za-z0-9-]*)", text, re.IGNORECASE
    )
    return match.group(1).upper() if match else None


def _static_calls(path: Path) -> list[str]:
    try:
        text = read_source(path)
    except OSError:
        return []
    lines = [
        indicator_and_code_area(line)
        for line in text.splitlines()
        if len(line) > 6 and not is_fixed_comment_line(line)
    ]
    body = "\n".join(lines)
    return sorted(
        {
            m.upper()
            for m in re.findall(
                r"\bCALL\s+['\"]([A-Za-z0-9][A-Za-z0-9-]*)['\"]", body, re.IGNORECASE
            )
        }
    )


def _expanded(text: str, source: Path, copybook_paths: list[str]) -> str:
    if not re.search(r"\bCOPY\b", text, re.IGNORECASE):
        return text
    try:
        from lucille.cobol.api import expand_copybooks

        paths = [str(p) for p in copybook_paths] or [str(source.parent)]
        expansion = expand_copybooks(text, copybook_paths=paths)
        expanded = getattr(expansion, "expanded_source", None)
        if expanded is None and isinstance(expansion, tuple):
            expanded = expansion[0]
        return str(expanded or text)
    except Exception:  # noqa: BLE001 - the parse below reports what is missing
        logger.debug("cannot expand the copybooks of %s", source, exc_info=True)
        return text


def _conditions(step: Any) -> list[str | None]:
    """What must allow `step` to run, in the order z/OS decides it: the
    enclosing IF/ELSE (`JobStep.if_condition`), then the step's own `COND=`
    (`JobStep.cond`). lu cobol 4.0 keeps the two apart (#896); its
    `condition` holds only the `COND=` when both are coded, so reading it
    alone would run both branches of the IF. A step object without the two
    fields (a hand-built one) is decided by `condition` alone."""
    if_condition = getattr(step, "if_condition", None)
    cond = getattr(step, "cond", None)
    if if_condition is None and cond is None:
        return [step.condition]
    return [c for c in (if_condition, cond) if c is not None]


def _verdict(
    steps: list[StepResult],
    datasets: list[dict[str, Any]],
    gaps: list[str],
    record: bool,
) -> str:
    if gaps or any(s.status in ("gap", "abended") for s in steps):
        return "incomplete"
    if any(s.status == "failed" for s in steps):
        return "failed"
    if record:
        return "recorded"
    if any(d["status"] in ("differs", "missing") for d in datasets):
        return "failed"
    if any(d["status"] == "new" for d in datasets):
        return "incomplete"
    return "passed"


PATH_VERSION = 1


def execution_path(jobs: list[dict[str, Any]], folder: Path) -> dict[str, Any]:
    """Every step of `jobs` (job reports) in the order it ran, with the
    trace and coverage file of each COBOL step, named from `folder`: what
    `--trace` writes there as `path.json`."""
    steps = []
    for job in jobs:
        for step in job.get("steps", []):
            entry: dict[str, Any] = {
                "job": job.get("name") or job.get("job"),
                "step": step.get("name"),
                "program": step.get("program"),
                "kind": step.get("kind"),
                "status": step.get("status"),
                "rc": step.get("rc"),
            }
            for key in ("trace", "coverage"):
                if step.get(key):
                    entry[key] = _relative(Path(step[key]), folder)
            steps.append(entry)
    return {"version": PATH_VERSION, "steps": steps}


def _relative(path: Path, folder: Path) -> str:
    try:
        return path.relative_to(folder).as_posix()
    except ValueError:
        return str(path)


def write_execution_path(folder: Path, jobs: list[dict[str, Any]]) -> Path:
    """Write `folder/path.json` and, from it and the trace files it names,
    the pages to read: `folder/index.html` with each traced program's
    source, the lines that ran marked (`source_view`), and `folder/path.md`
    (`path_report`). The JSON file's path."""
    from lucille.mock.jobstream.path_report import write_readable_path
    from lucille.mock.jobstream.source_view import write_source_views

    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "path.json"
    steps = execution_path(jobs, folder)
    # Before path.json: each step that got a page names it as `source`.
    write_source_views(folder, steps)
    path.write_text(json.dumps(steps, indent=2) + "\n", encoding="utf-8")
    write_readable_path(folder, steps)
    return path


def readable_path_of(execution_path: str) -> str:
    """The readable page written beside the `path.json` a report names."""
    return str(Path(execution_path).with_suffix(".md"))


def source_view_of(execution_path: str) -> str:
    """The index of the source pages written beside that `path.json`."""
    return str(Path(execution_path).with_name("index.html"))


def run_job_stream(options: JobOptions) -> dict[str, Any]:
    """Run the job; its report (see the module docstring)."""
    return JobRun(options).run()


def format_job_console(report: dict[str, Any]) -> str:
    lines = [
        f"JOB {report.get('job') or '?'} ({report.get('jcl')}): {report.get('verdict')}"
    ]
    for step in report.get("steps", []):
        rc = "" if step.get("rc") is None else f" RC={step['rc']}"
        detail = f" -- {step['detail']}" if step.get("detail") else ""
        lines.append(
            f"  step {step['name']:<8} {str(step.get('program') or ''):<9} {step['status']}{rc}{detail}"
        )
    for dataset in report.get("datasets", []):
        detail = f" -- {dataset['detail']}" if dataset.get("detail") else ""
        lines.append(f"  dataset {dataset['name']}: {dataset['status']}{detail}")
    for gap in report.get("gaps", []):
        lines.append(f"  gap: {gap}")
    for note in report.get("notes", []):
        lines.append(f"  note: {note}")
    for generated in report.get("generated_inputs", []):
        lines.append(f"  generated input dataset: {generated}")
    if report.get("execution_path"):
        readable = readable_path_of(report["execution_path"])
        lines.append(f"  execution path: {readable} (steps: path.json beside it)")
        lines.append(
            f"  lines that ran, on the source: {source_view_of(report['execution_path'])}"
        )
    return "\n".join(lines)
