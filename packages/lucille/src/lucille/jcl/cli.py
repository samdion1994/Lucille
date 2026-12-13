"""
Command-line interface for lucille.jcl.

Usage:
    lu jcl analyze FILE                              Show job summary (FILE "-" is stdin)
    lu jcl analyze steps FILE                        List all steps
    lu jcl analyze procs FILE [PROCNAME]             List/detail procedures
    lu jcl analyze procs FILE --explode              Show procedure expansion audit
    lu jcl analyze procs FILE --list-available       List PROCs in --proc-path libraries
    lu jcl analyze FILE STEP                         Show step details
    lu jcl analyze FILE STEP.DDNAME                  Show a specific DD statement
    lu jcl analyze FILE DDNAME                       Show all DDs with that name
    lu jcl parse FILE                       Full parse result as JSON
    lu jcl analyze --validate FILE                   Validate the JCL
    lu jcl analyze detect FILE                       Detect file type (JCL/PROC/UNKNOWN)
    lu jcl analyze metrics FILE                      Structural metrics for the job
    lu jcl lint FILE [--format sarif]        Run lint rules against the job
    lu jcl lint --list-rules                       List all available lint rule codes
    lu jcl parse --json-schema                     JSON Schema of the --json output
    lu jcl analyze datasets FILE                     Dataset lifecycle analysis
    lu jcl analyze sql FILE                          SQL/DB2 detection
    lu jcl analyze utilities FILE [STEPNAME]           Program profile analysis
    lu jcl analyze paths FILE                        RC feasibility path analysis
    lu jcl analyze DIR [lineage [DIR2 ...]] [dot|mermaid]   Cross-job dataset lineage
    lu jcl lint DIR [--format sarif]         Lint every job of a directory
    lu jcl analyze --validate DIR [--format sarif]   Validate every file of a directory

Lint reads the [jcl.lint] table of the nearest lucille.toml (or
--config) and honours ``//* jcl-lint: disable=CODE`` comments; the separate
``lu jcl lint PATH...`` command lints several files at once.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import io
import json
import logging
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lucille.core.cli_flags import (
    add_output,
    add_profile,
    add_removed_alias,
    usage_error,
)
from lucille.core.exit_codes import FINDINGS, OK, USAGE, exit_for
from lucille.core.output import emit

from . import __version__
from .checks import (
    FileReport,
    add_jcl_discovery,
    add_lint_flags,
    add_proc_path,
    as_finding,
    exit_code,
    filter_reports,
    invalid_jcl_findings,
    lint_config_for,
    lint_paths,
    render_reports,
    validate_paths,
)
from .control_members import (
    ControlMemberIndex,
    attach_control_members,
    control_roots,
)
from .dataset_lifecycle import analyze_dataset_lifecycle, validate_dataset_lifecycle
from .deck import deck_parts
from .errors import (
    CircularProcedureError,
    ExplosionDepthError,
    JCLStructureError,
    JCLSyntaxError,
    JCLValidationError,
    ParseError,
    ProcedureNotFoundError,
    Severity,
    UndefinedSymbolError,
    ValidationError,
)
from .jcl_file_type import detect_file_type
from .lineage import JobStream, LineageReport, load_job_stream
from .lint import LintConfig, LintConfigError, all_rules, lint_job, to_sarif
from .metrics import JobMetrics, compute_metrics
from .model import (
    DDStatement,
    Job,
    Procedure,
    Step,
    iter_execution_steps,
)
from .parser import parse_jcl, validate_jcl
from .proc_loader import JCLLIBProcedureLoader
from .profiling import ProfilingResult
from .program_profiles import analyze_job, analyze_step
from .program_profiles.command_uses import command_label
from .rc_analysis import FeasibilityReport, compute_feasible_paths
from .serialization import (
    JOB_JSON_SCHEMA,
    dd_to_dict,
    job_to_dict,
    procedure_to_dict,
    step_or_conditional_to_dict,
    step_to_dict,
)
from .sql_detector import detect_sql_in_job
from .utils import (
    glob_pattern_error,
    is_positional_key,
    proc_base_paths,
    read_source,
    split_source_lines,
)

logger = logging.getLogger(__name__)

#: The program name in usage lines; ``lucille`` sets the verb the user typed.
PROG = "lu jcl"

#: What ``--fail-on`` is when neither it nor the lint config sets it.
DEFAULT_FAIL_ON = "warning"


@dataclass(frozen=True)
class _Out:
    """How a command writes its result: JSON (with ``--indent``) or text,
    and the *prog* its error lines name."""

    json: bool = False
    indent: int = 2
    prog: str = "lu jcl analyze"

    def emit(self, document: Any, fmt: str = "json") -> None:
        emit(document, fmt, indent=self.indent)


_TEXT = _Out()


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns exit code.

    An operating-system error (``FILE`` is a directory, unreadable, ...) is
    reported as ``lu jcl: error: ...`` on stderr with exit code 2, not a
    traceback. Exit codes (``lucille.core.exit_codes``): 0 clean, 1 findings
    (validation or lint findings at ``--fail-on``, dataset / SQL findings,
    directory files not parsed), 2 a usage, file or parse error or a name the
    job does not have.
    """
    return run_query(sys.argv[1:] if argv is None else argv)


def run_query(
    argv: Sequence[str],
    prog: str | None = None,
    query: Sequence[str] = (),
    flags: Sequence[str] = (),
) -> int:
    """``FILE [QUERY ...]`` with *query* words put before the ones in *argv*
    and *flags* added, as a verb of :func:`lucille.jcl.api.main` runs it.

    FILE is the first word of *argv* that is not a flag or a flag's value,
    wherever it stands (``--profile-top-n 5 FILE``). *prog* names the
    command in usage lines (default :data:`PROG`). May raise
    ``SystemExit`` from argument parsing, like :func:`main`.
    """
    prog = prog or PROG
    try:
        return _main(list(argv), prog, query, flags)
    except OSError as exc:
        return usage_error(prog, str(exc))


def _main(
    argv: list[str],
    prog: str,
    query: Sequence[str] = (),
    flags: Sequence[str] = (),
) -> int:
    """:func:`run_query` without the OS-error guard."""
    # --lint-list / --json-schema don't require FILE — handle before argparse
    if "--lint-list" in argv:
        return _cmd_lint_list()
    if "--json-schema" in argv:
        emit(JOB_JSON_SCHEMA)
        return OK

    # Intermixed: flags may sit between FILE and the query tokens
    # ("FILE --explode steps"); plain parse_args() hands the whole positional
    # run to FILE/query before the flag and then rejects "steps".
    arg_parser = _build_arg_parser(prog)
    if not argv:
        # A bare `lu jcl` used to print only "the following arguments
        # are required: FILE"; show the queries and examples instead.
        arg_parser.print_help()
        return USAGE
    args = arg_parser.parse_intermixed_args([*argv, *flags])
    args.query = [*query, *args.query]
    args.prog = prog
    if args.profile_output and not args.profile:
        arg_parser.error("--profile-output requires --profile")  # exits 2
    # None, not [], when no --proc-path: external PROC loading stays off.
    args.proc_path = args.proc_path or None
    _apply_format(args)
    if args.output is None:
        return _run(args)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        status = _run(args)
    emit(buffer.getvalue(), "text", args.output)
    return status


def _run(args: argparse.Namespace) -> int:
    source: Path | str
    if args.file == "-":
        # "-" reads the JCL from stdin (issue #132).
        source = _read_stdin()
    else:
        source = Path(args.file)
        if not source.exists():
            return usage_error(args.prog, f"file not found: {source}")
        if source.is_dir():
            return _cmd_directory(source, args)
        deck = deck_parts(source) if source.is_file() else None
        if deck:
            return _run_deck(deck, args)
    return _run_source(source, args)


def _run_deck(deck: list[tuple[int, str, str]], args: argparse.Namespace) -> int:
    """Answer the query about each job of a multi-job deck in turn: in text,
    each under a ``== JOB NAME (line N)`` heading (line numbers below count
    from the job's JOB statement); in JSON, a list of ``{"job", "line",
    "result"}``; in SARIF, one log of every job's results, lines counted in
    the file. Lint reads its configuration from the deck's own folder. The
    exit status is the worst of the jobs'."""
    status = OK
    results: list[dict[str, object]] = []
    sarif: dict[str, Any] | None = None
    if args.validate:
        return _validate_deck(Path(args.file), args)
    for offset, name, text in deck:
        args.deck = (Path(args.file), offset)
        if not args.out.json and not args.sarif:
            print(f"== JOB {name or '(unnamed)'} (line {offset + 1})")
            status = max(status, _run_source(text, args))
            continue
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            status = max(status, _run_source(text, args))
        raw = buffer.getvalue()
        try:
            result: object = json.loads(raw) if raw.strip() else None
        except ValueError:
            result = raw
        if args.sarif:
            sarif = _merged_sarif(sarif, result)
        else:
            results.append({"job": name, "line": offset + 1, "result": result})
    args.deck = None
    if args.sarif and sarif is not None:
        args.out.emit(sarif, "sarif")
    elif args.out.json:
        args.out.emit(results)
    return status


def _validate_deck(path: Path, args: argparse.Namespace) -> int:
    """``--validate`` of a multi-job deck: every job checked, each seeing the
    PROCs coded before the first JOB card, lines counted in the file."""
    from .checks import validate_file

    errors = validate_file(path, proc_base_path=args.proc_path)
    return _report_validation(
        errors, args.out, args.sarif, _validate_fail_on(args), path
    )


def _merged_sarif(log: dict[str, Any] | None, more: object) -> dict[str, Any] | None:
    """*log* with the results of the SARIF log *more* added to its run: the
    rule tables merged, each added result's ``ruleIndex`` pointing at its
    rule in the merged table (each job's log numbers its rules from 0)."""
    if not isinstance(more, dict) or not more.get("runs"):
        return log
    if log is None:
        return more
    run, other = log["runs"][0], more["runs"][0]
    driver = run.setdefault("tool", {}).setdefault("driver", {})
    rules = driver.setdefault("rules", [])
    index = {rule.get("id"): at for at, rule in enumerate(rules)}
    for rule in other.get("tool", {}).get("driver", {}).get("rules", []):
        if rule.get("id") not in index:
            index[rule.get("id")] = len(rules)
            rules.append(rule)
    for result in other.get("results", []):
        if result.get("ruleId") in index:
            result["ruleIndex"] = index[result["ruleId"]]
        run.setdefault("results", []).append(result)
    return log


def _run_source(source: Path | str, args: argparse.Namespace) -> int:
    if args.validate:
        return _cmd_validate(
            source,
            out=args.out,
            proc_path=args.proc_path,
            sarif=args.sarif,
            fail_on=_validate_fail_on(args),
            deck=getattr(args, "deck", None),
        )

    # --- detect mode (no parse needed) ---
    if (
        args.query
        and args.query[0].lower() == "detect"
        and not _names_job_item(source, args, args.query[0])
    ):
        return _cmd_detect(source, args.out)

    loaded = _load_job(source, args)
    if loaded is None:
        return USAGE
    job, prof = loaded
    if prof is None:
        return _run_query(job, args, source)
    return _run_query_with_profile(job, args, prof, source)


def _apply_format(args: argparse.Namespace) -> None:
    """``--format`` as the ``json`` / ``sarif`` switches the commands read."""
    args.sarif = args.format == "sarif"
    args.out = _Out(json=args.format == "json", indent=args.indent, prog=args.prog)


def _read_stdin() -> str:
    """The JCL piped on stdin, decoded like a file (``FILE`` is ``-``)."""
    return read_source(getattr(sys.stdin, "buffer", sys.stdin))


def _names_job_item(source: Path | str, args: argparse.Namespace, token: str) -> bool:
    """True if *token* (a pre-parse query word such as ``DETECT``) names a step
    or DD of the job, so it is looked up rather than run (issue #133).

    Only an all-uppercase token can name one; the file is parsed quietly to
    find out, and a file that does not parse names nothing.
    """
    if token != token.upper():
        return False
    try:
        job = _parse_file(source, args.proc_path)
    except (JCLSyntaxError, JCLValidationError, JCLStructureError):
        return False
    return _is_step_or_dd_name(job, token)


def _is_step_or_dd_name(job: Job, token: str) -> bool:
    """True if *token*, exactly as typed, is the name of a step or DD in *job*.

    JCL names are uppercase, so ``SQL`` can name a step while ``sql`` is
    always the query word; an exact-case name wins over the word (#133).
    """
    if any(step.name == token for step in iter_execution_steps(job.steps)):
        return True
    return any(
        dd.name == token
        for step in iter_execution_steps(job.steps)
        for dd in step.dd_statements
    )


#: The query words ``lu jcl analyze FILE <word>`` understands, for typo hints.
_QUERY_WORDS = (
    "steps",
    "procs",
    "detect",
    "metrics",
    "lint",
    "datasets",
    "sql",
    "analyze",
    "utilities",
    "paths",
    "lineage",
)

_HELP_EPILOG = """\
queries (the words after FILE):
  (none)              job summary; with --json the whole parse as JSON
  steps               every step, the program or PROC it runs, its DDs
  procs [PROCNAME]    inline/external PROCs; --explode shows the expansion
  STEP                one step in detail        e.g. STEP010
  STEP.DDNAME         one DD statement          e.g. STEP010.SYSIN
  DDNAME              that DD in every step     e.g. SYSOUT
  detect              is the file a JOB, a PROC, or neither
  metrics             step, DD, PROC and dataset counts, complexity
  lint                lint rules (--lint-list lists them; --format sarif for CI)
  datasets            dataset lifecycle: created, read, deleted, passed
  sql                 DB2 / SQL usage by step
  analyze [STEP]      what each utility step (SORT, IDCAMS, ...) does
  utilities [STEP]    the same as analyze
  paths               which steps can run, from the COND / IF logic

  FILE may be a directory: 'lineage [dot|mermaid]' (the default) maps
  datasets across its jobs, 'lint' and --validate check every file
  (--glob picks them). FILE '-' reads the JCL from stdin.

examples:
  lu jcl analyze PAYROLL.jcl
  lu jcl analyze steps PAYROLL.jcl --explode --proc-path ./proclib
  lu jcl analyze PAYROLL.jcl STEP010.SYSIN
  lu jcl lint PAYROLL.jcl --fail-on info
  lu jcl analyze --validate PAYROLL.jcl --format json
  lu jcl analyze lineage jobs/ mermaid > lineage.mmd
  lu jcl lint jobs/*.jcl --format sarif -o jcl.sarif   (several files, for CI)

exit codes:
  0  success, nothing found
  1  output printed and something found: lint or --validate findings at
     --fail-on or above, dataset / SQL findings, directory files not parsed
  2  the command line was rejected, a name the job does not have, or the
     file could not be read, parsed or written

defaults:
  --fail-on is warning (lint: the [jcl.lint] fail-on setting first). lint
  reads [jcl.lint] from the nearest lucille.toml or pyproject.toml (or
  --config; --no-config reads none). External PROCs are loaded only with
  --proc-path, except by --validate, which falls back to the
  JCL_PROCLIB_PATH variable.
"""


def _build_arg_parser(prog: str | None = None) -> argparse.ArgumentParser:
    prog = prog or PROG
    parser = argparse.ArgumentParser(
        prog=prog,
        usage=f"{prog} FILE [QUERY ...] [options]",
        description="Parse and inspect IBM z/OS JCL: jobs, steps, DDs and PROCs.",
        epilog=_HELP_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "file",
        metavar="FILE",
        help="JCL file to parse, or a directory of jobs for 'lineage'",
    )
    parser.add_argument(
        "query",
        nargs="*",
        default=[],
        metavar="QUERY",
        help="What to show (see 'queries' below); none prints the job summary",
    )
    fmt = add_output(parser, ("text", "json", "sarif"), "text")
    fmt.help = "output format; sarif for lint and --validate (default: text)"
    add_removed_alias(parser, "--sarif", "--format sarif")
    parser.add_argument(
        "--validate", action="store_true", help="Validate the JCL and report errors"
    )
    parser.add_argument(
        "--explode",
        action="store_true",
        help="Expand procedure calls before displaying",
    )
    add_proc_path(parser)
    parser.add_argument(
        "--list-available",
        action="store_true",
        help="List PROCs available in --proc-path libraries (use with 'procs')",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.add_argument(
        "--lint-list",
        action="store_true",
        help="List all available lint rule codes and descriptions, then exit",
    )
    parser.add_argument(
        "--json-schema",
        action="store_true",
        help="Print the JSON Schema of the --json job document, then exit",
    )
    add_jcl_discovery(parser)
    add_lint_flags(parser)
    add_profile(parser)
    return parser


def _subfolder_hint(path: Path | str) -> str:
    """A hint when the folder *path* holds no job but its subfolders hold
    files: the default pattern reads only the folder itself."""
    folder = Path(path)
    if not folder.is_dir():
        return ""
    try:
        nested = any(
            child.is_dir()
            and not child.name.startswith(".")
            and any(child.rglob("*.*"))
            for child in folder.iterdir()
        )
    except OSError:
        return ""
    return (
        " (its subfolders hold files: add --glob '**/*' to read them)" if nested else ""
    )


def _load_job(
    path: Path | str, args: argparse.Namespace
) -> tuple[Job, ProfilingResult | None] | None:
    """Parse (and with ``--explode`` explode) *path*; ``None`` after printing
    the error when that fails."""
    prof = None
    try:
        if args.profile:
            from .profiling import ProfilerContext

            ctx = ProfilerContext(
                top_n=args.profile_top_n,
                prof_output=args.profile_output,
                reset_peak=True,
            )
            with ctx:
                job = _parse_file(path, args.proc_path)
            assert ctx.result is not None
            prof = ctx.result
        else:
            job = _parse_file(path, args.proc_path)
    except (JCLSyntaxError, JCLValidationError, JCLStructureError) as exc:
        usage_error(args.prog, f"parse error: {exc}")
        return None

    if args.explode:
        try:
            job = job.explode()
        except (
            ProcedureNotFoundError,
            CircularProcedureError,
            ExplosionDepthError,
            UndefinedSymbolError,
        ) as exc:
            usage_error(args.prog, f"explosion error: {exc}")
            return None
        if Path(path).is_file():
            # the PROCs' control DDs too
            roots = control_roots(Path(path))
            attach_control_members(job, ControlMemberIndex(roots).lookup)
    return job, prof


def _parse_file(path: Path | str, proc_path: Sequence[str] | None) -> Job:
    job = _parse_file_only(path, proc_path)
    file = Path(path)
    if file.is_file():
        # control cards kept in a library member (SYSIN DD DSN=CTL(SORTC))
        attach_control_members(job, ControlMemberIndex(control_roots(file)).lookup)
    return job


def _parse_file_only(path: Path | str, proc_path: Sequence[str] | None) -> Job:
    try:
        return parse_jcl(
            path,
            proc_base_path=proc_path,
            enable_external_procs=proc_path is not None,
        )
    except (JCLSyntaxError, JCLValidationError, JCLStructureError):
        # A PROCLIB member with no PROC statement opens with an EXEC: read
        # it as a procedure named after the file, with its own line
        # numbers, as lu jcl lint and DIR lint already do (#234).
        from .checks import _bare_member_job

        file = Path(path)
        bare = _bare_member_job(file) if file.is_file() else None
        if bare is None:
            raise
        return bare


def _run_query_with_profile(
    job: Job, args: argparse.Namespace, prof: ProfilingResult, source: Path | str
) -> int:
    """:func:`_run_query`, plus the ``--profile`` metrics (issue #131).

    JSON output gains a ``profiling`` key (a JSON list is wrapped as
    ``{"result": [...], "profiling": {...}}``); text output is followed by
    a profiling block.
    """
    if not args.out.json:
        code = _run_query(job, args, source)
        _print_profiling(prof)
        return code
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = _run_query(job, args, source)
    data: Any = json.loads(buffer.getvalue()) if buffer.getvalue().strip() else {}
    if not isinstance(data, dict):
        data = {"result": data}
    data["profiling"] = prof.to_dict()
    args.out.emit(data)
    return code


def _print_profiling(prof: ProfilingResult) -> None:
    print()
    print("Profiling:")
    print(f"  Wall clock:  {prof.wall_clock_s:.4f} s")
    if prof.cpu_user_s is not None and prof.cpu_system_s is not None:
        print(
            f"  CPU:         {prof.cpu_user_s:.4f} s user, {prof.cpu_system_s:.4f} s system"
        )
    print(f"  Peak memory: {prof.peak_memory_mb:.2f} MB")
    for caveat in prof.caveats:
        print(f"  Note:        {caveat}")
    if prof.prof_file:
        print(f"  cProfile:    {prof.prof_file}")
    if prof.top_functions:
        print("  Top functions (cumulative time):")
        for func in prof.top_functions:
            print(f"    {func.cumul_time_s:9.4f} s  {func.calls:7d}  {func.function}")


def _run_query(job: Job, args: argparse.Namespace, source: Path | str) -> int:
    """Answer the query tokens of *args* about *job*, parsed from *source*
    (a path, or the JCL text read from stdin)."""
    tokens = args.query  # list[str]
    out: _Out = args.out
    if not tokens:
        if out.json:
            out.emit(job_to_dict(job))
        else:
            _print_summary(job)
        return OK

    query = tokens[0]
    if _is_step_or_dd_name(job, query):
        # An exact-case step or DD name wins over a query word (#133).
        return _cmd_step_or_dd(job, query, out)
    command = _JOB_QUERIES.get(query.lower())
    if command is not None:
        return command(job, out)

    if query.lower() == "lint":
        return _cmd_lint(job, args, source)

    if query.lower() in ("analyze", "utilities"):
        # `lu jcl --help` lists `analyze utilities`: on a file the word is
        # the query itself (`FILE utilities`, as `FILE datasets`)
        step_filter = tokens[1].upper() if len(tokens) > 1 else None
        return _cmd_analyze(job, out, step_filter=step_filter)

    if query.lower() == "steps":
        if out.json:
            steps = [step_or_conditional_to_dict(s) for s in job.steps]
            out.emit(steps)
        else:
            _print_steps(job)
        return OK

    if query.lower() == "procs":
        subquery = tokens[1].upper() if len(tokens) > 1 else None
        return _cmd_procs(job, args, subquery)

    if query.lower() == "lineage":
        return usage_error(
            out.prog,
            "'lineage' reads a directory of jobs, not one file: pass the "
            "folder that holds them (e.g. lu jcl analyze lineage jobs/)",
        )

    return _cmd_step_or_dd(job, query, out)


def _cmd_procs(job: Job, args: argparse.Namespace, subquery: str | None) -> int:
    out: _Out = args.out
    # lu jcl analyze procs FILE PROCNAME  — single proc detail
    if subquery:
        proc = job.get_procedure(subquery)
        if proc is None:
            return usage_error(args.prog, f"procedure not found: {subquery}")
        if out.json:
            out.emit(procedure_to_dict(proc))
        else:
            _print_proc_detail(proc)
        return OK
    # lu jcl analyze procs FILE --list-available
    if args.list_available:
        return _cmd_list_available(args, job)
    # lu jcl analyze procs FILE [--explode]
    if args.explode:
        if out.json:
            out.emit(_explosion_audit_to_dict(job))
        else:
            _print_explosion_audit(job)
    elif out.json:
        out.emit(_procs_to_dict(job))
    else:
        _print_procs(job, proc_path=args.proc_path)
    return OK


def _cmd_step_or_dd(job: Job, query: str, out: _Out) -> int:
    # Try as step name first -- an exploded step name ("CALLER.PROCSTEP")
    # contains a dot itself, so this must come before the STEP.DDNAME split.
    step = job.get_step(query.upper())
    if step is None and "." in query:
        # STEP.DDNAME -- split on the *last* dot: a DD name never contains a
        # dot, but an exploded step name does ("CALLER.PROCSTEP.DDNAME").
        step_name, dd_name = query.rsplit(".", 1)
        return _print_step_dd(job, step_name, dd_name, out)
    if step is not None:
        if out.json:
            out.emit(step_to_dict(step))
        else:
            _print_step_detail(step)
        return OK

    # Fall back to DD name across all steps
    status = _print_dd_across_steps(job, query.upper(), out)
    if status != OK:
        hint = _not_found_hint(job, query)
        if hint:
            print(hint, file=sys.stderr)
    return status


def _not_found_hint(job: Job, query: str) -> str | None:
    """A "did you mean" line for a query that named no step or DD.

    A mistyped query word (``stpes``) used to read only as "No step or DD
    named 'STPES' found", which sends a new user looking for a step.
    """
    import difflib

    words = difflib.get_close_matches(query.lower(), _QUERY_WORDS, n=1, cutoff=0.6)
    names = sorted(
        {s.name for s in iter_execution_steps(job.steps) if s.name}
        | {
            dd.name
            for s in iter_execution_steps(job.steps)
            for dd in s.dd_statements
            if dd.name
        }
    )
    close = difflib.get_close_matches(query.upper(), names, n=3, cutoff=0.6)
    # JCL names are uppercase: an uppercase query is a misspelt name first,
    # a lowercase one a misspelt query word first.
    name_hint = "Did you mean: " + ", ".join(close) + "?" if close else None
    word_hint = (
        f"Did you mean the query '{words[0]}'? (see 'lu jcl --help')" if words else None
    )
    if query == query.upper():
        return name_hint or word_hint
    return word_hint or name_hint


def _cmd_directory(path: Path, args: argparse.Namespace) -> int:
    """``lu jcl analyze DIR [lineage [dot|mermaid]]``: cross-job dataset lineage;
    ``DIR lint`` and ``DIR --validate`` check every file."""
    bad_glob = glob_pattern_error(args.glob)
    if bad_glob is not None:
        return usage_error(args.prog, bad_glob)
    # `DIR lineage DIR2 DIR3 ...`: more folders of jobs, one lineage over all
    # (a dataset written in one folder and read in another keeps its link)
    more = [Path(t) for t in args.query[1:] if Path(t).is_dir()]
    tokens = [t.lower() for t in args.query if not Path(t).is_dir()]
    if more and tokens[:1] != ["lineage"]:
        tokens = ["lineage", *tokens]
    if tokens[:1] in (["dot"], ["mermaid"]):
        # DIR [lineage] [dot|mermaid]: lineage is the default query (CMD-J4).
        tokens = ["lineage", *tokens]
    if args.validate and not tokens:
        reports = validate_paths([path], **_discovery(args))
        if not reports:
            return usage_error(args.prog, f"no files matching {_globs(args)} in {path}")
        _print_reports(reports, args, "OK - no errors found.")
        return exit_code(reports, _validate_fail_on(args))
    if tokens == ["lint"] and not args.validate:
        return _cmd_lint_directory(path, args)
    if args.validate or (tokens and tokens[0] != "lineage"):
        return usage_error(
            args.prog,
            f"{path} is a directory; only 'lineage', 'lint' and --validate apply to one",
        )
    return _cmd_lineage(path, args, tokens[1] if len(tokens) > 1 else "text", more)


def _merged_stream(paths: list[Path], args: argparse.Namespace) -> JobStream:
    """The jobs of every folder in *paths*, as one stream: each id is the
    folder joined to the file's id within it, so two folders' namesakes
    stay apart."""
    merged = JobStream(Path("."))
    for folder in paths:
        # A PROC folder given beside the JCL one (`lineage jcl proc`) serves
        # every folder's jobs, after --proc-path.
        discovery = _discovery(args)
        others = [str(p) for p in paths if p != folder]
        # --proc-path, else the configured default (JCL_PROCLIB_PATH), first
        base = [str(p) for p in proc_base_paths(args.proc_path or None)]
        discovery["proc_base_path"] = [*base, *others] or None
        stream = load_job_stream(folder, **discovery)
        prefix = folder.as_posix().rstrip("/") + "/"
        merged.jobs.update({prefix + k: v for k, v in stream.jobs.items()})
        merged.procedures += [prefix + k for k in stream.procedures]
        merged.errors.update({prefix + k: v for k, v in stream.errors.items()})
        merged.warnings.update({prefix + k: v for k, v in stream.warnings.items()})
        merged.includes += [prefix + k for k in stream.includes]
        # a submitted job's parent, so its edge and run order survive
        merged.submitted_by.update(
            {prefix + k: prefix + v for k, v in stream.submitted_by.items()}
        )
        merged.deck_jobs.update(
            {prefix + k: prefix + v for k, v in stream.deck_jobs.items()}
        )
        merged.more_submitters.update(
            {
                prefix + k: [prefix + v for v in parents]
                for k, parents in stream.more_submitters.items()
            }
        )
    return merged


def _cmd_lineage(
    path: Path, args: argparse.Namespace, fmt: str, more: list[Path] | None = None
) -> int:
    """``lu jcl analyze DIR lineage [DIR2 ...] [dot|mermaid]``, printed in
    *fmt*."""
    if fmt not in ("text", "dot", "mermaid"):
        return usage_error(args.prog, f"unknown lineage format: {fmt}")
    if more:
        stream = _merged_stream([path, *more], args)
    else:
        stream = load_job_stream(path, **_discovery(args))
    if not stream.jobs:
        usage_error(args.prog, f"no JCL jobs found in {path}{_subfolder_hint(path)}")
        for job_id, message in stream.errors.items():
            print(f"  {job_id}: {message}", file=sys.stderr)
        return USAGE
    report = stream.lineage()
    if fmt in ("dot", "mermaid"):
        print(report.to_dot() if fmt == "dot" else report.to_mermaid(), end="")
        for job_id, message in stream.errors.items():
            print(f"{args.prog}: not parsed: {job_id}: {message}", file=sys.stderr)
    elif args.out.json:
        args.out.emit({**stream.to_dict(), **report.to_dict(), "note": LINEAGE_NOTE})
    else:
        _print_lineage(stream, report)
    # Some files did not parse: the lineage of the rest is printed, but it is
    # incomplete.
    return FINDINGS if stream.errors else OK


def _discovery(args: argparse.Namespace) -> dict[str, Any]:
    """The directory discovery keywords of ``load_job_stream`` and
    ``validate_paths`` from *args*."""
    return {
        "pattern": args.glob,
        "proc_base_path": args.proc_path,
        "exclude": args.exclude,
        "extensions": args.extensions,
    }


def _globs(args: argparse.Namespace) -> str:
    return ", ".join(repr(g) for g in args.glob or ["*"])


def _cmd_lint_directory(path: Path, args: argparse.Namespace) -> int:
    config = _lint_config(args, path)
    if config is None:
        return USAGE
    reports = lint_paths(
        [path],
        pattern=args.glob,
        config=config,
        explode=args.explode,
        proc_base_path=args.proc_path,
        exclude=args.exclude,
        extensions=args.extensions,
    )
    if not reports:
        return usage_error(
            args.prog, f"no JCL jobs found in {path}{_subfolder_hint(path)}"
        )
    reports = filter_reports(reports, args.min_severity)
    _print_reports(reports, args, "OK - no lint findings.")
    return exit_code(reports, config.fail_on)


def _print_reports(
    reports: list[FileReport], args: argparse.Namespace, ok_message: str
) -> None:
    fmt = "sarif" if args.sarif else "json" if args.out.json else "text"
    args.out.emit(render_reports(reports, fmt, ok_message), fmt)


def _lint_config(args: argparse.Namespace, start: Path | None) -> LintConfig | None:
    """The lint configuration for *args* (see
    :func:`~lucille.jcl.checks.lint_config_for`); ``None`` after printing the
    error when it cannot be read."""
    try:
        return lint_config_for(args, start)
    except (LintConfigError, OSError) as exc:
        usage_error(args.prog, str(exc))
        return None


#: What lineage cannot see: it reads the JCL, never the programs.
LINEAGE_NOTE = (
    "A step counts as writing a dataset from its DISP (NEW, MOD) or an IDCAMS "
    "command. A program that opens a DISP=SHR or OLD dataset for output is "
    "listed as reading it: `lu cobol analyze dataset-users DSN` reads the "
    "programs too."
)


def _print_run_order(report: LineageReport) -> None:
    print("Run order: " + (" -> ".join(report.run_order) or "(none)"))
    if report.cycles:
        print("Not orderable (dependency cycle): " + ", ".join(report.cycles))
    if report.blocked:
        print(
            "Waiting behind that cycle (ordered as if it ran): "
            + ", ".join(report.blocked)
        )


def _print_lineage(stream: JobStream, report: LineageReport) -> None:
    print(f"Jobs: {len(stream.jobs)}  (directory {stream.root})")
    for job_id, job in stream.jobs.items():
        print(f"  {job_id}: {job.name}")
    if stream.procedures:
        print(
            f"PROC members (used to explode the jobs): {', '.join(stream.procedures)}"
        )
    for label, entries in (("Not parsed", stream.errors), ("Note", stream.warnings)):
        for job_id, message in entries.items():
            print(f"{label}: {job_id}: {message}")
    print()
    _print_run_order(report)
    print()
    print("Dependencies:")
    for dep in report.dependencies:
        print(f"  {dep.producer} -> {dep.consumer}: {', '.join(dep.datasets)}")
    if not report.dependencies:
        print("  (none)")
    if report.external_inputs:
        print()
        print("External inputs (read, written by no job):")
        for dsn in report.external_inputs:
            print(f"  {dsn}")
    if report.final_outputs:
        print()
        print("Final outputs (written, read by no job):")
        for dsn in report.final_outputs:
            print(f"  {dsn}")
    print()
    print(f"Note: {LINEAGE_NOTE}")


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _validate_fail_on(args: argparse.Namespace) -> str:
    """The lowest severity that fails ``--validate``: ``--fail-on``, else
    warning (as for every lucille check)."""
    return args.fail_on or DEFAULT_FAIL_ON


def _validate_exit(
    errors: Sequence[ParseError | ValidationError], fail_on: Severity | str
) -> int:
    """1 when a finding in *errors* is at least as severe as *fail_on*."""
    return exit_code([FileReport("", [as_finding(e) for e in errors])], fail_on)


def _cmd_validate(
    path: Path | str,
    out: _Out = _TEXT,
    proc_path: Sequence[str] | None = None,
    sarif: bool = False,
    fail_on: Severity | str = DEFAULT_FAIL_ON,
    deck: tuple[Path, int] | None = None,
) -> int:
    # --proc-path is the base for external PROCs and INCLUDE members, as for
    # every other command; without it JCL_PROCLIB_PATH still applies (#129).
    errors = validate_jcl(path, level="structure", proc_base_path=proc_path)
    if deck is not None:
        errors = [
            dataclasses.replace(err, line_number=err.line_number + deck[1])
            if getattr(err, "line_number", None)
            else err
            for err in errors
        ]
        path = deck[0]
    return _report_validation(errors, out, sarif, fail_on, path)


def _report_validation(
    errors: Sequence[Any],
    out: _Out,
    sarif: bool,
    fail_on: Severity | str,
    path: Path | str,
) -> int:
    status = _validate_exit(list(errors), fail_on)
    if sarif:
        uri = path.as_posix() if isinstance(path, Path) else None
        findings = [as_finding(err) for err in errors]
        out.emit(to_sarif(findings, artifact_uri=uri))
        return status
    if out.json:
        items = [
            {
                "severity": (
                    getattr(err, "severity", None) and err.severity.name or "ERROR"
                ),
                "line": getattr(err, "line_number", None),
                "message": err.message,
            }
            for err in errors
        ]
        valid = not any(i["severity"] == "ERROR" for i in items)
        out.emit({"valid": valid, "errors": items})
        return status
    if not errors:
        print("OK - no errors found.")
        return OK
    for err in errors:
        severity = getattr(err, "severity", None)
        tag = f"[{severity.name}]" if severity else "[ERROR]"
        line = getattr(err, "line_number", None)
        loc = f" line {line}" if line else ""
        print(f"{tag}{loc} {err.message}")
    return status


def _cmd_list_available(args: argparse.Namespace, job: Job) -> int:
    """List all PROC names available in the proc-path libraries."""
    out: _Out = args.out
    proc_path = args.proc_path
    if not proc_path:
        return usage_error(args.prog, "--proc-path is required for --list-available")
    loader = JCLLIBProcedureLoader(proc_path)
    available = loader.list_all_procedures()
    if out.json:
        out.emit(available)
        return OK
    if not available:
        print(f"(no PROCs found under {_quoted(proc_path)})")
        return OK
    for lib_name, procs in available.items():
        print(f"{lib_name}:")
        for name in procs:
            used = any(p.name.upper() == name for p in job.procedures)
            marker = " *" if used else ""
            print(f"  {name}{marker}")
    print()
    used_count = sum(
        1
        for lib_procs in available.values()
        for n in lib_procs
        if any(p.name.upper() == n for p in job.procedures)
    )
    if used_count:
        print("(* = referenced by this job)")
    return OK


def _cmd_detect(path: Path | str, out: _Out = _TEXT) -> int:
    file_type = detect_file_type(path)
    name = file_type.name  # "JCL", "PROC", or "UNKNOWN"
    if out.json:
        label = str(path) if isinstance(path, Path) else "-"
        out.emit({"file_type": name, "path": label})
    else:
        print(name)
    return OK


def _cmd_metrics(job: Job, out: _Out = _TEXT) -> int:
    m = compute_metrics(job)
    if out.json:
        out.emit(m.to_dict())
    else:
        _print_metrics(m)
    return OK


def _print_metrics(m: JobMetrics) -> None:
    fields = m.to_dict()
    width = max(len(k) for k in fields)
    for k, v in fields.items():
        print(f"  {k:<{width}}  {v}")


def _cmd_lint_list() -> int:
    rules = all_rules()
    if not rules:
        print("(no lint rules registered)")
        return OK
    width = max(len(r.code) for r in rules)
    for rule in rules:
        print(f"  {rule.code:<{width}}  {rule.description}")
    return OK


def _cmd_lint(job: Job, args: argparse.Namespace, source: Path | str) -> int:
    """``FILE lint``: exit 1 if a finding reaches the configured ``fail-on``
    severity (by default warning); 2 if the config is unusable."""
    out: _Out = args.out
    deck: tuple[Path, int] | None = getattr(args, "deck", None)
    path = source if isinstance(source, Path) else deck[0] if deck else None
    config = _lint_config(args, path)
    if config is None:
        return USAGE
    text = source if isinstance(source, str) else read_source(source)
    findings = [
        *invalid_jcl_findings(text, config, args.proc_path),
        *lint_job(job, config, source=text),
    ]
    if deck is not None:
        findings = _deck_suppressed(findings, *deck, sarif=args.sarif)
    if args.min_severity is not None:
        findings = [f for f in findings if f.severity.at_least(args.min_severity)]
    status = exit_for((f.severity for f in findings), config.fail_on)
    if args.sarif:
        uri = path.as_posix() if path is not None else None
        out.emit(to_sarif(findings, artifact_uri=uri), "sarif")
    elif args.out.json:
        items = [
            {
                "code": getattr(e, "error_code", None) or "",
                "severity": e.severity.name if e.severity else "WARNING",
                "line": e.line_number,
                "message": e.message,
            }
            for e in findings
        ]
        out.emit({"findings": items, "count": len(items)})
    else:
        _print_lint_findings(findings)
    return status


def _deck_suppressed(
    findings: list[Any], path: Path, offset: int, *, sarif: bool
) -> list[Any]:
    """One deck job's *findings* less those the whole file's directives
    switch off (a ``disable-file`` before the first JOB holds for every
    job); lines stay counted from the job's JOB statement, except in SARIF,
    where they count in the file."""
    from .lint.suppress import parse_suppressions

    try:
        suppressions = parse_suppressions(read_source(path))
    except (OSError, UnicodeError, ValueError):
        logger.debug("deck %s not read for its directives", path, exc_info=True)
        return findings
    for f in findings:
        if f.line_number:
            f.line_number += offset
    kept = suppressions.filter(findings)
    if not sarif:
        for f in kept:
            if f.line_number:
                f.line_number -= offset
    return list(kept)


def _print_lint_findings(findings: list[Any]) -> None:
    if not findings:
        print("OK - no lint findings.")
        return
    for e in findings:
        code = getattr(e, "error_code", None) or "LINT"
        line = e.line_number
        loc = f" line {line:>4}" if line else "       "
        print(f"[{code}]{loc}: {e.message}")


def _cmd_datasets(job: Job, out: _Out = _TEXT) -> int:
    lifecycle = analyze_dataset_lifecycle(job, idcams=True)
    violations = validate_dataset_lifecycle(job)
    if out.json:
        lifecycle_dict = {
            dsn: [
                {
                    "step": ev.step_name,
                    "dd": ev.dd_name,
                    "action": ev.action,
                    "disp_status": ev.disp_status,
                    "disp_normal": ev.disp_normal,
                    "command": command_label(ev.command) if ev.command else "",
                    "line": ev.line_number,
                }
                for ev in events
            ]
            for dsn, events in lifecycle.items()
        }
        viol_list = [
            {
                "severity": e.severity.name if e.severity else "WARNING",
                "message": e.message,
                "line": e.line_number,
            }
            for e in violations
        ]
        out.emit({"lifecycle": lifecycle_dict, "violations": viol_list})
    else:
        _print_datasets(lifecycle, violations)
    return FINDINGS if violations else OK


def _print_datasets(lifecycle: dict[str, Any], violations: list[Any]) -> None:
    if not lifecycle:
        print("(no datasets found)")
        return
    for dsn, events in sorted(lifecycle.items()):
        print(dsn)
        for ev in events:
            disp = f"  status={ev.disp_status}" if ev.disp_status else ""
            norm = f", normal={ev.disp_normal}" if ev.disp_normal else ""
            if ev.command:
                disp, norm = f"  {command_label(ev.command)}", ""
            action = ev.action
            if ev.disp_normal == "DELETE" and ev.disp_status in ("OLD", "SHR", "MOD"):
                # (MOD,DELETE) / (OLD,DELETE): the step deletes the dataset
                action = f"{action}+DELETE"
            print(
                f"  {action:<12} {ev.step_name:<10} line {ev.line_number:>4}"
                f"  (dd={ev.dd_name}{disp}{norm})"
            )
        print()
    if violations:
        print(f"Violations ({len(violations)}):")
        for e in violations:
            sev = e.severity.name if e.severity else "WARNING"
            print(f"  [{sev}] {e.message}")


def _cmd_sql(job: Job, out: _Out = _TEXT) -> int:
    results = detect_sql_in_job(job)
    hits = [r for r in results if r.has_sql]
    if out.json:
        items = [
            {
                "step": r.step_name,
                "program": r.program,
                "is_db2_program": r.is_db2_program,
                "has_sql": r.has_sql,
                "sql_categories": sorted(r.sql_categories),
                "sql_statements": [
                    {"keyword": kw, "category": cat, "dd": dd}
                    for kw, cat, dd in r.sql_statements
                ],
            }
            for r in hits
        ]
        out.emit({"results": items, "count": len(items)})
    else:
        _print_sql_results(hits)
    return FINDINGS if hits else OK


def _print_sql_results(hits: list[Any]) -> None:
    if not hits:
        print("(no SQL detected)")
        return
    for r in hits:
        db2_tag = " [DB2 program]" if r.is_db2_program else ""
        cats = ", ".join(sorted(r.sql_categories)) if r.sql_categories else ""
        cat_tag = f"  categories={cats}" if cats else ""
        print(
            f"  {r.step_name or '(unnamed)':<12} PGM={r.program or '(none)'}{db2_tag}{cat_tag}"
        )
        for kw, cat, dd in r.sql_statements:
            print(f"    {kw:<20} [{cat}] in DD={dd}")


def _cmd_analyze(job: Job, out: _Out = _TEXT, step_filter: str | None = None) -> int:
    if step_filter:
        step = job.get_step(step_filter)
        if step is None:
            return usage_error(out.prog, f"step not found: {step_filter}")
        result = analyze_step(step)
        results = [result] if result is not None else []
    else:
        results = analyze_job(job)

    if out.json:
        items = [
            {
                "step": r.step_name,
                "program": r.program,
                "summary": r.summary,
                "notes": r.notes,
                "invoked_programs": r.invoked_programs,
                "raw_control": r.raw_control,
            }
            for r in results
        ]
        out.emit({"results": items})
    else:
        _print_analyze_results(results)
    return OK


def _print_analyze_results(results: list[Any]) -> None:
    if not results:
        print("(no program profile matches)")
        return
    for r in results:
        step_label = r.step_name or "(unnamed)"
        print(f"  {step_label:<12} PGM={r.program}")
        if r.summary:
            print(f"    {r.summary}")
        for note in r.notes:
            print(f"    note: {note}")
        print()


def _cmd_paths(job: Job, out: _Out = _TEXT) -> int:
    report = compute_feasible_paths(job)
    if out.json:
        out.emit(
            {
                "unreachable_steps": report.unreachable_steps,
                "always_skipped": report.always_skipped,
                "contradictory_conditions": [
                    list(pair) for pair in report.contradictory_conditions
                ],
                "duplicate_if_branches": [
                    {"line": line, "condition": cond}
                    for line, cond in report.duplicate_if_branches
                ],
                "unanalysed_conditions": [
                    list(pair) for pair in report.unanalysed_conditions
                ],
            }
        )
    else:
        _print_paths(report)
    return OK


def _print_paths(report: FeasibilityReport) -> None:
    if report.is_empty():
        print("(no feasibility issues found)")
        _print_unanalysed(report)
        return
    if report.unreachable_steps:
        print("Unreachable steps:")
        for s in report.unreachable_steps:
            print(f"  {s}")
    if report.always_skipped:
        print("Always skipped:")
        for s in report.always_skipped:
            print(f"  {s}")
    if report.contradictory_conditions:
        print("Contradictory conditions:")
        for a, b in report.contradictory_conditions:
            print(f"  {a}  vs  {b}")
    if report.duplicate_if_branches:
        print("Duplicate IF branches:")
        for line, cond in report.duplicate_if_branches:
            print(f"  line {line}: {cond}")
    _print_unanalysed(report)


def _print_unanalysed(report: FeasibilityReport) -> None:
    if report.unanalysed_conditions:
        print("Not analysed:")
        for cond, reason in report.unanalysed_conditions:
            print(f"  {cond}  ({reason})")


def _print_summary(job: Job) -> None:
    steps = list(iter_execution_steps(job.steps))
    print(f"Job:    {job.name}")
    if job.accounting_info:
        print(f"Acct:   {job.accounting_info}")
    if job.parameters:
        params = ", ".join(_fmt_param(k, v) for k, v in job.parameters.items())
        print(f"Params: {params}")
    print(f"Steps:  {len(steps)}")
    if job.procedures:
        print(f"Procs:  {', '.join(p.name for p in job.procedures)}")
    print()
    _print_steps(job)


def _print_steps(job: Job) -> None:
    steps = list(iter_execution_steps(job.steps))
    if not steps:
        print("(no steps)")
        return
    # Calculate column widths
    name_w = max(len(s.name or "(unnamed)") for s in steps)
    name_w = max(name_w, 4)  # min header width
    for step in steps:
        name = step.name or "(unnamed)"
        target = step.program or step.procedure or ""
        kind = "PROC" if step.is_procedure else "PGM"
        dd_count = len(step.dd_statements)
        print(f"  {name:<{name_w}}  {kind}={target:<16} DDs: {dd_count}")


def _quoted(paths: Sequence[str]) -> str:
    return ", ".join(f"'{p}'" for p in paths)


def _print_procs(job: Job, proc_path: Sequence[str] | None = None) -> None:
    """Print PROC definitions (inline and externally-loaded)."""
    if not job.procedures:
        print("(no inline procedures)")
    else:
        for proc in job.procedures:
            tag = _proc_tag(proc)
            print(f"PROC: {proc.name}  {tag}")
            if proc.parameters:
                for k, v in proc.parameters.items():
                    print(f"  {_fmt_param(k, v)}")
            steps = list(iter_execution_steps(proc.steps))
            print(f"  Steps: {len(steps)}")
            for step in steps:
                target = step.program or step.procedure or ""
                kind = "PROC" if step.is_procedure else "PGM"
                print(f"    {step.name or '(unnamed)'}  {kind}={target}")
                for dd in step.dd_statements:
                    _print_dd_brief(dd, indent=6)
            print()
    if proc_path and not any(p.is_external for p in job.procedures):
        print(_no_external_procs_note(job, proc_path))


def _no_external_procs_note(job: Job, proc_path: Sequence[str]) -> str:
    """Why ``procs`` lists no PROC from *proc_path*.

    The parse already loads every PROC the job calls from *proc_path* (they
    are listed as ``[external]``), so none listed means the job calls no PROC
    that is there; ``--explode`` would not find one either.
    """
    missing = sorted(
        {
            step.procedure
            for step in iter_execution_steps(job.steps)
            if step.procedure and job.get_procedure(step.procedure) is None
        }
    )
    if missing:
        return (
            f"Note: PROC(s) {', '.join(missing)} not found under {_quoted(proc_path)}"
        )
    return (
        f"Note: this job calls no PROC from {_quoted(proc_path)} "
        "(procs --list-available lists the PROCs there)"
    )


def _proc_tag(proc: Procedure) -> str:
    """``[builtin]`` (bundled template), ``[external]`` or ``[inline]``."""
    if proc.is_builtin:
        return "[builtin]"
    return "[external]" if proc.is_external else "[inline]"


def _print_proc_detail(proc: Procedure) -> None:
    """Print full detail for a single PROC definition."""
    tag = _proc_tag(proc)
    print(f"PROC: {proc.name}  {tag}  (line {proc.line_number})")
    if proc.parameters:
        print("  Parameters (defaults):")
        for k, v in proc.parameters.items():
            print(f"    {_fmt_param(k, v)}")
    steps = list(iter_execution_steps(proc.steps))
    print(f"  Steps: {len(steps)}")
    for step in steps:
        target = step.program or step.procedure or ""
        kind = "PROC" if step.is_procedure else "PGM"
        print(
            f"    Step: {step.name or '(unnamed)'}  {kind}={target}  (line {step.line_number})"
        )
        if step.dd_statements:
            for dd in step.dd_statements:
                _print_dd_brief(dd, indent=6)
        else:
            print("      (no DD statements)")


def _print_explosion_audit(job: Job) -> None:
    """Print procedure expansion audit records, enriched from explosion_map."""
    audit = job.explosion_audit
    if not audit:
        print("(no procedure expansions recorded)")
        return
    proc_source = {
        p.name.upper(): "external" if p.is_external else "inline"
        for p in job.procedures
    }
    for record in audit:
        source_label = proc_source.get(record.proc_name.upper(), "external")
        tag = f"[{source_label}]"
        info = job.explosion_map.get(record.step_name)
        src_lines = (
            f"  line {info.source_line_numbers[0]}"
            if info and info.source_line_numbers
            else ""
        )
        print(
            f"Expansion: {record.step_name} -> {record.proc_name} {tag}"
            f"  (depth {record.depth}{src_lines})"
        )
        # Show EXEC overrides (what the caller supplied)
        if record.parameters:
            overrides = ", ".join(
                _fmt_param(k, v) for k, v in record.parameters.items()
            )
            print(f"  Overrides: {overrides}")
        # Show resolved parameters (merged EXEC overrides + PROC defaults + SET symbols)
        if info and info.resolved_parameters:
            resolved = ", ".join(
                _fmt_param(k, v) for k, v in info.resolved_parameters.items()
            )
            print(f"  Resolved:  {resolved}")
        if record.expanded_steps:
            print(f"  Expanded steps: {', '.join(record.expanded_steps)}")
        print()


def _print_step_detail(step: Step) -> None:
    name = step.name or "(unnamed)"
    print(f"Step: {name}  (line {step.line_number})")
    if step.program:
        print(f"  PGM={step.program}")
    if step.procedure:
        print(f"  PROC={step.procedure}")
    if step.parameters:
        for k, v in step.parameters.items():
            print(f"  {_fmt_param(k, v)}")
    if step.comments:
        for c in step.comments:
            print(f"  * {c}")
    print()
    if not step.dd_statements:
        print("  (no DD statements)")
        return
    for dd in step.dd_statements:
        _print_dd_brief(dd, indent=2)


def _print_step_dd(job: Job, step_name: str, dd_name: str, out: _Out = _TEXT) -> int:
    step = job.get_step(step_name.upper())
    if step is None:
        return usage_error(out.prog, f"step not found: {step_name}")
    dd = step.get_dd(dd_name.upper())
    if dd is None:
        return usage_error(
            out.prog, f"DD '{dd_name.upper()}' not found in step {step_name.upper()}"
        )
    if out.json:
        out.emit(dd_to_dict(dd))
    else:
        _print_dd_detail(dd)
    return OK


def _print_dd_across_steps(job: Job, dd_name: str, out: _Out = _TEXT) -> int:
    found_dds: list[tuple[str, DDStatement]] = []
    for step in iter_execution_steps(job.steps):
        for dd in step.dd_statements:
            if dd.name == dd_name:
                found_dds.append((step.name or "(unnamed)", dd))
    if not found_dds:
        return usage_error(out.prog, f"no step or DD named '{dd_name}' found")
    if out.json:
        items = [{**dd_to_dict(dd), "step": step_label} for step_label, dd in found_dds]
        out.emit(items)
    else:
        for step_label, dd in found_dds:
            print(f"[{step_label}]")
            _print_dd_detail(dd)
            print()
    return OK


# ---------------------------------------------------------------------------
# DD display helpers
# ---------------------------------------------------------------------------


def _fmt_value(value: object) -> str:
    """Render a parsed parameter value back in JCL syntax.

    Lists (sublists such as ``DISP=(,CATLG,DELETE)``) are shown in
    parentheses instead of as Python ``['', 'CATLG', 'DELETE']`` reprs.
    """
    if isinstance(value, (list, tuple)):
        return "(" + ",".join(_fmt_value(v) for v in value) + ")"
    if value is True:
        return ""
    return str(value)


def _fmt_param(key: str, value: object) -> str:
    """Render one ``KEY=value`` operand; positional operands show bare."""
    if is_positional_key(key):
        return _fmt_value(value)
    if value is True:
        return key
    return f"{key}={_fmt_value(value)}"


def _print_dd_brief(dd: DDStatement, indent: int = 0) -> None:
    pad = " " * indent
    dsn = dd.dataset_name or ""
    disp = f"DISP={_fmt_value(dd.disposition)}" if dd.disposition else ""
    inline = " [inline data]" if dd.has_inline_data else ""
    sysout_val = dd.parameters.get("SYSOUT")
    sysout = f"SYSOUT={_fmt_value(sysout_val)}" if sysout_val else ""
    # Positional operands: DUMMY used to leave the line blank.
    positional = [
        _fmt_value(v) for k, v in dd.parameters.items() if is_positional_key(k)
    ]
    parts = [p for p in [*positional, dsn, disp, sysout] if p]
    detail = "  ".join(parts)
    print(f"{pad}{dd.name:<12} {detail}{inline}")


def _print_dd_detail(dd: DDStatement) -> None:
    print(f"  DD: {dd.name}  (line {dd.line_number})")
    if dd.dataset_name:
        print(f"    DSN={dd.dataset_name}")
    if dd.disposition:
        print(f"    DISP={_fmt_value(dd.disposition)}")
    sysout_val = dd.parameters.get("SYSOUT")
    if sysout_val:
        print(f"    SYSOUT={_fmt_value(sysout_val)}")
    # Every other operand as coded: a summary of the typed DCB / SPACE used to
    # drop DSORG=, a DCB=model reference, directory blocks and RLSE, and the
    # parentheses of SPACE=(CYL,(5,1)), which then read as directory blocks.
    skip_keys = {"DSN", "DSNAME", "DISP", "SYSOUT", "*"}
    for k, v in dd.parameters.items():
        if k not in skip_keys:
            print(f"    {_fmt_param(k, v)}")
    if dd.has_inline_data:
        print("    --- inline data ---")
        for line in split_source_lines(dd.inline_data or ""):
            print(f"    {line}")
        print("    ---")


# ---------------------------------------------------------------------------
# JSON serialisation
# ---------------------------------------------------------------------------


def _procs_to_dict(job: Job) -> list[dict[str, Any]]:
    """Serialize PROC definitions to a list of dicts."""
    return [procedure_to_dict(proc) for proc in job.procedures]


def _explosion_audit_to_dict(job: Job) -> list[dict[str, Any]]:
    """Serialize explosion audit records, enriched with explosion_map data."""
    proc_source = {
        p.name.upper(): "external" if p.is_external else "inline"
        for p in job.procedures
    }
    result = []
    for record in job.explosion_audit:
        d = record.to_dict()
        d["source"] = proc_source.get(record.proc_name.upper(), "external")
        info = job.explosion_map.get(record.step_name)
        if info:
            d["resolved_parameters"] = info.resolved_parameters
            d["source_line_numbers"] = info.source_line_numbers
        result.append(d)
    return result


#: Query words that take only the job and ``--json``.
_JOB_QUERIES: dict[str, Callable[[Job, _Out], int]] = {
    "metrics": _cmd_metrics,
    "datasets": _cmd_datasets,
    "sql": _cmd_sql,
    "paths": _cmd_paths,
}
