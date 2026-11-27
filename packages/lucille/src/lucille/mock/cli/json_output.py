"""`--json` for `lint`, `generate` and `run`: one JSON document on stdout.

Every command that takes `--json` as a flag prints exactly one document of
this shape, on success and on failure alike:

    {
      "version": 1,
      "command": "lint" | "generate" | "run",
      "ok": true,                 # exitCode == 0
      "exitCode": 0,
      "problems": [ <problem>, ... ],
      "messages": [ "...", ... ], # every line the command would have printed
      ...                         # the command's own fields (see below)
    }

    <problem> = {
      "code": "UNMOCKED_CALL" | null,  # the refusal code, null for other errors
      "message": "...",
      "detail": [ "...", ... ],         # indented lines under it (parse errors)
      "fix": {"target": "this TESTCASE", "text": "MOCK CALL ...\\nEND-MOCK"} | null,
      "cutFile": "..."                  # lint only: which suite it belongs to
    }

Command fields: `lint` adds `suites` (one entry per checked suite, with its
own `problems`, `warnings` and `notes`); `generate` adds `cutFile` and
`testCases` (and `dataFiles` with `--real-files`, `filledCases` /
`addedBlocks` with `--fill`); `run` adds `reports`, the `--json-report`
document of each suite run (see report/json_report.py), unchanged.

The human-readable text is not lost: it is captured into `messages`
instead of being printed, so stdout holds nothing but the document (an
agent running the command through a shell sees stdout and stderr merged).
Output a child process writes straight to file descriptor 1 is sent to
stderr for the duration, for the same reason.

This module is imported only when `--json` is given, and imports nothing
heavy itself: `main()`'s fast path stays as it is.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from lucille.core.exit_codes import FINDINGS, OK
from lucille.core.output import emit

JSON_OUTPUT_VERSION = 1

#: Subcommands whose `--json` flag produces the document above; main.py's
#: `_wants_json_output` checks the same set. (`collect`, `suites`, `doctor`
#: and `skills` have their own, older `--json` shapes, and `report --json-report`
#: names a file.)
JSON_COMMANDS = frozenset({"lint", "generate", "run"})

_REFUSED_RE = re.compile(r"^refused \((?P<code>[A-Z][A-Z0-9_]*)\): (?P<message>.*)$")
_ADD_TO_RE = re.compile(r"^\s+Add to (?P<target>.+):$")
_FIX_INDENT = "    "


def problem_entries(
    lines: list[str], prefix: str | None = None
) -> list[dict[str, Any]]:
    """Group pre-formatted problem lines into structured entries.

    `lines` is either `StaticCheckResult.problems` (a top-level line, then
    indented lines belonging to it) or a command's captured output with
    `prefix` ("lucille mock run: ") on each top-level line. With a prefix only
    `refused (CODE): ...` lines start an entry: any other prefixed line is a
    status message, not a problem, and stays in `messages` only. Without a
    prefix every unindented line is a problem."""
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    fix_lines: list[str] | None = None

    def close() -> None:
        nonlocal current, fix_lines
        if current is not None and fix_lines is not None:
            current["fix"]["text"] = "\n".join(fix_lines)
        current, fix_lines = None, None

    for raw in lines:
        line = raw.rstrip("\n")
        if line[:1].isspace():
            if current is None:
                continue
            if fix_lines is not None:
                fix_lines.append(
                    line[len(_FIX_INDENT) :]
                    if line.startswith(_FIX_INDENT)
                    else line.strip()
                )
                continue
            add_to = _ADD_TO_RE.match(line)
            if add_to:
                current["fix"] = {"target": add_to.group("target"), "text": ""}
                fix_lines = []
            else:
                current["detail"].append(line.strip())
            continue
        close()
        text = line
        if prefix is not None:
            if not text.startswith(prefix):
                continue
            text = text[len(prefix) :]
        refused = _REFUSED_RE.match(text)
        if refused is None and prefix is not None:
            continue
        current = {
            "code": refused.group("code") if refused else None,
            "message": refused.group("message") if refused else text,
            "detail": [],
            "fix": None,
        }
        entries.append(current)
    close()
    return entries


_SUITE_BANNER_RE = re.compile(r"^== .* ==")


def _plain_problems(messages: list[str], prefix: str) -> list[dict[str, Any]]:
    # The `== X.cut ==` banner lint and run print before each suite names
    # a suite, not a problem.
    stripped = [
        line[len(prefix) :] if line.startswith(prefix) else line
        for line in messages
        if not _SUITE_BANNER_RE.match(line)
    ]
    return problem_entries(stripped) or [
        {"code": None, "message": "failed without a message", "detail": [], "fix": None}
    ]


#: The case name `run` gives the synthetic report it writes for a suite that
#: failed before any case ran (`_write_failure_reports`: an invalid .cut, a
#: compile failure, a refusal).
_SETUP_CASE = "lucille mock run"
_REFUSED_PREFIX_RE = re.compile(r"^refused \([A-Z_]+\): ")


def _setup_failure_problems(
    reports: list[Any] | None, problems: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """A problem for each report's synthetic setup-failure case (the other
    cases, if listed, are ``not_run``): no test case ran, so its failure is
    something to fix, not a test result (#488). The report itself is kept.
    A failure already listed (a refusal's own problem) is not repeated."""
    seen = " ".join(str(p.get("message") or "") for p in problems)
    extra: list[dict[str, Any]] = []
    for report in reports or []:
        cases = report.get("cases") if isinstance(report, dict) else None
        setup = [
            case
            for case in cases or []
            if isinstance(case, dict)
            and case.get("name") == _SETUP_CASE
            and case.get("line") is None
        ]
        for failure in (setup[0].get("failures") or []) if setup else []:
            text = str((failure or {}).get("message") or "").strip()
            if not text:
                continue
            first, *rest = text.splitlines()
            # A refusal is already a problem under its code.
            if _REFUSED_PREFIX_RE.sub("", first) in seen:
                continue
            seen += " " + first
            extra.append(
                {
                    "code": None,
                    "message": first,
                    "detail": [line for line in rest if line.strip()],
                    "fix": None,
                }
            )
    return extra


class _Capture(io.StringIO):
    """Stands in for sys.stdout / sys.stderr while a command runs."""

    encoding = "utf-8"

    def isatty(self) -> bool:
        return False


@contextlib.contextmanager
def _captured_output() -> Iterator[_Capture]:
    buffer = _Capture()
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.flush()
    saved_fd: int | None = None
    try:
        saved_fd = os.dup(1)
        os.dup2(2, 1)
    except OSError:
        saved_fd = None
    try:
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
            yield buffer
    finally:
        if saved_fd is not None:
            os.dup2(saved_fd, 1)
            os.close(saved_fd)


def run_with_json_output(
    args: argparse.Namespace, dispatch: Callable[[argparse.Namespace], int]
) -> int:
    """Run `dispatch(args)` with its output captured, then print the one
    JSON document. Returns the command's own exit code."""
    command = args.command
    payload: dict[str, Any] = {}
    args._json_payload = payload
    run_reports: _RunReports | None = _RunReports(args) if command == "run" else None
    try:
        with _captured_output() as captured:
            try:
                exit_code = dispatch(args)
            except Exception as exc:  # noqa: BLE001 -- the document must still print
                print(
                    f"lucille mock {command}: internal error: {type(exc).__name__}: {exc}"
                )
                exit_code = FINDINGS
        if run_reports is not None:
            payload["reports"] = run_reports.collect()
    finally:
        if run_reports is not None:
            run_reports.cleanup()
    messages = captured.getvalue().splitlines()
    problems = payload.pop("problems", None)
    if problems is None:
        problems = problem_entries(messages, prefix=f"lucille mock {command}: ")
    if not problems and exit_code != OK and not payload.get("reports"):
        # A failure with no refusal behind it (a missing file, no
        # toolchain, an output that already exists): its own lines are
        # the problem, so `problems` is never empty on a failed exit.
        # A run that produced reports failed on its test cases, which the
        # reports already itemize: those are results, not problems.
        problems = _plain_problems(messages, f"lucille mock {command}: ")
    problems = problems + _setup_failure_problems(payload.get("reports"), problems)
    document: dict[str, Any] = {
        "version": JSON_OUTPUT_VERSION,
        "command": command,
        "ok": exit_code == OK,
        "exitCode": exit_code,
        "problems": problems,
        "messages": messages,
        **payload,
    }
    emit(document)
    return exit_code


def config_error_document(command: str, message: str) -> dict[str, Any]:
    """The document for a malformed config file, which stops a command
    before it starts."""
    return {
        "version": JSON_OUTPUT_VERSION,
        "command": command,
        "ok": False,
        "exitCode": FINDINGS,
        "problems": [{"code": None, "message": message, "detail": [], "fix": None}],
        "messages": [message],
    }


class _RunReports:
    """Points `run`'s --json-report at a scratch folder for the run and
    reads every suite's report back from it afterwards. A --json-report
    the user gave as well still gets its file(s), under the same names a
    run without --json would have written."""

    _BASE = "report.json"

    def __init__(self, args: argparse.Namespace) -> None:
        self._user_target: str | None = getattr(args, "json_report", None)
        self._folder = Path(tempfile.mkdtemp(prefix="lucille-mock-json-"))
        args.json_report = str(self._folder / self._BASE)

    def collect(self) -> list[Any]:
        files = sorted(self._folder.glob("report*.json"))
        reports: list[Any] = []
        for path in files:
            try:
                reports.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
            if self._user_target:
                self._copy_to_user_target(path)
        return reports

    def _copy_to_user_target(self, path: Path) -> None:
        target = Path(self._user_target or "")
        suffix = path.stem[len(Path(self._BASE).stem) :]  # "" or "-<suite tag>"
        destination = target.with_name(f"{target.stem}{suffix}{target.suffix}")
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, destination)
        except OSError as exc:
            print(
                f"lucille mock run: could not write --json-report to {destination}: {exc}",
                file=sys.stderr,
            )

    def cleanup(self) -> None:
        shutil.rmtree(self._folder, ignore_errors=True)
