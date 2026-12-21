"""Which jobs of a mapped application a change can reach.

`lu mock app diff` runs the module twice. A job that neither runs, copies,
includes nor names a changed member, and that shares no dataset with a job
that does, writes the same bytes in both runs: running it tells nothing.
This module finds the jobs that are left, so a change to one program of a
checkout with hundreds of jobs runs the few jobs that matter.

Two closures, both wider than the truth, never narrower:

1. **By name.** A member is reached when it is a changed file or its text
   spells, as a whole word, the name of a reached member (a program's file
   stem and PROGRAM-ID, a copybook, a PROC, an INCLUDE or control member).
   That covers COPY, CALL 'X', EXEC PGM=X, EXEC PROC and a member named on
   a DD without parsing anything; a name spelled in a comment only adds a
   job. A job is reached when its JCL member is.
2. **By dataset.** From the reached jobs, down: every job that reads or
   writes a dataset one of them writes. Then up: every job that must run
   before one of those (`AppJob.after`, the writers of what it reads), so
   the kept jobs find their inputs as in a full run.

What it cannot see is a program name built at run time (a dynamic CALL
whose literal appears nowhere). `app diff --all-jobs` runs every job.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from lucille.core.source_io import read_source

if TYPE_CHECKING:
    from lucille.mock.jobstream.app import AppJob, AppMap

#: Characters of a COBOL or JCL name: a match must not sit inside a longer one.
_NAME_CHARS = "A-Z0-9@#$_-"
_PROGRAM_ID = re.compile(r"PROGRAM-ID\.?\s+['\"]?([A-Z0-9][A-Z0-9-]*)")
_SKIP_DIRS = {".git", ".lucille", ".mockymock", "__pycache__", "node_modules", ".venv"}
#: A member larger than this is data, not source: it is not searched.
_MAX_MEMBER_BYTES = 4_000_000


@dataclass
class Reach:
    """The jobs a change reaches, in the application's run order."""

    jobs: list[str] = field(default_factory=list)
    #: Jobs of the application (reached or not).
    total: int = 0
    #: The reached jobs that run, copy or name a changed member themselves.
    direct: list[str] = field(default_factory=list)


def _names(path: Path, text: str | None) -> set[str]:
    """The names another member can spell to mean *path*."""
    names = {path.name.upper(), path.stem.upper()}
    if text is not None:
        found = _PROGRAM_ID.search(text)
        if found:
            names.add(found.group(1))
    return {n for n in names if n}


def _member_texts(app: AppMap) -> dict[Path, str]:
    """Upper-cased text of every member of the application's JCL, PROC,
    source, copybook, DDL, DBD, and PSB folders (searched recursively)."""
    texts: dict[Path, str] = {}
    folders = [
        *app.jcl,
        *app.proclib,
        *app.src,
        *app.copybook_paths,
        *app.ddl,
        *app.dbd,
        *app.psb,
    ]
    for folder in dict.fromkeys(app.resolve(f).resolve() for f in folders):
        files = [folder] if folder.is_file() else sorted(folder.rglob("*"))
        for path in files:
            if path in texts or not path.is_file():
                continue
            if _SKIP_DIRS.intersection(path.relative_to(folder).parts[:-1]):
                continue
            try:
                if path.stat().st_size > _MAX_MEMBER_BYTES:
                    continue
                texts[path] = read_source(path).upper()
            except (OSError, UnicodeError):
                continue
    return texts


def reached_members(texts: dict[Path, str], changed: list[Path]) -> set[Path]:
    """The members of *texts* the *changed* files reach by name (closure 1).
    A changed file need not exist (the change deleted it) nor be a member."""
    reached = {path for path in changed if path in texts}
    words = set()
    for path in changed:
        words |= _names(path, texts.get(path))
    seen: set[str] = set()
    while words - seen:
        fresh = sorted(words - seen, key=len, reverse=True)
        seen |= words
        spelled = re.compile(
            f"(?<![{_NAME_CHARS}])(?:{'|'.join(map(re.escape, fresh))})"
            f"(?![{_NAME_CHARS}])"
        )
        for path, text in texts.items():
            if path not in reached and spelled.search(text):
                reached.add(path)
                words |= _names(path, text)
    return reached


def _library(dataset: str) -> str:
    """``LIB(MEMBER)`` as ``LIB``: a step that reads the library whole reads
    the member too."""
    return dataset.split("(", 1)[0]


def _touched(job: AppJob) -> set[str]:
    return (
        {_library(d) for d in (*job.reads, *job.writes)}
        | set(job.db_reads)
        | set(job.db_writes)
    )


def dataset_closure(jobs: list[AppJob], start: set[str]) -> set[str]:
    """*start* (job names) with every job that shares a dataset or DB2/IMS
    resource one of them writes, then every job that runs before one of
    those (closure 2)."""
    by_name = {job.name: job for job in jobs}
    kept = {name for name in start if name in by_name}
    written: set[str] = set()
    grew = True
    while grew:
        written = {_library(d) for name in kept for d in by_name[name].writes} | {
            r for name in kept for r in by_name[name].db_writes
        }
        more = {job.name for job in jobs if _touched(job) & written} - kept
        kept |= more
        grew = bool(more)
    pending = list(kept)
    while pending:
        for before in by_name[pending.pop()].after:
            if before in by_name and before not in kept:
                kept.add(before)
                pending.append(before)
    return kept


def sharing_jobs(jobs: list[AppJob], start: set[str]) -> set[str]:
    """*start* (job names) with every job that shares a dataset or DB2/IMS
    resource with one of them, whatever each does with it, through any
    number of jobs. Wider than :func:`dataset_closure` whatever the DDs'
    real roles are, so it can be taken from a light map
    (`map_application(light=True)`): the jobs outside it need no closer look."""
    touched = {job.name: _touched(job) for job in jobs}
    kept = {name for name in start if name in touched}
    datasets: set[str] = set()
    grew = True
    while grew:
        datasets = set().union(*(touched[name] for name in kept)) if kept else set()
        more = {name for name, used in touched.items() if used & datasets} - kept
        kept |= more
        grew = bool(more)
    return kept


def _is_global_input(resolved: Path, app: AppMap) -> bool:
    """True when *resolved* is app.toml, inputs_dir, or a DB2/IMS seed or DDL file."""
    root = app.root.resolve()
    inputs = app.resolve(app.inputs_dir).resolve()
    if resolved == root / "app.toml" or resolved.is_relative_to(inputs):
        return True
    global_roots = (*app.ddl, *app.db_seed, *app.ims_data)
    return any(
        resolved == app.resolve(p).resolve()
        or resolved.is_relative_to(app.resolve(p).resolve())
        for p in global_roots
    )


def directly_reached(app: AppMap, changed: list[Path]) -> set[str] | None:
    """The jobs whose JCL member the *changed* files reach by name, or None
    when the change is to the run itself (see :func:`reached_jobs`)."""
    for path in changed:
        if _is_global_input(path.resolve(), app):
            return None
    members = reached_members(_member_texts(app), [p.resolve() for p in changed])
    return {job.name for job in app.jobs if app.resolve(job.jcl).resolve() in members}


def reached_jobs(app: AppMap, changed: list[Path]) -> Reach | None:
    """The jobs of *app* that *changed* (absolute paths) can reach, or None
    when the change is to the run itself (``app.toml``, a file of the
    inputs folder), which every job may read."""
    direct = directly_reached(app, changed)
    if direct is None:
        return None
    kept = dataset_closure(app.jobs, direct)
    return Reach(
        jobs=[job.name for job in app.jobs if job.name in kept],
        total=len(app.jobs),
        direct=[job.name for job in app.jobs if job.name in direct],
    )
