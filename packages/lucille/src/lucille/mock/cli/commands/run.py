"""`lu mock run`: one suite, several, or every suite under the test root.
Running a suite is `lucille.mock.engine.run_suite`; this module is the
flags and the directory mode, which runs each suite found in turn."""

from __future__ import annotations

import argparse
import copy
import logging
import os
from pathlib import Path
from typing import Any

from lucille.core.exit_codes import FINDINGS, OK
from lucille.mock._lines import read_utf8_source
from lucille.mock.cli._args import (
    _percent,
    _timeout_seconds,
    add_copybook_path,
    add_format,
)
from lucille.mock.cli._common import (
    _layout,
    _report_broken_claims,
    _several_suites,
)
from lucille.mock.engine.run_suite import (
    RunSuiteRequest,
    _write_failure_reports,
    run_suite,
)

logger = logging.getLogger(__name__)


def _cmd_run(args: argparse.Namespace) -> int:
    """`lu mock run`. `lu mock run PROG.cut` is the natural mistake: the
    positional is the COBOL source, so a .cut there is the suite -- taken
    as --cut, the program inferred from it. With neither a program nor
    --cut, every suite under the test root runs (`_run_directory`)."""
    if args.program and args.program.lower().endswith(".cut") and args.cut is None:
        args.cut, args.program = args.program, None
    if args.program is None and args.cut is None:
        return _run_directory(args)
    if (several := _several_suites(args)) is not None:
        return _run_directory(args, several)
    return _run_one(args)


def _run_one(args: argparse.Namespace) -> int:
    """One suite, in process; the run's state is copied back onto `args`
    (`--format json` reads its report from there)."""
    request = RunSuiteRequest.from_namespace(args)
    result = run_suite(request)
    args.run_report = request.run_report
    args.saved_run_report = request.saved_run_report
    return result.exit_code


def _per_pair_report_path(base: str, cut_path: Path, test_root: Path) -> str:
    """Insert the .cut file's path (relative to `test_root`, separators
    folded to '-') before the extension: 'report.xml' + 'ORDRPROC.cut'
    -> 'report-ORDRPROC.xml'; 'svc1/ORDRPROC.cut' -> 'report-svc1-
    ORDRPROC.xml'. Used so directory-mode output files don't have every
    discovered pair overwrite the same single file -- the relative path,
    not just the stem, because two suites with the same stem in
    different directories (a monorepo's svc1/PROG.cut and svc2/PROG.cut)
    are exactly the case a per-pair name exists to keep apart."""
    base_path = Path(base)
    try:
        relative = cut_path.relative_to(test_root)
    except ValueError:
        try:
            relative = cut_path.resolve().relative_to(test_root.resolve())
        except ValueError:
            relative = Path(cut_path.name)
    tag = "-".join(relative.with_suffix("").parts)
    return str(base_path.with_name(f"{base_path.stem}-{tag}{base_path.suffix}"))


def _report_tag_root(cut_files: list[Path], test_root: Path) -> Path:
    """What `_per_pair_report_path` names each suite's report relative to:
    the test root when every suite lies under it (directory mode), else
    the deepest folder holding all of them. `run PROG.cbl` with several
    suites gets them from `find_suites` -- a sibling `src/pay/PROG.cut`
    beside `tests/pay/PROG.cut`, or suites in different folders that name
    PROG with a PROGRAM line -- which need not lie under the test root;
    naming those by file name alone gave two of them one report file, and
    the second suite's report silently replaced the first's."""

    def under(path: Path) -> bool:
        try:
            path.relative_to(test_root)
            return True
        except ValueError:
            return False

    if all(under(path) for path in cut_files):
        return test_root
    return Path(os.path.commonpath([str(p.resolve().parent) for p in cut_files]))


# Every `run` flag naming an output file: each gets a per-pair name in
# directory mode, or the second suite silently overwrites the first's.
_RUN_OUTPUT_PATH_FLAGS = (
    "junit_xml",
    "json_report",
    "coverage_json",
    "coverage_out",
    "trace_json",
    "branch_coverage",
    "boundary_coverage",
)


def _build_directory_sub_args(
    args: argparse.Namespace,
    program_path: Path,
    cut_path: Path,
    selection: tuple[list[str], list[str]] | None,
    tag_root: Path,
) -> argparse.Namespace:
    """Build per-suite run arguments with isolated output report paths."""
    sub_args = copy.copy(args)
    sub_args.program = str(program_path)
    sub_args.cut = str(cut_path)
    if selection is not None:
        sub_args.case = selection[0] or None
        sub_args.tag = selection[1] or None
    for flag in _RUN_OUTPUT_PATH_FLAGS:
        if getattr(args, flag, None):
            setattr(
                sub_args,
                flag,
                _per_pair_report_path(getattr(args, flag), cut_path, tag_root),
            )
    return sub_args


def _print_directory_summary(
    ran: int, unresolved: list[str], skipped_unselected: int
) -> None:
    """Print unresolved suites and the final directory-mode summary line."""
    for reason in unresolved:
        print(f"lu mock run: {reason}")
    summary = (
        f"lu mock run: {ran} suite(s) run, {len(unresolved)} .cut file(s) "
        f"skipped (no program found)"
    )
    if skipped_unselected:
        summary += f", {skipped_unselected} with no selected TESTCASE"
    print(summary)


def _run_directory(
    args: argparse.Namespace, cut_files: list[Path] | None = None
) -> int:
    """`lu mock run` with neither a program nor --cut given: discover
    every .cut file under the test root (the config file's own
    test_root, default '.') and run each against its sibling program.
    Reuses _cmd_run's own single-pair code path unchanged, via a shallow
    copy of args with program/cut filled in, rather than a parallel
    implementation -- so a plain `lu mock run PROG.cbl --cut PROG.cut`
    invocation is completely untouched by this function ever existing.
    See design/mock/2026-09-15-cli-ergonomics-design.md."""
    from lucille.mock.project.discovery import (
        DiscoveryError,
        discover_cut_files,
        read_program_line,
        resolve_program_path,
    )

    config = getattr(args, "_config", None)
    test_root = Path((config.test_root if config else None) or ".")
    layout = _layout(args)
    if cut_files is None:
        cut_files = discover_cut_files(test_root)
    if not cut_files:
        print(f"lu mock run: no .cut files found under {test_root}")
        return FINDINGS

    # --case/--tag pick a subset across the whole project, like `pytest
    # -m`: a suite with no selected case is skipped (no report written), and
    # only a selector that matches nothing in ANY suite is an error. Each
    # suite then gets only the selectors it actually matches, so its own
    # typo check never refuses it (issue #254).
    selections = _directory_selections(args, cut_files)
    if selections is None:
        return FINDINGS

    exit_code = OK
    ran = 0
    skipped_unselected = 0
    unresolved: list[str] = []
    broken_claims = 0
    tag_root = _report_tag_root(cut_files, test_root)
    for cut_path in cut_files:
        selection = selections.get(cut_path)
        if selection is not None and not selection[0] and not selection[1]:
            print(f"== {cut_path} == skipped: no selected TESTCASE")
            skipped_unselected += 1
            continue
        try:
            program_path = resolve_program_path(None, cut_path, layout)
        except DiscoveryError as exc:
            unresolved.append(str(exc))
            if read_program_line(cut_path) is not None:
                broken_claims += 1
            _write_skipped_suite_reports(args, cut_path, tag_root, str(exc))
            continue
        ran += 1
        sub_args = _build_directory_sub_args(
            args, program_path, cut_path, selection, tag_root
        )
        print(f"== {cut_path} ==")
        exit_code = _run_one(sub_args) or exit_code

    _print_directory_summary(ran, unresolved, skipped_unselected)
    if ran == 0 or _report_broken_claims("run", broken_claims):
        return FINDINGS
    return exit_code


def _write_skipped_suite_reports(
    args: argparse.Namespace, cut_path: Path, tag_root: Path, reason: str
) -> None:
    """A failing --junit-xml / --json-report entry for a directory-mode
    suite skipped because its program was not found (issue #303), so a
    CI collector sees the skip instead of a smaller, clean build."""
    if not getattr(args, "junit_xml", None) and not getattr(args, "json_report", None):
        return
    from lucille.mock.dsl.parser import CutParseError, parse_cut

    try:
        cut_suite = parse_cut(read_utf8_source(cut_path))
    except (CutParseError, OSError, UnicodeDecodeError):
        cut_suite = None
    sub_args = copy.copy(args)
    for flag in ("junit_xml", "json_report"):
        if getattr(args, flag, None):
            setattr(
                sub_args,
                flag,
                _per_pair_report_path(getattr(args, flag), cut_path, tag_root),
            )
    _write_failure_reports(
        RunSuiteRequest.from_namespace(sub_args),
        "run",
        cut_suite.name if cut_suite is not None else cut_path.stem,
        reason,
        cut_suite=cut_suite,
        cut_file=cut_path,
    )


def _directory_selections(
    args: argparse.Namespace, cut_files: list[Path]
) -> dict[Path, tuple[list[str], list[str]]] | None:
    """Per .cut file, the --case names and --tag tags it matches, or an
    empty dict when no selector was given. A file that cannot be read or
    parsed is left out, so it still runs and reports its own problem. None
    (after printing why) when a selector matches nothing in any suite."""
    from lucille.mock.dsl.parser import parse_cut

    case_names = list(getattr(args, "case", None) or [])
    tag_names = list(getattr(args, "tag", None) or [])
    if not case_names and not tag_names:
        return {}
    selections: dict[Path, tuple[list[str], list[str]]] = {}
    for cut_path in cut_files:
        try:
            suite = parse_cut(read_utf8_source(cut_path))
        except Exception:  # noqa: BLE001 -- the suite's own run reports it
            logger.debug("cannot parse %s", cut_path, exc_info=True)
            continue
        names = {case.name for case in suite.test_cases}
        tags = {tag for case in suite.test_cases for tag in case.tags}
        selections[cut_path] = (
            [name for name in case_names if name in names],
            [tag for tag in tag_names if tag in tags],
        )
    if len(selections) < len(cut_files):
        return selections  # an unparsed suite might hold the selected case
    unmatched = [
        f"no TESTCASE named {name!r} in any suite"
        for name in case_names
        if not any(name in sel[0] for sel in selections.values())
    ] + [
        f"no TESTCASE carries tag {tag!r} in any suite"
        for tag in tag_names
        if not any(tag in sel[1] for sel in selections.values())
    ]
    if unmatched:
        for problem in unmatched:
            print(f"lu mock run: {problem}")
        return None
    return selections


def register_run(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lu mock run` to the top-level parser."""
    run_parser = subparsers.add_parser(
        "run",
        help="Splice, compile, run, and assert a COBOL program against a .cut file",
    )
    run_parser.add_argument(
        "program",
        nargs="?",
        help=(
            "COBOL source file. Omit to infer it from --cut's sibling "
            "file (same directory, same stem); omit both program and "
            "--cut to discover and run every .cut file under the "
            "current directory (or the config file's test_root)"
        ),
    )
    run_parser.add_argument(
        "--cut",
        help="Test file. Omit to infer it from program's sibling .cut file",
    )
    run_parser.add_argument(
        "--junit-xml",
        help="Write a JUnit XML report (one testcase per TESTCASE) to this file, "
        "for CI test dashboards",
    )
    run_parser.add_argument(
        "--json-report",
        help=(
            "Write a machine-readable run report (per-case status, .cut "
            "line numbers, expected/actual per failure, tags) to this file"
        ),
    )
    run_parser.add_argument(
        "--case",
        action="append",
        help=(
            "Run only the TESTCASE with this exact name (repeatable; "
            "combines with --tag as a union). The suite still runs as one "
            "compile + binary, just with only the selected cases spliced in"
        ),
    )
    run_parser.add_argument(
        "--tag",
        action="append",
        help=(
            "Run only TESTCASEs carrying this tag (repeatable; combines "
            "with --case as a union)"
        ),
    )
    add_copybook_path(run_parser)
    run_parser.add_argument(
        "--extra-copybook-path",
        action="append",
        help=(
            "Directory to search for copybooks after the --copybook-path / "
            "config file list (repeatable; adds to it instead of replacing it)"
        ),
    )
    run_parser.add_argument(
        "--keep-sandbox",
        action="store_true",
        help="Do not delete the sandbox; print its path for inspection",
    )
    run_parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="On compile failure, print the path to the instrumented source",
    )
    run_parser.add_argument(
        "--coverage",
        action="store_true",
        help=(
            "Compile with GnuCOBOL's --coverage flag and report per-line "
            "coverage after the run (gcov-based). The headline figure is "
            "the ORIGINAL .cbl's own coverage; the instrumented sandbox "
            "copy's number, which counts the inserted test code too, is "
            "reported below it for reference"
        ),
    )
    run_parser.add_argument(
        "--coverage-out",
        help="Write the full coverage report (percentage + uncovered lines) to this file",
    )
    run_parser.add_argument(
        "--coverage-fail-under",
        type=_percent,
        metavar="PERCENT",
        help=(
            "Exit nonzero when the ORIGINAL .cbl's line coverage is below "
            "this percentage -- the `run` counterpart of `mutate "
            "--fail-under`, so coverage can be CI-gated the same way. "
            "Implies --coverage"
        ),
    )
    run_parser.add_argument(
        "--coverage-json",
        help=(
            "Write machine-readable coverage to this file, remapped onto "
            "the ORIGINAL .cbl's line numbers (splicer-inserted lines "
            "excluded). Implies --coverage"
        ),
    )
    run_parser.add_argument(
        "--trace",
        action="store_true",
        help=(
            "Trace the executed path through the program for a single test "
            "case and print it after the run, together with the mocks that "
            "fired in order. Requires exactly one --case"
        ),
    )
    run_parser.add_argument(
        "--branch-coverage",
        metavar="FILE",
        help=(
            "Write paragraph, branch (IF true/false, each EVALUATE WHEN) and "
            "statement coverage of every case, for the program and every "
            "USE REAL CALL program, to this JSON file, and print a summary. "
            "Read from GnuCOBOL's statement trace, so it works on any "
            "GnuCOBOL 3.x"
        ),
    )
    run_parser.add_argument(
        "--boundary-coverage",
        metavar="FILE",
        help=(
            "Write which of the program's boundaries (CALLs, file I/O, EXEC "
            "SQL/CICS/DLI, ACCEPT, ...) the suite reached, and which of those "
            "a VERIFY pins, to this JSON file, and print a summary listing "
            "the boundaries no case reached"
        ),
    )
    run_parser.add_argument(
        "--boundary-coverage-fail-under",
        metavar="PERCENT",
        type=_percent,
        help=(
            "Exit non-zero when fewer than PERCENT of the program's "
            "boundaries were reached. Prints the boundary-coverage summary "
            "even without --boundary-coverage"
        ),
    )
    run_parser.add_argument(
        "--signs",
        choices=("native", "mainframe"),
        default="native",
        help=(
            "How a signed DISPLAY field keeps its sign. native (default): "
            "GnuCOBOL's own form. mainframe: the form of a z/OS file "
            "transcoded to ASCII ({ and A-I positive, } and J-R negative), "
            "so real files from a mainframe are read as they are and the "
            "files the program writes carry the same characters"
        ),
    )
    run_parser.add_argument(
        "--trace-json",
        help=(
            "Write the machine-readable execution trace (executed path "
            "remapped onto the ORIGINAL .cbl's line numbers, plus the "
            "ordered mock timeline) to this file. Implies --trace"
        ),
    )
    run_parser.add_argument(
        "--timeout",
        type=_timeout_seconds,
        default=30,
        help=(
            "Binary execution timeout in seconds (default 30); a mocked "
            "CALL that removes a loop's terminating condition can "
            "otherwise hang until this limit kills it -- give a "
            'retrieve-and-loop CALL a sequence instead, MOCK CALL "X" '
            "ROWS ( ... ) TERMINAL ( ... ), so later calls end the loop "
            "(mirrors mutate's own --timeout)"
        ),
    )
    run_parser.add_argument(
        "--record-expectations",
        action="store_true",
        help=(
            "Golden/characterization mode: run the suite, capture the real "
            "runtime value behind every '*> STUB EXPECT <name>' comment in "
            "the .cut file, and rewrite the file in place with those stubs "
            "turned into real EXPECT lines. Best-effort and cumulative -- "
            "recorded/skipped counts are printed, with a reason for every "
            "skip. Never touches a line that isn't a stub comment (so a "
            "hand-written or previously-recorded EXPECT is never "
            "overwritten), and never rewrites the file at all if nothing "
            "was recorded. Does not change the run's exit code."
        ),
    )
    run_parser.add_argument(
        "--record-baseline",
        metavar="FILE",
        help=(
            "Record what every case sends out of the program (each mocked "
            "boundary in order, the bytes of every value passed to it, the "
            "program's DISPLAY output and RETURN-CODE) to FILE, as the "
            "baseline later runs are compared with."
        ),
    )
    run_parser.add_argument(
        "--baseline",
        metavar="FILE",
        help=(
            "Compare this run's behaviour with a baseline recorded by "
            "--record-baseline, case by case (by name). Exits 1 when any "
            "case's behaviour differs, even if every EXPECT passed"
        ),
    )
    run_parser.add_argument(
        "--baseline-json",
        metavar="FILE",
        help="Write the --baseline comparison as JSON to FILE",
    )
    add_format(
        run_parser,
        (
            "Print one JSON document on stdout instead of text: exit code, "
            "structured problems (refusal code, message, suggested fix), "
            "each suite's --json-report document, and the text output as messages"
        ),
    )
    run_parser.set_defaults(func=_cmd_run)
