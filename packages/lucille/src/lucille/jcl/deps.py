"""``lu jcl deps``: the programs and PROCs each job runs.

:func:`deps` is the library call; :func:`deps_main` its command line, whose
JSON is one object for one file and a list for several.

``programs`` counts the programs run inside the job's PROCs too: the job is
exploded with the in-stream PROCs, the ``--proc-path`` libraries and the
bundled IBM templates.  A PROC found nowhere is listed in
``unresolved_procedures`` (its programs are unknown).  ``warnings`` holds
the exploded job's warnings (an undefined symbol, a missing INCLUDE member); a
job that cannot be exploded at all (a circular PROC call, nesting too deep)
keeps the programs its own steps name, with the reason there.

A step that runs the load module an earlier step made (``EXEC
PGM=*.LKED.SYSLMOD``) is resolved against the earlier steps' DDs: the member
of the dataset that DD names (``&&GOSET(GO)`` runs ``GO``) goes in
``programs``; a DD whose DSN is itself a backward reference is followed to
the dataset at the end of the chain.  Each such reference is listed in
``program_references``; one
that names no earlier DD, or a dataset without a member, stays out of
``programs`` and gets a ``warnings`` entry.

A launcher step (IKJEFT01/1A/1B, DFSRRC00/02, BPXBATCH) also runs the
programs :func:`~.program_profiles._launched.step_launched_programs` reads,
which go in ``programs`` beside the launcher, as ``lu scan`` records
them; each find, REXX execs too, is listed in ``launched_programs``. A TSO
step whose commands are in a ``SYSTSIN`` dataset, and that runs nothing
else known, gets a ``warnings`` entry.
"""

from __future__ import annotations

import argparse
import re
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from lucille.core.cli_flags import add_output, usage_error
from lucille.core.exit_codes import OK

from .backward_refs import resolve_backward_reference
from .builtin_procs import create_builtin_proc_loader
from .checks import add_proc_path, emit_or_error
from .deck import is_multiple_jobs_error
from .errors import JCLParseError
from .explosion import explode_job
from .model import DDStatement, Job, Step, iter_execution_steps
from .parser import parse_jcl
from .proc_loader import (
    MISSING_ORIGIN,
    ChainedProcLoader,
    InlineProcedureLoader,
    JCLLIBProcedureLoader,
)
from .program_profiles._launched import (
    TSO_LAUNCHERS,
    LaunchedProgram,
    step_launched_programs,
)
from .utils import ProcBasePath

#: A PDS member at the end of a dataset name: ``LOAD.LIB(PAYROLL)``.
_DSN_MEMBER = re.compile(r"\(([A-Z@#$][A-Z0-9@#$]{0,7})\)$")
#: A load-module or member name.
_MEMBER_NAME = re.compile(r"[A-Z@#$][A-Z0-9@#$]{0,7}")


def _program_reference(step: Step, earlier: Sequence[Step]) -> dict[str, Any]:
    """What ``EXEC PGM=*.STEP.DD`` in *step* runs: the member of the dataset
    the DD names (at the end of a chain of backward references), or ``None``
    when there is no such DD or no member."""
    ref = (step.program or "").strip()
    found = resolve_backward_reference(ref, step, earlier)
    dataset = found.dataset if found else None
    member = _DSN_MEMBER.search(dataset) if dataset else None
    return {
        "step": step.name,
        "reference": ref,
        "dataset": dataset,
        "program": member.group(1) if member else None,
    }


def _reference_warning(found: dict[str, Any]) -> str:
    where = f"step {found['step']}: PGM={found['reference']}"
    if found["dataset"] is None:
        return f"{where} names no earlier DD with a dataset; its program is unknown"
    return (
        f"{where} names {found['dataset']}, which has no member; its program is unknown"
    )


def _is_named(launched: LaunchedProgram) -> bool:
    """Whether a launched program has a name a library could hold, as
    ``lu scan`` keeps them: not an IMS ``PARM`` symbol left unresolved
    (``&PGM``), nor the last part of a BPXBATCH path that is no member name
    (``/u/bin/my-tool``)."""
    if launched.via == "PARM":
        return not launched.name.startswith("&")
    if launched.via == "PGM":
        return _MEMBER_NAME.fullmatch(launched.name) is not None
    return True


def _launched_by(step: Step) -> tuple[list[dict[str, Any]], list[str]]:
    """What a launcher *step* runs on its behalf, and a warning when a TSO
    step's commands are in a ``SYSTSIN`` dataset (not read) and nothing else
    it runs is known."""
    launcher = (step.program or "").upper()
    found = [
        {
            "step": step.name,
            "launcher": launcher,
            "program": launched.name,
            "via": launched.via,
            "kind": launched.kind,
        }
        for launched in step_launched_programs(step)
        if _is_named(launched)
    ]
    dd = step.get_dd("SYSTSIN") if launcher in TSO_LAUNCHERS else None
    dataset = _command_dataset(dd) if dd is not None and not found else None
    if dataset is None:
        return found, []
    return found, [
        f"step {step.name}: {launcher} reads its TSO commands from {dataset}; "
        "the programs they run are unknown"
    ]


def _command_dataset(dd: DDStatement) -> str | None:
    """The dataset a ``SYSTSIN`` DD reads its commands from, or None when it
    names none, as ``lu scan`` reads it: in-stream data (even empty),
    ``DUMMY``, ``NULLFILE``, a backward reference or a temporary dataset."""
    dsn = (dd.dataset_name or "").strip().upper()
    if not dsn or dsn == "NULLFILE" or dsn.startswith(("*.", "&&")):
        return None
    return None if dd.is_dummy or "DUMMY" in dd.parameters else dsn


def _programs_run(
    steps: Iterable[Step],
) -> tuple[set[str], list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    """The programs *steps* run, their backward-reference PGMs resolved and
    their launchers' programs added; the references; a warning for each
    reference that names no program and each TSO step whose commands are
    not read; and what the launcher steps run."""
    programs: set[str] = set()
    references: list[dict[str, Any]] = []
    warnings: list[str] = []
    launched: list[dict[str, Any]] = []
    earlier: list[Step] = []
    for step in steps:
        if (step.program or "").strip().startswith("*."):
            found = _program_reference(step, earlier)
            references.append(found)
            if found["program"]:
                programs.add(found["program"])
            else:
                warnings.append(_reference_warning(found))
        elif step.program:
            programs.add(step.program)
            runs, unread = _launched_by(step)
            launched += runs
            programs.update(r["program"] for r in runs if r["kind"] == "program")
            warnings += unread
        earlier.append(step)
    return programs, references, warnings, launched


def _exploded_programs(
    job: Job, proc_base_path: ProcBasePath
) -> tuple[set[str], list[str], list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    """The programs *job* runs once its PROCs are expanded, the PROCs found
    nowhere, the exploded job's warnings (parse warnings included), its
    backward-reference PGMs and what its launcher steps run
    (:func:`_programs_run`).

    A missing PROC is served an empty stand-in, so it costs only its own
    programs; any other explosion error falls back to the programs the job's
    own steps name, with ``not exploded: <error>`` as the warning.
    """
    loader = ChainedProcLoader(
        [
            ("instream", InlineProcedureLoader(job.procedures)),
            ("library", JCLLIBProcedureLoader(proc_base_path)),
            ("template", create_builtin_proc_loader()),
        ],
        missing=True,
    )
    try:
        # max_steps=0: only the program names are read, so a large fan-out
        # costs no programs.
        exploded = explode_job(job, proc_loader=loader, max_steps=0, audit=False)
    except JCLParseError as exc:
        steps, warnings = job.steps, [f"not exploded: {exc}"]
    else:
        steps, warnings = exploded.steps, list(exploded.warnings)
    programs, references, unknown, launched = _programs_run(iter_execution_steps(steps))
    missing = sorted(loader.names_from(MISSING_ORIGIN))
    return programs, missing, warnings + unknown, references, launched


def job_deps(path: str | Path, proc_base_path: ProcBasePath = None) -> dict[str, Any]:
    """The job in *path*: its name, the programs it runs (inside its PROCs and
    IF/THEN/ELSE blocks too), the PROCs its steps call, each step's program
    or PROC, the PROCs found nowhere, any explosion warning, each
    ``PGM=*.STEP.DD`` backward reference with the program it runs, and what
    each launcher step runs."""
    job = parse_jcl(Path(path), proc_base_path=proc_base_path)
    return _deps_of(job, path, proc_base_path)


def _deps_of(
    job: Job, path: str | Path, proc_base_path: ProcBasePath
) -> dict[str, Any]:
    run = list(iter_execution_steps(job.steps))
    programs, unresolved, warnings, references, launched = _exploded_programs(
        job, proc_base_path
    )
    return {
        "file": str(path),
        "job": job.name,
        "programs": sorted(programs),
        "procedures": sorted({s.procedure for s in run if s.procedure}),
        "steps": [
            {"step": s.name, "program": s.program, "procedure": s.procedure}
            for s in run
        ],
        "unresolved_procedures": unresolved,
        "warnings": warnings,
        "program_references": references,
        "launched_programs": launched,
    }


def deps(
    paths: Iterable[str | Path], proc_base_path: ProcBasePath = None
) -> list[dict[str, Any]]:
    """:func:`job_deps` of each of *paths*.

    Raises:
        FileNotFoundError: A path is not a file.
        JCLParseError: A file does not parse.
    """
    out = []
    for path in paths:
        if not Path(path).is_file():
            raise FileNotFoundError(f"file not found: {path}")
        try:
            out.append(job_deps(path, proc_base_path))
        except JCLParseError as exc:
            if not is_multiple_jobs_error(exc):
                raise
            # a deck: each of its jobs
            out.extend(_deck_deps(path, proc_base_path))
    return out


def _deck_deps(path: str | Path, proc_base_path: ProcBasePath) -> list[dict[str, Any]]:
    """:func:`job_deps` of each job of the multi-job deck *path*, each with
    the ``line`` its JOB statement sits on; a PROC coded before the first
    JOB card serves every job (:func:`~lucille.jcl.deck.parse_deck`)."""
    from lucille.core.recovery import ErrorRecoveryMode

    from .deck import parse_deck
    from .utils import _read_file_with_fallback

    out = []
    for part in parse_deck(
        _read_file_with_fallback(path),
        error_recovery=ErrorRecoveryMode.FAIL_FAST,
        proc_base_path=proc_base_path,
    ):
        if part.job is None:
            failure = part.errors[-1].error if part.errors else None
            raise failure or JCLParseError(f"job at line {part.offset + 1}")
        entry = _deps_of(part.job, path, proc_base_path)
        entry["line"] = part.offset + 1
        out.append(entry)
    return out


def _build_parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog, description="The programs and PROCs a JCL job runs"
    )
    parser.add_argument("files", nargs="+", metavar="FILE", help="Source files")
    add_output(parser, ("json",), "json")
    add_proc_path(parser)
    return parser


def deps_main(argv: list[str], prog: str = "lu jcl deps") -> int:
    """``lu jcl deps FILE...``: JSON on stdout; exit 0, or 2 when a file is
    missing or does not parse. May raise ``SystemExit`` from argument
    parsing."""
    args = _build_parser(prog).parse_args(argv)
    try:
        entries = deps(args.files, args.proc_path or None)
    except (JCLParseError, OSError, UnicodeError) as exc:
        return usage_error(prog, str(exc))
    out: Any = entries[0] if len(entries) == 1 else entries
    failed = emit_or_error(prog, out, "json", args.output, args.indent)
    return failed if failed is not None else OK


__all__ = ["deps", "deps_main", "job_deps"]
