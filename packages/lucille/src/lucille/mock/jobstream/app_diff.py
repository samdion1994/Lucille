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
"""

from __future__ import annotations

import errno
import json
import re
import shutil
import subprocess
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
    order: list[str] = field(default_factory=list)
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
    command: Callable[[list[str]], int] | None = None,
    work_dir: Path | None = None,
    keep: bool = False,
    progress: Callable[[str], None] | None = None,
) -> AppDiff:
    """Run the module at *base* and with the work tree's changes; see the
    module docstring."""
    from lucille.mock.jobstream.app import (
        load_app_toml,
        map_application,
        run_application,
        write_app_toml,
    )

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
        new_top, base_top = scratch / "new", scratch / "base"
        shutil.copytree(top, new_top, symlinks=True)
        new_root = new_top / root.relative_to(top)
        app_toml = new_root / "app.toml"
        if not app_toml.is_file():
            if progress is not None:
                progress("mapping the module (app init) with the change in place")
            app = map_application(
                new_root,
                inputs_dir=Path(_inputs_folder(new_root, inputs)),
                command=command,
                order=list(order or []),
            )
            if not app.jobs:
                result.problem = f"no JCL job under {root}"
                return result
            write_app_toml(app, app_toml)
        shutil.copytree(new_top, base_top, symlinks=True)
        base_root = base_top / root.relative_to(top)
        mapped = load_app_toml(app_toml)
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
            return result
        if progress is not None:
            progress(f"recording the module at {base}")
        base_app = load_app_toml(base_root / "app.toml")
        recorded = run_application(
            base_app,
            record=True,
            command=command,
            work_dir=scratch,
            progress=progress,
        )
        base_gaps = report_gaps(recorded)
        new_app = load_app_toml(app_toml)
        result.order = list(new_app.order) or [j.name for j in new_app.jobs]
        expected = new_app.resolve(new_app.expected_dir)
        if expected.exists():
            shutil.rmtree(expected)
        recording = base_app.resolve(base_app.expected_dir)
        if recording.is_dir():
            shutil.copytree(recording, expected)
        if progress is not None:
            progress("running the module with the change")
        compared = run_application(
            new_app, command=command, work_dir=scratch, progress=progress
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
        return result
    finally:
        if keep:
            result.details.setdefault("(work folder)", str(scratch))
        else:
            shutil.rmtree(scratch, ignore_errors=True)


def format_app_diff(diff: AppDiff) -> str:
    if diff.problem:
        return f"lu mock app diff: {diff.problem}"
    lines = [
        f"lu mock app diff: ran the module at {diff.base} and with the change "
        f"to {', '.join(diff.changed_files)} (jobs in order: {', '.join(diff.order)})."
    ]
    if diff.differs:
        count = len(diff.differs)
        lines.append(
            f"{count} catalogued dataset{'s come' if count > 1 else ' comes'} "
            "out different:"
        )
        lines += [f"  {name} ({diff.details[name]})" for name in diff.differs]
    else:
        lines.append("No catalogued dataset comes out different.")
    if diff.restored:
        lines.append(
            "Not in that list, because a later job writes them back as they were "
            "without the change:"
        )
        lines += [f"  {name} ({how})" for name, how in sorted(diff.restored.items())]
    if diff.gaps:
        lines.append(
            "Steps that did not run (one that failed in both runs failed the same "
            "way with and without the change):"
        )
        lines += [f"  {gap}" for gap in diff.gaps]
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
