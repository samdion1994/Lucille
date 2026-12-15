"""A `SuiteEngine` stand-in for tests written against the old interface,
where a job step or `lu mock app` was handed a command-line callable
(`argv -> exit code`) and read the run's --json-report file.

`ArgvEngine(command)` turns each engine request back into that argv and
calls `command`; a run's report is read from the --json-report path it
was given, and each case's `returnCode` becomes its `TestResult`."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from lucille.mock.engine.generate_suite import GenerateSuiteRequest, GenerateSuiteResult
from lucille.mock.engine.run_suite import RunSuiteRequest, RunSuiteResult
from lucille.mock.report.results import TestResult


def _generate_argv(request: GenerateSuiteRequest) -> list[str]:
    argv = ["generate", request.program]
    if request.output:
        argv += ["-o", request.output]
    if request.force:
        argv.append("--force")
    if request.seed is not None:
        argv += ["--seed", str(request.seed)]
    if request.scenarios != "happy":
        argv += ["--scenarios", request.scenarios]
    if request.rows is not None:
        argv += ["--rows", str(request.rows)]
    if request.real_files:
        argv.append("--real-files")
    for path in request.copybook_path:
        argv += ["--copybook-path", path]
    for real in request.real:
        argv += ["--real", real]
    return argv


def _run_argv(request: RunSuiteRequest, report: Path) -> list[str]:
    argv = ["run", str(request.program), "--cut", str(request.cut)]
    argv += ["--json-report", str(report), "--timeout", str(request.timeout)]
    for path in request.copybook_path:
        argv += ["--copybook-path", path]
    for case in request.case or []:
        argv += ["--case", case]
    if request.trace_json:
        argv += ["--trace-json", request.trace_json]
    if request.branch_coverage:
        argv += ["--branch-coverage", request.branch_coverage]
    if request.signs != "native":
        argv += ["--signs", request.signs]
    return argv


@dataclass
class ArgvEngine:
    command: Callable[[list[str]], int]

    def generate(
        self, request: GenerateSuiteRequest, out: TextIO | None = None
    ) -> GenerateSuiteResult:
        code = int(self.command(_generate_argv(request)) or 0)
        written = Path(request.output) if request.output and code == 0 else None
        return GenerateSuiteResult(exit_code=code, cut_path=written)

    def run(
        self, request: RunSuiteRequest, out: TextIO | None = None
    ) -> RunSuiteResult:
        # Beside the .cut, where a job step's report always was: a stand-in
        # writes the step's SAVE FILE outputs relative to it.
        report_path = Path(str(request.cut)).parent / "report.json"
        report_path.unlink(missing_ok=True)
        code = int(self.command(_run_argv(request, report_path)) or 0)
        try:
            report: dict[str, Any] | None = json.loads(
                report_path.read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            report = None
        cases = tuple(
            TestResult(
                case_id=f"{index:03d}",
                case_name=str(case.get("name") or ""),
                ended=case.get("status") != "crashed",
                return_code=case.get("returnCode"),
            )
            for index, case in enumerate((report or {}).get("cases") or [], 1)
        )
        return RunSuiteResult(exit_code=code, report=report, cases=cases)
