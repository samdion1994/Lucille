"""`lu mock run`: splice, compile and run a suite (or a directory of
suites), with the crash-isolation reruns, baseline and coverage reports."""

from __future__ import annotations

import argparse
import logging
import os
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any

from lucille.core import atomic_write
from lucille.core.exit_codes import FINDINGS, OK, USAGE
from lucille.core.lines import split_source_lines
from lucille.mock._lines import read_utf8_source
from lucille.mock.cli._args import (
    _percent,
    _timeout_seconds,
    add_copybook_path,
    add_format,
)
from lucille.mock.cli._common import (
    _apply_config_to_args,
    _layout,
    _print_cics_eib_synthesis,
    _print_linkage_neutralization,
    _report_broken_claims,
    _resolve_program_and_cut,
    _save_result,
    _several_suites,
    _write_report_file,
)
from lucille.mock.engine.build import BuildOptions, build_instrumented
from lucille.mock.report.artifacts import fingerprint

if TYPE_CHECKING:
    from lucille.mock.dsl.stub_expectations import StubScanResult
    from lucille.mock.engine.build import InstrumentedProgram
    from lucille.mock.engine.checks import StaticCheckResult
    from lucille.mock.model import MockTestSuite
    from lucille.mock.report.results import TestSuiteResult
    from lucille.mock.report.trace import TraceFile

logger = logging.getLogger(__name__)


def _write_failure_reports(
    args: argparse.Namespace,
    command: str,
    suite_name: str,
    reason: str,
    *,
    cut_suite: Any = None,
    cut_file: Path | None = None,
    program_file: Path | None = None,
) -> None:
    """Write `run`'s --junit-xml/--json-report for an exit that never
    produced a TestSuiteResult at all -- a static refusal or a compile
    failure. Without this, those two exit paths returned 1 with nothing
    written, so a CI pipeline that always publishes whatever the configured
    report path holds (the common pattern) saw "no test results found"
    instead of a visible failure -- worse than a failing test, since it can
    read as "nothing ran" rather than "something failed" (carried-over open
    item from the 2026-08-10 framework audit). Reuses the ordinary
    formatters via one synthetic TestResult standing in for the whole run,
    rather than a bespoke report shape only this path would exercise.

    `cut_suite`/`cut_file`/`program_file`, when known, go into the JSON
    report so an editor can still place the failure (issue #204): without
    them `cutFile`, `programFile` and the suite line were all null."""
    if not args.junit_xml and not args.json_report:
        return

    from lucille.mock.report.formatters import format_junit_xml
    from lucille.mock.report.json_report import build_json_report, format_json_report
    from lucille.mock.report.results import TestResult, TestSuiteResult

    suite_result = TestSuiteResult(
        suite_name=suite_name,
        results=[
            TestResult(
                case_id="0",
                case_name=f"lu mock {command}",
                failure_reasons=[reason],
                ended=True,
            )
        ],
        tests_run=1,
        failures=1,
    )
    if args.junit_xml:
        _write_report_file(
            command, "--junit-xml", args.junit_xml, format_junit_xml(suite_result)
        )
    if args.json_report:
        _write_report_file(
            command,
            "--json-report",
            args.json_report,
            format_json_report(
                build_json_report(
                    suite_result,
                    cut_suite=cut_suite,
                    cut_file=str(cut_file) if cut_file is not None else None,
                    program_file=(
                        str(program_file) if program_file is not None else None
                    ),
                )
            ),
        )


def _hint_pending_stubs(
    cut_text: str, suite: Any, suite_result: Any, risky: list[str]
) -> None:
    """Point a risky case that still holds `*> STUB EXPECT` comments (the
    ones `generate` writes for what a program returns) at the run that
    turns them into EXPECTs: those cases are risky only because nobody ran
    it yet."""
    from lucille.mock.dsl.stub_expectations import scan_stub_expectations

    try:
        scan = scan_stub_expectations(cut_text, suite)
    except Exception:  # noqa: BLE001 -- a hint, never a failure
        logger.debug("cannot scan stub expectations", exc_info=True)
        return
    stubbed = {f"{stub.case_index:03d}" for stub in scan.stubs}
    pending = [
        result.case_name
        for result in suite_result.results
        if result.case_id in risky and result.case_id in stubbed
    ]
    if pending:
        print(
            f"lu mock run: {len(pending)} risky case(s) still hold "
            "`*> STUB EXPECT` comments -- re-run with --record-expectations "
            "to turn them into EXPECTs, then check the values recorded: "
            + ", ".join(repr(name) for name in pending)
        )


def _print_assertion_quality(cut_text: str, suite: Any) -> None:
    """Print intent/characterization/unlabelled counts and vacuous cases."""
    from lucille.mock.analysis.assertion_labels import (
        format_assertion_quality_line,
        summarize_assertion_quality,
    )

    print(format_assertion_quality_line(summarize_assertion_quality(cut_text, suite)))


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
    import copy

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
        print(f"== {cut_path} ==")
        exit_code = _cmd_run(sub_args) or exit_code

    for reason in unresolved:
        print(f"lu mock run: {reason}")
    summary = (
        f"lu mock run: {ran} suite(s) run, {len(unresolved)} .cut file(s) "
        f"skipped (no program found)"
    )
    if skipped_unselected:
        summary += f", {skipped_unselected} with no selected TESTCASE"
    print(summary)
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
    import copy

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
        sub_args,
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


#: The most times `run` builds the cases a crash kept from running again.
_MAX_ISOLATION_RERUNS = 25


#: Reruns in a row in which only the first case ran, and crashed, before
#: `run` stops rerunning.
_MAX_STALLED_RERUNS = 2


def _cmd_run(args: argparse.Namespace) -> int:
    """`run` for one suite. When the binary crashes or times out part-way
    (one case looping forever, an abend), every case after it used to be
    reported NOT RUN and nothing was learned about them, nor recorded
    under --record-expectations (2026-11-03, NIST IX102A: a looping happy
    path hid five cases). Those cases are built and run again on their
    own, and again after each further crash, so one bad case costs only
    itself. The --json-report, and the result saved for `lucille
    mock report`, get their results merged in.

    The left-over cases are picked by their position in the suite, never
    by name: TESTCASE names need not be unique, and a name shared with the
    case that crashed reran that case instead of the ones left over."""
    exit_code = _cmd_run_suite(args)
    remaining = list(getattr(args, "not_run_after_crash", None) or [])
    if not remaining or not _can_rerun_left_over_cases(args):
        return exit_code
    import copy

    from lucille.core.output import render

    reruns: list[tuple[dict[str, Any], list[int | None]]] = []
    stalled = 0
    for _ in range(_MAX_ISOLATION_RERUNS):
        print(
            f"lu mock run: the test binary stopped before {len(remaining)} "
            f"case(s) could run; running them again without the case that "
            f"stopped it"
        )
        sub_args = copy.copy(args)
        sub_args.case_positions = remaining
        sub_args.not_run_after_crash = None
        sub_args.run_report = None
        # The rerun's report is merged into the first run's below, never
        # written over the user's --json-report file.
        sub_args.json_report = None
        exit_code = _cmd_run_suite(sub_args) or exit_code
        if getattr(sub_args, "run_report", None) is not None:
            reruns.append(sub_args.run_report)
        left = list(getattr(sub_args, "not_run_after_crash", None) or [])
        if not left or len(left) >= len(remaining):
            break
        # Only the first left-over case ran, and it crashed too: when that
        # happens twice running, the cases share whatever hangs (a loop in
        # code they all reach), and running each to its own timeout would
        # outlast any job limit (NIST RL107A).
        stalled = stalled + 1 if len(left) == len(remaining) - 1 else 0
        if stalled >= _MAX_STALLED_RERUNS:
            print(
                f"lu mock run: {len(left)} case(s) left not run -- the "
                f"cases before them each stopped the binary too, so they "
                f"likely share the cause"
            )
            break
        remaining = left
    first = getattr(args, "run_report", None)
    if first is None or not reruns:
        return exit_code
    merged = _merge_rerun_reports(first, reruns)
    text = render(merged)
    if args.json_report:
        _write_report_file("run", "--json-report", args.json_report, text)
    saved = getattr(args, "saved_run_report", None)
    if saved is not None and Path(saved).is_file():
        try:
            Path(saved).write_text(text, encoding="utf-8", newline="\n")
        except OSError:
            pass
    return exit_code


def _apply_file_checks(
    suite: Any,
    suite_result: Any,
    snapshots: dict[str, bytes],
    cut_path: Path,
    layouts: dict[str, Any],
    record: bool,
) -> None:
    """EXPECT FILE / SAVE FILE (splicer.real_files.check_files): a differing
    or missing file fails its case; a recorded golden file is announced."""
    from lucille.mock.splicer.real_files import check_files

    by_id = {result.case_id: result for result in suite_result.results}
    ran = {
        index
        for index in range(1, len(suite.test_cases) + 1)
        if (r := by_id.get(f"{index:03d}")) is not None and r.ended
    }
    for outcome in check_files(suite, snapshots, cut_path.parent, layouts, record, ran):
        result = by_id.get(f"{outcome.case_index:03d}")
        if outcome.recorded:
            print(
                f"lu mock run: --record-expectations: recorded golden file "
                f"{outcome.check.path} for EXPECT FILE {outcome.check.file}"
            )
        if outcome.failure is None or result is None:
            continue
        if result.passed:
            suite_result.failures += 1
        result.failure_reasons.append(outcome.failure)


def _write_branch_coverage(
    args: argparse.Namespace,
    trace: str | TraceFile | None,
    suite_result: Any,
    cut_path: Path,
    source_path: Path,
    ast: Any,
    normalized_lines: list[str],
    instrumented: list[str],
    source_location_map: dict[int, tuple[str, int]] | None,
    real_programs: Any,
    real_sources: list[tuple[str, list[str]]],
    suite: Any = None,
) -> None:
    """`run --branch-coverage FILE`: measure every program of the run from
    the whole trace and write the JSON document (report.branch_coverage).
    The program under test's points no test can reach are marked
    (report.unreachable)."""
    from lucille.mock.report.branch_coverage import (
        format_branch_coverage_console,
        format_branch_coverage_json,
        measure_trace,
        origin_lookup,
        program_points,
        program_report,
    )
    from lucille.mock.report.coverage import (
        build_normalized_line_map,
        build_normalized_to_original_map,
    )
    from lucille.mock.report.trace import iter_trace, trace_lines

    if not trace:
        print(
            "lu mock run: branch coverage not written -- the binary wrote "
            "no trace (it may have died before running a statement)"
        )
        return
    main_points = program_points(ast, normalized_lines)
    units = [
        (
            main_points,
            build_normalized_line_map(instrumented, normalized_lines),
            str(source_path),
            origin_lookup(
                source_location_map or None,
                build_normalized_to_original_map(
                    normalized_lines,
                    split_source_lines(read_utf8_source(source_path)),
                ),
            ),
        )
    ]
    instrumented_real = dict(real_sources)
    for prepared in real_programs or ():
        real_lines = instrumented_real.get(f"real_{prepared.program_id.upper()}.cbl")
        if real_lines is None:
            continue
        points = program_points(prepared.ast, list(prepared.lines))
        points.program_id = prepared.program_id.upper()
        try:
            original = split_source_lines(read_utf8_source(prepared.spec.source))
        except OSError:
            original = []
        units.append(
            (
                points,
                build_normalized_line_map(real_lines, list(prepared.lines)),
                str(prepared.spec.source),
                origin_lookup(
                    None,
                    build_normalized_to_original_map(list(prepared.lines), original),
                ),
            )
        )
    measure_trace(
        ((unit[0], unit[1]) for unit in units), iter_trace(trace_lines(trace))
    )
    reports = []
    for index, (points, _, program_file, lookup) in enumerate(units):
        unreachable = None
        if index == 0 and suite is not None:
            from lucille.mock.report.unreachable import classify

            unreachable = classify(ast, points, suite)
        reports.append(program_report(points, program_file, lookup, unreachable))
    text = format_branch_coverage_json(
        reports,
        str(cut_path),
        cases_run=len(suite_result.results),
        trace_cut=not isinstance(trace, str) and trace.cut,
    )
    _write_report_file("run", "--branch-coverage", args.branch_coverage, text)
    print(format_branch_coverage_console(reports))


def _failed_verify_lines(suite_result: Any, suite: Any) -> set[int]:
    """The .cut lines of the VERIFYs the run failed."""
    from lucille.mock.report.json_report import _attribute_failure

    lines: set[int] = set()
    for result in suite_result.results:
        try:
            case = suite.test_cases[int(result.case_id) - 1]
        except (ValueError, IndexError):
            continue
        for reason in result.failure_reasons:
            failure = _attribute_failure(reason, case)
            if failure.kind == "verify" and failure.line:
                lines.add(failure.line)
    return lines


def _wants_boundary_coverage(args: argparse.Namespace) -> bool:
    return bool(
        getattr(args, "boundary_coverage", None)
        or getattr(args, "boundary_coverage_fail_under", None) is not None
    )


def _report_boundary_coverage(
    args: argparse.Namespace,
    surface: Any,
    suite: Any,
    suite_result: Any,
    cut_path: Path,
    source_path: Path,
    normalized_lines: list[str],
    source_location_map: dict[int, tuple[str, int]] | None,
) -> bool:
    """`run --boundary-coverage [FILE]` / `--boundary-coverage-fail-under
    PCT`: print (and write) which of the program's boundaries the run
    reached and which a VERIFY pins (report.boundary_coverage). True when
    the reached share is under the gate."""
    from lucille.mock.report.boundary_coverage import (
        format_boundary_coverage_console,
        format_boundary_coverage_json,
        measure,
    )
    from lucille.mock.report.branch_coverage import origin_lookup
    from lucille.mock.report.coverage import build_normalized_to_original_map

    lookup = origin_lookup(
        source_location_map or None,
        build_normalized_to_original_map(
            normalized_lines, split_source_lines(read_utf8_source(source_path))
        ),
    )
    coverage = measure(surface, suite, suite_result, lookup)
    if args.boundary_coverage:
        _write_report_file(
            "run",
            "--boundary-coverage",
            args.boundary_coverage,
            format_boundary_coverage_json(
                coverage,
                str(cut_path),
                str(source_path),
                cases_run=len(suite_result.results),
            ),
        )
    print(format_boundary_coverage_console(coverage))
    threshold = getattr(args, "boundary_coverage_fail_under", None)
    if threshold is not None and coverage.percent < threshold:
        print(
            f"lu mock run: boundary coverage {coverage.percent:.1f}% is under "
            f"--boundary-coverage-fail-under {threshold:g}%"
        )
        return True
    return False


def _can_rerun_left_over_cases(args: argparse.Namespace) -> bool:
    """Whether `run`'s outputs survive running the left-over cases in a
    second binary: not under a case/tag selection (that run already chose
    its cases), and not for the outputs that describe one binary as a
    whole (JUnit, coverage, trace, a behaviour baseline)."""
    whole_binary = (
        "case",
        "tag",
        "junit_xml",
        "coverage",
        "coverage_out",
        "coverage_json",
        "coverage_fail_under",
        "trace",
        "trace_json",
        "branch_coverage",
        "boundary_coverage",
        "boundary_coverage_fail_under",
        "record_baseline",
        "baseline",
    )
    return not any(getattr(args, flag, None) for flag in whole_binary)


def _merge_rerun_reports(
    first: tuple[dict[str, Any], list[int | None]],
    reruns: list[tuple[dict[str, Any], list[int | None]]],
) -> dict[str, Any]:
    """The first run's JSON report with each not-run case replaced by the
    entry a rerun reported for it, and its summary counted again. Each
    report comes with the suite position of every case entry
    (`json_report.report_case_positions`), which is how an entry is
    matched: a name can be shared, and `--record-expectations` moves
    every line below a recorded value between the runs."""
    report, positions = first
    report = dict(report)
    cases = list(report.get("cases", []))
    by_position = {
        position: index
        for index, position in enumerate(positions)
        if position is not None and index < len(cases)
    }
    for rerun, rerun_positions in reruns:
        for entry, position in zip(
            rerun.get("cases", []), rerun_positions, strict=False
        ):
            index = by_position.get(position) if position is not None else None
            if index is None or entry.get("status") == "not_run":
                continue
            if cases[index].get("status") == "not_run":
                cases[index] = dict(entry, rerun=True)
    report["cases"] = cases
    statuses = [entry.get("status") for entry in cases]
    summary = dict(report.get("summary") or {})
    summary["testsRun"] = sum(1 for status in statuses if status != "not_run")
    summary["casesFailed"] = statuses.count("failed")
    summary["casesCrashed"] = statuses.count("crashed")
    summary["casesNotRun"] = statuses.count("not_run")
    summary["casesRisky"] = sum(1 for entry in cases if entry.get("risky"))
    report["summary"] = summary
    return report


def _crash_detail(executed: Any, suite_result: TestSuiteResult) -> str | None:
    """Why the binary died, when it did.

    Real evidence about why the binary died beats the formatters' default
    STOP-RUN hypothesis: a timeout (exit 124, with run_binary's
    infinite-loop hint on stderr) and a runtime abort (nonzero exit,
    libcob's message on stderr) are distinct failure modes and must not
    both render as a generic crash."""
    from lucille.mock.report.formatters import CLEAN_EXIT_CRASH_DETAIL
    from lucille.mock.runtime.executor import TIMEOUT_EXIT_CODE

    if executed.exit_code == TIMEOUT_EXIT_CODE:
        return "binary timed out (exit 124); see stderr below"
    if executed.exit_code != 0:
        return f"binary exited with code {executed.exit_code}"
    if any(result.crashed for result in suite_result.results):
        # A clean exit with a case left unfinished: control never came back
        # to the driver. Saying so beats a bare [CRASH] (issue #238).
        return CLEAN_EXIT_CRASH_DETAIL
    return None


@dataclass
class _SuiteRun:
    """One suite run of `_cmd_run_suite` once its static checks passed and
    the toolchain is up: `stage`, `build` and `execute` each return an exit
    code to stop with, or None to go on; `report` returns the final one."""

    args: argparse.Namespace
    toolchain: ModuleType
    checked: StaticCheckResult
    source_path: Path
    cut_path: Path
    case_positions: list[int] | None
    saved_inputs: dict[str, Any] | None
    lines: list[str] = field(default_factory=list)
    normalized_lines: list[str] = field(default_factory=list)
    real_fixtures: dict[tuple[int, str], tuple[Path, str]] = field(default_factory=dict)
    behaviour: bool = False
    baseline_document: dict[str, Any] | None = None
    cut_text: str = ""
    stub_scan: StubScanResult | None = None
    record_conditions: set[str] = field(default_factory=set)
    instrumented: list[str] = field(default_factory=list)
    trace_compile: bool = False
    executed: Any = None
    trace: TraceFile | None = None
    file_snapshots: dict[str, bytes] = field(default_factory=dict)
    coverage_text: str | None = None
    coverage_report: Any = None
    instrumented_name: str = ""
    built: InstrumentedProgram | None = None  # set by build()

    @property
    def suite(self) -> MockTestSuite:
        suite = self.checked.suite
        assert suite is not None  # implied by checked.problems being empty
        return suite

    @property
    def ast(self) -> Any:
        result = self.checked.parse_result
        assert result is not None  # implied by checked.problems being empty
        return result.ast

    def _built(self) -> InstrumentedProgram:
        assert self.built is not None  # set by build(), which runs first
        return self.built

    def stage(self) -> int | None:
        """Stage USE REAL FILE fixtures, read a --baseline, scan the .cut for
        --record-expectations stubs."""
        from lucille.mock.dsl.pictures import table_fields
        from lucille.mock.dsl.stub_expectations import (
            scan_stub_expectations,
            skip_unsubscripted_table_stubs,
        )

        checked, args = self.checked, self.args
        lines = checked.lines
        assert (
            checked.parse_result is not None
            and checked.suite is not None
            and checked.surface is not None
            and lines is not None
            and checked.scope_map is not None
        )  # implied by checked.problems being empty
        suite = checked.suite
        # The original-coverage remap needs the pre-splice normalized lines;
        # splice_program mutates nothing, but keep our own copy to be explicit.
        self.normalized_lines = list(lines)
        self.lines = lines

        # USE REAL FILE: each real file's ASSIGN names a file in the sandbox,
        # and every FROM source must exist before anything compiles.
        if checked.real_file_selects:
            staged = _stage_real_files(checked, suite, lines, self.cut_path)
            if staged is None:
                return FINDINGS
            self.lines, self.real_fixtures = staged
            for note in indexed_fixture_notes(
                self.real_fixtures, checked.real_file_indexed
            ):
                print(f"lu mock run: {note}")

        # --record-baseline / --baseline: every mocked boundary reports what it
        # was sent (splicer.behaviour, report.baseline). A baseline to compare
        # with is read before anything compiles, so a bad path fails fast.
        self.behaviour = bool(args.record_baseline or args.baseline)
        if args.baseline:
            from lucille.mock.report.baseline import BaselineError, load_baseline

            try:
                self.baseline_document = load_baseline(Path(args.baseline))
            except BaselineError as exc:
                print(f"lu mock run: --baseline: {exc}")
                return USAGE

        # --record-expectations: scan the raw .cut text (not the parsed suite --
        # a "*> STUB EXPECT" line is an ordinary comment to parse_cut) against
        # the POST-filter `suite` (--case/--tag already applied by
        # run_static_checks) so a stub's case_index always means what
        # build_driver means by it. See
        # design/mock/2026-08-04-record-expectations-design.md.
        # Untranslated newlines, like `generate --fill`: the rewrite in
        # `_record_expectations` must keep a CRLF .cut CRLF (issue #199), so
        # it is written back with newline="" and rewrite_cut_text joins with
        # the file's own newline.
        self.cut_text = read_utf8_source(self.cut_path, keep_newlines=True)
        stub_scan = (
            scan_stub_expectations(self.cut_text, suite)
            if args.record_expectations
            else None
        )
        if stub_scan is not None:
            stub_scan = skip_unsubscripted_table_stubs(
                stub_scan, table_fields(self.ast)
            )
        self.stub_scan = stub_scan
        return None

    def _count_targets(self) -> dict[int, list[tuple[Any, str]]]:
        """The mocks whose call counts `--record-expectations` records."""
        if self.stub_scan is None:
            return {}
        from lucille.mock.report.record_rewrite import count_targets

        return count_targets(self.stub_scan, self.suite)

    def build(self) -> int | None:
        """Splice the instrumented program (and the real-file staging)."""
        args, checked = self.args, self.checked
        record_targets: dict[int, list[str]] = {}
        if self.stub_scan is not None:
            for stub in self.stub_scan.stubs:
                record_targets.setdefault(stub.case_index, []).append(stub.data_name)

        self.built = build_instrumented(
            checked,
            BuildOptions(
                copybook_paths=args.copybook_path,
                trace=args.trace,
                behaviour=self.behaviour,
                record_targets=record_targets,
                count_targets=self._count_targets(),
                site_markers=_wants_boundary_coverage(args),
            ),
            lines=self.lines,
        )
        self.record_conditions = self.built.condition_names
        instrumented = self.built.source()
        if checked.real_file_selects:
            from lucille.mock.splicer.real_files import (
                insert_case_staging,
                insert_indexed_declarations,
            )

            instrumented = insert_case_staging(
                instrumented,
                self.suite,
                {key: sandbox for key, (_, sandbox) in self.real_fixtures.items()},
                checked.real_file_indexed,
                start_empty=_not_optional(
                    self.lines,
                    checked.real_file_selects,
                    _owner_lines(checked),
                ),
            )
            instrumented, loader_problems = insert_indexed_declarations(
                instrumented, checked.real_file_indexed
            )
            if loader_problems:
                for problem in loader_problems:
                    print(f"lu mock run: {problem}")
                return FINDINGS
        self.instrumented = instrumented
        # --branch-coverage reads the statement trace of the whole run, so the
        # binary is compiled with -ftraceall even without --trace.
        self.trace_compile = bool(args.trace or getattr(args, "branch_coverage", None))
        return None

    def execute(self) -> int | None:
        """Compile and run the binary in a sandbox."""
        from lucille.mock.runtime.sandbox import sandbox_dir_maybe_kept

        args, toolchain = self.args, self.toolchain
        # --verbose needs the sandbox retained too: the instrumented-source path
        # it prints on compile failure must still exist by the time the user
        # reads it, but plain --verbose (no --keep-sandbox) shouldn't leave
        # cruft behind after a run that actually succeeds -- see the explicit
        # cleanup below.
        with sandbox_dir_maybe_kept(
            root=toolchain.WORK_ROOT, keep=args.keep_sandbox or args.verbose
        ) as tmp:
            if args.keep_sandbox:
                print(f"lu mock run: keeping sandbox {tmp}")

            instrumented_path = tmp / self.source_path.with_suffix(".cbl").name
            instrumented_path.write_text(
                "\n".join(self.instrumented) + "\n", encoding="utf-8", newline="\n"
            )
            compiled = self._compile(tmp, instrumented_path)
            if not compiled.success:
                self._compile_failed(tmp, instrumented_path, compiled)
                # Deliberately no cleanup here even under plain --verbose: the
                # path just printed must still resolve after this function
                # returns, which is the whole point of printing it. Contrast
                # the try/finally below, guarding the run_binary/run_gcov
                # phase -- unlike a compile failure, an exception there prints
                # no path pointing at the sandbox, so leaving it behind would
                # just leak silently instead of helping anyone (audit finding
                # F10; a `return 1` from *this* branch used to be lumped in
                # with that same fix, which broke the documented, tested
                # --verbose-survives-a-compile-failure contract below).
                return FINDINGS

            # try/finally, not just a statement after the `with`: plain
            # --verbose (no --keep-sandbox) asks sandbox_dir_maybe_kept to
            # retain `tmp` for this phase and relies on this cleanup running
            # afterward. A bare statement placed after the `with` block used
            # to rely on this phase never raising -- an exception from
            # run_binary/run_gcov skipped it and leaked the directory
            # permanently, with no printed path (unlike the compile-failure
            # branch above) to tell anyone it was there (audit finding F10).
            try:
                self._run(tmp, instrumented_path, compiled)
            finally:
                if args.verbose and not args.keep_sandbox:
                    shutil.rmtree(tmp, ignore_errors=True)
        return None

    def _compile(self, tmp: Path, instrumented_path: Path) -> Any:
        """Write the fixtures and real programs into the sandbox, compile."""
        args, toolchain = self.args, self.toolchain
        if self.checked.real_file_selects:
            from lucille.mock.splicer.real_files import (
                EMPTY_FIXTURE,
                FILES_DIR,
                FIXTURES_DIR,
                OUT_DIR,
            )

            for folder in (FILES_DIR, FIXTURES_DIR, OUT_DIR):
                (tmp / folder).mkdir(exist_ok=True)
            layouts = self.checked.real_file_layouts
            for (_, file), (source, sandbox) in self.real_fixtures.items():
                _stage_fixture(source, tmp / sandbox, layouts.get(file))
            (tmp / EMPTY_FIXTURE).write_bytes(b"")
        extra_sources = []
        for name, real_lines in self._built().extra_sources:
            real_path = tmp / name
            real_path.write_text(
                "\n".join(real_lines) + "\n", encoding="utf-8", newline="\n"
            )
            extra_sources.append(real_path)

        # Only what the run asks for is passed, so a toolchain stand-in
        # that takes the earlier arguments still works.
        options: dict[str, Any] = {}
        if extra_sources:
            options["extra_sources"] = extra_sources
        if getattr(args, "signs", "native") == "mainframe":
            options["mainframe_signs"] = True
        dialect = _run_dialect(args)
        if dialect is not None and _takes(toolchain.compile_source, "dialect"):
            # [mock.dialect]: collating sequence, TRUNC, signs, ARITH
            options["dialect"] = dialect
        return toolchain.compile_source(
            instrumented_path,
            coverage=args.coverage,
            trace=self.trace_compile,
            **options,
        )

    def _compile_failed(
        self, tmp: Path, instrumented_path: Path, compiled: Any
    ) -> None:
        args = self.args
        print("lu mock run: compile failed:")
        print(compiled.stderr)
        diagnosis = _compile_failure_diagnosis(
            self.toolchain,
            tmp,
            self.normalized_lines,
            compiled.stderr,
            returncode=getattr(compiled, "returncode", None),
            real_programs=[
                (
                    f"real_{prepared.program_id.upper()}.cbl",
                    prepared.program_id,
                    list(prepared.lines),
                )
                for prepared in self.checked.real_programs
            ],
        )
        if diagnosis:
            print(f"lu mock run: {diagnosis}")
        if args.verbose or args.keep_sandbox:
            print(f"lu mock run: instrumented source at {instrumented_path}")
        _write_failure_reports(
            args,
            "run",
            self.suite.name,
            compiled.stderr,
            cut_suite=self.suite,
            cut_file=self.cut_path,
            program_file=self.source_path,
        )

    def _real_sql_broker(self) -> Any | None:
        """The handler answering the binary's `USE REAL SQL` requests: a
        database per test case, or None when no case uses one."""
        if not self.checked.uses_broker:
            return None
        from lucille.mock.engine.real_sql import RealSqlCaseRouter
        from lucille.mock.runtime.db2_sqlite import declared_cursors

        return RealSqlCaseRouter(
            self.suite,
            self.cut_path.resolve().parent,
            declared_cursors(self.checked.lines or []),
        )

    def _run(self, tmp: Path, instrumented_path: Path, compiled: Any) -> None:
        """Run the binary; read the trace, the output files and gcov while
        the sandbox still exists."""
        from lucille.mock.report.coverage import (
            parse_gcov,
        )
        from lucille.mock.report.trace import read_trace
        from lucille.mock.runtime.executor import TRACE_BYTE_CAP

        args, toolchain = self.args, self.toolchain
        assert compiled.binary_path is not None  # implied by compiled.success
        trace_path = (
            tmp / f"{instrumented_path.stem}.trace" if self.trace_compile else None
        )
        broker = self._real_sql_broker()
        try:
            self.executed = toolchain.run_binary(
                compiled.binary_path,
                timeout_seconds=args.timeout,
                trace_path=trace_path,
                # Passed only when a case needs it, so a toolchain stand-in
                # that knows nothing of brokers still serves every other run.
                **({"broker_handler": broker} if broker is not None else {}),
            )
        finally:
            if broker is not None:
                broker.close()

        # Must be read while the sandbox still exists -- the context
        # manager removes it on exit unless --keep-sandbox was given.
        if trace_path is not None and trace_path.exists():
            self.trace = read_trace(trace_path)
            if self.trace.cut:
                print(
                    f"lu mock run: the execution trace passed "
                    f"{TRACE_BYTE_CAP // (1024 * 1024)} MiB; only its start is "
                    f"read, so --trace / --branch-coverage stop where it was "
                    f"cut (a case that loops until the timeout writes that much)"
                )
        if self.checked.real_file_selects:
            from lucille.mock.splicer.real_files import OUT_DIR

            for snapshot in sorted((tmp / OUT_DIR).glob("*")):
                self.file_snapshots[f"{OUT_DIR}/{snapshot.name}"] = (
                    snapshot.read_bytes()
                )

        self.instrumented_name = instrumented_path.name
        if args.coverage:
            gcov_result = toolchain.run_gcov(instrumented_path)
            if gcov_result.success:
                # Only the raw gcov parse happens inside the sandbox
                # (the .gcov file dies with it); the console text is
                # formatted in `report`, once the original-.cbl remap the
                # headline number comes from has been computed.
                self.coverage_report = parse_gcov(gcov_result.gcov_text)
            else:
                self.coverage_text = (
                    f"lu mock run: coverage: {gcov_result.stderr.rstrip()}"
                )

    def suite_position(self, position: int | None) -> int | None:
        """A position in the selected cases as one in the whole suite."""
        case_positions = self.case_positions
        if position is None or not case_positions:
            return position
        chosen = sorted(set(case_positions))
        return chosen[position - 1] if 0 < position <= len(chosen) else None

    def report(self) -> int:
        """Report the run: console, recorded expectations, report files,
        coverage, trace, baseline; returns the exit code."""
        from lucille.mock._decimal import decimal_point_is_comma
        from lucille.mock.dsl.pictures import field_pictures
        from lucille.mock.report.formatters import (
            format_console,
            format_junit_xml,
        )
        from lucille.mock.report.json_report import (
            not_run_case_names,
            not_run_case_positions,
            readable_suite,
            risky_case_ids,
        )
        from lucille.mock.report.results import parse_stdout

        args, checked, suite, executed = (
            self.args,
            self.checked,
            self.suite,
            self.executed,
        )
        suite_result = parse_stdout(executed.stdout)
        if checked.real_file_selects:
            _apply_file_checks(
                suite,
                suite_result,
                self.file_snapshots,
                self.cut_path,
                checked.real_file_layouts,
                record=bool(args.record_expectations),
            )

        crash_detail = _crash_detail(executed, suite_result)
        not_run = not_run_case_names(suite_result, suite)

        if crash_detail is not None and not_run:
            # For `_cmd_run`: the cases this crash kept from running, by their
            # position in the whole suite.
            args.not_run_after_crash = [
                position
                for position in (
                    self.suite_position(p)
                    for p in not_run_case_positions(suite_result, suite)
                )
                if position is not None
            ]
        # Under --record-expectations the run exists to fill in the missing
        # assertions, so labelling its cases risky would only be noise.
        risky = (
            [] if self.stub_scan is not None else risky_case_ids(suite_result, suite)
        )
        # A numeric EXPECT's "got" is the field's raw DISPLAY image; the
        # console and the JSON report show the value it holds (issue #374).
        pictures = field_pictures(self.ast, checked.captures)
        decimal_comma = decimal_point_is_comma(self.ast)
        # The JUnit XML reads the same rendered reasons: a CI page showing
        # "expected 123.45, got -0012345" left the reader to place the implied
        # decimal point and sign themselves.
        readable = readable_suite(suite_result, suite, pictures, decimal_comma)
        print(
            format_console(
                readable,
                crash_detail=crash_detail,
                not_run=not_run,
                risky=risky,
            )
        )
        _print_assertion_quality(self.cut_text, suite)
        if risky and self.stub_scan is None:
            # A recording run fills the stubs itself: no hint to run it.
            _hint_pending_stubs(self.cut_text, suite, suite_result, risky)
        if executed.stderr:
            print("lu mock run: binary stderr:")
            print(executed.stderr.rstrip("\n"))

        if self.stub_scan is not None:
            self._record_expectations(suite_result, pictures, decimal_comma)

        if args.junit_xml:
            _write_report_file(
                "run",
                "--junit-xml",
                args.junit_xml,
                format_junit_xml(readable, crash_detail=crash_detail, not_run=not_run),
            )

        self._write_run_report(suite_result, crash_detail, pictures, decimal_comma)
        coverage_gate_failed = self._report_coverages(suite_result)

        if args.trace:
            _print_trace(
                args,
                self.trace,
                suite_result,
                suite,
                self.instrumented,
                self.normalized_lines,
                checked,
                self.source_path,
                self.cut_path,
                self._built().extra_sources,
            )
        return self._exit_code(suite_result, coverage_gate_failed)

    def _record_expectations(
        self, suite_result: TestSuiteResult, pictures: Any, decimal_comma: bool
    ) -> None:
        # Best-effort and cumulative, never gating the run's own exit code
        # (see the design doc's "Best-effort, cumulative reporting" and
        # "Never overwrite a hand-edited EXPECT" sections): every stub the
        # scanner found ends up in exactly one of recorded/skipped, and the
        # file is only ever touched when at least one stub was recorded.
        from lucille.mock.dsl.pictures import address_fields, clock_value_fields
        from lucille.mock.model import MockCategory
        from lucille.mock.report.record_rewrite import (
            build_recording_report,
            demote_reach_checks,
            recorded_counts,
            rewrite_cut_text,
        )
        from lucille.mock.splicer.reset import index_names

        ast, suite, cut_text, cut_path = (
            self.ast,
            self.suite,
            self.cut_text,
            self.cut_path,
        )
        stub_scan = self.stub_scan
        assert stub_scan is not None  # the caller checked
        recording = build_recording_report(
            stub_scan,
            suite_result,
            address_fields(ast),
            pictures,
            condition_names=self.record_conditions,
            index_names={name.upper() for name in index_names(ast)},
            clock_fields=clock_value_fields(ast),
            clock_pinned={
                (index, directive.key.upper())
                for index, case in enumerate(suite.test_cases, start=1)
                for directive in case.mocks
                if directive.category is MockCategory.ACCEPT
            },
        )
        recording.counts = recorded_counts(stub_scan, suite, suite_result)
        # A generated reach check the run failed: the case never reached its
        # arm. Recording makes the suite green, so it becomes a NOTE.
        demoted = demote_reach_checks(
            cut_text, _failed_verify_lines(suite_result, suite)
        )
        rewritten = rewrite_cut_text(
            demoted if demoted is not None else cut_text,
            recording,
            pictures,
            decimal_comma=decimal_comma,
        )
        if rewritten is None:
            rewritten = demoted
        if demoted is not None:
            print(
                "lu mock run: --record-expectations: demoted the generated "
                "reach check(s) of case(s) that never reached their arm to a NOTE"
            )
        if rewritten is not None:
            atomic_write.write_text(cut_path, rewritten, newline="")
        print(
            f"lu mock run: --record-expectations: recorded "
            f"{len(recording.recorded)}, skipped {len(recording.skipped)}"
        )
        for item in recording.recorded:
            print(
                f"  recorded {item.stub.data_name} (line {item.stub.line}) "
                f"= {item.value}"
            )
        for skip in recording.skipped:
            print(f"  skipped {skip.data_name} (line {skip.line}): {skip.reason}")
        if recording.counts:
            print(
                f"lu mock run: --record-expectations: recorded the call count "
                f"of {len(recording.counts)} mock(s) (VERIFY ... WAS CALLED n TIMES)"
            )
        if rewritten is not None:
            print(f"lu mock run: rewrote {cut_path}")

    def _write_run_report(
        self,
        suite_result: TestSuiteResult,
        crash_detail: str | None,
        pictures: Any,
        decimal_comma: bool,
    ) -> None:
        from lucille.mock.report.json_report import (
            build_json_report,
            format_json_report,
            report_case_positions,
        )

        args, suite, cut_path = self.args, self.suite, self.cut_path
        run_report = build_json_report(
            suite_result,
            cut_suite=suite,
            crash_detail=crash_detail,
            cut_file=str(cut_path),
            program_file=str(self.source_path),
            pictures=pictures,
            decimal_comma=decimal_comma,
            cut_text=self.cut_text,
        )
        # For `_cmd_run`, which merges the reruns of left-over cases into it.
        args.run_report = (
            run_report,
            [
                self.suite_position(p)
                for p in report_case_positions(suite_result, suite)
            ],
        )
        run_json_text = format_json_report(run_report)
        if args.json_report:
            _write_report_file("run", "--json-report", args.json_report, run_json_text)
        if self.saved_inputs is not None:
            from lucille.mock.report.artifacts import artifact_path

            _save_result(
                "run",
                cut_path,
                self.source_path,
                "run",
                run_json_text,
                args,
                self.saved_inputs,
            )
            args.saved_run_report = artifact_path(cut_path, "run")

    def _report_coverages(self, suite_result: TestSuiteResult) -> bool:
        """Line, branch and boundary coverage; True when a gate failed."""
        args, checked = self.args, self.checked
        coverage_gate_failed = _report_coverage(
            args,
            self.coverage_report,
            self.coverage_text,
            self.instrumented,
            self.instrumented_name,
            self.normalized_lines,
            self.source_path,
            self.cut_path,
            self.saved_inputs,
        )

        if getattr(args, "branch_coverage", None):
            _write_branch_coverage(
                args,
                self.trace,
                suite_result,
                self.cut_path,
                self.source_path,
                self.ast,
                self.normalized_lines,
                self.instrumented,
                checked.source_location_map,
                checked.real_programs,
                self._built().extra_sources,
                self.suite,
            )

        if _wants_boundary_coverage(args):
            surface = checked.surface
            assert surface is not None  # implied by checked.problems being empty
            coverage_gate_failed = (
                _report_boundary_coverage(
                    args,
                    surface,
                    self.suite,
                    suite_result,
                    self.cut_path,
                    self.source_path,
                    self.normalized_lines,
                    checked.source_location_map,
                )
                or coverage_gate_failed
            )
        return coverage_gate_failed

    def _exit_code(
        self, suite_result: TestSuiteResult, coverage_gate_failed: bool
    ) -> int:
        # A nonzero binary exit is a failed run even when every case that got
        # to print its markers passed (e.g. libcob aborted after the SUMMARY
        # line, or the timeout killed a straggler). A tripped
        # --coverage-fail-under gate fails the command the same way, so a green
        # suite under an unmet coverage floor still exits nonzero in CI.
        if (
            suite_result.results
            and suite_result.tests_run == 0
            and all(result.passed for result in suite_result.results)
        ):
            # Every case printed a clean END, yet the driver never reached its
            # SUMMARY line: something the program ran after the last case
            # ended the binary before AFTER-ALL. Exiting 1 under an all-PASS
            # report without saying why read as a lu mock bug (issue #264).
            print(
                "lu mock run: every case passed, but the test binary ended "
                "without printing its SUMMARY line -- program code that ran "
                "after the last case (a STOP RUN, GOBACK, or abend) stopped it "
                "before AFTER-ALL, so the run is not counted as passed"
            )
        baseline_differs = False
        if self.behaviour:
            baseline_differs = _finish_baseline(
                self.args,
                suite_result,
                self.cut_path,
                self.source_path,
                self.checked.real_programs,
                self.baseline_document,
            )
        if coverage_gate_failed or baseline_differs:
            return FINDINGS
        return (
            OK if suite_result.all_passed and self.executed.exit_code == 0 else FINDINGS
        )


def _cmd_run_suite(args: argparse.Namespace) -> int:
    from lucille.mock.engine.checks import (
        run_static_checks,
    )
    from lucille.mock.runtime.toolchain import active as active_toolchain

    toolchain = active_toolchain()

    # `lu mock run PROG.cut` is the natural mistake: the positional is the
    # COBOL source, so a .cut there is the suite. Take it as --cut and let the
    # program be inferred from it, rather than failing on a missing file.
    if args.program and args.program.lower().endswith(".cut") and args.cut is None:
        args.cut, args.program = args.program, None

    # Directory-wide mode: no program, no --cut -- discover every .cut
    # file under the test root and run each against its sibling program.
    # See design/mock/2026-09-15-cli-ergonomics-design.md.
    if args.program is None and args.cut is None:
        return _run_directory(args)
    if (several := _several_suites(args)) is not None:
        return _run_directory(args, several)

    # Input existence is the one check that runs even before anything else:
    # a typo'd path must fail in milliseconds with no traceback.
    pair = _resolve_program_and_cut("lu mock run", args)
    if pair is None:
        return FINDINGS
    source_path, cut_path = pair

    _apply_config_to_args(args, source_path)
    # Taken before anything runs: `--record-expectations` rewrites the .cut,
    # and the saved result belongs to the suite as it ran (issue #352).
    case_positions = getattr(args, "case_positions", None)
    saved_inputs = (
        fingerprint(source_path, cut_path, args.copybook_path)
        if not args.case and not args.tag and not case_positions
        else None
    )

    if not _imply_run_flags(args):
        return FINDINGS

    # Static checks run BEFORE the toolchain comes up (see the lint design
    # doc): a bad .cut/.cbl fails fast with the real problem regardless of
    # Docker state, instead of paying a multi-minute image build (or a
    # misleading "Docker not available" error) first.
    checked = run_static_checks(
        source_path,
        cut_path,
        args.copybook_path,
        case_names=args.case,
        tag_names=args.tag,
        case_positions=case_positions,
    )
    if not _report_checks(args, checked, source_path, cut_path):
        return FINDINGS

    try:
        toolchain.ensure_toolchain()
    except toolchain.ToolchainNotAvailableError as exc:
        print(f"lu mock run: {exc}")
        return FINDINGS

    run = _SuiteRun(
        args=args,
        toolchain=toolchain,
        checked=checked,
        source_path=source_path,
        cut_path=cut_path,
        case_positions=case_positions,
        saved_inputs=saved_inputs,
    )
    for step in (run.stage, run.build, run.execute):
        failed = step()
        if failed is not None:
            return failed
    return run.report()


def _report_coverage(
    args: argparse.Namespace,
    coverage_report: Any,
    coverage_text: str | None,
    instrumented: list[str],
    instrumented_name: str,
    normalized_lines: list[str],
    source_path: Path,
    cut_path: Path,
    saved_inputs: Any,
) -> bool:
    """`--coverage`: print and write the coverage report, mapped onto the
    original program, and judge `--coverage-fail-under`. True when the
    gate failed."""
    from lucille.mock.report.coverage import (
        format_coverage_console,
        format_coverage_json,
        map_coverage_to_original,
        summarize_original,
    )

    # The original-.cbl remap is what BOTH the console headline and the
    # --coverage-fail-under gate read, so it is computed once here for
    # every --coverage run -- not only when --coverage-json asked for it,
    # as it was when the instrumented number was the only one printed.
    original_coverage = None
    if coverage_report is not None:
        original_source_lines = split_source_lines(read_utf8_source(source_path))
        mapped = map_coverage_to_original(
            coverage_report,
            instrumented,
            normalized_lines,
            original_source_lines,
        )
        original_coverage = summarize_original(mapped, original_source_lines)
        coverage_text = format_coverage_console(
            coverage_report,
            instrumented_name,
            original=original_coverage,
            program_name=source_path.name,
        )
        coverage_json_text = format_coverage_json(
            coverage_report,
            mapped,
            program_file=str(source_path),
            instrumented_name=instrumented_name,
        )
        if args.coverage_json:
            _write_report_file(
                "run", "--coverage-json", args.coverage_json, coverage_json_text
            )
        if saved_inputs is not None:
            _save_result(
                "run",
                cut_path,
                source_path,
                "coverage",
                coverage_json_text,
                args,
                saved_inputs,
            )
    elif args.coverage_json:
        print(
            "lu mock run: coverage JSON not written -- the gcov pass "
            "failed (see the coverage error above)"
        )

    if coverage_text is not None:
        print(coverage_text)
        if args.coverage_out:
            _write_report_file(
                "run", "--coverage-out", args.coverage_out, coverage_text + "\n"
            )

    # The coverage gate is the `run` counterpart of `mutate --fail-under`,
    # and is judged against the ORIGINAL program's coverage -- gating on
    # the instrumented number would make the threshold move whenever
    # lucille mock's own injected line count changed, which says nothing about
    # the program under test. A failed gcov pass fails the gate rather than
    # passing it silently: "no number" must never read as "good enough".
    # Recorded, not returned on, so --trace still prints below: the gate is
    # folded into this command's single final exit-code decision instead.
    coverage_gate_failed = False
    if args.coverage_fail_under is not None:
        if original_coverage is None:
            print(
                f"lu mock run: coverage gate failed -- no coverage was "
                f"measured (the gcov pass failed; see above), so "
                f"--coverage-fail-under {args.coverage_fail_under} cannot "
                f"be satisfied"
            )
            coverage_gate_failed = True
        elif original_coverage.percentage < args.coverage_fail_under:
            print(
                f"lu mock run: coverage {original_coverage.percentage:.2f}% "
                f"is below --coverage-fail-under {args.coverage_fail_under}"
            )
            coverage_gate_failed = True
    return coverage_gate_failed


def _imply_run_flags(args: argparse.Namespace) -> bool:
    """Turn on what a more specific flag implies (`--coverage-json` means
    `--coverage`, `--trace-json` means `--trace`, ...); False, after saying
    why, when the flags cannot be honoured together."""
    # Asking for the coverage JSON, or a coverage report file, is asking
    # for coverage.
    if args.coverage_json:
        args.coverage = True
    if args.coverage_out:
        args.coverage = True
    # ... and so is asking for the coverage gate: --coverage-fail-under is
    # the `run` counterpart of `mutate --fail-under`, so it must be usable
    # on its own in a CI lane without also remembering --coverage.
    if args.coverage_fail_under is not None:
        args.coverage = True

    # Asking for the trace JSON is asking for the trace.
    if args.trace_json:
        args.trace = True
    if args.trace and (len(args.case or []) != 1 or args.tag):
        # The suite compiles and runs as ONE binary, and the trace file is a
        # separate stream from stdout with no shared timestamps -- so an
        # unscoped trace interleaves every case with nothing to segment it
        # by. Requiring a single case makes attribution true by
        # construction. See design/mock/2026-07-21-debug-trace-design.md.
        print(
            "lu mock run: --trace requires exactly one --case (and no "
            "--tag): the suite runs as a single binary, so an unscoped "
            "trace cannot be attributed to one case"
        )
        return False
    return True


def _report_checks(
    args: argparse.Namespace,
    checked: StaticCheckResult,
    source_path: Path,
    cut_path: Path,
) -> bool:
    """Print the static checks' notes and warnings; False, after printing
    the problems and writing the failure reports, when the run must stop."""
    for note in checked.notes:
        print(f"lu mock run: {note}")
    for warning in checked.warnings:
        print(f"lu mock run: {warning}")
    if checked.linkage is not None:
        _print_linkage_neutralization(
            "run",
            checked.linkage,
            applied=True,
            address_of=checked.linkage_address_of,
        )
    if checked.cics_eib is not None:
        _print_cics_eib_synthesis("run", checked.cics_eib, applied=True)
    if checked.problems:
        for problem in checked.problems:
            if problem.startswith("  "):
                print(problem)  # indented parse-error detail lines
            else:
                print(f"lu mock run: {problem}")
        _write_failure_reports(
            args,
            "run",
            checked.suite.name if checked.suite is not None else "",
            "\n".join(checked.problems),
            cut_suite=checked.suite,
            cut_file=cut_path,
            program_file=source_path,
        )
        return False
    return True


def _stage_fixture(source: Path, target: Path, layout: Any) -> None:
    """Copy a FROM file into the sandbox; a variable-length sequential
    file's records (RDW, lines or fixed) get GnuCOBOL's record headers."""
    if layout is not None and getattr(layout, "variable", False):
        from lucille.mock.splicer.real_files import to_gnucobol_variable

        target.write_bytes(
            to_gnucobol_variable(source.read_bytes(), layout.record_length)
        )
        return
    shutil.copyfile(source, target)


def _collect_real_file_fixtures(
    suite: MockTestSuite, cut_dir: Path
) -> tuple[dict[tuple[int, str], tuple[Path, str]], list[str]]:
    """Resolve and validate USE REAL FILE FROM and EXPECT/SAVE FILE paths
    against *cut_dir* so no .cut path can read or write outside it."""
    from lucille.core.paths import is_within_directory
    from lucille.mock.splicer.real_files import FIXTURES_DIR

    fixtures: dict[tuple[int, str], tuple[Path, str]] = {}
    problems: list[str] = []
    anchor = cut_dir.resolve()
    for index, case in enumerate(suite.test_cases, start=1):
        for real in case.real_files:
            if real.source is None:
                continue
            candidate = cut_dir / real.source
            # a profile's file stays inside the profile's own folder
            inside = Path(real.anchor).resolve() if real.anchor else anchor
            if not is_within_directory(candidate, inside):
                problems.append(
                    f"USE REAL FILE {real.file} FROM {real.source!r} "
                    f"(.cut line {real.line}): path escapes test directory {inside}"
                )
                continue
            fixture = candidate.resolve()
            if not fixture.is_file():
                problems.append(
                    f"USE REAL FILE {real.file} FROM {real.source!r} "
                    f"(.cut line {real.line}): no such file {fixture}"
                )
            fixtures[(index, real.file)] = (
                fixture,
                f"{FIXTURES_DIR}/{index:03d}-{real.file}",
            )
        for check in case.file_checks:
            if not is_within_directory(cut_dir / check.path, anchor):
                problems.append(
                    f"{check.kind} FILE {check.file} {check.path!r} "
                    f"(.cut line {check.line}): path escapes test directory {anchor}"
                )
    return fixtures, problems


def _stage_real_files(
    checked: StaticCheckResult, suite: MockTestSuite, lines: list[str], cut_path: Path
) -> tuple[list[str], dict[tuple[int, str], tuple[Path, str]]] | None:
    """USE REAL FILE: `lines` with each real file's ASSIGN pointed into the
    sandbox, and (case index, file) -> (fixture on disk, sandbox path) for
    every FROM source; None, after printing why, when a source is missing
    or any real-file path escapes the .cut directory."""
    from lucille.mock.splicer.real_files import rewrite_assigns

    owners = checked.real_file_owners
    lines, assign_problems = rewrite_assigns(
        lines,
        checked.real_file_selects,
        {file for file in checked.real_file_selects if file not in owners},
    )
    # A real file a USE REAL CALL program declares: its ASSIGN is pointed
    # into the same sandbox, in that program's own lines.
    for prepared in checked.real_programs:
        owned = {f for f, o in owners.items() if o == prepared.program_id}
        if owned:
            prepared.lines, problems = rewrite_assigns(
                prepared.lines, checked.real_file_selects, owned
            )
            assign_problems.extend(problems)
    real_fixtures, path_problems = _collect_real_file_fixtures(suite, cut_path.parent)
    assign_problems.extend(path_problems)
    if assign_problems:
        for problem in assign_problems:
            print(f"lu mock run: {problem}")
        return None
    return lines, real_fixtures


def _called_line_maps(
    real_programs: Any, real_sources: list[tuple[str, list[str]]]
) -> dict[str, tuple[str, dict[int, int]]]:
    """PROGRAM-ID -> (source file name, instrumented line -> source line)
    of each program the run calls for real (`format_trace_json`'s
    `called`). One whose source cannot be read is left out."""
    from lucille.mock.report.coverage import build_original_line_map

    instrumented = dict(real_sources)
    called: dict[str, tuple[str, dict[int, int]]] = {}
    for prepared in real_programs or ():
        program_id = prepared.program_id.upper()
        lines = instrumented.get(f"real_{program_id}.cbl")
        if lines is None:
            continue
        try:
            original = split_source_lines(read_utf8_source(prepared.spec.source))
        except OSError:
            continue
        called[program_id] = (
            Path(prepared.spec.source).name,
            build_original_line_map(lines, list(prepared.lines), original),
        )
    return called


def _print_trace(
    args: argparse.Namespace,
    trace: str | TraceFile | None,
    suite_result: TestSuiteResult,
    suite: MockTestSuite,
    instrumented: list[str],
    normalized_lines: list[str],
    checked: StaticCheckResult,
    source_path: Path,
    cut_path: Path,
    real_sources: list[tuple[str, list[str]]] | None = None,
) -> None:
    """`--trace`: print (and with `--trace-json`, write) the one selected
    case's execution trace, mapped back onto the original source.
    `real_sources`: the instrumented lines of the programs called for
    real, by file name, so their statements are placed in their own
    source."""
    import json

    from lucille.mock.report.coverage import (
        build_copybook_line_map,
        build_original_line_map,
    )
    from lucille.mock.report.trace import (
        format_trace_console,
        format_trace_json,
        iter_case_entries,
        iter_trace,
        trace_lines,
    )

    if not trace:
        print(
            "lu mock run: no execution trace produced -- the binary "
            "wrote no trace file (it may have died before executing a "
            "single statement)"
        )
    else:
        # Exactly one case is selected (enforced above), but the trace
        # also holds the BEFORE-ALL/AFTER-ALL steps run around it, so
        # it is cut to the case's own span (case_entries, #334).
        selected = args.case[0]
        case_result = next(
            (r for r in suite_result.results if r.case_name == selected), None
        )
        model_case = next((c for c in suite.test_cases if c.name == selected), None)
        trace_json = format_trace_json(
            iter_case_entries(
                iter_trace(trace_lines(trace)),
                instrumented,
                case_result.case_id if case_result is not None else None,
            ),
            build_original_line_map(
                instrumented,
                normalized_lines,
                split_source_lines(read_utf8_source(source_path)),
            ),
            case_result.mock_hits if case_result is not None else [],
            selected,
            model_case.line if model_case is not None else None,
            str(cut_path),
            str(source_path),
            build_copybook_line_map(
                instrumented, normalized_lines, checked.source_location_map
            ),
            original_lines=split_source_lines(read_utf8_source(source_path)),
            called=_called_line_maps(checked.real_programs, real_sources or []),
        )
        if args.trace_json:
            _write_report_file("run", "--trace-json", args.trace_json, trace_json)
        print(format_trace_console(json.loads(trace_json)))


def _baseline_inputs(
    cut_path: Path, source_path: Path, real_programs: Any
) -> dict[str, str]:
    """SHA-256 of every file a baseline depends on, by role."""
    from lucille.mock.report.baseline import sha256_file

    inputs = {"cut": sha256_file(cut_path), "program": sha256_file(source_path)}
    for prepared in real_programs or ():
        inputs[f"real:{prepared.program_id.upper()}"] = sha256_file(
            Path(prepared.spec.source)
        )
    return inputs


def _finish_baseline(
    args: argparse.Namespace,
    suite_result: Any,
    cut_path: Path,
    source_path: Path,
    real_programs: Any,
    baseline_document: Any,
) -> bool:
    """Write the --record-baseline file and/or compare with --baseline.
    True when the run's behaviour differs from the baseline."""
    from lucille.core.output import render
    from lucille.mock import __version__
    from lucille.mock.report.baseline import (
        build_baseline,
        compare,
        format_comparison,
        write_baseline,
    )

    inputs = _baseline_inputs(cut_path, source_path, real_programs)
    differs = False
    if baseline_document is not None:
        comparison = compare(baseline_document, suite_result, inputs)
        print(format_comparison(comparison))
        if args.baseline_json:
            _write_report_file(
                "run",
                "--baseline-json",
                args.baseline_json,
                render(comparison.to_dict()),
            )
        differs = not comparison.matches
    if args.record_baseline:
        document = build_baseline(suite_result, inputs, __version__)
        target = Path(args.record_baseline)
        try:
            write_baseline(target, document)
        except OSError as exc:
            print(f"lu mock run: --record-baseline: cannot write {target}: {exc}")
            return True
        print(
            f"lu mock run: recorded a baseline of {len(document['cases'])} "
            f"case(s) to {target}"
        )
    return differs


_EXEC_RE = re.compile(r"\bEXEC\s+(SQL|CICS|DLI|SQLIMS)\b", re.IGNORECASE)


_UNRECOGNIZED_OPTION_RE = re.compile(r"unrecognized option '(?P<option>--?[\w-]+)'")

#: What a compile killed for memory leaves behind: gcc's own report when
#: its cc1 is killed under cobc, or an allocator giving up.
_KILLED_COMPILE_RE = re.compile(
    r"Killed signal terminated program|terminated by signal 9|"
    r"virtual memory exhausted|out of memory|cannot allocate memory|"
    r"^\s*Killed\s*$",
    re.IGNORECASE | re.MULTILINE,
)

#: SIGKILL as an exit status (128 + 9), and as Python reports a child
#: killed by it.
_SIGKILL_STATUSES = frozenset({137, -9})


def _compile_was_killed(stderr: str, returncode: int | None) -> bool:
    """Whether the compiler was killed (in the memory-capped container,
    by the kernel's out-of-memory killer) rather than rejecting the
    source."""
    return returncode in _SIGKILL_STATUSES or bool(_KILLED_COMPILE_RE.search(stderr))


def _killed_compile_diagnosis(
    returncode: int | None, toolchain: ModuleType | None = None
) -> str:
    sign = (
        f"exit {returncode}"
        if returncode in _SIGKILL_STATUSES
        else "the compiler reported it was killed"
    )
    if str(getattr(toolchain, "__name__", "")).endswith("native_toolchain"):
        # A local cobc has no container or memory cap of lucille mock's.
        return (
            f"the compiler was killed before it finished ({sign}), most likely "
            f"out of memory: a large program's generated C can need more than "
            f"this machine had free. This says nothing about the program or "
            f"lucille mock's changes -- run it again with fewer compiles at once "
            f"or with more memory free"
        )
    container = getattr(toolchain, "CONTAINER", None) or "lucille-cobc-<tag>"
    return (
        f"the compiler was killed before it finished ({sign}), most likely "
        f"out of memory: the {container} container is capped at "
        f"{_container_memory_limit()} and a large program's generated C can "
        f"need more. This says nothing about the program or lucille mock's "
        f"changes -- run it again with fewer compiles at once, and check "
        f"`docker inspect {container}` / the container's oom_kill count"
    )


def _container_memory_limit() -> str:
    try:
        from lucille.mock.runtime.docker_toolchain import MEMORY_LIMIT
    except Exception:  # noqa: BLE001 -- only wording
        logger.debug("cannot read the container memory limit", exc_info=True)
        return "a fixed memory limit"
    units = {"g": "GiB", "m": "MiB"}
    unit = units.get(MEMORY_LIMIT[-1:].lower())
    return f"{MEMORY_LIMIT[:-1]} {unit}" if unit else MEMORY_LIMIT


def _compile_failure_diagnosis(
    toolchain: ModuleType,
    tmp: Path,
    normalized_lines: list[str],
    stderr: str = "",
    real_programs: Sequence[tuple[str, str, list[str]]] = (),
    returncode: int | None = None,
) -> str | None:
    """Whose compile failure this is, when that can be told: the program
    as lu mock read it (copybooks expanded, nothing spliced) is compiled
    on its own. It failing too means the program itself does not compile
    under GnuCOBOL; it compiling means lucille mock's changes broke it. None
    when the program holds EXEC blocks (cobc cannot compile those without
    lucille mock's rewrite, so the check would prove nothing) or when the
    check cannot run.

    A cobc that rejects one of the flags the run itself asked for
    (`--coverage` on GnuCOBOL older than 3.2) is told apart first: the
    probe compiles without that flag, so it succeeded and the failure
    used to be reported as a lu mock bug.

    `real_programs` are the USE REAL CALL programs linked into the run, as
    (file name in the sandbox, PROGRAM-ID, lines as lu mock read them):
    they are compiled with the probe, unchanged. A real program that does
    not compile was reported as "the program compiles on its own, so ... a
    lu mock bug" (2026-11-05): only the program under test was probed."""
    if _compile_was_killed(stderr, returncode):
        return _killed_compile_diagnosis(returncode, toolchain)
    option = _UNRECOGNIZED_OPTION_RE.search(stderr)
    if option is not None:
        return (
            f"this GnuCOBOL does not support {option.group('option')}, which "
            f"the requested run needs (--coverage needs GnuCOBOL 3.2 or "
            f"later) -- drop the option, or run with the lucille-cobc "
            f"Docker image"
        )
    if _holds_exec(normalized_lines):
        return None
    # A real program with EXEC blocks cannot be probed either; an error in
    # one leaves the verdict open.
    reals = [real for real in real_programs if not _holds_exec(real[2])]
    unprobed = {name for name, _, _ in real_programs} - {name for name, _, _ in reals}
    if any(f"{name}:" in stderr for name in unprobed):
        return None
    probe = tmp / "UTPROBE" / "PROBE.cbl"
    try:
        probe.parent.mkdir(exist_ok=True)
        probe.write_text("\n".join(normalized_lines) + "\n", encoding="utf-8")
        extra: list[Path] = []
        for name, _, lines in reals:
            extra.append(probe.parent / name)
            extra[-1].write_text("\n".join(lines) + "\n", encoding="utf-8")
        result = (
            toolchain.compile_source(probe, extra_sources=extra)
            if extra
            else toolchain.compile_source(probe)
        )
    except Exception:  # noqa: BLE001 -- a diagnosis must never hide the failure
        logger.debug("compile-failure diagnosis failed", exc_info=True)
        return None
    probe_status = getattr(result, "returncode", None)
    if not result.success and _compile_was_killed(result.stderr, probe_status):
        return _killed_compile_diagnosis(probe_status, toolchain)
    if not result.success:
        for name, program_id, _ in reals:
            first = next(
                (
                    line.strip()
                    for line in result.stderr.splitlines()
                    if f"{name}:" in line and "error:" in line
                ),
                "",
            )
            if first:
                first = re.sub(rf"^.*?{re.escape(name)}:(\d+):", r"line \1:", first)
                return (
                    f"the real program {program_id} (USE REAL CALL) does not "
                    f"compile under GnuCOBOL even without lucille mock's changes "
                    f"({first}) -- fix it, or mock its CALL instead"
                )
    if result.success:
        return (
            "the program compiles on its own, so the code lu mock added "
            "broke the compile -- a lu mock bug; please report it with "
            "this program"
        )
    first = next(
        (line.strip() for line in result.stderr.splitlines() if "error:" in line),
        "",
    )
    # `PROBE.cbl:58: error: ...` -> `line 58: error: ...` (the normalized
    # lines keep the program's own line numbers).
    first = re.sub(r"^.*?PROBE\.cbl:(\d+):", r"line \1:", first)
    return (
        "the program does not compile under GnuCOBOL even without "
        "lucille mock's changes"
        + (f" ({first})" if first else "")
        + " -- fix that first; generated tests cannot run before it compiles"
    )


def _holds_exec(lines: list[str]) -> bool:
    """Whether `lines` hold an EXEC block, which plain cobc cannot compile."""
    return any(_EXEC_RE.search(line.split("*>", 1)[0]) for line in lines)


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
            "copy's higher number is reported below it for reference"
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


def _run_dialect(args: argparse.Namespace) -> Any | None:
    """The ``[mock.dialect]`` of the run's lucille.toml (the one
    ``lu mock`` read, else the one above the ``.cut``), or ``None``."""
    config = getattr(args, "_config", None)
    if config is not None and config.dialect is not None:
        return config.dialect
    cut = getattr(args, "cut", None)
    if not cut or config is not None:
        return None
    from lucille.mock.project.config import ConfigError, load_config

    try:
        return load_config(Path(cut).resolve().parent).dialect
    except ConfigError:
        logger.debug("no [mock.dialect] read for %s", cut, exc_info=True)
        return None


def _takes(function: Any, name: str) -> bool:
    """True when *function* has a parameter *name* (a stand-in toolchain
    may take no dialect; both real ones do)."""
    import inspect

    try:
        return name in inspect.signature(function).parameters
    except (TypeError, ValueError):
        return False


def _not_optional(
    lines: Sequence[str],
    selects: Mapping[str, int],
    owner_lines: Mapping[str, Sequence[str]] | None = None,
) -> frozenset[str]:
    """The real files whose SELECT is not ``SELECT OPTIONAL``: with no FROM
    they start as an empty file (an OPTIONAL one starts absent, status 05).
    A file a USE REAL CALL program declares is looked for in that
    program's lines (*owner_lines*: file -> them), and the name must end
    where a COBOL word ends (``SELECT OPTIONAL IN-FILE-2`` is not
    ``IN-FILE``)."""
    owned = owner_lines or {}
    text = "\n".join(lines)
    texts = {file: "\n".join(own) for file, own in owned.items()}
    return frozenset(
        name.upper()
        for name in selects
        if not re.search(
            rf"\bSELECT\s+OPTIONAL\s+{re.escape(name)}(?![A-Za-z0-9_-])",
            texts.get(name, text),
            re.IGNORECASE,
        )
    )


def _owner_lines(checked: Any) -> dict[str, Sequence[str]]:
    """file -> the lines of the USE REAL CALL program declaring it."""
    by_program = {p.program_id: p.lines for p in checked.real_programs}
    return {
        file: by_program[owner]
        for file, owner in checked.real_file_owners.items()
        if owner in by_program
    }


def indexed_fixture_notes(
    fixtures: Mapping[tuple[int, str], tuple[Path, str]],
    indexed: Mapping[str, Any],
) -> list[str]:
    """A note for each INDEXED real file's FROM data that the load changes:
    a record whose primary key an earlier record has (the second WRITE is
    INVALID KEY, so it is not loaded), and a last record shorter than the
    record length (padded with spaces)."""
    notes: list[str] = []
    seen: set[tuple[Path, str]] = set()
    for (_case, file), (source, _sandbox) in sorted(fixtures.items()):
        layout = indexed.get(file)
        if layout is None or not layout.keys or (source, file) in seen:
            continue
        seen.add((source, file))
        try:
            data = source.read_bytes()
        except OSError:
            continue
        size = layout.record_length
        key = layout.keys[0]
        keys: dict[bytes, int] = {}
        for number, start in enumerate(range(0, len(data), size), start=1):
            record = data[start : start + size]
            if len(record) < size:
                notes.append(
                    f"USE REAL FILE {file} FROM {source.name}: record {number} has "
                    f"{len(record)} of {size} bytes; it is loaded padded with spaces"
                )
            value = record[key.offset : key.offset + key.length]
            if value in keys:
                notes.append(
                    f"USE REAL FILE {file} FROM {source.name}: record {number} "
                    f"repeats the primary key of record {keys[value]} "
                    f"({value.decode('latin-1')!r}); it is not loaded "
                    "(a duplicate key is INVALID KEY)"
                )
            keys.setdefault(value, number)
        notes.extend(_key_order_note(file, source.name, list(keys)))
    return notes


def _key_order_note(file: str, source: str, keys: list[bytes]) -> list[str]:
    """A note when GnuCOBOL's indexed file (ASCII key order) reads *keys* in
    another order than a KSDS on z/OS (EBCDIC: letters before digits);
    GnuCOBOL keeps no collating sequence for an indexed file's keys."""
    from lucille.mock.runtime.vsam_store import ebcdic_order

    native, mainframe = sorted(keys), sorted(keys, key=ebcdic_order)
    if native == mainframe:
        return []
    at = next(
        i for i, (a, b) in enumerate(zip(native, mainframe, strict=True)) if a != b
    )
    return [
        f"USE REAL FILE {file} FROM {source}: GnuCOBOL reads an indexed file "
        f"in ASCII key order, so {native[at].decode('latin-1')!r} comes before "
        f"{mainframe[at].decode('latin-1')!r}; a KSDS on z/OS reads them the "
        "other way (EBCDIC order), and [mock.dialect] collating does not "
        "change an indexed file's order"
    ]
