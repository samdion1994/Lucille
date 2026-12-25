"""`lu mock app`: map a whole batch application and run it end to end.

`lu mock job` runs one job. An application module is dozens of jobs that
hand datasets to each other, over programs some of which have no source
here and resources (DB2, CICS, MQ, called programs) that do not exist off
the mainframe. Two steps:

* `init` (:func:`map_application`, :func:`write_app_toml`) finds every job,
  PROC library, program and copybook folder under a root; reads each job
  with lu jcl (PROCs and INCLUDEs expanded, symbols resolved); orders
  the jobs so that each runs after the jobs that write the datasets it
  reads; lists the datasets that come from outside the module; and writes
  every mock the run needs into one editable `app.toml`: per program the
  DB2 tables it uses and the body of each SQL / CICS / DLI / CALL / MQ /
  ACCEPT mock (`lu mock generate`'s placeholders, seeded), and a stub for
  each step program with no source (what it writes to each output DD).
* `run` (:func:`run_application`) runs the jobs in that order through one
  catalog of datasets (`JobOptions.carry`), each with the app's mocks and
  stubs. `--record` writes every dataset each job wrote under
  `expected/<JOB>/`, and generates the outside inputs that are missing
  (saved in the inputs folder, so later runs read the same records); a
  later run compares, and names the first job whose output changed.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import shutil
import tempfile
import tomllib
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lucille.cobol.api import COPYBOOK_SUFFIXES as COBOL_COPYBOOK_SUFFIXES
from lucille.cobol.api import SOURCE_SUFFIXES as COBOL_SOURCE_SUFFIXES
from lucille.core.lines import split_source_lines
from lucille.core.source_io import read_source
from lucille.jcl.api import has_job_card
from lucille.mock.engine.generate_suite import GenerateSuiteRequest
from lucille.mock.engine.suite_engine import SuiteEngine
from lucille.mock.jobstream.db_state import (
    CARRY_INTERNAL_NAMES,
    db2_table_access,
    discover_db_definitions,
    ims_psb_access,
    ims_step_info,
    is_ims_mock_header,
    is_sql_mock_header,
    load_psbs,
)
from lucille.mock.jobstream.idcams import (
    IDCAMS_PROGRAMS,
    join_commands,
    operands,
    tokens,
)
from lucille.mock.jobstream.real_data import (
    CONVERTED,
    CONVERTED_LAYOUT,
    FROM_FILE,
    REFUSED,
    REFUSED_DECODE,
    REFUSED_VIEW,
    RealInputResult,
    convert_real_input,
    find_data_file,
    normalize_signs,
)
from lucille.mock.jobstream.runner import (
    JobOptions,
    StubSpec,
    _disposition,
    _expanded,
    _is_temporary,
    catalog_file,
    dataset_key,
    index_sources,
    is_input_dd,
    is_output_dd,
    launched_program,
    mock_header,
    readable_path_of,
    real_subprograms,
    run_job_stream,
    source_view_of,
    write_execution_path,
)
from lucille.mock.jobstream.signs import MAINFRAME, NATIVE, SIGN_MODES
from lucille.mock.jobstream.utilities import (
    COPY_PROGRAMS,
    NOOP_PROGRAMS,
    SORT_PROGRAMS,
)

if TYPE_CHECKING:
    from lucille.mock.jobstream.datasets import WrittenDataset

logger = logging.getLogger(__name__)

APP_REPORT_VERSION = 1
APP_FILE = "app.toml"

_JCL_SUFFIXES = {".jcl", ".prc", ".proc", ".jcls", ".cntl"}
_COBOL_SUFFIXES = frozenset(COBOL_SOURCE_SUFFIXES)
_COPYBOOK_SUFFIXES = frozenset({*COBOL_COPYBOOK_SUFFIXES, ".cbk", ".dcl"})
#: MOCK categories that stand for a resource outside the program (the file
#: ones are the job's datasets, staged for real).
_RESOURCE_CATEGORIES = ("SQL", "CICS", "DLI", "CALL", "MQ", "ACCEPT")
_MOCK_LINE_RE = re.compile(r"^MOCK\s+(?P<cat>[A-Z-]+)\s+(?P<rest>.*)$", re.IGNORECASE)
#: DDs a step's launcher or the system reads, never the program's files:
#: load libraries, and the IMS region's own libraries and log.
SYSTEM_DDS = frozenset(
    {
        "STEPLIB",
        "JOBLIB",
        "IMS",
        "DFSRESLB",
        "IMSACB",
        "DFSVSAMP",
        "IEFRDER",
        "IMSLOGR",
        "DBDLIB",
        "PSBLIB",
    }
)
_SKIP_DIRS = {".git", ".lucille", ".mockymock", "__pycache__", "node_modules", ".venv"}


# -- the map ---------------------------------------------------------------


@dataclass
class AppJob:
    name: str
    jcl: Path
    #: Jobs that write a dataset this one reads (run before it).
    after: list[str] = field(default_factory=list)
    #: Datasets it reads that it did not write first.
    reads: list[str] = field(default_factory=list)
    writes: list[str] = field(default_factory=list)
    #: `JOB.STEP` -> its program, in step order.
    steps: list[tuple[str, str]] = field(default_factory=list)
    #: DB2 tables (`DB2.<TABLE>`) and IMS DBDs (`IMS.<DBD>`) read/written.
    db_reads: list[str] = field(default_factory=list)
    db_writes: list[str] = field(default_factory=list)


@dataclass
class AppInput:
    dataset: str
    #: `JOB.STEP (PROGRAM DD)` of each step that reads it.
    read_by: list[str] = field(default_factory=list)
    #: How `run --record` makes it when the inputs folder has no file:
    #: `layout` (from the record layout of the COBOL program that reads it
    #: first) or `lines` (numbered placeholder lines, for a utility or stub).
    generate: str = "layout"
    lrecl: int | None = None
    view: str | None = None
    #: SHA-256 of the file `app init` wrote for it in the inputs folder.
    #: A later `init --force` rewrites or removes that file only while it
    #: still has this digest: one the user changed or put there is theirs.
    sha256: str | None = None
    #: That file was written with `--mask-pii`.
    masked: bool = False


@dataclass
class AppProgram:
    name: str
    source: Path
    steps: list[str] = field(default_factory=list)
    db2_tables: list[str] = field(default_factory=list)
    ims_databases: list[str] = field(default_factory=list)
    #: (MOCK header, body lines) for each resource the program reaches.
    mocks: list[tuple[str, list[str]]] = field(default_factory=list)
    #: DD -> a file of records appended to what the program reads through
    #: it in every run (see `write_probes`).
    probes: dict[str, Path] = field(default_factory=dict)


@dataclass
class AppStub:
    program: str
    steps: list[str] = field(default_factory=list)
    rc: int = 0
    outputs: dict[str, str] = field(default_factory=dict)
    #: Stands for the listed steps only (a utility step the run cannot
    #: emulate); otherwise for every step of a program with no source.
    steps_only: bool = False
    #: Why init wrote it (shown as a comment).
    reason: str | None = None


@dataclass
class AppMap:
    root: Path
    name: str
    jcl: list[Path] = field(default_factory=list)
    src: list[Path] = field(default_factory=list)
    copybook_paths: list[Path] = field(default_factory=list)
    proclib: list[Path] = field(default_factory=list)
    inputs_dir: Path = Path("app/inputs")
    expected_dir: Path = Path("app/expected")
    rows: int = 10
    seed: int = 0
    timeout: int = 60
    #: `native` or `mainframe`: how signed DISPLAY fields keep their sign
    #: in the module's data (`jobstream.signs`).
    signs: str = "native"
    jobs: list[AppJob] = field(default_factory=list)
    inputs: list[AppInput] = field(default_factory=list)
    programs: list[AppProgram] = field(default_factory=list)
    stubs: list[AppStub] = field(default_factory=list)
    #: Datasets written by a job and read by none (the module's results).
    outputs: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    #: Dataset -> `generate` of the input files this `init` wrote itself
    #: (not written to app.toml; None when the map was not made by init).
    written_now: dict[str, str] | None = None
    #: The jobs `run` runs, in order, a job named again running again (a
    #: nightly sequence such as the README's); empty: every job of `jobs`,
    #: in their order.
    order: list[str] = field(default_factory=list)
    #: Real DB2 / IMS batch definitions and seed data (optional).
    ddl: list[Path] = field(default_factory=list)
    db_seed: list[Path] = field(default_factory=list)
    dbd: list[Path] = field(default_factory=list)
    psb: list[Path] = field(default_factory=list)
    ims_data: list[Path] = field(default_factory=list)

    def resolve(self, path: Path) -> Path:
        return path if path.is_absolute() else self.root / path


@dataclass
class _Use:
    job: str
    step: str
    program: str
    dd: str
    dataset: str
    role: str  # read | write
    lrecl: int | None
    #: The DD deletes the dataset (normal disposition DELETE, not NEW).
    deletes: bool = False
    #: A LISTCAT name: only its catalog entry is read (`_without_own_listings`).
    listed: bool = False


#: DDs a utility writes, whatever their DISP (#505): a copy's SYSUT2, a
#: sort's SORTOUT / SORTOFnn, the binder's SYSLMOD, a compiler's object deck.
_UTILITY_OUTPUT_DDS: dict[str, frozenset[str]] = {
    **{p: frozenset({"SYSUT2"}) for p in ("IEBGENER", "ICEGENER", "IEBCOPY")},
    **{p: frozenset({"SORTOUT"}) for p in ("SORT", "ICEMAN", "DFSORT", "SYNCSORT")},
    **{
        p: frozenset({"SYSLMOD"})
        for p in ("IEWL", "IEWBLINK", "IEWLDRGO", "HEWL", "HEWLH096", "LINKEDIT")
    },
    **{
        p: frozenset({"SYSLIN", "SYSPUNCH"})
        for p in ("IGYCRCTL", "IKFCBL00", "IBMZPLI", "IEL1AA", "ASMA90", "IEV90")
    },
    **{p: frozenset({"DBRMLIB", "SYSCIN"}) for p in ("DSNHPC", "DSNHPSM")},
}
_SORT_OUTFIL_DD_RE = re.compile(r"^SORTOF[A-Z0-9@#$]{1,2}$")
#: Program libraries, not record data (#505).
_LIBRARY_DDS = frozenset({"SYSLIB"})


def _role(
    dd: Any,
    *,
    program: str = "",
    ddname: str = "",
    open_modes: dict[str, set[str]] | None = None,
) -> str | None:
    """read / write / None, as lucille jcl's lineage counts a DISP: a normal
    disposition of DELETE on an existing dataset is a read (it must follow
    the job that made it), `(NEW,DELETE)` a scratch dataset (neither).

    An existing dataset (`OLD` / `SHR`) is a read unless the step writes it
    in place (#505): the DD of a utility's output (`_UTILITY_OUTPUT_DDS`),
    or a file the program only OPENs OUTPUT / EXTEND (`open_modes`, DD name
    -> the modes its program opens it in). A program library (SYSLIB) is
    no record data: None."""
    status, normal, _ = _disposition(dd)
    if normal == "DELETE":
        return None if status == "NEW" else "read"
    if ddname in _LIBRARY_DDS:
        return None
    if status in ("NEW", "MOD"):
        return "write"
    if status in ("OLD", "SHR"):
        if ddname in _UTILITY_OUTPUT_DDS.get(program, frozenset()) or (
            program in ("SORT", "ICEMAN", "DFSORT", "SYNCSORT")
            and _SORT_OUTFIL_DD_RE.match(ddname)
        ):
            return "write"
        modes = (open_modes or {}).get(ddname)
        if modes and modes <= {"OUTPUT", "EXTEND"}:
            return "write"
        return "read"
    return None


def _scan_support_dirs(
    root: Path,
    skip: list[Path],
    src_dirs: dict[Path, None],
    copy_dirs: dict[Path, None],
    proc_dirs: dict[Path, None],
) -> None:
    """Scan *root* for source, copybook, and PROC folders when JCL paths were explicit."""
    for path in _walk_files(root, root, skip):
        suffix = path.suffix.lower()
        if suffix in _COBOL_SUFFIXES:
            src_dirs.setdefault(path.parent, None)
        elif suffix in _COPYBOOK_SUFFIXES:
            copy_dirs.setdefault(path.parent, None)
        elif suffix in _JCL_SUFFIXES or (not suffix and _looks_like_jcl(path)):
            # A JOB-less member under the root is a PROC library too.
            if not has_job_card(read_source(path)):
                proc_dirs.setdefault(path.parent, None)


def discover(
    root: Path,
    *,
    jcl: list[Path] | None = None,
    src: list[Path] | None = None,
    copybook_paths: list[Path] | None = None,
    proclib: list[Path] | None = None,
    exclude: list[Path] | None = None,
) -> tuple[list[Path], list[Path], list[Path], list[Path], list[Path]]:
    """(job files, JCL folders, source folders, copybook folders, PROC
    folders) under `root`. A JCL member with no JOB card is a PROC or
    INCLUDE member: its folder is a PROC library. A folder given
    explicitly replaces what the walk would find for that kind."""
    skip = [p.resolve() for p in exclude or []]
    job_files: list[Path] = []
    jcl_dirs: dict[Path, None] = {}
    src_dirs: dict[Path, None] = {}
    copy_dirs: dict[Path, None] = {}
    proc_dirs: dict[Path, None] = {}
    walk_roots = jcl or [root]
    for start in walk_roots:
        for path in _walk_files(start, root, skip):
            suffix = path.suffix.lower()
            if suffix in _JCL_SUFFIXES or (not suffix and _looks_like_jcl(path)):
                if has_job_card(read_source(path)):
                    job_files.append(path)
                    jcl_dirs.setdefault(path.parent, None)
                else:
                    proc_dirs.setdefault(path.parent, None)
            elif suffix in _COBOL_SUFFIXES and not jcl:
                src_dirs.setdefault(path.parent, None)
            elif suffix in _COPYBOOK_SUFFIXES and not jcl:
                copy_dirs.setdefault(path.parent, None)
    if jcl and (src is None or copybook_paths is None or proclib is None):
        _scan_support_dirs(root, skip, src_dirs, copy_dirs, proc_dirs)
    return (
        job_files,
        list(jcl or jcl_dirs),
        list(src if src is not None else src_dirs),
        list(copybook_paths if copybook_paths is not None else copy_dirs),
        list(proclib if proclib is not None else proc_dirs),
    )


def _keep_dir(dp: Path, name: str, skip: list[Path]) -> bool:
    if name in _SKIP_DIRS or name.startswith("."):
        return False
    if not skip:
        return True
    try:
        sub = (dp / name).resolve()
    except OSError:
        return False
    return not any(sub.is_relative_to(s) for s in skip)


def _include_file(path: Path, skip: list[Path]) -> bool:
    if not path.is_file():
        return False
    if not (skip and path.is_symlink()):
        return True
    try:
        resolved = path.resolve()
    except OSError:
        return False
    return not any(resolved.is_relative_to(s) for s in skip)


def _walk_files(start: Path, root: Path, skip: list[Path]) -> list[Path]:
    """Sorted regular files under *start*, pruning skipped/hidden dirs early."""
    if _skipped(start, root, skip):
        return []
    if start.is_file():
        return [start]
    if not start.is_dir():
        return []
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(start):
        dp = Path(dirpath)
        dirnames[:] = [d for d in sorted(dirnames) if _keep_dir(dp, d, skip)]
        for name in sorted(filenames):
            p = dp / name
            if _include_file(p, skip):
                found.append(p)
    return found


def _skipped(path: Path, root: Path, skip: list[Path]) -> bool:
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        parts = path.parts
    dirs = parts if path.is_dir() else parts[:-1]
    if any(
        part not in (".", "..") and (part in _SKIP_DIRS or part.startswith("."))
        for part in dirs
    ):
        return True
    resolved = path.resolve()
    return any(resolved.is_relative_to(s) for s in skip)


def _looks_like_jcl(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(2) == b"//"
    except OSError:
        return False


def _only(job_files: list[Path], only_jobs: list[Path] | None) -> list[Path]:
    """*job_files*, or those of them *only_jobs* names."""
    if only_jobs is None:
        return job_files
    wanted = {p.resolve() for p in only_jobs}
    return [p for p in job_files if p.resolve() in wanted]


#: What a folder holding only the app's own files may hold beside its
#: inputs and expected folders.
_APP_FILE_SUFFIXES = frozenset({".toml", ".json", ".md", ".txt", ".log"})


class OrderError(ValueError):
    """``--order`` names a job the module does not have: a usage error."""


def _app_folders(root: Path, inputs: Path, expected: Path) -> list[Path]:
    """The folders `map_application` leaves out of discovery: the inputs
    and expected folders, the probes folder `write_probes` writes beside
    the inputs (its records are not application code), and their parent
    when everything in it is one of them or an app file (app.toml, a
    report)."""
    probes = inputs.parent / "probes"
    own = [d for d in (inputs, expected, probes) if d.resolve().is_relative_to(root)]
    found = [d for d in own if d.resolve() != root]
    for parent in {d.parent.resolve() for d in own}:
        if parent == root or not parent.is_relative_to(root) or not parent.is_dir():
            continue
        mine = {d.resolve() for d in own}
        if all(
            child.resolve() in mine
            or child.name.startswith(".")
            or (child.is_file() and child.suffix.lower() in _APP_FILE_SUFFIXES)
            for child in parent.iterdir()
        ):
            found.append(parent)
    return found


def _attach_db_definitions(
    app: AppMap,
    root: Path,
    exclude: list[Path],
    *,
    ddl: list[Path] | None,
    db_seed: list[Path] | None,
    dbd: list[Path] | None,
    psb: list[Path] | None,
    ims_data: list[Path] | None,
) -> None:
    """Attach explicit or discovered DB2/IMS definition and seed paths to *app*."""
    found_ddl, found_dbd, found_psb = discover_db_definitions(
        root, ddl=ddl, dbd=dbd, psb=psb, exclude=exclude
    )
    app.ddl = found_ddl
    app.db_seed = list(db_seed or ())
    app.dbd = found_dbd
    app.psb = found_psb
    app.ims_data = list(ims_data or ())


def _collect_db_uses(
    app: AppMap,
    job_steps: dict[str, list[Any]],
    index: dict[str, Path],
) -> tuple[list[tuple[str, str, str]], dict[str, list[str]]]:
    """Collect `(job_name, resource_key, role)` for DB2 tables and IMS DBDs,
    plus `program -> sorted IMS DBD names`."""
    psbs = load_psbs(app.psb) if app.psb else {}
    db2_cache: dict[str, tuple[list[str], list[str]]] = {}
    uses: list[tuple[str, str, str]] = []
    ims_by_program: dict[str, set[str]] = {}
    for job_name, steps in job_steps.items():
        for step in steps:
            if getattr(step, "program", None) is None:
                continue
            program = launched_program(step)
            if program in index:
                if program not in db2_cache:
                    db2_cache[program] = db2_table_access(
                        index[program], app.copybook_paths, _expanded
                    )
                reads, writes = db2_cache[program]
                uses.extend((job_name, f"DB2.{t}", "read") for t in reads)
                uses.extend((job_name, f"DB2.{t}", "write") for t in writes)
            info = ims_step_info(step)
            if info is not None and info.psb_name in psbs:
                reads, writes = ims_psb_access(psbs[info.psb_name])
                uses.extend((job_name, f"IMS.{d}", "read") for d in reads)
                uses.extend((job_name, f"IMS.{d}", "write") for d in writes)
                ims_by_program.setdefault(program, set()).update(reads + writes)
    return uses, {p: sorted(dbs) for p, dbs in ims_by_program.items()}


def _collect_step_dd_uses(
    job_name: str,
    step_name: str,
    program: str,
    step: Any,
    parsed_for: dict[str, Path],
    open_modes: Callable[[str], dict[str, set[str]]],
) -> list[_Use]:
    """Collect dataset reads and writes declared by a non-IDCAMS step's DDs."""
    if program in IDCAMS_PROGRAMS:
        return []  # its commands say what it reads and writes
    step_uses: list[_Use] = []
    for dd in step.dd_statements:
        ddname = (dd.name or "").upper()
        if ddname in SYSTEM_DDS:
            continue
        for card in dd.flatten():
            if not card.dataset or card.is_dummy or _is_temporary(card.dataset):
                continue
            role = _role(
                card,
                program=program,
                ddname=ddname,
                open_modes=open_modes(program) if program in parsed_for else None,
            )
            if role is None:
                continue
            step_uses.append(
                _Use(
                    job_name,
                    step_name,
                    program,
                    ddname,
                    dataset_key(card.dataset),
                    role,
                    card.record_length,
                    deletes=role == "read" and _disposition(card)[1] == "DELETE",
                )
            )
    return step_uses


def _process_job_steps(
    app_job: AppJob,
    job: Any,
    root: Path,
    index: dict[str, Path],
    open_modes: Callable[[str], dict[str, set[str]]],
    uses: list[_Use],
    step_programs: dict[str, list[str]],
    stub_steps: dict[str, list[tuple[str, Any]]],
    utility_steps: dict[str, tuple[list[str], list[tuple[str, Any]]]],
) -> None:
    """Classify each step of *job* and collect its dataset uses."""
    name = app_job.name
    for number, step in enumerate(job.steps, 1):
        if step.program is None:
            continue
        step_name = f"{name}.{(step.name or f'STEP{number}').upper()}"
        program = launched_program(step)
        app_job.steps.append((step_name, program))
        if program in IDCAMS_PROGRAMS:
            uses.extend(_idcams_uses(name, step_name, program, step, root))
        elif program in NOOP_PROGRAMS | COPY_PROGRAMS | SORT_PROGRAMS:
            why = utility_gap(program, step, root)
            if why is not None:
                reasons, entries = utility_steps.setdefault(program, ([], []))
                entries.append((step_name, step))
                if why not in reasons:
                    reasons.append(why)
        elif program in index:
            step_programs.setdefault(program, []).append(step_name)
        else:
            stub_steps.setdefault(program, []).append((step_name, step))
        uses.extend(
            _collect_step_dd_uses(name, step_name, program, step, index, open_modes)
        )


def _parse_app_jobs(
    app: AppMap,
    job_files: list[Path],
    jcl_parser: Any,
    root: Path,
    index: dict[str, Path],
    open_modes: Callable[[str], dict[str, set[str]]],
) -> tuple[
    dict[str, AppJob],
    dict[str, list[Any]],
    list[_Use],
    dict[str, list[str]],
    dict[str, list[tuple[str, Any]]],
    dict[str, tuple[list[str], list[tuple[str, Any]]]],
]:
    """Parse each JCL member in *job_files* and gather jobs, steps, and dataset uses."""
    uses: list[_Use] = []
    jobs: dict[str, AppJob] = {}
    job_steps: dict[str, list[Any]] = {}
    step_programs: dict[str, list[str]] = {}
    stub_steps: dict[str, list[tuple[str, Any]]] = {}
    utility_steps: dict[str, tuple[list[str], list[tuple[str, Any]]]] = {}
    for path in job_files:
        parsed = jcl_parser.parse(read_source(path), filename=path.name)
        rel = _rel(path, root)
        for error in parsed.errors:
            message = error.get("message") if isinstance(error, dict) else error
            app.notes.append(f"{rel}: {message}")
        for item in parsed.unresolved:
            app.notes.append(f"{rel}: {item}")
        if not parsed.jobs:
            app.notes.append(f"{rel}: no JOB; left out")
            continue
        if len(parsed.jobs) > 1:
            app.notes.append(
                f"{rel}: {len(parsed.jobs)} jobs in the deck; only {parsed.jobs[0].name} runs"
            )
        job = parsed.jobs[0]
        name = job.name.upper()
        if name in jobs:
            app.notes.append(
                f"{rel}: job {name} is also {_rel(jobs[name].jcl, root)}; left out"
            )
            continue
        app_job = AppJob(name, path)
        jobs[name] = app_job
        job_steps[name] = list(job.steps)
        _process_job_steps(
            app_job,
            job,
            root,
            index,
            open_modes,
            uses,
            step_programs,
            stub_steps,
            utility_steps,
        )
    return jobs, job_steps, uses, step_programs, stub_steps, utility_steps


def map_application(
    root: Path,
    *,
    jcl: list[Path] | None = None,
    src: list[Path] | None = None,
    copybook_paths: list[Path] | None = None,
    proclib: list[Path] | None = None,
    inputs_dir: Path = Path("app/inputs"),
    expected_dir: Path = Path("app/expected"),
    rows: int = 10,
    seed: int = 0,
    engine: SuiteEngine | None = None,
    scenario_inputs: bool = True,
    probes: bool = True,
    order: list[str] | None = None,
    signs: str | None = None,
    data: list[Path] | None = None,
    only_jobs: list[Path] | None = None,
    light: bool = False,
    mask_pii: bool = False,
    subset: int | None = None,
    linked_inputs: bool = True,
    input_views: dict[str, str] | None = None,
    reimport: set[str] | None = None,
    view_retry: set[str] | None = None,
    kept: dict[str, tuple[str, bool, str]] | None = None,
    scheduler: Path | None = None,
    scheduler_format: str = "auto",
    ddl: list[Path] | None = None,
    db_seed: list[Path] | None = None,
    dbd: list[Path] | None = None,
    psb: list[Path] | None = None,
    ims_data: list[Path] | None = None,
) -> AppMap:
    """Map the application under `root` (see the module docstring).
    `engine` (`engine.suite_engine.ENGINE`) generates, in process, each
    program's mocks; without it the programs carry no mock bodies. With
    `scenario_inputs` (and `engine`), each outside dataset with no file in
    the inputs folder yet is written there from lucille cobol's fixture
    scenarios for the program that reads it first (`write_scenario_inputs`).
    With `probes` (and `engine`), each program that reads a dataset made
    inside the module gets probe records for it (`write_probes`).
    `only_jobs` keeps only these JCL members of the jobs found (`app diff`
    maps the jobs a change reaches; `app_reach`): the folders are still
    the whole checkout's. `light` stops after the jobs and the datasets
    their DDs name, parsing no program: a DD's role is then read off its
    DISP alone (a program that writes through DISP=SHR reads, here), and
    the map has no inputs, programs or stubs. It is for finding which jobs
    share a dataset in a checkout of thousands of programs
    (`app_reach.sharing_jobs`), not for running."""
    from lucille.cobol.api import JclParser, library_members

    root = root.resolve()
    app_inputs = inputs_dir if inputs_dir.is_absolute() else root / inputs_dir
    app_expected = expected_dir if expected_dir.is_absolute() else root / expected_dir
    excluded = _app_folders(root, app_inputs, app_expected)
    job_files, jcl_dirs, src_dirs, copy_dirs, proc_dirs = discover(
        root,
        jcl=jcl,
        src=src,
        copybook_paths=copybook_paths,
        proclib=proclib,
        # The app's own folders, and the folder that holds them when it
        # holds nothing else, inside the root and not the root itself
        # (inputs in ROOT/data, or outside ROOT, must not hide the whole
        # tree; nor must the default app/inputs hide a checkout that keeps
        # its code under app/, as CardDemo does).
        exclude=excluded,
    )
    job_files = _only(job_files, only_jobs)
    app = AppMap(
        root=root,
        name=root.name,
        jcl=jcl_dirs,
        src=src_dirs,
        copybook_paths=copy_dirs,
        proclib=proc_dirs,
        inputs_dir=inputs_dir,
        expected_dir=expected_dir,
        rows=rows,
        seed=seed,
        signs=signs or NATIVE,
    )
    _attach_db_definitions(
        app,
        root,
        excluded,
        ddl=ddl,
        db_seed=db_seed,
        dbd=dbd,
        psb=psb,
        ims_data=ims_data,
    )
    # Light: no program is parsed, so a DD's role is its DISP's.
    index = {} if light else index_sources(src_dirs)
    modes_by_program: dict[str, dict[str, set[str]]] = {}

    def open_modes(program: str) -> dict[str, set[str]]:
        if program not in modes_by_program:
            from lucille.mock.jobstream.datasets import dd_open_modes

            modes_by_program[program] = dd_open_modes(index[program], copy_dirs)
        return modes_by_program[program]

    # The PROC libraries are listed once, not once a job (a library of a
    # thousand members, listed for each of a thousand jobs, was a third of
    # the mapping time).
    proc_paths = [str(p) for p in proc_dirs]
    jcl_parser = JclParser(proc_paths, library=library_members(proc_paths))
    jobs, job_steps, uses, step_programs, stub_steps, utility_steps = _parse_app_jobs(
        app, job_files, jcl_parser, root, index, open_modes
    )
    uses = _without_own_listings(uses)
    db_uses, ims_by_program = _collect_db_uses(app, job_steps, index)
    _order(app, jobs, uses, db_uses)
    if light:
        return app
    _inputs_and_outputs(app, jobs, uses, index)
    _member_inputs(app, app_inputs)
    before = _file_marks(app_inputs)
    real = _real_inputs(
        app,
        app_inputs,
        data or [],
        index=index,
        mask_pii=mask_pii,
        auto_signs=(signs is None),
        subset=subset,
        input_views=input_views,
        reimport=reimport,
        view_retry=view_retry,
        kept=kept,
    )
    _apply_job_order(
        app,
        jobs,
        order=order,
        scheduler=scheduler,
        scheduler_format=scheduler_format,
    )
    for program, steps in sorted(step_programs.items()):
        app.programs.append(
            _program(
                app,
                program,
                index[program],
                steps,
                index,
                engine,
                ims_databases=ims_by_program.get(program),
            )
        )
    _stubs(app, stub_steps, utility_steps)
    _populate_generated_inputs(
        app,
        app_inputs,
        index,
        engine,
        linked_inputs=linked_inputs,
        scenario_inputs=scenario_inputs,
        probes=probes,
        mask_pii=mask_pii,
    )
    # What this run wrote, before `_stamp_inputs` restores the origin of the
    # files it only kept: the report counts these, not the kept ones.
    app.written_now = {
        entry.dataset: entry.generate
        for entry in app.inputs
        if entry.generate != "layout"
    }
    _stamp_inputs(
        app,
        app_inputs,
        before,
        kept or {},
        set(real.ingested) if mask_pii else set(),
        ingested=set(real.ingested),
        resigned=real.resigned,
    )
    return app


def file_digest(path: Path) -> str:
    """SHA-256 of the file, read in pieces: an input can be larger than
    memory."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _file_marks(folder: Path) -> dict[str, tuple[int, int]]:
    """Dataset (the file's name in capitals) -> (size, modification time)
    of *folder*'s files: enough to tell afterwards which ones this run
    touched, without reading any of them."""
    if not folder.is_dir():
        return {}
    marks: dict[str, tuple[int, int]] = {}
    for path in folder.iterdir():
        if path.is_file():
            info = path.stat()
            marks[path.name.upper()] = (info.st_size, info.st_mtime_ns)
    return marks


def _stamp_inputs(
    app: AppMap,
    inputs: Path,
    before: dict[str, tuple[int, int]],
    kept: dict[str, tuple[str, bool, str]],
    masked: set[str],
    *,
    ingested: Collection[str] = (),
    resigned: Collection[str] = (),
) -> None:
    """Record on each `[[input]]` the digest of the file this init wrote
    for it (`AppInput.sha256`): a file that is new or changed since
    *before* (`_file_marks`, taken when init started). Only those files
    are read. A file left as it was keeps the record of the app.toml being
    replaced (*kept*: dataset -> (digest, masked, generate), verified
    against the file when that app.toml was read), `generate` included, so
    a file brought in from `--data` stays known as one; any other file is
    the user's and gets none. *masked*: the datasets brought in with
    `--mask-pii`. *resigned*: the kept files whose signs alone this run
    rewrote (not in *ingested*): the same import in another sign form, so
    it keeps its origin and whether it was masked, with its new digest."""
    now = _file_marks(inputs)
    for entry in app.inputs:
        name = entry.dataset.upper()
        entry.sha256, entry.masked = None, False
        if name not in now:
            continue
        sign_only = name in resigned and name not in ingested and name in kept
        if sign_only:
            _, entry.masked, entry.generate = kept[name]
            entry.sha256 = _entry_digest(inputs, entry)
        elif before.get(name) != now[name]:
            entry.sha256, entry.masked = _entry_digest(inputs, entry), name in masked
        elif name in kept:
            entry.sha256, entry.masked, entry.generate = kept[name]


def _entry_digest(inputs: Path, entry: AppInput) -> str | None:
    path = _input_file(inputs, entry.dataset)
    return file_digest(path) if path is not None else None


def _apply_job_order(
    app: AppMap,
    jobs: dict[str, AppJob],
    *,
    order: list[str] | None,
    scheduler: Path | None,
    scheduler_format: str,
) -> None:
    """Apply explicit ``--order`` or imported scheduler order to *app*."""
    if order:
        wanted = [name.upper() for name in order]
        unknown = [name for name in wanted if name not in jobs]
        if unknown:
            raise OrderError(
                f"--order names jobs that are not here: {', '.join(unknown)}"
            )
        app.order = wanted
        return
    if scheduler is None:
        return
    from lucille.mock.jobstream.schedulers import import_scheduler_order

    graph = import_scheduler_order(
        scheduler,
        fmt=scheduler_format,
        known_jobs=[j.name for j in app.jobs],
    )
    app.order = list(graph.order)
    app.notes.append(
        f"imported job order from {scheduler.name} ({graph.format}; "
        f"{len(graph.edges)} dependencies)"
    )
    for warning in graph.warnings:
        app.notes.append(f"scheduler: {warning}")


def _stubs(
    app: AppMap,
    stub_steps: dict[str, list[tuple[str, Any]]],
    utility_steps: dict[str, tuple[list[str], list[tuple[str, Any]]]],
) -> None:
    """The stubs of the programs with no source and of the utility steps
    the run cannot emulate."""
    for program, entries in sorted(stub_steps.items()):
        app.stubs.append(_stub(program, entries))
    for program, (reasons, entries) in sorted(utility_steps.items()):
        stub = _stub(program, entries)
        stub.steps_only = True
        stub.reason = (
            "; ".join(reasons)
            + ": the run cannot emulate these steps, so they copy their input"
        )
        if program in stub_steps:
            app.notes.append(f"program {program}: also stubbed with no source")
        app.stubs.append(stub)


def _idcams_commands(step: Any, root: Path) -> list[str]:
    """An IDCAMS step's commands: its in-stream SYSIN, or the member of a
    control library its SYSIN names when a file of that name is under
    *root* (see `_member_file`)."""
    lines: list[str] = []
    for dd in step.dd_statements:
        if (dd.name or "").upper() != "SYSIN":
            continue
        for card in dd.flatten():
            if card.is_instream:
                lines.extend(card.instream_lines or [])
            elif card.dataset:
                member = _member_file(root, card.dataset)
                if member is not None:
                    lines.extend(split_source_lines(read_source(member)))
    return join_commands(lines)


#: What DEFINE makes that stands for another entry's records.
_RELATED = ("ALTERNATEINDEX", "AIX", "PATH")

#: The datasets IDCAMS commands open, by verb: (keyword, role, whether the
#: keyword names a DD rather than the dataset). PRINT and VERIFY open the
#: dataset they name (`Idcams._open_one`), so they read it.
_IDCAMS_OPENS: dict[str, tuple[tuple[str, str, bool], ...]] = {
    "REPRO": (
        ("INFILE", "read", True),
        ("IFILE", "read", True),
        ("OUTFILE", "write", True),
        ("OFILE", "write", True),
        ("INDATASET", "read", False),
        ("IDS", "read", False),
        ("OUTDATASET", "write", False),
        ("ODS", "write", False),
    ),
    "PRINT": (
        ("INFILE", "read", True),
        ("IFILE", "read", True),
        ("INDATASET", "read", False),
        ("IDS", "read", False),
    ),
    "BLDINDEX": (
        ("INFILE", "read", True),
        ("IFILE", "read", True),
        ("INDATASET", "read", False),
        ("IDS", "read", False),
    ),
    "VERIFY": (
        ("FILE", "read", True),
        ("DATASET", "read", False),
        ("DS", "read", False),
    ),
}


def _without_own_listings(uses: list[_Use]) -> list[_Use]:
    """`uses` less each LISTCAT name its own job writes: the create-if-missing
    idiom (LISTCAT ENT(X), IF LASTCC NE 0 THEN DEFINE CLUSTER (NAME(X)), a
    REPRO into X) makes the entry itself, so no other job must run first."""
    written = {(use.job, use.dataset) for use in uses if use.role == "write"}
    return [
        use for use in uses if not (use.listed and (use.job, use.dataset) in written)
    ]


def _idcams_uses(
    job: str, step_name: str, program: str, step: Any, root: Path
) -> list[_Use]:
    """What an IDCAMS step reads and writes, from its commands: REPRO's
    INFILE / INDATASET a read and OUTFILE / OUTDATASET a write, PRINT's
    INFILE / INDATASET and VERIFY's FILE / DATASET a read, each name LISTCAT
    ENTRIES lists a read (its catalog entry must exist, so the job that makes
    it runs first; a generic name is skipped, and so is a name the same job
    writes), DEFINE CLUSTER a write and
    DELETE a read that deletes (whatever the DDs' DISP says: a KSDS loaded
    through DISP=SHR is written)."""
    dds: dict[str, Any] = {}
    for dd in step.dd_statements:
        cards = list(dd.flatten())
        if dd.name and cards and cards[0].dataset:
            dds[dd.name.upper()] = cards[0]
    found: list[_Use] = []

    def use(
        dataset: str,
        role: str,
        dd: str = "",
        lrecl: int | None = None,
        deletes: bool = False,
        listed: bool = False,
    ) -> None:
        dataset = dataset.strip("'")
        if dataset and not _is_temporary(dataset):
            found.append(
                _Use(
                    job,
                    step_name,
                    program,
                    dd,
                    dataset_key(dataset),
                    role,
                    lrecl,
                    deletes=deletes,
                    listed=listed,
                )
            )

    for dd in step.dd_statements:
        if (dd.name or "").upper() == "SYSIN":
            for card in dd.flatten():
                if card.dataset and not card.is_dummy:
                    use(card.dataset, "read", "SYSIN")
    for command in _idcams_commands(step, root):
        words = tokens(command)
        if words[:1] == ["IF"] and "THEN" in words:
            words = words[words.index("THEN") + 1 :]
        if words:
            _command_uses(words, dds, use)
    return found


def _command_uses(words: list[str], dds: dict[str, Any], use: Any) -> None:
    """Call ``use`` for each dataset one IDCAMS command opens, lists, defines
    or deletes (see `_idcams_uses`)."""
    verb = {"DEF": "DEFINE", "DEL": "DELETE", "LISTC": "LISTCAT"}.get(
        words[0], words[0]
    )
    ops = dict(operands(words[1:]))
    if verb in _IDCAMS_OPENS:
        _open_uses(_IDCAMS_OPENS[verb], ops, dds, use)
    elif verb == "LISTCAT":
        for entry in ops.get("ENTRIES") or ops.get("ENT") or []:
            if isinstance(entry, str) and not set(entry) & {"*", "%"}:
                use(entry, "read", listed=True)
    elif verb == "DEFINE" and words[1:2] in (["CLUSTER"], ["CL"]):
        inner = ops.get("CLUSTER") or ops.get("CL") or []
        name = dict(operands(_words_of(inner))).get("NAME")
        if name:
            use(str(name[0]), "write")
    elif verb == "DEFINE" and words[1:2] and words[1] in _RELATED:
        _related_uses(ops.get(words[1]) or [], use)
    elif verb == "DELETE" and len(words) > 1 and words[1] != "(":
        # An alternate index or a path holds no records of its own and a
        # missing one is not an error: deleting it waits on no other job.
        if not set(words[2:]) & {"ALTERNATEINDEX", "AIX", "PATH"}:
            use(words[1], "read", deletes=True)


def _related_uses(inner: list[Any], use: Any) -> None:
    """A DEFINE ALTERNATEINDEX or PATH makes its NAME: a write, so no file
    from outside the module is asked for it and its readers run after the
    job (`Idcams._relate` makes it stand for the base cluster's records)."""
    name = dict(operands(_words_of(inner))).get("NAME")
    if name:
        use(str(name[0]), "write")


def _open_uses(
    opens: tuple[tuple[str, str, bool], ...],
    ops: dict[str, list[Any] | None],
    dds: dict[str, Any],
    use: Any,
) -> None:
    """The datasets a REPRO, PRINT or VERIFY opens, by name or through a DD
    of the step (a DD the step lacks names nothing)."""
    for word, role, by_dd in opens:
        values = ops.get(word)
        if not values:
            continue
        if not by_dd:
            use(str(values[0]), role)
        elif str(values[0]) in dds:
            card = dds[str(values[0])]
            use(card.dataset, role, str(values[0]), card.record_length)


def _words_of(values: list[Any]) -> list[str]:
    out: list[str] = []
    for value in values:
        if isinstance(value, list):
            out += ["(", *_words_of(value), ")"]
        else:
            out.append(str(value))
    return out


_MEMBER_RE = re.compile(r"\(([A-Z0-9#@$]{1,8})\)$")


def _member_file(
    root: Path, dataset: str, notes: list[str] | None = None
) -> Path | None:
    """The file under *root* holding PDS member ``X(MEMBER)``: one named
    MEMBER, not empty, with a suffix that is not a program's, a copybook's
    or JCL's (``ctl/REPROCT.ctl``). Of several, the one nearest the root
    when it is alone at that depth (a sub-application's copy sits deeper);
    at a tie, the one whose folder or suffix names a control library
    (``ctl``, ``cntl``, ``parm``...). A tie still left is named in *notes*."""
    match = _MEMBER_RE.search(dataset.upper())
    if match is None:
        return None
    member = match.group(1)
    found = [
        path
        for path in root.rglob("*")
        if path.is_file()
        and path.stem.upper() == member
        and path.suffix.lower()
        not in _COBOL_SUFFIXES | _COPYBOOK_SUFFIXES | _JCL_SUFFIXES
        and not set(path.relative_to(root).parts) & _SKIP_DIRS
        and _not_empty(path)
    ]
    if not found:
        return None
    depth = min(len(path.relative_to(root).parts) for path in found)
    nearest = [path for path in found if len(path.relative_to(root).parts) == depth]
    if len(nearest) > 1:
        nearest = [p for p in nearest if _control_like(p, root)] or nearest
    if len(nearest) == 1:
        return nearest[0]
    if notes is not None:
        names = ", ".join(sorted(p.relative_to(root).as_posix() for p in nearest))
        notes.append(
            f"{dataset}: several files could hold the member ({names}); none "
            "copied, so the step reads placeholder lines"
        )
    return None


#: Folder names and suffixes that say a file holds control statements.
_CONTROL_WORDS = frozenset(
    {"ctl", "cntl", "ctlcard", "ctlcards", "control", "parm", "parms", "parmlib",
     "sysin", "cards", "card"}
)  # fmt: skip


def _control_like(path: Path, root: Path) -> bool:
    """Whether *path* sits in a control-statement folder below *root* (the
    folders above the application do not count) or has such a suffix."""
    try:
        folders = path.parent.relative_to(root).parts
    except ValueError:
        folders = ()
    words = {part.lower() for part in folders}
    return bool(words & _CONTROL_WORDS) or path.suffix.lower().lstrip(".") in (
        _CONTROL_WORDS
    )


def _not_empty(path: Path) -> bool:
    try:
        return path.stat().st_size > 0
    except OSError:
        return False


def _member_inputs(app: AppMap, inputs: Path) -> None:
    """Each outside input that is a control-library member (``X(MEMBER)``)
    and has a file of that name under the root is copied into the inputs
    folder (`generate = "member"`), so the steps read the real control
    statements instead of placeholder lines."""
    for entry in app.inputs:
        if (inputs / entry.dataset).exists():
            continue
        member = _member_file(app.root, entry.dataset, app.notes)
        if member is None:
            continue
        inputs.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(member, inputs / entry.dataset)
        entry.generate = "member"


def _reader_record_for(
    app: AppMap, entry: AppInput, index: dict[str, Path]
) -> tuple[Any | None, tuple[int, int] | None]:
    if not entry.read_by:
        return None, None
    from lucille.mock.jobstream.datasets import reader_of
    from lucille.mock.jobstream.linked_inputs import resolve_reader_record

    reader = reader_of(entry.read_by[0])
    if reader is None or reader[0] not in index:
        return None, None
    return resolve_reader_record(index[reader[0]], reader[1], list(app.copybook_paths))


def _record_real_notes(
    app: AppMap,
    done: dict[str, list[str]],
    details: list[str],
    pii_warnings: list[str],
    masked_notes: list[str],
    auto_mainframe: bool,
) -> None:
    if done[CONVERTED_LAYOUT]:
        app.notes.append(
            f"{len(done[CONVERTED_LAYOUT])} EBCDIC data file(s) were converted "
            "using their COBOL record layout (preserving COMP-3/binary fields): "
            + ", ".join(done[CONVERTED_LAYOUT])
        )
    if done[CONVERTED]:
        app.notes.append(
            f"{len(done[CONVERTED])} data files were converted from EBCDIC as text "
            "(a record with packed or binary fields does not convert): "
            + ", ".join(done[CONVERTED])
        )
    if done[REFUSED]:
        app.notes.append(
            f"{len(done[REFUSED])} EBCDIC data files hold packed or binary fields"
            " and were not used (converting them as text would change those"
            " fields; convert them with their record layout and put the result"
            " in the inputs folder): " + ", ".join(done[REFUSED])
        )
    app.notes.extend(details)
    if pii_warnings:
        app.notes.append(
            "PII detected in real input data (re-run with --mask-pii to redact): "
            + "; ".join(pii_warnings)
        )
    if masked_notes:
        app.notes.append("masked PII fields: " + "; ".join(masked_notes))
    if auto_mainframe:
        app.notes.append(
            'auto-selected signs = "mainframe" from EBCDIC / mainframe-signed '
            "real input data (pass --signs native to override)"
        )


def _ingest_one_real_input(
    app: AppMap,
    entry: AppInput,
    source: Path,
    inputs: Path,
    *,
    index: dict[str, Path],
    mask_pii: bool,
    auto_signs: bool,
    selected_view: str | None,
    keep_spans: list[tuple[int, int]],
) -> tuple[RealInputResult, Any | None]:
    """(what happened to *source*, the reading program's record or None)."""
    if selected_view:
        entry.view = selected_view
    record, key_span = _reader_record_for(app, entry, index)
    result = convert_real_input(
        source,
        inputs,
        entry.dataset,
        record=record,
        view=selected_view,
        mask_pii=mask_pii,
        signs=app.signs,
        auto_signs=auto_signs,
        key_span=key_span,
        keep_spans=keep_spans,
    )
    return result, record


def _collect_real_outcome(
    entry: AppInput,
    result: RealInputResult,
    *,
    mask_pii: bool,
    done: dict[str, list[str]],
    details: list[str],
    pii_warnings: list[str],
    masked_notes: list[str],
) -> bool:
    done.setdefault(result.outcome, []).append(entry.dataset)
    if result.refused:
        if result.detail:
            details.append(f"refused real data ({result.outcome}): {result.detail}")
        return False
    entry.generate = FROM_FILE
    if result.masked_fields:
        masked_notes.append(
            f"{entry.dataset} ({', '.join(sorted(result.masked_fields))})"
        )
    elif result.pii_fields and not mask_pii:
        pii_warnings.append(f"{entry.dataset} ({', '.join(sorted(result.pii_fields))})")
    return result.detected_mainframe_signs


@dataclass
class _RealRun:
    """What `_real_inputs` gathers over the datasets it brings in."""

    done: dict[str, list[str]] = field(
        default_factory=lambda: {
            CONVERTED: [],
            CONVERTED_LAYOUT: [],
            REFUSED: [],
            REFUSED_DECODE: [],
            REFUSED_VIEW: [],
        }
    )
    details: list[str] = field(default_factory=list)
    pii_warnings: list[str] = field(default_factory=list)
    masked_notes: list[str] = field(default_factory=list)
    detected_mainframe: bool = False
    #: Dataset (upper case) -> brought in as a text file of lines.
    ingested: dict[str, bool] = field(default_factory=dict)
    #: Files written in GnuCOBOL's sign form: (entry, record, lines, view).
    native: list[tuple[AppInput, Any, bool | None, str | None]] = field(
        default_factory=list
    )
    #: Datasets (upper case) whose signs this run rewrote in place.
    resigned: set[str] = field(default_factory=set)
    #: Dataset -> the key-link spans `--mask-pii` keeps (None: not scanned).
    link_spans: dict[str, list[tuple[int, int]]] | None = None


def _kept_spans(
    app: AppMap, run: _RealRun, dataset: str, folders: list[Path], inputs: Path
) -> list[tuple[int, int]]:
    """The bytes of *dataset* that key links between two real files read
    (one in `--data` or already in *inputs*), from one scan of the
    repository made when the first file is masked."""
    if run.link_spans is None:
        from lucille.mock.jobstream.linked_inputs import link_spans

        real = {
            entry.dataset.upper()
            for entry in app.inputs
            if find_data_file(folders, entry.dataset) is not None
            or _input_file(inputs, entry.dataset) is not None
        }
        run.link_spans = link_spans(app.root, real)
    return run.link_spans.get(dataset.upper(), [])


def _after_real_input(
    run: _RealRun,
    entry: AppInput,
    result: RealInputResult,
    record: Any | None,
    existing: Path | None,
    inputs: Path,
    *,
    mask_pii: bool,
) -> None:
    """Settle the file that was there before a dataset was brought in again
    (*existing*), whatever its name's case: replaced on success; on a
    refusal under `--mask-pii` removed, with every other file of that name
    in another case, since it is the unmasked copy the run was asked to
    replace (the source in `--data` is untouched); on any other refusal
    left as it was."""
    if result.refused:
        if existing is not None and mask_pii:
            _retire_unmasked(
                run, entry, inputs, "since it could not be written again masked"
            )
        return
    # Every file of this name was checked to be init's own before the
    # dataset was brought in again (`_foreign_variants`).
    for other in _input_files(inputs, entry.dataset):
        if other != inputs / entry.dataset:
            other.unlink(missing_ok=True)
    run.ingested[entry.dataset.upper()] = result.line_sequential
    if result.native_signs and record is not None:
        run.native.append((entry, record, result.line_sequential, entry.view))


def _retire_unmasked(run: _RealRun, entry: AppInput, inputs: Path, why: str) -> None:
    for path in _input_files(inputs, entry.dataset):
        path.unlink()
    run.details.append(
        f"{entry.dataset}: its earlier unmasked copy in the inputs folder "
        f"was removed, {why}"
    )


def _foreign_variants(
    inputs: Path, dataset: str, kept: dict[str, tuple[str, bool, str]]
) -> list[Path]:
    """The files named *dataset* in some case that are not the one init
    wrote (its recorded digest): on a case-sensitive disk `APP.CUST` and a
    hand-made `app.cust` can sit side by side, and bringing the dataset in
    again would replace or remove both. Empty when init's record of the
    dataset is not known (nothing to tell them apart by)."""
    record = kept.get(dataset.upper())
    if record is None:
        return []
    return [
        path for path in _input_files(inputs, dataset) if file_digest(path) != record[0]
    ]


def _kept_native(
    app: AppMap,
    inputs: Path,
    run: _RealRun,
    kept: dict[str, tuple[str, bool, str]],
    index: dict[str, Path],
) -> list[tuple[AppInput, Any, bool | None, str | None]]:
    """The files an earlier init wrote in GnuCOBOL's sign form and this run
    left as they were (*kept*), with their reader's record, for
    `_signs_to_mainframe`. A file in the folder that init did not write is
    the user's: it is not rewritten, and a note names it."""
    found: list[tuple[AppInput, Any, bool | None, str | None]] = []
    others = []
    for entry in app.inputs:
        name = entry.dataset.upper()
        if name in run.ingested or _input_file(inputs, entry.dataset) is None:
            continue
        record = _reader_record_for(app, entry, index)[0] if name in kept else None
        if record is not None:
            found.append((entry, record, None, entry.view))
        elif name not in kept:
            others.append(entry.dataset)
    if others:
        app.notes.append(
            f"{len(others)} file(s) already in the inputs folder were not written "
            'by init and are left as they are; with signs = "mainframe" their '
            "signed fields must be in the mainframe's form: " + ", ".join(others)
        )
    return found


def _real_inputs(
    app: AppMap,
    inputs: Path,
    folders: list[Path],
    *,
    index: dict[str, Path] | None = None,
    mask_pii: bool = False,
    auto_signs: bool = False,
    subset: int | None = None,
    input_views: dict[str, str] | None = None,
    reimport: set[str] | None = None,
    view_retry: set[str] | None = None,
    kept: dict[str, tuple[str, bool, str]] | None = None,
) -> _RealRun:
    """Copy or convert each outside dataset found in a `--data` folder into
    *inputs* (`generate = "file"`). Uses the reading program's COBOL record
    layout when available (handling EBCDIC ``COMP-3``/binary fields, PII
    warnings/masking, and fail-honest decode / ``REDEFINES`` diagnostics).

    A dataset with a file in *inputs* already is left alone, with two
    exceptions the app.toml being replaced gives (`commands/app.py`):
    *reimport*, the datasets an earlier `app init` brought in from `--data`,
    converted again when `mask_pii` is set, so the copy made before masking
    was asked for does not stay behind with its PII; and *view_retry*, the
    datasets that earlier init generated records for and that now have a
    `view`, so the real file refused for its `REDEFINES` replaces them.
    Under `mask_pii` a *reimport* dataset whose source is no longer in
    `--data` is removed, with a note: it is init's own unmasked copy and
    cannot be written again masked. A source that is the inputs file itself
    is not brought in onto itself.

    *kept*: dataset -> (digest, masked, generate) of the files an earlier init wrote
    that are unchanged; when this run switches the app to mainframe signs,
    those are rewritten too (`_kept_native`)."""
    run = _RealRun()
    views_map = {k.upper(): v for k, v in (input_views or {}).items()}
    # A recorded view holds whether or not the file is brought in again:
    # it is how the kept file is read, and the next app.toml keeps it.
    for entry in app.inputs:
        entry.view = entry.view or views_map.get(entry.dataset.upper())
    unmasked = {name.upper() for name in reimport or ()} if mask_pii else set()
    if not folders:
        _refuse_unmasked_without_data(app, inputs, unmasked)
        return run
    again = {name.upper() for name in view_retry or ()}
    again |= unmasked
    for entry in app.inputs:
        existing = _input_file(inputs, entry.dataset)
        if existing is not None and entry.dataset.upper() not in again:
            continue
        foreign = _foreign_variants(inputs, entry.dataset, kept or {})
        if existing is not None and foreign:
            run.details.append(
                f"{entry.dataset}: not brought in again, since the inputs "
                f"folder also holds a file of that name that init did not "
                f"write ({', '.join(path.name for path in foreign)}); it is "
                f"left as it is"
                + (
                    ", and init's own unmasked copy with it"
                    if entry.dataset.upper() in unmasked
                    else ""
                )
            )
            continue
        source = find_data_file(folders, entry.dataset)
        if source is None:
            if existing is not None and entry.dataset.upper() in unmasked:
                _retire_unmasked(
                    run, entry, inputs, "since its source is no longer in --data"
                )
            continue
        if existing is not None and source.resolve() == existing.resolve():
            continue
        result, record = _ingest_one_real_input(
            app,
            entry,
            source,
            inputs,
            index=index or {},
            mask_pii=mask_pii,
            auto_signs=auto_signs,
            selected_view=entry.view,
            keep_spans=(
                _kept_spans(app, run, entry.dataset, folders, inputs)
                if mask_pii
                else []
            ),
        )
        if _collect_real_outcome(
            entry,
            result,
            mask_pii=mask_pii,
            done=run.done,
            details=run.details,
            pii_warnings=run.pii_warnings,
            masked_notes=run.masked_notes,
        ):
            run.detected_mainframe = True
        _after_real_input(
            run, entry, result, record, existing, inputs, mask_pii=mask_pii
        )
    auto_mainframe = _settle_signs(
        app, inputs, run, kept or {}, index or {}, auto_signs=auto_signs
    )
    _record_real_notes(
        app, run.done, run.details, run.pii_warnings, run.masked_notes, auto_mainframe
    )
    if subset is not None and subset > 0:
        from lucille.mock.jobstream.linked_inputs import apply_real_subset

        apply_real_subset(
            app, inputs, subset, only=set(run.ingested), framing=run.ingested
        )
    return run


def _settle_signs(
    app: AppMap,
    inputs: Path,
    run: _RealRun,
    kept: dict[str, tuple[str, bool, str]],
    index: dict[str, Path],
    *,
    auto_signs: bool,
) -> bool:
    """Put the files of this run in the app's sign form. True when the run
    switched the app to mainframe signs: the files an earlier init wrote
    are then rewritten with the ones brought in now."""
    if auto_signs and run.detected_mainframe and app.signs != MAINFRAME:
        app.signs = MAINFRAME
        run.resigned |= _signs_to_mainframe(
            app, inputs, [*run.native, *_kept_native(app, inputs, run, kept, index)]
        )
        return True
    if app.signs == MAINFRAME and run.native:
        # The mode did not change, but a file brought in now came in
        # GnuCOBOL's form: it is read as mainframe like the rest.
        run.resigned |= _signs_to_mainframe(app, inputs, run.native)
    return False


def _refuse_unmasked_without_data(
    app: AppMap, inputs: Path, unmasked: set[str]
) -> None:
    """`--mask-pii` with no `--data`: the files an earlier init brought in
    unmasked cannot be written again masked, and leaving them would make a
    run that was asked to mask read unmasked records. Stop and say what to
    pass; nothing is removed."""
    still = sorted(
        entry.dataset
        for entry in app.inputs
        if entry.dataset.upper() in unmasked
        and _input_file(inputs, entry.dataset) is not None
    )
    if still:
        raise ValueError(
            f"--mask-pii: {len(still)} file(s) an earlier init brought in "
            f"unmasked are still in {inputs} ({', '.join(still)}); repeat the "
            f"--data folder(s) they came from so they are written again "
            f"masked, or remove them"
        )


def _signs_to_mainframe(
    app: AppMap,
    inputs: Path,
    native: list[tuple[AppInput, Any, bool | None, str | None]],
) -> set[str]:
    """One sign mode holds for the whole module, so once a file switched it
    to `mainframe`, the files copied earlier in GnuCOBOL's form are
    rewritten in the mainframe's, or their negative values would be read
    wrong. Returns the datasets (upper case) rewritten."""
    rewritten = [
        entry.dataset
        for entry, record, line_sequential, view in native
        if normalize_signs(
            _input_file(inputs, entry.dataset) or inputs / entry.dataset,
            record,
            line_sequential,
            view,
        )
    ]
    if rewritten:
        app.notes.append(
            f"{len(rewritten)} data file(s) held signed fields in GnuCOBOL's form "
            'and were rewritten in the mainframe\'s to match signs = "mainframe": '
            + ", ".join(rewritten)
        )
    return {name.upper() for name in rewritten}


def _populate_generated_inputs(
    app: AppMap,
    inputs: Path,
    index: dict[str, Path],
    engine: SuiteEngine | None,
    *,
    linked_inputs: bool,
    scenario_inputs: bool,
    probes: bool,
    mask_pii: bool,
) -> None:
    """Populate missing outside datasets (key-linked first when cross-file
    keys exist, then per-program scenarios) and stage probes."""
    if linked_inputs and scenario_inputs and engine is not None:
        from lucille.mock.jobstream.linked_inputs import write_linked_inputs

        write_linked_inputs(app, inputs, mask_pii=mask_pii)
    if engine is not None and scenario_inputs:
        write_scenario_inputs(app, index, engine)
    if engine is not None and probes:
        write_probes(app, index, engine)


def write_probes(app: AppMap, index: dict[str, Path], engine: SuiteEngine) -> None:
    """Give each program that reads a dataset made inside the module (one
    an earlier step or job writes) probe records for that DD: lucille cobol's
    fixture scenarios for the program itself (both arms of each IF it tests
    on that input, the values either side of each comparison), written to
    `probes/<PROGRAM>.<DD>` next to the inputs folder. Every run, recorded
    or compared, appends them to what the step reads, so a guard in a later
    stage is exercised even when the records the module hands it never
    reach its threshold. The same probes go into both runs, so a dataset
    that differs differs because of the source, not the probes."""
    from lucille.mock.jobstream.datasets import program_files, reader_of

    outside = {
        reader
        for entry in app.inputs
        for reader in (reader_of(r) for r in entry.read_by)
        if reader is not None
    }
    folder = app.resolve(app.inputs_dir).parent / "probes"
    for program in app.programs:
        source = index.get(program.name)
        if source is None:
            continue
        files = program_files(
            source,
            engine,
            copybook_paths=list(app.copybook_paths),
            real_subprograms=real_subprograms(source, index),
            rows=app.rows,
            seed=app.seed,
            signs=app.signs,
        )
        for name, data in sorted(files.records.items()):
            dd = files.ddnames.get(name)
            if not dd or not data or (program.name, dd) in outside:
                continue
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f"{program.name}.{dd}"
            target.write_bytes(data)
            program.probes[dd] = target


def write_scenario_inputs(
    app: AppMap, index: dict[str, Path], engine: SuiteEngine
) -> None:
    """Write each outside dataset that has no file in the inputs folder yet
    from lucille cobol's fixture scenarios for the COBOL program that reads
    it first (`lucille.mock.jobstream.datasets`): every scenario's records,
    one after another, so the module runs on inputs that take each branch
    the reader tests on its input, not only random ones. The entry's
    `generate` becomes `scenarios`; an input whose reader yields no records
    keeps `layout` (random records at `run --record`)."""
    from lucille.mock.jobstream.datasets import program_files, reader_of

    inputs = app.resolve(app.inputs_dir)
    for entry in app.inputs:
        if entry.generate != "layout" or not entry.read_by:
            continue
        if _input_file(inputs, entry.dataset):
            continue
        reader = reader_of(entry.read_by[0])
        if reader is None or reader[0] not in index:
            continue
        source = index[reader[0]]
        files = program_files(
            source,
            engine,
            copybook_paths=list(app.copybook_paths),
            real_subprograms=real_subprograms(source, index),
            rows=app.rows,
            seed=app.seed,
            signs=app.signs,
        )
        data = files.for_dd(reader[1])
        if not data:
            continue
        inputs.mkdir(parents=True, exist_ok=True)
        (inputs / entry.dataset).write_bytes(data)
        entry.generate = "scenarios"


def utility_gap(program: str, step: Any, root: Path | None = None) -> str | None:
    """Why the job runner cannot emulate this IEBGENER / SORT step, or None.
    SORT control statements in a control-library member are read from the
    file of that name under *root* (`_member_file`); SYMNAMES symbols are
    replaced as the runner replaces them."""
    from lucille.mock.jobstream.sort_tasks import check_sort
    from lucille.mock.jobstream.utilities import (
        UtilityGap,
        apply_symnames,
        control_statements,
    )

    def lines_of(ddname: str) -> list[str] | None:
        dd = step.dd(ddname) if hasattr(step, "dd") else None
        cards = [] if dd is None else [c for c in dd.flatten() if not c.is_dummy]
        lines: list[str] = []
        for card in cards:
            if card.dataset:
                member = _member_file(root, card.dataset) if root is not None else None
                if member is None:
                    return None
                lines += split_source_lines(read_source(member))
            else:
                lines += card.instream_lines or []
        return lines

    if program in COPY_PROGRAMS:
        return _copy_gap(lines_of("SYSIN"))
    if program not in SORT_PROGRAMS:
        return None
    lines = lines_of("SYSIN")
    if lines is None:
        return "SORT control statements in a dataset"
    symnames: list[str] | None = []
    if hasattr(step, "dd") and step.dd("SYMNAMES") is not None:
        symnames = lines_of("SYMNAMES")
        if symnames is None:
            return "SORT SYMNAMES in a dataset"
    try:
        if symnames:
            lines = apply_symnames(lines, symnames)
        check_sort(control_statements(lines))
    except UtilityGap as exc:
        return f"SORT: {exc}"
    return None


def _copy_gap(lines: list[str] | None) -> str | None:
    """Why IEBGENER's control statements cannot be emulated, or None."""
    from lucille.mock.jobstream.sort_tasks import iebgener_plan
    from lucille.mock.jobstream.utilities import UtilityGap

    if lines is None:
        return "IEBGENER control statements in a dataset"
    try:
        iebgener_plan(lines)
    except UtilityGap as exc:
        return str(exc)
    return None


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _apply_db_edges(
    jobs: dict[str, AppJob],
    db_uses: list[tuple[str, str, str]],
    edge: Callable[[str, str], None],
) -> None:
    """Record DB2 table / IMS DBD reads and writes on jobs and add writer->reader edges."""
    writers: dict[str, list[str]] = {}
    readers: dict[str, list[str]] = {}
    for job_name, resource, role in db_uses:
        job = jobs[job_name]
        if role == "write":
            if resource not in job.db_writes:
                job.db_writes.append(resource)
            bucket = writers.setdefault(resource, [])
        else:
            if resource not in job.db_writes and resource not in job.db_reads:
                job.db_reads.append(resource)
            bucket = readers.setdefault(resource, [])
        if job_name not in bucket:
            bucket.append(job_name)
    for resource, consumers in readers.items():
        for consumer in consumers:
            for producer in writers.get(resource, []):
                edge(producer, consumer)


def _collect_rw_maps(
    jobs: dict[str, AppJob], uses: list[_Use]
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Populate each job's reads/writes lists and return ``(writers, readers)`` maps."""
    writers: dict[str, list[str]] = {}
    readers: dict[str, list[str]] = {}
    for use in uses:
        job = jobs[use.job]
        if use.role == "write":
            if use.dataset not in job.writes:
                job.writes.append(use.dataset)
            bucket = writers.setdefault(use.dataset, [])
        else:
            if use.dataset not in job.writes and use.dataset not in job.reads:
                job.reads.append(use.dataset)
            bucket = readers.setdefault(use.dataset, [])
        if use.job not in bucket:
            bucket.append(use.job)
    return writers, readers


def _add_dataset_edges(
    readers: dict[str, list[str]],
    writers: dict[str, list[str]],
    uses: list[_Use],
    edge: Callable[[str, str], None],
) -> None:
    """Add producer->consumer and user->deleter dependency edges."""
    for dataset, consumers in readers.items():
        for consumer in consumers:
            for producer in writers.get(dataset, []):
                edge(producer, consumer)
    for dataset in readers:
        for deleter in _deleters(dataset, uses):
            for user in [*readers.get(dataset, []), *writers.get(dataset, [])]:
                edge(user, deleter)


def _topo_order_jobs(
    app: AppMap, jobs: dict[str, AppJob], after: dict[str, list[str]]
) -> list[AppJob]:
    """Order jobs honoring *after* dependencies, breaking cycles in file order."""
    pending = sorted(jobs, key=lambda n: str(jobs[n].jcl))
    done: list[str] = []
    while pending:
        ready = [n for n in pending if set(after[n]) <= set(done)]
        if not ready:
            first = pending[0]
            waiting = ", ".join(n for n in after[first] if n not in done)
            app.notes.append(
                f"jobs {', '.join(pending)} wait on each other (a cycle in the datasets they "
                f"read, write and delete): {first} runs first although it waits on {waiting}"
            )
            ready = [first]
        for name in ready:
            done.append(name)
            pending.remove(name)
    return [jobs[n] for n in done]


def _order(
    app: AppMap,
    jobs: dict[str, AppJob],
    uses: list[_Use],
    db_uses: list[tuple[str, str, str]] = [],  # noqa: B006 - read only
) -> None:
    """Each job's reads and writes, and the jobs in an order that runs every
    writer of a dataset before the jobs that read it, and a job that deletes
    a dataset after every other job that uses it -- lucille jcl's lineage
    rules (`lucille.jcl.lineage`), applied to the datasets the job runner
    sees (plus DB2 table and IMS DBD read/write lineage). Ties keep file
    order; a cycle is broken at its first job in file order, with a note."""
    writers, readers = _collect_rw_maps(jobs, uses)
    after: dict[str, list[str]] = {name: [] for name in jobs}

    def edge(producer: str, consumer: str) -> None:
        if producer != consumer and producer not in after[consumer]:
            after[consumer].append(producer)

    _add_dataset_edges(readers, writers, uses, edge)
    _apply_db_edges(jobs, db_uses, edge)
    for name, job in jobs.items():
        job.after = after[name]
    app.jobs = _topo_order_jobs(app, jobs, after)


def _deleters(dataset: str, uses: list[_Use]) -> list[str]:
    """Jobs whose last DD on `dataset` deletes it (a job that deletes it and
    then creates it again is a writer, not a deleter)."""
    last: dict[str, _Use] = {}
    for use in uses:
        if use.dataset == dataset:
            last[use.job] = use
    return [job for job, use in last.items() if use.deletes]


def _inputs_and_outputs(
    app: AppMap, jobs: dict[str, AppJob], uses: list[_Use], index: dict[str, Path]
) -> None:
    written = {d for job in jobs.values() for d in job.writes}
    # A library some step writes a member of (`LIB(PROG)`) is made inside
    # the module, even when a later step reads it whole (#505: PRECOMP's
    # DBRMLIB(&PROG), read by BIND).
    written_libraries = {d.split("(", 1)[0] for d in written if "(" in d}
    inputs: dict[str, AppInput] = {}
    order = {job.name: i for i, job in enumerate(app.jobs)}
    first_reader: dict[str, tuple[int, int, _Use]] = {}
    for position, use in enumerate(uses):
        if (
            use.role != "read"
            or use.dataset in written
            or use.dataset in written_libraries
        ):
            continue
        entry = inputs.setdefault(use.dataset, AppInput(use.dataset))
        reader = f"{use.step} ({use.program} {use.dd})"
        if reader not in entry.read_by:
            entry.read_by.append(reader)
        if use.lrecl and not entry.lrecl:
            entry.lrecl = use.lrecl
        rank = (order.get(use.job, 0), position)
        if use.dataset not in first_reader or rank < first_reader[use.dataset][:2]:
            first_reader[use.dataset] = (rank[0], rank[1], use)
    for dataset, entry in inputs.items():
        use = first_reader[dataset][2]
        entry.generate = "layout" if use.program in index else "lines"
    app.inputs = [inputs[d] for d in sorted(inputs)]
    app.outputs = sorted(
        d
        for d in written
        if not any(d in job.reads and d not in job.writes for job in jobs.values())
    )


def _filter_real_db_mocks(
    mocks: list[tuple[str, list[str]]],
    *,
    real_db2: bool,
    real_ims: bool,
) -> list[tuple[str, list[str]]]:
    """Drop generated placeholder SQL/IMS mocks when real DB2 or IMS is active."""
    if not real_db2 and not real_ims:
        return mocks
    return [
        (header, body)
        for header, body in mocks
        if not (real_db2 and is_sql_mock_header(header))
        and not (real_ims and is_ims_mock_header(header))
    ]


def _program(
    app: AppMap,
    program: str,
    source: Path,
    steps: list[str],
    index: dict[str, Path],
    engine: SuiteEngine | None,
    *,
    ims_databases: list[str] | None = None,
) -> AppProgram:
    entry = AppProgram(program, source, steps, ims_databases=list(ims_databases or ()))
    entry.db2_tables = _db2_tables(source, app.copybook_paths)
    if engine is None:
        return entry
    with tempfile.TemporaryDirectory(prefix="lucille-mock-app-") as tmp:
        cut = Path(tmp) / f"{program}.cut"
        code = engine.generate(
            GenerateSuiteRequest(
                program=str(source),
                output=str(cut),
                force=True,
                seed=app.seed,
                copybook_path=[str(path) for path in app.copybook_paths],
                real=[str(real) for real in real_subprograms(source, index)],
            ),
            out=io.StringIO(),
        ).exit_code
        if code != 0 or not cut.is_file():
            app.notes.append(
                f"program {program}: lu mock generate could not scaffold it, so it has no mocks here (its steps will gap)"
            )
            return entry
        entry.mocks = _filter_real_db_mocks(
            resource_mocks(cut.read_text(encoding="utf-8")),
            real_db2=bool(app.ddl),
            real_ims=bool(app.dbd and app.psb and entry.ims_databases),
        )
    return entry


def resource_mocks(cut_text: str) -> list[tuple[str, list[str]]]:
    """(header, dedented body lines) of each resource MOCK (SQL, CICS, DLI,
    CALL, MQ, ACCEPT) in the first case of a generated suite."""
    mocks: list[tuple[str, list[str]]] = []
    in_case = 0
    in_mock = False
    header: str | None = None  # None: a file MOCK, whose body is skipped
    body: list[str] = []
    for line in cut_text.split("\n"):
        stripped = line.strip()
        if in_mock:
            if re.match(r"^END-MOCK\.?$", stripped, re.IGNORECASE):
                if header is not None:
                    mocks.append((header, _dedent(body)))
                in_mock = False
            else:
                body.append(line)
            continue
        if stripped.upper().startswith("TESTCASE "):
            in_case += 1
            if in_case > 1:
                break
            continue
        match = _MOCK_LINE_RE.match(stripped)
        if match is None:
            continue
        in_mock = True
        body = []
        header = (
            mock_header(stripped[len("MOCK") :])
            if match.group("cat").upper() in _RESOURCE_CATEGORIES
            else None
        )
    return mocks


def _dedent(lines: list[str]) -> list[str]:
    body = [line.rstrip() for line in lines]
    while body and not body[-1].strip():
        body.pop()
    margins = [len(line) - len(line.lstrip()) for line in body if line.strip()]
    cut = min(margins) if margins else 0
    return [line[cut:] for line in body]


def _db2_tables(source: Path, copybook_paths: list[Path]) -> list[str]:
    from lucille.cobol import parse_cobol

    try:
        text = read_source(source)
        expanded = _expanded(text, source, [str(p) for p in copybook_paths])
        ast = parse_cobol(expanded, filename=source.name).ast
    except Exception:  # noqa: BLE001 - a program that does not parse lists no tables
        logger.debug("cannot parse %s", source, exc_info=True)
        return []
    if ast is None:
        return []
    tables: list[str] = []
    for node in ast.find_all_by_type("ExecSQLStatement"):
        for table in getattr(node, "tables", None) or []:
            name = str(table).upper()
            if name not in tables:
                tables.append(name)
    return sorted(tables)


def _stub(program: str, entries: list[tuple[str, Any]]) -> AppStub:
    """The default stand-in: each output dataset gets the records of the
    step's input datasets, one after the other (a pass-through), or is
    empty when the step reads none."""
    stub = AppStub(program, [name for name, _ in entries])
    for _, step in entries:
        inputs = [
            (dd.name or "").upper()
            for dd in step.dd_statements
            if dd.name and is_input_dd(dd)
        ]
        for dd in step.dd_statements:
            if not dd.name or dd.sysout is not None or not is_output_dd(dd):
                continue
            ddname = dd.name.upper()
            if ddname in stub.outputs:
                continue
            stub.outputs[ddname] = "copy " + " ".join(inputs) if inputs else "empty"
    return stub


# -- app.toml ----------------------------------------------------------------


def _q(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def _lit(text: str) -> str:
    """A TOML literal string when it can be one (no escapes to read)."""
    if "'" in text or "\n" in text or any(ord(c) < 32 for c in text):
        return _q(text)
    return f"'{text}'"


def _list(items: list[str]) -> str:
    return "[" + ", ".join(_q(i) for i in items) + "]"


def _ml(lines: list[str]) -> str:
    body = "\n".join(lines)
    if "'''" not in body:
        return "'''\n" + body + "\n'''"
    return _q(body)


def _input_toml_lines(entry: AppInput) -> list[str]:
    lines = [
        "",
        "[[input]]",
        f"dataset = {_q(entry.dataset)}",
        f"read_by = {_list(entry.read_by)}",
        f"generate = {_q(entry.generate)}",
    ]
    if entry.lrecl:
        lines.append(f"lrecl = {entry.lrecl}")
    if entry.view:
        lines.append(f"view = {_q(entry.view)}")
    if entry.sha256:
        # what init wrote; `init --force` only replaces a file still like it
        lines.append(f"sha256 = {_q(entry.sha256)}")
    if entry.masked:
        lines.append("masked = true")
    return lines


def _db_config_toml_lines(app: AppMap, rel: Callable[[Path], str]) -> list[str]:
    lines: list[str] = []
    for key, paths in (
        ("ddl", app.ddl),
        ("db_seed", app.db_seed),
        ("dbd", app.dbd),
        ("psb", app.psb),
        ("ims_data", app.ims_data),
    ):
        if paths:
            lines.append(f"{key} = {_list([rel(p) for p in paths])}")
    return lines


def _job_db_toml_lines(job: AppJob) -> list[str]:
    lines: list[str] = []
    if job.db_reads:
        lines.append(f"db_reads = {_list(job.db_reads)}")
    if job.db_writes:
        lines.append(f"db_writes = {_list(job.db_writes)}")
    return lines


def _program_ims_toml_lines(program: AppProgram) -> list[str]:
    return (
        [f"ims_databases = {_list(program.ims_databases)}"]
        if program.ims_databases
        else []
    )


def _format_programs_toml(
    programs: list[AppProgram], rel: Callable[[Path], str]
) -> list[str]:
    out = [
        "",
        "# ---- Programs with source: DB2 tables and the mocks of their resources ----",
        "# Each [[program.mock]] body replaces the generated MOCK body in the step's run;",
        "# delete one to fall back to the generated placeholder.",
        "# probes: DD = file of records appended to what the program reads there in",
        "# every run (lu cobol scenarios for the program, so its own IFs are",
        "# exercised whatever earlier stages hand it); delete one to drop it.",
    ]
    for program in programs:
        out += [
            "",
            "[[program]]",
            f"name = {_q(program.name)}",
            f"source = {_q(rel(program.source))}",
            f"steps = {_list(program.steps)}",
            f"db2_tables = {_list(program.db2_tables)}",
            *_program_ims_toml_lines(program),
        ]
        if program.probes:
            probes = ", ".join(
                f"{dd} = {_q(rel(path))}" for dd, path in sorted(program.probes.items())
            )
            out.append(f"probes = {{ {probes} }}")
        for header, body in program.mocks:
            out += [
                "",
                "[[program.mock]]",
                f"mock = {_lit(header)}",
                f"body = {_ml(body)}",
            ]
    return out


def _format_stubs_toml(stubs: list[AppStub]) -> list[str]:
    out = [
        "",
        "# ---- Step programs with no source: what each stands for ----",
        '# outputs: DD = "copy DD [DD ...]" (the step\'s input records), "empty", or',
        '# "file PATH" (relative to this file). rc: the return code it ends with.',
    ]
    for stub in stubs:
        out += [
            "",
            "[[stub]]",
            f"program = {_q(stub.program)}",
            f"steps = {_list(stub.steps)}",
            f"rc = {stub.rc}",
        ]
        if stub.steps_only:
            out.insert(len(out) - 3, f"# {stub.reason}" if stub.reason else "")
            out.append("steps_only = true")
        outputs = ", ".join(f"{k} = {_q(v)}" for k, v in stub.outputs.items())
        out.append(f"outputs = {{ {outputs} }}" if outputs else "outputs = {}")
    return out


def write_app_toml(app: AppMap, path: Path) -> str:
    """Render `app` as an editable app.toml; also write it to `path`."""
    base = path.parent.resolve()

    def rel(p: Path) -> str:
        return _rel(p if p.is_absolute() else app.root / p, base) if p else ""

    out = [
        f"# lu mock app: the {app.name} application module, mapped by `lu mock app init`.",
        "# Edit freely: `lu mock app run --record` records a run, `lu mock app run`",
        "# compares a later one. Paths are relative to this file.",
        "",
        "[app]",
        f"name = {_q(app.name)}",
        f"jcl = {_list([rel(p) for p in app.jcl])}",
        f"src = {_list([rel(p) for p in app.src])}",
        f"copybook_path = {_list([rel(p) for p in app.copybook_paths])}",
        f"proclib = {_list([rel(p) for p in app.proclib])}",
        *_db_config_toml_lines(app, rel),
        "# Datasets from outside the module, one file per dataset name.",
        f"inputs = {_q(rel(app.inputs_dir))}",
        "# What --record writes: expected/<JOB>/<dataset>.",
        f"expected = {_q(rel(app.expected_dir))}",
        f"rows = {app.rows}",
        f"seed = {app.seed}",
        f"timeout = {app.timeout}",
        *_signs_lines(app),
        "",
    ]
    for note in app.notes:
        out.append(f"# note: {note}")
    if app.notes:
        out.append("")
    if app.outputs:
        out.append("# The module's results (written by a job, read by no other job):")
        out.extend(f"#   {d}" for d in app.outputs)
        out.append("")
    if app.order:
        out.append(
            "# The run's job sequence (a job named twice runs twice); delete it to"
        )
        out.append("# run every [[job]] below once, in their order.")
        out.append(f"order = {_list(app.order)}")
        out.append("")
    out.append("# ---- Jobs, in the order they run ----")
    for job in app.jobs:
        out += [
            "",
            "[[job]]",
            f"name = {_q(job.name)}",
            f"jcl = {_q(rel(job.jcl))}",
            f"after = {_list(job.after)}",
            f"reads = {_list(job.reads)}",
            f"writes = {_list(job.writes)}",
            *_job_db_toml_lines(job),
            "steps = " + _list([f"{s} {p}" for s, p in job.steps]),
        ]
    out += ["", "# ---- Datasets that come from outside the module ----"]
    out.append(
        '# generate = "linked" (app init wrote key-linked datasets from the scan),'
    )
    out.append('# "scenarios" (app init wrote it into the inputs folder from')
    out.append(
        "# lucille cobol's fixture scenarios for the program that reads it first),"
    )
    out.append('# "file" (app init copied it from a --data folder),')
    out.append('# "layout" (from that program\'s record layout) or "lines" (numbered')
    out.append(
        "# placeholder lines); used by --record when the inputs folder has no file of"
    )
    out.append("# that name. Put the real file there.")
    for entry in app.inputs:
        out.extend(_input_toml_lines(entry))
    out.extend(_format_programs_toml(app.programs, rel))
    out.extend(_format_stubs_toml(app.stubs))
    text = "\n".join(out) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")
    return text


def load_app_toml(path: Path) -> AppMap:
    """Read an app.toml (see :func:`write_app_toml`)."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    base = path.parent.resolve()

    def p(text: str) -> Path:
        return Path(text) if Path(text).is_absolute() else base / text

    section = data.get("app", {})
    app = AppMap(
        root=base,
        name=str(section.get("name") or base.name),
        jcl=[p(x) for x in section.get("jcl", [])],
        src=[p(x) for x in section.get("src", [])],
        copybook_paths=[p(x) for x in section.get("copybook_path", [])],
        proclib=[p(x) for x in section.get("proclib", [])],
        inputs_dir=p(section.get("inputs", "app/inputs")),
        expected_dir=p(section.get("expected", "app/expected")),
        rows=int(section.get("rows", 10)),
        seed=int(section.get("seed", 0)),
        timeout=int(section.get("timeout", 60)),
        signs=_signs(section.get("signs", NATIVE)),
        ddl=[p(x) for x in section.get("ddl", [])],
        db_seed=[p(x) for x in section.get("db_seed", [])],
        dbd=[p(x) for x in section.get("dbd", [])],
        psb=[p(x) for x in section.get("psb", [])],
        ims_data=[p(x) for x in section.get("ims_data", [])],
    )
    app.order = [str(x).upper() for x in section.get("order", [])]
    for job in data.get("job", []):
        app.jobs.append(
            AppJob(
                str(job["name"]).upper(),
                p(job["jcl"]),
                after=[str(x).upper() for x in job.get("after", [])],
                reads=list(job.get("reads", [])),
                writes=list(job.get("writes", [])),
                db_reads=list(job.get("db_reads", [])),
                db_writes=list(job.get("db_writes", [])),
            )
        )
    for entry in data.get("input", []):
        app.inputs.append(
            AppInput(
                str(entry["dataset"]).upper(),
                read_by=list(entry.get("read_by", [])),
                generate=str(entry.get("generate", "layout")),
                lrecl=entry.get("lrecl"),
                view=str(entry["view"]) if entry.get("view") else None,
                sha256=str(entry["sha256"]) if entry.get("sha256") else None,
                masked=entry.get("masked") is True,
            )
        )
    for program in data.get("program", []):
        app.programs.append(
            AppProgram(
                str(program["name"]).upper(),
                p(program["source"]) if program.get("source") else base,
                steps=list(program.get("steps", [])),
                db2_tables=list(program.get("db2_tables", [])),
                ims_databases=list(program.get("ims_databases", [])),
                mocks=[
                    (str(m["mock"]), str(m.get("body", "")).strip("\n").split("\n"))
                    for m in program.get("mock", [])
                ],
                probes={
                    str(dd).upper(): p(str(path))
                    for dd, path in dict(program.get("probes", {})).items()
                },
            )
        )
    for stub in data.get("stub", []):
        outputs = {}
        for dd, action in dict(stub.get("outputs", {})).items():
            action = str(action)
            verb, _, argument = action.partition(" ")
            if verb.lower() == "file" and argument.strip():
                action = f"file {p(argument.strip())}"
            outputs[str(dd).upper()] = action
        app.stubs.append(
            AppStub(
                str(stub["program"]).upper(),
                steps=list(stub.get("steps", [])),
                rc=int(stub.get("rc", 0)),
                outputs=outputs,
                steps_only=bool(stub.get("steps_only", False)),
            )
        )
    return app


# -- the run -------------------------------------------------------------------


def placeholder_lines(dataset: str, rows: int, lrecl: int | None) -> bytes:
    """`rows` numbered lines naming `dataset`, `lrecl` (default 80) wide,
    newline-terminated -- an input for a utility or a stub, which have no
    record layout to generate from."""
    width = lrecl or 80
    lines = []
    for number in range(1, rows + 1):
        text = f"{number:08d} {dataset}"[:width].ljust(width)
        lines.append(text.encode("latin-1") + b"\n")
    return b"".join(lines)


def _resolved_paths(app: AppMap, paths: list[Path]) -> list[Path]:
    return [app.resolve(p) for p in paths]


def _stage_app_inputs(
    app: AppMap,
    inputs: Path,
    catalog: Path,
    record: bool,
    report: dict[str, Any],
) -> None:
    """Create missing placeholder inputs (when recording) and copy all inputs into *catalog*."""
    if record:
        inputs.mkdir(parents=True, exist_ok=True)
        for entry in app.inputs:
            if entry.generate != "lines" or _input_file(inputs, entry.dataset):
                continue
            (inputs / entry.dataset).write_bytes(
                placeholder_lines(entry.dataset, app.rows, entry.lrecl)
            )
            report["generated_inputs"].append(entry.dataset)
    if inputs.is_dir():
        for path in sorted(inputs.iterdir()):
            if path.is_file():
                shutil.copyfile(path, catalog / path.name.upper())


def _collect_generated_inputs(
    job_report: dict[str, Any],
    catalog: Path,
    inputs: Path,
    report: dict[str, Any],
) -> None:
    """Copy datasets generated during one job run back into the app's inputs folder."""
    for dataset in job_report.get("generated_inputs", []):
        # The JCL names the dataset: a path-like name (#155, #212)
        # must not read outside the catalog or write outside inputs.
        generated = catalog_file(catalog, dataset)
        kept = catalog_file(inputs, dataset)
        if generated is None or kept is None:
            continue
        if generated.is_file() and not _input_file(inputs, dataset):
            inputs.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(generated, kept)
            report["generated_inputs"].append(dataset)


def run_application(
    app: AppMap,
    *,
    record: bool = False,
    engine: SuiteEngine | None = None,
    work_dir: Path | None = None,
    keep: bool = False,
    only: list[str] | None = None,
    progress: Callable[[str], None] | None = None,
    trace_dir: Path | None = None,
    allow_degraded: bool = False,
) -> dict[str, Any]:
    """Run every job of `app` in order through one catalog; the app report.
    With `trace_dir`, each COBOL step's trace and coverage go in
    `trace_dir/<JOB>/` and the steps in run order in `trace_dir/path.json`."""
    work = _work_folder(work_dir)
    catalog = work / "catalog"
    catalog.mkdir()
    inputs = app.resolve(app.inputs_dir)
    expected = app.resolve(app.expected_dir)
    report: dict[str, Any] = {
        "version": APP_REPORT_VERSION,
        "app": app.name,
        "mode": "record" if record else "compare",
        "jobs": [],
        "generated_inputs": [],
        "notes": [],
    }
    try:
        _stage_app_inputs(app, inputs, catalog, record, report)
        stubs = {
            s.program: StubSpec(
                rc=s.rc,
                outputs=dict(s.outputs),
                steps=frozenset(x.upper() for x in s.steps)
                if s.steps_only
                else frozenset(),
            )
            for s in app.stubs
        }
        mocks = {prog.name: dict(prog.mocks) for prog in app.programs if prog.mocks}
        probes = {prog.name: prog.probes for prog in app.programs if prog.probes}
        wanted = {name.upper() for name in only or []}
        by_name = {job.name: job for job in app.jobs}
        sequence = [by_name[n] for n in app.order if n in by_name] or app.jobs
        seen: dict[str, int] = {}
        source_index = index_sources(_resolved_paths(app, app.src))
        ddl_paths = _resolved_paths(app, app.ddl)
        db_seed_paths = _resolved_paths(app, app.db_seed)
        dbd_paths = _resolved_paths(app, app.dbd)
        psb_paths = _resolved_paths(app, app.psb)
        ims_data_paths = _resolved_paths(app, app.ims_data)
        for job in sequence:
            if wanted and job.name not in wanted:
                continue
            seen[job.name] = seen.get(job.name, 0) + 1
            # A job run again keeps its outputs apart: expected/<JOB>.<n>.
            run_name = (
                job.name if seen[job.name] == 1 else f"{job.name}.{seen[job.name]}"
            )
            if progress is not None:
                progress(f"job {run_name} ({_rel(job.jcl, app.root)})")
            job_expected = expected / run_name
            if record and job_expected.exists():
                shutil.rmtree(job_expected)
            before = {p.name for p in catalog.iterdir()}
            options = JobOptions(
                jcl=job.jcl,
                sources=list(app.src),
                data=catalog,
                expected=job_expected,
                copybook_paths=[str(p) for p in app.copybook_paths],
                proc_paths=[str(p) for p in app.proclib],
                record=record,
                generate_inputs=record,
                input_rows=app.rows,
                seed=app.seed,
                work_dir=work,
                keep=keep,
                timeout=app.timeout,
                engine=engine,
                source_index=source_index,
                signs=app.signs,
                carry=catalog,
                stubs=stubs,
                mocks=mocks,
                probes=probes,
                trace_dir=_job_trace(trace_dir, run_name),
                allow_degraded=allow_degraded,
                ddl=ddl_paths,
                db_seed=db_seed_paths,
                dbd=dbd_paths,
                psb=psb_paths,
                ims_data=ims_data_paths,
            )
            job_report = run_job_stream(options)
            _collect_generated_inputs(job_report, catalog, inputs, report)
            job_report["name"] = run_name
            job_report["new_datasets"] = sorted(
                {p.name for p in catalog.iterdir()} - before - CARRY_INTERNAL_NAMES
            )
            report["jobs"].append(job_report)
        report["verdict"] = _app_verdict(report["jobs"], record)
        report["first_failure"] = next(
            (
                j["name"]
                for j in report["jobs"]
                if j.get("verdict") not in ("passed", "recorded")
            ),
            None,
        )
        _note_degraded_jobs(report)
        _note_execution_path(report, trace_dir)
        return report
    finally:
        if keep:
            report["work_dir"] = str(work)
        else:
            shutil.rmtree(work, ignore_errors=True)


def _work_folder(work_dir: Path | None) -> Path:
    """A fresh folder for the run, under `work_dir` (made when missing)."""
    if work_dir is not None:
        work_dir.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="lucille-mock-app-", dir=work_dir))


def _job_trace(trace_dir: Path | None, run_name: str) -> Path | None:
    return None if trace_dir is None else trace_dir / run_name


def _note_degraded_jobs(report: dict[str, Any]) -> None:
    degraded = [
        {"job": j.get("name"), "steps": j.get("degraded_steps", [])}
        for j in report.get("jobs", [])
        if j.get("degraded_steps")
    ]
    if degraded:
        report["trust_verdict"] = "degraded"
        report["degraded_jobs"] = degraded


def _note_execution_path(report: dict[str, Any], trace_dir: Path | None) -> None:
    if trace_dir is not None:
        report["execution_path"] = str(write_execution_path(trace_dir, report["jobs"]))


def _path_lines(report: dict[str, Any]) -> list[str]:
    if not report.get("execution_path"):
        return []
    traced = sum(
        1 for j in report.get("jobs", []) for s in j.get("steps", []) if s.get("trace")
    )
    readable = readable_path_of(report["execution_path"])
    return [
        f"  execution path: {readable} ({traced} COBOL steps traced;"
        " steps: path.json beside it)",
        f"  lines that ran, on the source: {source_view_of(report['execution_path'])}",
    ]


def _signs_lines(app: AppMap) -> list[str]:
    if app.signs == NATIVE:
        return []
    return [
        "# How signed DISPLAY fields keep their sign in the data: mainframe is",
        "# { and A-I for a positive last digit, } and J-R for a negative one.",
        f"signs = {_q(app.signs)}",
    ]


def _input_files(folder: Path, dataset: str) -> list[Path]:
    """The files of *folder* named *dataset*, in any case."""
    if not folder.is_dir():
        return []
    return sorted(
        path
        for path in folder.iterdir()
        if path.is_file() and path.name.upper() == dataset.upper()
    )


def _input_file(folder: Path, dataset: str) -> Path | None:
    return next(iter(_input_files(folder, dataset)), None)


def _signs(value: Any) -> str:
    if value not in SIGN_MODES:
        raise ValueError(f"signs must be one of {', '.join(SIGN_MODES)}: {value!r}")
    return str(value)


def _app_verdict(jobs: list[dict[str, Any]], record: bool) -> str:
    verdicts = [j.get("verdict") for j in jobs]
    if any(v == "incomplete" for v in verdicts):
        return "incomplete"
    if any(v == "failed" for v in verdicts):
        return "failed"
    return "recorded" if record else "passed"


def format_app_console(report: dict[str, Any]) -> str:
    jobs = report.get("jobs", [])
    counts: dict[str, int] = {}
    for job in jobs:
        counts[str(job.get("verdict"))] = counts.get(str(job.get("verdict")), 0) + 1
    summary = ", ".join(f"{n} {v}" for v, n in sorted(counts.items()))
    lines = [
        f"APP {report.get('app')}: {report.get('verdict')} ({len(jobs)} jobs: {summary or 'none'})"
    ]
    for job in jobs:
        steps = job.get("steps", [])
        ran = sum(1 for s in steps if s.get("status") == "ran")
        stubbed = sum(1 for s in steps if s.get("kind") == "stub")
        lines.append(
            f"  job {job.get('name'):<9} {job.get('verdict'):<10} {ran}/{len(steps)} steps ran"
            + (f", {stubbed} stubbed" if stubbed else "")
        )
        if job.get("verdict") not in ("passed", "recorded"):
            for step in steps:
                if step.get("status") in ("gap", "abended", "failed"):
                    lines.append(
                        f"      step {step['name']} {step.get('program') or ''}: {step['status']} -- {step.get('detail', '')}"
                    )
            for dataset in job.get("datasets", []):
                if dataset.get("status") in ("differs", "missing", "new"):
                    detail = f" -- {dataset['detail']}" if dataset.get("detail") else ""
                    lines.append(
                        f"      dataset {dataset['name']}: {dataset['status']}{detail}"
                    )
            for gap in job.get("gaps", []):
                if not any(gap.startswith(f"step {s['name']} ") for s in steps):
                    lines.append(f"      gap: {gap}")
    if report.get("first_failure"):
        lines.append(f"  first job that did not pass: {report['first_failure']}")
    for dataset in report.get("generated_inputs", []):
        lines.append(f"  generated input dataset: {dataset}")
    lines.extend(_path_lines(report))
    return "\n".join(lines)


def write_job_datasets(
    root: Path,
    jcl: list[Path],
    out_dir: Path,
    engine: SuiteEngine,
    *,
    src: list[Path] | None = None,
    copybook_paths: list[Path] | None = None,
    proclib: list[Path] | None = None,
    rows: int = 10,
    seed: int = 0,
    scenarios: str = "all",
    force: bool = False,
) -> tuple[list[WrittenDataset], list[str]]:
    """Write every dataset the jobs in `jcl` read and none of them writes,
    named by its DSN, into `out_dir`: from the record layout of the COBOL
    program that reads it first, or numbered lines when a utility or a
    program with no source reads it first. (written, notes)."""
    from lucille.mock.jobstream.datasets import (
        ProgramFiles,
        WrittenDataset,
        program_files,
        reader_of,
    )

    def absolute(paths: list[Path] | None) -> list[Path] | None:
        return [p.resolve() for p in paths] if paths else None

    app = map_application(
        root,
        jcl=absolute(jcl),
        src=absolute(src),
        copybook_paths=absolute(copybook_paths),
        proclib=absolute(proclib),
        inputs_dir=out_dir.resolve(),
        rows=rows,
        seed=seed,
        engine=None,
    )
    notes = list(app.notes)
    if not app.jobs:
        return [], [*notes, f"no JCL job in {', '.join(str(p) for p in jcl)}"]
    index = index_sources(app.src)
    cache: dict[str, ProgramFiles] = {}
    written: list[WrittenDataset] = []
    for entry in app.inputs:
        target = out_dir / entry.dataset
        if target.exists() and not force:
            notes.append(f"{target} exists (use --force to replace it)")
            continue
        reader = reader_of(entry.read_by[0]) if entry.read_by else None
        data: bytes | None = None
        how = "lines"
        if reader is not None and reader[0] in index:
            program, dd = reader
            if program not in cache:
                cache[program] = program_files(
                    index[program],
                    engine,
                    copybook_paths=list(app.copybook_paths),
                    real_subprograms=real_subprograms(index[program], index),
                    rows=rows,
                    seed=seed,
                    scenarios=scenarios,
                )
            files = cache[program]
            data = files.for_dd(dd)
            if data is None:
                notes.append(
                    f"{entry.dataset}: {files.error or f'{program} has no file for DD {dd}'}; numbered lines instead"
                )
            else:
                how = scenarios
        if data is None:
            data = placeholder_lines(entry.dataset, rows, entry.lrecl)
        out_dir.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        first = entry.read_by[0] if entry.read_by else ""
        written.append(WrittenDataset(entry.dataset, how, len(data), first))
    return written, notes
