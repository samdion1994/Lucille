"""`lu mock affected`: run the suites an edit can break.

Finds every suite whose files (the `.cut`, its program, the copybooks
the program COPYs, `USE REAL CALL` programs) include a changed file,
runs each one, and reports the test cases that fail. Inside git, a
failing suite is run again against its files as the `--since` revision
(default HEAD) has them, so only failures the edit introduced are reported; one that was already failing
is counted but not blamed on the edit.

`--hook` reads a Claude Code PostToolUse event on stdin: an edit that
breaks a case exits 2 with the failures on stderr (Claude reads them and
fixes the edit), and a clean run hands Claude a one-line summary. See
project/affected.py and .okf/cli.md ("lu mock affected").
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lucille.core.cli_flags import git_revision
from lucille.core.exit_codes import FINDINGS, OK
from lucille.core.output import emit
from lucille.core.selfexec import module_command
from lucille.mock.cli._args import add_copybook_path, add_format
from lucille.mock.cli._common import HOOK_FEEDBACK, _layout

if TYPE_CHECKING:
    from lucille.mock.project.affected import SuiteDeps
    from lucille.mock.project.discovery import ProjectLayout

#: Most suites one invocation runs; the rest are listed as not run.
DEFAULT_MAX_SUITES = 8


@dataclass
class SuiteRun:
    """One suite's run, reduced to what `affected` reports."""

    cut: Path
    program: Path
    ran: bool = False  # at least one case executed
    cases: int = 0
    #: case name -> sorted failure messages, for failed/crashed cases
    failures: dict[str, list[str]] = field(default_factory=dict)
    #: refusals / compile errors that stopped the suite before any case
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failures and not self.problems


def _run_suite(
    cut: Path,
    program: Path,
    cwd: Path,
    timeout: int,
    copybook_paths: list[str],
    config: list[str] | None = None,
) -> SuiteRun:
    """`lu mock run PROGRAM --cut CUT --json` in a child process, with
    *config* as its `--config` words (default: this process's choice)."""
    from lucille.mock.project.config import config_argv
    from lucille.mock.runtime._proc import run_child

    argv = [
        # -P in it: the cwd is the user's tree, never import Python from it (#150)
        *module_command("lucille.mock"),
        "run",
        str(program),
        "--cut",
        str(cut),
        "--json",
        "--timeout",
        str(timeout),
    ]
    for path in copybook_paths:
        argv += ["--copybook-path", path]
    argv += config_argv() if config is None else config
    result = SuiteRun(cut=cut, program=program)
    try:
        # not subprocess.run: on a stop or a timeout it SIGKILLs the child,
        # which then leaves its test binary running and its sandbox behind
        proc = run_child(argv, cwd=cwd, timeout=max(120, timeout * 20))
    except subprocess.TimeoutExpired:
        result.problems.append("the suite did not finish in time")
        return result
    try:
        doc = json.loads(proc.stdout)
    except json.JSONDecodeError:
        tail = (proc.stdout + proc.stderr).strip().splitlines()[-3:]
        result.problems.append("lu mock run failed: " + " | ".join(tail))
        return result
    for report in doc.get("reports") or []:
        for case in report.get("cases") or []:
            name = str(case.get("name"))
            if name == "lu mock run" and case.get("line") is None:
                continue  # the synthetic case for a suite that never ran
            result.cases += 1
            result.ran = True
            if case.get("status") in ("failed", "crashed", "notRun", "not_run"):
                messages = sorted(
                    str(f.get("message", "")) for f in case.get("failures") or []
                ) or [str(case.get("status"))]
                result.failures[name] = messages
    if not result.ran:
        result.problems.extend(
            str(p.get("message")) for p in doc.get("problems") or [] if p.get("message")
        )
        if not result.problems and not doc.get("ok"):
            result.problems.extend(str(m) for m in (doc.get("messages") or [])[-3:])
    return result


def _new_failures(now: SuiteRun, before: SuiteRun | None) -> SuiteRun:
    """The part of `now` that `before` (the baseline run) did not already have."""
    if before is None:
        return now
    diff = SuiteRun(cut=now.cut, program=now.program, ran=now.ran, cases=now.cases)
    for name, messages in now.failures.items():
        if before.failures.get(name) != messages:
            diff.failures[name] = messages
    if now.problems and sorted(now.problems) != sorted(before.problems):
        diff.problems = list(now.problems)
    return diff


def _rel(path: Path, root: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return str(path)


def _changed_files(args: argparse.Namespace, root: Path) -> list[Path] | None:
    from lucille.mock.project.affected import git_changed_files, is_watched

    if args.hook:
        return _hook_changed_files(root)
    if args.files:
        files = [Path(f) for f in args.files]
    else:
        found = git_changed_files(root, args.since)
        if found is None:
            return None
        files = found
    return [f for f in files if is_watched(f)]


def _hook_changed_files(root: Path) -> list[Path]:
    """The files a PostToolUse event changed. An Edit/Write names its file;
    a Bash command can change any file, so for one the changes are what git
    reports since HEAD. Either way, when the work tree's watched changes are
    exactly what the previous hook run saw, nothing is run again (a shell
    command that only read files costs one git call)."""
    from lucille.mock.project.affected import (
        changes_already_checked,
        changes_fingerprint,
        git_changed_files,
        hook_event_files,
        hook_event_is_shell,
        is_watched,
    )

    event = sys.stdin.read()
    files = [f for f in hook_event_files(event) if is_watched(f)]
    shell = not files and hook_event_is_shell(event)
    if not files and not shell:
        return []
    changed = git_changed_files(root)
    if changed is None:  # outside git: an edit still runs, a shell command cannot tell
        return files
    if changes_already_checked(root, changes_fingerprint([*changed, *files])):
        return []
    return files or changed


def _toolchain_problem() -> str | None:
    from lucille.mock.runtime.toolchain import ToolchainNotAvailableError, active

    try:
        active().ensure_toolchain()
    except ToolchainNotAvailableError as exc:
        return str(exc)
    return None


def _snapshot_watched(root: Path) -> dict[Path, float]:
    """Map every watched COBOL/copybook/.cut file under *root* to its mtime."""
    import os

    from lucille.mock.project.affected import is_watched

    snap: dict[Path, float] = {}
    skip = {".git", ".lucille", ".venv", "__pycache__", "node_modules"}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if d not in skip and not d.startswith(".")
        )
        for name in filenames:
            path = Path(dirpath) / name
            if not is_watched(path):
                continue
            try:
                snap[path] = path.stat().st_mtime
            except OSError:
                continue
    return snap


def watch_affected(
    args: argparse.Namespace,
    *,
    interval: float = 0.5,
    max_cycles: int | None = None,
) -> int:
    """Poll watched files under the project root and re-run affected suites
    whenever any COBOL, copybook, or `.cut` file changes."""
    import time

    layout = _layout(args)
    root = layout.root
    last = _snapshot_watched(root)
    code = _affected(args)
    cycles = 0
    try:
        while max_cycles is None or cycles < max_cycles:
            time.sleep(max(0.05, interval))
            cycles += 1
            current = _snapshot_watched(root)
            # New and modified files, and deleted ones: a copybook that
            # went still changes the suites that COPY it.
            changed = sorted(
                {p for p, mtime in current.items() if last.get(p) != mtime}
                | (last.keys() - current.keys())
            )
            last = current
            if not changed:
                continue
            run_args = argparse.Namespace(**vars(args))
            run_args.files = [str(p) for p in changed]
            code = _affected(run_args)
    except KeyboardInterrupt:
        return OK
    return code


def _cmd_affected(args: argparse.Namespace) -> int:
    """`lu mock affected [FILE ...] [--since REF] [--hook] [--list] [--run] [--watch]`.
    As a hook, its own crash must never block the agent: exit 1 shows the
    error to the user only."""
    if getattr(args, "run", False):
        args.list = False
    if getattr(args, "watch", False) and not args.hook:
        return watch_affected(args, interval=float(getattr(args, "interval", 0.5)))
    if not args.hook:
        return _affected(args)
    try:
        return _affected(args)
    except Exception as exc:  # noqa: BLE001 -- a hook never blocks on its own bug
        print(
            f"lu mock affected --hook: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return FINDINGS


def _affected(args: argparse.Namespace) -> int:
    from lucille.mock.project.affected import (
        affected_suites,
        resolved_copybook_paths,
    )

    layout = _layout(args)
    root = layout.root
    changed = _changed_files(args, root)
    if changed is None:
        print(
            "lu mock affected: not a git work tree; name the changed files",
            file=sys.stderr,
        )
        return FINDINGS
    if not changed:
        if args.json:
            emit({"version": 1, "changed": [], "suites": []}, indent=0)
        elif not args.hook:
            print("lu mock affected: no changed programs, copybooks or suites")
        return OK

    copybook_paths = resolved_copybook_paths(
        args.copybook_path, getattr(args, "_config", None)
    )
    found = affected_suites(changed, layout, copybook_paths)
    suites = found.suites
    skipped = suites[args.max_suites :]
    suites = suites[: args.max_suites]

    if args.list:
        return _print_list(args, root, found, suites, skipped)
    if not suites:
        return _report(args, root, found, [], [], skipped, pre_existing=0)

    problem = _toolchain_problem()
    if problem is not None:
        message = f"lu mock affected: suites not run, no GnuCOBOL toolchain: {problem}"
        if args.json:
            emit({"version": 1, "error": message}, indent=0)
        else:
            print(message, file=sys.stderr)
        return FINDINGS

    runs, new, pre_existing, stuck = _execute_affected_suites(
        suites, layout, args, copybook_paths
    )
    return _report(args, root, found, runs, new, skipped, pre_existing, stuck)


def _execute_affected_suites(
    suites: list[SuiteDeps],
    layout: ProjectLayout,
    args: argparse.Namespace,
    copybook_paths: list[str],
) -> tuple[list[SuiteRun], list[SuiteRun], int, list[SuiteRun]]:
    """Run each affected suite and compare failing ones against their baseline."""
    root = layout.root
    explicit_paths = list(args.copybook_path or [])
    runs: list[SuiteRun] = []
    new: list[SuiteRun] = []
    pre_existing = 0
    stuck: list[SuiteRun] = []  # could not run, on the baseline's files either
    for deps in suites:
        now = _run_suite(deps.cut, deps.program, root, args.timeout, explicit_paths)
        runs.append(now)
        before = None
        if not now.ok and not args.no_baseline:
            with tempfile.TemporaryDirectory(prefix="lucille-mock-affected-") as tmp:
                before = _baseline_run(deps, layout, Path(tmp), args, copybook_paths)
        diff = _new_failures(now, before)
        pre_existing += len(now.failures) - len(diff.failures)
        if not diff.ok:
            new.append(diff)
        elif now.problems:
            stuck.append(now)
    return runs, new, pre_existing, stuck


def _baseline_run(
    deps: SuiteDeps,
    layout: ProjectLayout,
    dest: Path,
    args: argparse.Namespace,
    copybook_paths: list[str],
) -> SuiteRun | None:
    """The suite run on its files as the `--since` revision (default HEAD)
    has them, copied under *dest*; None when no faithful baseline can be
    built, so every failure counts as new. With `--since main` on a branch
    whose change is committed, HEAD already holds the change (#148).

    The copybook folders the current run searches (the `--copybook-path`
    values, else the config's `copybook_path`, absolute ones included) are
    passed moved into that copy, ahead of anything the child finds itself,
    and so is a `--config` file (#82): otherwise a path into the work tree
    makes the baseline compile the edited copybook."""
    from lucille.mock.project.affected import baseline_tree, rebase_paths

    tree = baseline_tree(deps, layout, dest, ref=_baseline_ref(args))
    if tree is None:
        return None
    paths = rebase_paths(copybook_paths, layout.root, dest)
    config = _baseline_config(layout.root, dest)
    return _run_suite(tree[0], tree[1], dest, args.timeout, paths, config)


def _baseline_ref(args: Any) -> str:
    """The revision the baseline is built from: `--since`, else HEAD."""
    return getattr(args, "since", None) or "HEAD"


def _baseline_config(root: Path, dest: Path) -> list[str]:
    """The `--config` words for a baseline child: a chosen config file
    inside *root* is copied to (and named at) its place under *dest*, so
    its relative `copybook_path` entries resolve in the copy."""
    from lucille.mock.project.affected import rebase_paths
    from lucille.mock.project.config import config_argv

    words = config_argv()
    if words[:1] != ["--config"]:
        return words
    source = Path(words[1])
    target = Path(rebase_paths([words[1]], root, dest)[0])
    if target == source:
        return words
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    return ["--config", str(target)]


def _print_list(args: Any, root: Any, found: Any, suites: Any, skipped: Any) -> int:
    if args.json:
        emit(
            {
                "version": 1,
                "changed": [_rel(p, root) for p in found.changed],
                "suites": [
                    {"cut": _rel(d.cut, root), "program": _rel(d.program, root)}
                    for d in suites
                ],
                "notRun": [_rel(d.cut, root) for d in skipped],
                "uncoveredPrograms": [_rel(p, root) for p in found.uncovered_programs],
            }
        )
        return OK
    for deps in suites + skipped:
        print(f"{_rel(deps.cut, root)} -> {_rel(deps.program, root)}")
    for program in found.uncovered_programs:
        print(f"lu mock affected: no suite covers {_rel(program, root)}")
    if not suites and not found.uncovered_programs:
        print("lu mock affected: no suite depends on the changed files")
    return OK


def _case_lines(run: SuiteRun, root: Path) -> list[str]:
    lines = []
    for problem in run.problems:
        lines.append(f"  {_rel(run.cut, root)}: suite did not run: {problem}")
    for name, messages in run.failures.items():
        lines.append(f"  {_rel(run.cut, root)} [FAIL] {name}: {'; '.join(messages)}")
    return lines


def _report(
    args: Any,
    root: Any,
    found: Any,
    runs: Any,
    new: Any,
    skipped: Any,
    pre_existing: Any,
    stuck: Any = (),
) -> int:
    edited = ", ".join(_rel(p, root) for p in found.changed)
    if args.json:
        emit(
            {
                "version": 1,
                "changed": [_rel(p, root) for p in found.changed],
                "suites": [
                    {
                        "cut": _rel(r.cut, root),
                        "program": _rel(r.program, root),
                        "cases": r.cases,
                        "failures": r.failures,
                        "problems": r.problems,
                    }
                    for r in runs
                ],
                "newFailures": [
                    {
                        "cut": _rel(r.cut, root),
                        "failures": r.failures,
                        "problems": r.problems,
                    }
                    for r in new
                ],
                "preExistingFailures": pre_existing,
                "notRunBeforeEither": [
                    {"cut": _rel(r.cut, root), "problems": r.problems} for r in stuck
                ],
                "notRun": [_rel(d.cut, root) for d in skipped],
                "uncoveredPrograms": [_rel(p, root) for p in found.uncovered_programs],
                "ok": not new,
            }
        )
        return HOOK_FEEDBACK if new and args.hook else (FINDINGS if new else OK)

    notes: list[str] = []
    if pre_existing:
        notes.append(
            f"{pre_existing} case(s) were already failing before this change "
            "and are not listed"
        )
    for run in stuck:
        notes.append(
            f"{_rel(run.cut, root)} could not run, "
            f"on {_baseline_ref(args)}'s files either: " + run.problems[0]
        )
    if skipped:
        notes.append(
            f"{len(skipped)} more affected suite(s) not run (--max-suites): "
            + ", ".join(_rel(d.cut, root) for d in skipped)
        )
    uncovered = ""
    if found.uncovered_programs:
        names = ", ".join(_rel(p, root) for p in found.uncovered_programs)
        uncovered = (
            f"no lu mock suite covers {names}, so its behaviour is unchecked; "
            "`lu mock init PROGRAM.cbl` writes one with recorded expectations"
        )

    if new:
        lines = [
            f"lu mock affected: after the change to {edited}, "
            f"{sum(len(r.failures) or 1 for r in new)} test case(s) that passed "
            "before now fail:",
        ]
        for run in new:
            lines.extend(_case_lines(run, root))
        lines.append(
            "If the requirement asked for this new behaviour, update those EXPECT "
            "lines in the .cut file to the new values; otherwise the change broke "
            "behaviour it should have kept, so fix it."
        )
        lines.extend(notes)
        print("\n".join(lines), file=sys.stderr if args.hook else sys.stdout)
        return HOOK_FEEDBACK if args.hook else FINDINGS

    passed = [r for r in runs if r not in stuck]
    if passed:
        verdict = "no new failures" if pre_existing else "all pass"
        summary = (
            f"lu mock affected: ran {len(passed)} suite(s) covering {edited} "
            f"({sum(r.cases for r in passed)} case(s)): {verdict}"
        )
    elif runs:
        summary = f"lu mock affected: no suite covering {edited} could run"
    else:
        summary = f"lu mock affected: no suite depends on {edited}"
    parts = [summary, *notes] + ([uncovered] if uncovered else [])
    text = "; ".join(parts)
    if args.hook:
        if runs or uncovered:
            emit(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PostToolUse",
                        "additionalContext": text,
                    }
                },
                indent=0,
            )
        return OK
    print(text)
    return OK


def register_affected(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lu mock affected` to the top-level parser."""
    parser = subparsers.add_parser(
        "affected",
        help="Run the suites a change to programs or copybooks can break",
        description=(
            "Find every .cut suite whose program, copybooks, USE REAL CALL "
            "programs or .cut file a change touched, run them, and list the "
            "test cases that now fail. Inside git, a failing suite is run "
            "again on the --since revision's files (default HEAD) so only "
            "failures the change introduced are listed. With no FILE, the changed files are what git "
            "reports since --since (default HEAD), untracked files included."
        ),
        epilog=(
            "examples:\n"
            "  lu mock affected                    # working-tree changes vs HEAD\n"
            "  lu mock affected copy/CUSTREC.cpy   # one changed copybook\n"
            "  lu mock affected --list             # which suites, without running\n"
            "  lu mock affected --hook             # Claude Code PostToolUse hook\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("files", nargs="*", metavar="FILE")
    parser.add_argument(
        "--since",
        default="HEAD",
        metavar="REF",
        type=git_revision,
        help=(
            "With no FILE: the files changed since REF; failing suites are "
            "re-run on REF's files (default HEAD)"
        ),
    )
    parser.add_argument(
        "--hook",
        action="store_true",
        help=(
            "Read a Claude Code PostToolUse event on stdin; exit 2 with the "
            "new failures on stderr when the edit broke a case"
        ),
    )
    parser.add_argument(
        "--list", action="store_true", help="List the affected suites, run nothing"
    )
    parser.add_argument(
        "--run",
        action="store_true",
        help="Run the affected suites (default; overrides --list)",
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="Watch COBOL, copybook, and .cut files and re-run affected suites on edit",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=0.5,
        metavar="SEC",
        help="Poll interval in seconds for --watch (default 0.5)",
    )
    parser.add_argument(
        "--no-baseline",
        action="store_true",
        help=(
            "Report every failure, without re-running failing suites on the "
            "--since revision"
        ),
    )
    parser.add_argument(
        "--max-suites",
        type=int,
        default=DEFAULT_MAX_SUITES,
        help=f"Run at most this many suites (default {DEFAULT_MAX_SUITES})",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=30,
        help="Per-case timeout passed to each run (default 30)",
    )
    add_copybook_path(
        parser, "copybook directory (repeatable; default: from lucille.toml)"
    )
    add_format(parser, "Machine-readable output")
    parser.set_defaults(func=_cmd_affected)
