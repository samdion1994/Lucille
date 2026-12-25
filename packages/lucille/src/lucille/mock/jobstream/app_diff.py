"""`lu mock app diff`: which datasets an uncommitted change makes differ.

The recipe the app runner documents (init with the change in place, record
without it, run with it) as one command that never touches the work tree:

1. copy the work tree (with its ``.git``) to a scratch folder, ``new/``;
2. map the module there (``app init``, or the checkout's own ``app.toml``),
   so the scenario inputs and probes are written for the changed program;
3. copy ``new/`` to ``base/`` and check the base revision's tracked files
   out there without overlay, so a file the change added is gone too
   (``app.toml`` and the inputs folder are kept, so both runs read the
   same ones; see :func:`restore_base`);
4. ``app run --record`` in ``base/``, then ``app run`` in ``new/`` against
   that recording.

The datasets the second run names as different are the answer. A job that
did not run in either tree is reported, never guessed.

Only the jobs the change can reach are mapped and run (:mod:`.app_reach`):
a job that runs, copies or names no changed member and shares no dataset
with one that does writes the same bytes in both runs. ``--all-jobs`` runs
every job.
"""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.cobol.api import COPYBOOK_SUFFIXES as COBOL_COPYBOOK_SUFFIXES
from lucille.cobol.api import SOURCE_SUFFIXES as COBOL_SOURCE_SUFFIXES
from lucille.core.cli_flags import is_option_like
from lucille.core.paths import find_executable
from lucille.core.source_io import read_source
from lucille.jcl.api import has_job_card
from lucille.mock.engine.suite_engine import SuiteEngine

#: Folders tried, in order, for the datasets from outside the module when
#: neither --inputs nor an app.toml names one.
INPUT_FOLDERS = ("app/inputs", "data", "inputs")

_GENERATION = re.compile(r"\([+-]?\d+\)$")


@dataclass
class AppDiff:
    """What `app diff` found."""

    root: Path
    base: str
    changed_files: list[str] = field(default_factory=list)
    #: catalogued datasets that differ (or that only one run wrote), GDGs
    #: named without the generation
    differs: list[str] = field(default_factory=list)
    #: dataset -> how it differs (from the compare run's report)
    details: dict[str, str] = field(default_factory=dict)
    #: datasets a job leaves different and a later job writes back the same
    #: (not in ``differs``): dataset -> which jobs
    restored: dict[str, str] = field(default_factory=dict)
    #: steps or jobs that did not run, so the answer may be incomplete
    gaps: list[str] = field(default_factory=list)
    #: the jobs that ran, in order
    order: list[str] = field(default_factory=list)
    #: jobs of the module, when only the ones the change reaches ran (else 0)
    jobs_total: int = 0
    #: no job runs, copies or names a changed member: nothing was run
    unreached: bool = False
    generated_inputs: list[str] = field(default_factory=list)
    problem: str | None = None
    report: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "root": str(self.root),
            "base": self.base,
            "changed_files": self.changed_files,
            "differs": self.differs,
            "details": self.details,
            "restored": self.restored,
            "gaps": self.gaps,
            "order": self.order,
            "jobs_total": self.jobs_total or len(self.order),
            "unreached": self.unreached,
            "generated_inputs": self.generated_inputs,
            "problem": self.problem,
        }


def _git_program(cwd: Path) -> str:
    """The absolute path of git, found on PATH outside the current folder
    and *cwd*: a bare "git" would also be looked up there. Raises
    FileNotFoundError, as running a missing git would."""
    git = find_executable("git", exclude=[cwd])
    if git is None:
        raise FileNotFoundError(errno.ENOENT, "git is not on PATH", "git")
    return git


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [_git_program(cwd), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


def git_top(root: Path) -> Path | None:
    done = _git(["rev-parse", "--show-toplevel"], root)
    return Path(done.stdout.strip()) if done.returncode == 0 else None


def changed_tracked_files(top: Path, base: str) -> list[str] | None:
    """Tracked files that differ from *base* in the work tree, or None when
    *base* is not a revision (or would reach git as an option, #25)."""
    if is_option_like(base):
        return None
    done = _git(["diff", "--name-only", "--no-renames", base, "--"], top)
    if done.returncode != 0:
        return None
    return [n for n in done.stdout.splitlines() if n]


def dataset_base_name(name: str) -> str:
    """A GDG generation ``A.B(+1)`` as its base ``A.B``."""
    return _GENERATION.sub("", name)


def restore_base(tree: Path, base: str, keep: list[Path]) -> str | None:
    """Make the copy *tree* hold *base*'s tracked files: rewrite the files
    the change edited and remove the ones it added (a new program, or the
    new name of a renamed one, would otherwise shadow the base's; #91).
    Each path in *keep* (``app.toml``, the inputs folder) is put back as
    the change has it, files the change added inside included, so both
    runs read the same ones. Untracked files are never touched.

    The checkout writes a private copy of the index: in a ``git worktree``
    checkout the copied ``.git`` file points at the user's own gitdir, and
    the user's staged changes must survive. The error message, or None."""
    stash = Path(tempfile.mkdtemp(prefix="keep-", dir=tree.parent))
    try:
        saved = []
        for index, path in enumerate(keep):
            if path.is_relative_to(tree) and path.exists():
                copy = stash / str(index)
                if path.is_dir():
                    shutil.copytree(path, copy, symlinks=True)
                else:
                    shutil.copy2(path, copy)
                saved.append((copy, path))
        env = _private_index(tree, stash / "index")
        if env is None:
            return f"git checkout {base} failed: no git index under {tree}"
        done = subprocess.run(
            [_git_program(tree), "checkout", "--no-overlay", "-q", base, "--", "."],
            cwd=str(tree),
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        if done.returncode != 0:
            return f"git checkout {base} failed: {done.stderr.strip()}"
        for copy, path in saved:
            if copy.is_dir():
                shutil.copytree(copy, path, symlinks=True, dirs_exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(copy, path)
        return None
    finally:
        shutil.rmtree(stash, ignore_errors=True)


def _private_index(tree: Path, index: Path) -> dict[str, str] | None:
    """An environment whose ``GIT_INDEX_FILE`` is a copy, at *index*, of
    the index git would use in *tree*; None when there is none."""
    import os

    found = _git(["rev-parse", "--git-path", "index"], tree)
    if found.returncode != 0:
        return None
    source = Path(found.stdout.strip())
    if not source.is_absolute():
        source = tree / source
    if source.is_file():
        shutil.copy2(source, index)
    return {**os.environ, "GIT_INDEX_FILE": str(index)}


def _inputs_folder(root: Path, given: str | None) -> str:
    if given:
        return given
    for name in INPUT_FOLDERS:
        if (root / name).is_dir():
            return name
    return INPUT_FOLDERS[0]


_DIFFERENT = ("differs", "missing", "new")


def _dataset_detail(dataset: dict[str, Any], job: Any) -> str:
    detail = f"{dataset['status']} in job {job}"
    if dataset.get("detail"):
        text = str(dataset["detail"])
        detail += f": {text[:100]}" + ("..." if len(text) > 100 else "")
    return detail


def differing_datasets(report: dict[str, Any]) -> tuple[list[str], dict[str, str]]:
    """The datasets a compare run names as differing or missing, GDGs by
    base name, with each one's detail.

    The run compares a dataset after every job that writes it, and the
    answer is how the run leaves it: the last of those jobs decides. A
    dataset that differs after one job and that a later job writes back
    the same is not in the list (:func:`restored_datasets` names it). A
    GDG generation (``A.B(+1)``) is a dataset of its own each time, so one
    that differs keeps its base in the list whatever a later job writes."""
    last: dict[str, str | None] = {}
    generations: dict[str, str] = {}
    for job in report.get("jobs", []):
        for dataset in job.get("datasets", []):
            full = str(dataset["name"])
            name = dataset_base_name(full)
            different = dataset.get("status") in _DIFFERENT
            detail = _dataset_detail(dataset, job.get("name")) if different else None
            if name != full:
                if detail is not None:
                    generations.setdefault(name, detail)
            else:
                last[name] = detail
    names = {n: d for n, d in last.items() if d is not None}
    for name, detail in generations.items():
        names.setdefault(name, detail)
    return sorted(names), names


def restored_datasets(report: dict[str, Any]) -> dict[str, str]:
    """Datasets that differ after one job and match again after a later
    job that writes them: dataset -> "differs after job A, the same after
    job B". They are not part of the answer (the run leaves them as it did
    before the change), but a reader of the jobs would expect them in it."""
    differed: dict[str, str] = {}
    restored: dict[str, str] = {}
    for job in report.get("jobs", []):
        for dataset in job.get("datasets", []):
            name = str(dataset["name"])
            if dataset_base_name(name) != name:
                continue
            if dataset.get("status") in _DIFFERENT:
                differed[name] = str(job.get("name"))
                restored.pop(name, None)
            elif name in differed:
                restored[name] = (
                    f"differs after job {differed.pop(name)}, "
                    f"the same after job {job.get('name')}"
                )
    return restored


def report_gaps(report: dict[str, Any]) -> list[str]:
    gaps = []
    for job in report.get("jobs", []):
        for step in job.get("steps", []):
            if step.get("status") in ("gap", "abended", "failed"):
                gaps.append(
                    f"job {job.get('name')} step {step.get('name')} "
                    f"{step.get('program') or ''}: {step.get('status')}"
                    + (f" -- {step['detail']}" if step.get("detail") else "")
                )
    return gaps


def app_diff(
    root: Path,
    *,
    base: str = "HEAD",
    inputs: str | None = None,
    order: list[str] | None = None,
    engine: SuiteEngine | None = None,
    work_dir: Path | None = None,
    keep: bool = False,
    progress: Callable[[str], None] | None = None,
    all_jobs: bool = False,
) -> AppDiff:
    """Run the module at *base* and with the work tree's changes; see the
    module docstring. Only the jobs the change can reach run
    (:mod:`.app_reach`), unless *all_jobs*."""
    root = root.resolve()
    result = AppDiff(root=root, base=base)
    top = git_top(root)
    if top is None:
        result.problem = f"{root} is not in a git work tree, so there is no base"
        return result
    changed = changed_tracked_files(top, base)
    if changed is None:
        result.problem = f"{base} is not a revision of {top}"
        return result
    result.changed_files = changed
    if not changed:
        result.problem = f"no tracked file differs from {base}"
        return result
    scratch = Path(tempfile.mkdtemp(prefix="lucille-mock-app-diff-", dir=work_dir))
    try:
        run = _Run(result, top, scratch, engine, progress)
        if _map_new_tree(run, inputs, list(order or []), all_jobs):
            _run_both(run)
        return result
    finally:
        if keep:
            result.details.setdefault("(work folder)", str(scratch))
        else:
            _rmtree_safe(scratch)


def _rmtree_safe(path: Path) -> None:
    """Remove *path*, clearing read-only bits (e.g. ``.git/objects`` on Windows)."""
    if not path.exists():
        return

    def _handle_err(func: Any, target: str, _exc: Any) -> None:
        try:
            st = os.lstat(target)
            if not stat.S_ISLNK(st.st_mode) and st.st_nlink <= 1:
                os.chmod(target, stat.S_IWRITE)
            parent = os.path.dirname(target)
            if parent:
                pst = os.lstat(parent)
                if stat.S_ISDIR(pst.st_mode):
                    os.chmod(parent, pst.st_mode | stat.S_IWUSR)
            func(target)
        except OSError:
            pass

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_handle_err)
    else:  # pragma: no cover - Python 3.11 fallback
        shutil.rmtree(path, onerror=_handle_err)


@dataclass
class _Run:
    """One `app diff`: where its two trees are and what it was asked."""

    result: AppDiff
    top: Path
    scratch: Path
    engine: SuiteEngine | None
    progress: Callable[[str], None] | None
    #: The jobs to run when the checkout's own app.toml maps more of them.
    only: list[str] | None = None

    @property
    def new_top(self) -> Path:
        return self.scratch / "new"

    @property
    def new_root(self) -> Path:
        return self.new_top / self.result.root.relative_to(self.top)

    def say(self, text: str) -> None:
        if self.progress is not None:
            self.progress(text)


def _copytree_linked(
    src_root: Path,
    dst_root: Path,
    *,
    copy_names: frozenset[str] = frozenset(
        {".git", "app", "inputs", "data", "expected", "probes"}
    ),
    copy_paths: frozenset[Path] = frozenset(),
    copy_subtrees: tuple[Path, ...] = (),
) -> None:
    """Copy *src_root* to *dst_root*, hardlinking immutable source files."""
    resolved_subtrees = tuple(p.resolve() for p in copy_subtrees)

    def _copy(src: str, dst: str) -> None:
        src_path = Path(src)
        if src_path in copy_paths or src_path.name == "app.toml":
            shutil.copy2(src, dst)
            return
        if resolved_subtrees:
            try:
                resolved_src = src_path.resolve()
                if any(resolved_src.is_relative_to(sub) for sub in resolved_subtrees):
                    shutil.copy2(src, dst)
                    return
            except OSError:
                shutil.copy2(src, dst)
                return
        try:
            rel_parts = src_path.relative_to(src_root).parts
        except ValueError:
            rel_parts = src_path.parts
        if any(part in copy_names for part in rel_parts):
            shutil.copy2(src, dst)
            return
        try:
            os.link(src, dst)
        except OSError:
            shutil.copy2(src, dst)

    shutil.copytree(src_root, dst_root, symlinks=True, copy_function=_copy)


def _app_subtrees(app_toml: Path) -> tuple[Path, ...]:
    from lucille.mock.jobstream.app import load_app_toml

    if not app_toml.is_file():
        return ()
    mapped = load_app_toml(app_toml)
    return (
        mapped.resolve(mapped.inputs_dir),
        mapped.resolve(mapped.expected_dir),
    )


def _map_new_tree(
    run: _Run, inputs: str | None, order: list[str], all_jobs: bool
) -> bool:
    """Copy the work tree to ``new/`` and make sure it holds an ``app.toml``
    of the jobs to run. False when there is nothing to run: the result says
    why (a problem, or a change no job reaches)."""
    from lucille.mock.jobstream.app import OrderError as UnknownJobs
    from lucille.mock.jobstream.app import (
        load_app_toml,
        map_application,
        write_app_toml,
    )
    from lucille.mock.jobstream.app_reach import reached_jobs

    result, new_root = run.result, run.new_root
    subtrees = _app_subtrees(result.root / "app.toml")
    if inputs is not None:
        subtrees = (*subtrees, Path(_inputs_folder(result.root, inputs)))
    _copytree_linked(run.top, run.new_top, copy_subtrees=subtrees)
    changed = [run.new_top / name for name in result.changed_files]
    app_toml = new_root / "app.toml"
    if app_toml.is_file():
        reach = None if all_jobs else reached_jobs(load_app_toml(app_toml), changed)
        if reach is not None:
            result.jobs_total, run.only = reach.total, reach.jobs
        return reach is None or bool(reach.jobs) or _unreached(result)
    folder = Path(_inputs_folder(new_root, inputs))
    only_jobs = None
    if not all_jobs:
        found = _reached_job_files(new_root, folder, changed, order)
        if found is not None:
            result.jobs_total, only_jobs, order = found
            if not only_jobs:
                return _unreached(result)
    run.say("mapping the module (app init) with the change in place")
    try:
        app = map_application(
            new_root,
            inputs_dir=folder,
            engine=run.engine,
            order=order,
            only_jobs=only_jobs,
        )
    except UnknownJobs as exc:
        raise OrderError(str(exc)) from exc
    if not app.jobs:
        result.problem = f"no JCL job under {result.root}"
        return False
    write_app_toml(app, app_toml)
    return True


class OrderError(ValueError):
    """``--order`` names a job the module does not have: a usage error,
    whichever map finds it (the light map of `_reached_job_files`, or the
    full map that --all-jobs and a whole-module change go through)."""


def _reached_job_files(
    root: Path, inputs: Path, changed: list[Path], order: list[str]
) -> tuple[int, list[Path], list[str]] | None:
    """(jobs under *root*, the JCL members of the jobs *changed* reaches,
    *order* cut to those jobs), or None when every job must run (no job
    found, or a change to the run itself).

    Three steps, so that a checkout of thousands of programs parses only
    the programs that matter: a light map of every job (no program parsed)
    gives the jobs reached by name and every job sharing a dataset with
    them; a full map of those jobs alone gives each DD's real role, and
    with it the jobs the change reaches (`app_reach.reached_jobs`)."""
    from lucille.mock.jobstream.app import map_application
    from lucille.mock.jobstream.app_reach import (
        directly_reached,
        reached_jobs,
        sharing_jobs,
    )

    light = map_application(root, inputs_dir=inputs, light=True)
    names = {job.name for job in light.jobs}
    unknown = [name.upper() for name in order if name.upper() not in names]
    if unknown:
        raise OrderError(f"--order names jobs that are not here: {', '.join(unknown)}")
    direct = directly_reached(light, changed) if light.jobs else None
    if direct is None:
        return None
    near = sharing_jobs(light.jobs, direct)
    if not near:
        return len(light.jobs), [], []
    closer = map_application(
        root,
        inputs_dir=inputs,
        only_jobs=[job.jcl for job in light.jobs if job.name in near],
    )
    reach = reached_jobs(closer, changed)
    if reach is None:
        return None
    kept = set(reach.jobs)
    if order:
        order = [name for name in order if name.upper() in kept]
        kept = kept if order else set()
    return (
        len(light.jobs),
        [job.jcl for job in closer.jobs if job.name in kept],
        order,
    )


def _unreached(result: AppDiff) -> bool:
    result.unreached = True
    return False


def _run_both(run: _Run) -> None:
    """Record the module at the base in ``base/``, run it with the change
    in ``new/`` against that recording, and read the answer off the second
    run's report."""
    from lucille.mock.jobstream.app import load_app_toml, run_application

    result, new_root, scratch = run.result, run.new_root, run.scratch
    base, base_top = result.base, scratch / "base"
    app_toml = new_root / "app.toml"
    mapped = load_app_toml(app_toml)
    _copytree_linked(
        run.new_top,
        base_top,
        copy_paths=frozenset(
            {*(run.new_top / name for name in result.changed_files), app_toml}
        ),
        copy_subtrees=(
            mapped.resolve(mapped.inputs_dir),
            mapped.resolve(mapped.expected_dir),
        ),
    )
    base_root = base_top / result.root.relative_to(run.top)
    survivors = [app_toml, mapped.resolve(mapped.inputs_dir)]
    failure = restore_base(
        base_top,
        base,
        [
            base_root / p.resolve().relative_to(new_root.resolve())
            for p in survivors
            if p.resolve().is_relative_to(new_root.resolve())
        ],
    )
    if failure is not None:
        result.problem = failure
        return
    run.say(f"recording the module at {base}")
    base_app = load_app_toml(base_root / "app.toml")
    recorded = run_application(
        base_app,
        record=True,
        engine=run.engine,
        work_dir=scratch,
        only=run.only,
        progress=run.progress,
    )
    base_gaps = report_gaps(recorded)
    new_app = load_app_toml(app_toml)
    result.generated_inputs = _share_generated_inputs(base_app, new_app)
    result.order = [
        name
        for name in (list(new_app.order) or [j.name for j in new_app.jobs])
        if run.only is None or name in run.only
    ]
    expected = new_app.resolve(new_app.expected_dir)
    if expected.exists():
        shutil.rmtree(expected)
    recording = base_app.resolve(base_app.expected_dir)
    if recording.is_dir():
        shutil.copytree(recording, expected)
    run.say("running the module with the change")
    compared = run_application(
        new_app,
        engine=run.engine,
        work_dir=scratch,
        only=run.only,
        progress=run.progress,
    )
    result.report = compared
    new_gaps = report_gaps(compared)
    result.gaps = [
        *(f"in both runs: {g}" for g in base_gaps if g in new_gaps),
        *(f"at {base} only: {g}" for g in base_gaps if g not in new_gaps),
        *(f"with the change only: {g}" for g in new_gaps if g not in base_gaps),
    ]
    result.differs, result.details = differing_datasets(compared)
    result.restored = restored_datasets(compared)
    steps = _step_statuses(recorded) + _step_statuses(compared)
    if steps and "ran" not in steps:
        result.problem = _nothing_ran(steps, result.gaps)
        return
    programs = _changed_programs(result.changed_files)
    if programs is None:
        return  # only a copybook or other member changed: any program may use it
    changed = _step_statuses(recorded, programs) + _step_statuses(compared, programs)
    if changed and "ran" not in changed:
        # an IEFBR14 or SORT step ran, but none running the change did
        result.problem = _changed_never_ran(sorted(programs), changed, result.gaps)


#: Suffixes of a program's own source: its stem is the program a step runs.
_PROGRAM_SUFFIXES = frozenset({".cbl", ".cob", ".cobol", ".pli", ".pl1", ".asm"})


def _changed_programs(changed_files: list[str]) -> set[str] | None:
    """The programs the change edits, by source file stem; None when it
    edits no program source (only a copybook, which reaches programs of
    other names this cannot tell, or other files). A changed program that
    no step ran is reported even when other files changed with it."""
    programs = {
        Path(name).stem.upper()
        for name in changed_files
        if Path(name).suffix.lower() in _PROGRAM_SUFFIXES
    }
    return programs or None


def _step_statuses(
    report: dict[str, Any], programs: set[str] | None = None
) -> list[str]:
    """The status of every step a run report holds (only the steps running
    one of *programs*, when given)."""
    return [
        str(step.get("status"))
        for job in report.get("jobs", [])
        for step in job.get("steps", [])
        if programs is None or str(step.get("program") or "").upper() in programs
    ]


def _changed_never_ran(programs: list[str], steps: list[str], gaps: list[str]) -> str:
    """The problem when no step running a changed program ran: the other
    steps' datasets match, but the change itself was never compared."""
    problem = _nothing_ran(steps, gaps)
    lead = "no step ran, with or without the change, so nothing was compared"
    named = ", ".join(programs[:5]) + (", ..." if len(programs) > 5 else "")
    return problem.replace(
        lead,
        f"no step running the changed program ({named}) ran, with or without "
        "the change, so the change was not compared",
        1,
    )


def _nothing_ran(steps: list[str] | None = None, gaps: list[str] | None = None) -> str:
    """The problem when no step ran with or without the change: nothing was
    compared, so "no dataset comes out different" would be a false answer.
    The reason follows the step statuses: every step bypassed (COND / IF)
    says so; the toolchain is named only when a step could not run (a
    missing compiler fails every step the same way in both runs); the
    gaps found (a missing PROC...) are listed."""
    steps = steps if steps is not None else ["gap"]
    lead = "no step ran, with or without the change, so nothing was compared"
    if all(status == "bypassed" for status in steps):
        return lead + ": every step was bypassed (COND / IF) in both runs"
    why = _toolchain_reason() if "gap" in steps else None
    shown = "; ".join((gaps or [])[:3]) + ("; ..." if len(gaps or []) > 3 else "")
    if why and shown:
        # both: a missing PROC stays a gap once the toolchain is fixed
        return f"{lead}: {why}. Gaps: {shown} (--json lists every gap)"
    if why:
        return f"{lead}: {why}"
    if shown:
        return f"{lead}: {shown} (--json lists every gap)"
    return lead + " (every step failed in both runs; --json lists the gaps)"


def _toolchain_reason() -> str | None:
    """Why the COBOL toolchain cannot run, or None when it can."""
    from lucille.mock.runtime.toolchain import active, decision

    try:
        failure = active().toolchain_failure()
    except Exception as exc:  # the probe failing is itself the reason
        return str(exc).splitlines()[0] if str(exc) else type(exc).__name__
    if not failure:
        return None
    return (
        f"the {decision().backend} COBOL toolchain cannot run ({failure}); "
        "see lu mock setup"
    )


def _share_generated_inputs(base_app: Any, new_app: Any) -> list[str]:
    """Give the changed tree the outside datasets the recording run had to
    generate (placeholder lines for a dataset no file was given for). Both
    runs must read the same inputs: without this the second run finds the
    dataset missing, its step gaps, and what the job writes is reported as
    different although the change never touched it."""
    made = base_app.resolve(base_app.inputs_dir)
    wanted = new_app.resolve(new_app.inputs_dir)
    if not made.is_dir():
        return []
    generated: list[str] = []
    for path in sorted(made.iterdir()):
        if path.is_file() and not (wanted / path.name).exists():
            wanted.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, wanted / path.name)
            generated.append(path.name)
    return generated


#: Lines of one list a hook's answer keeps (the command prints them all).
HOOK_LIST_LINES = 15


def _listed(lines: list[str], limit: int | None) -> list[str]:
    if limit is None or len(lines) <= limit:
        return lines
    more = len(lines) - limit
    return [*lines[:limit], f"  ... and {more} more (lu mock app diff lists them)"]


def _how_it_ran(diff: AppDiff) -> str:
    """One sentence: which jobs ran, of how many, and why not the rest."""
    ran = len(diff.order)
    files = ", ".join(diff.changed_files)
    if diff.jobs_total > ran:
        return (
            f"Ran {ran} of {diff.jobs_total} jobs at {diff.base} and with the "
            f"change to {files}, in this order: {', '.join(diff.order)}. The "
            f"other {diff.jobs_total - ran} neither run, copy nor name a changed "
            "member and share no dataset with a job that does, so they write "
            "the same with and without the change (--all-jobs runs them too)."
        )
    return (
        f"Ran the module at {diff.base} and with the change to {files} "
        f"(jobs in order: {', '.join(diff.order)})."
    )


def format_app_diff(diff: AppDiff, *, list_lines: int | None = None) -> str:
    """The answer first (the datasets that differ), then how the module was
    run, then the steps that did not run. *list_lines* cuts each of the
    lists after the answer (a hook's output is capped; the answer is not
    cut)."""
    if diff.problem:
        return f"lu mock app diff: {diff.problem}"
    if diff.unreached:
        return (
            "lu mock app diff: No catalogued dataset comes out different: none "
            f"of the {diff.jobs_total} jobs runs, copies or names a changed "
            f"member ({', '.join(diff.changed_files)}), so no job was run. "
            "`lu mock app diff --all-jobs` runs every job anyway."
        )
    if diff.differs:
        count = len(diff.differs)
        lines = [
            f"lu mock app diff: {count} catalogued "
            f"dataset{'s come' if count > 1 else ' comes'} out different:"
        ]
        lines += [f"  {name} ({diff.details[name]})" for name in diff.differs]
    else:
        lines = ["lu mock app diff: No catalogued dataset comes out different."]
    if diff.restored:
        lines.append(
            "Not in that list, because a later job writes them back as they were "
            "without the change:"
        )
        lines += _listed(
            [f"  {name} ({how})" for name, how in sorted(diff.restored.items())],
            list_lines,
        )
    lines.append(_how_it_ran(diff))
    if diff.generated_inputs:
        lines.append(
            "Generated placeholder input data (no input file existed): "
            + ", ".join(diff.generated_inputs)
        )
    if diff.gaps:
        lines.append(
            "Steps that did not run (one that failed in both runs failed the same "
            "way with and without the change):"
        )
        lines += _listed([f"  {gap}" for gap in diff.gaps], list_lines)
    return "\n".join(lines)


# -- reading a question ---------------------------------------------------------

_NAME_LIST = re.compile(
    r"\b[A-Z@#$][A-Z0-9@#$]{0,7}(?:\s*,\s*(?:and\s+|then\s+)?[A-Z@#$][A-Z0-9@#$]{0,7}){2,}\b"
)
_LIST_NAME = re.compile(r"[A-Z@#$][A-Z0-9@#$]{0,7}")
_DATASET_WORD = re.compile(r"\bdata ?sets?\b|\bDSNs?\b", re.IGNORECASE)

#: Suffixes of the members a change to which `app diff --hook` acts on.
SOURCE_SUFFIXES = (
    COBOL_SOURCE_SUFFIXES + COBOL_COPYBOOK_SUFFIXES + (".jcl", ".proc", ".prc")
)


def job_members(root: Path) -> set[str]:
    """Upper-cased stems of every file under *root* that holds a JOB card."""
    from lucille.mock.jobstream.app import _looks_like_jcl

    names: set[str] = set()
    for path in root.rglob("*"):
        if ".git" in path.parts or not path.is_file():
            continue
        try:
            if _looks_like_jcl(path) and has_job_card(read_source(path)):
                names.add(path.stem.upper())
        except OSError:
            continue
    return names


def order_from_text(text: str, jobs: set[str]) -> list[str]:
    """The jobs a question lists in run order: the longest comma-separated
    list of three or more names that are all jobs of the checkout (``A, B,
    C``), or ``[]`` when it lists none. Case matters: job names are written
    in capitals, so prose never matches."""
    best: list[str] = []
    for match in _NAME_LIST.finditer(text):
        names = [
            n for n in _LIST_NAME.findall(match.group(0)) if n not in ("AND", "THEN")
        ]
        if all(n in jobs for n in names) and len(names) > len(best):
            best = names
    return best


def asks_about_datasets(prompt: str) -> bool:
    return bool(_DATASET_WORD.search(prompt))


def changed_sources(files: list[str]) -> list[str]:
    return [f for f in files if Path(f).suffix.lower() in SOURCE_SUFFIXES]


# -- the hook's cache -----------------------------------------------------------


def change_fingerprint(top: Path, base: str, order: list[str]) -> str | None:
    """A key for the work tree's change: the base commit, the diff and the
    order. The hook fires on every prompt; an unchanged key reuses the last
    answer instead of running the module again."""
    import hashlib

    if is_option_like(base):
        return None
    head = _git(["rev-parse", base], top)
    diff = _git(["diff", "--no-renames", base, "--"], top)
    if head.returncode or diff.returncode:
        return None
    digest = hashlib.sha256()
    for part in (head.stdout, diff.stdout, ",".join(order)):
        digest.update(part.encode() + b"\0")
    return digest.hexdigest()


def _cache_file(top: Path) -> Path | None:
    done = _git(["rev-parse", "--absolute-git-dir"], top)
    if done.returncode:
        return None
    return Path(done.stdout.strip()) / "lucille" / "app-diff.json"


def cached_answer(top: Path, key: str) -> str | None:
    path = _cache_file(top)
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path else None
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and data.get("key") == key:
        return str(data.get("text") or "")
    return None


def store_answer(top: Path, key: str, text: str) -> None:
    path = _cache_file(top)
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"key": key, "text": text}), encoding="utf-8")
    except OSError:
        pass
