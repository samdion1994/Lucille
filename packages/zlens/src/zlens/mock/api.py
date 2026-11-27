"""zlens mock's public Python API.

Everything importable from this module is supported for library use and
changes only with a deprecation period. Every other module under
`zlens mock` is internal: importable, but free to move or change in any
release (the `zlens mock` command line is the other supported surface).

    from zlens.mock.api import BuildOptions, build_instrumented, run_static_checks

    checked = run_static_checks(program, cut, copybook_paths=None)
    if not checked.problems:
        program_lines = build_instrumented(checked, BuildOptions()).source()

Typical uses:

* parse a `.cut` suite: `parse_cut(text) -> MockTestSuite`;
* run the same static checks `zlens mock lint` / `run` start with:
  `run_static_checks(program, cut, copybook_paths) -> StaticCheckResult`;
* build the instrumented COBOL a run compiles:
  `build_instrumented(checked, BuildOptions(...)) -> InstrumentedProgram`;
* read a test binary's output back: `parse_stdout(stdout) -> TestSuiteResult`;
* read the project config: `load_config(start_dir) -> MockConfig`;
* run a `zlens mock` command line: `main(argv, prog) -> int`, and list its
  commands: `command_help() -> dict[str, str]`;
* set up a process that runs tests from a command line: `prepare_process()`.

The names load lazily: importing this module is cheap.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from typing import TYPE_CHECKING

from zlens import __version__
from zlens.core.lazy import lazy_exports as _lazy_exports

if TYPE_CHECKING:
    # Imported on first use (``__getattr__`` below), so the command line can
    # import ``prepare_process`` without loading the engine.
    from zlens.mock.dsl.parser import parse_cut
    from zlens.mock.engine.build import (
        BuildOptions,
        InstrumentedProgram,
        build_instrumented,
    )
    from zlens.mock.engine.checks import StaticCheckResult, run_static_checks
    from zlens.mock.model import MockDirective, MockTestCase, MockTestSuite
    from zlens.mock.project.config import ConfigError, MockConfig, load_config
    from zlens.mock.report.results import TestResult, TestSuiteResult, parse_stdout

_LAZY: dict[str, str] = {
    "MockDirective": "zlens.mock.model",
    "MockTestCase": "zlens.mock.model",
    "MockTestSuite": "zlens.mock.model",
    "parse_cut": "zlens.mock.dsl.parser",
    "BuildOptions": "zlens.mock.engine.build",
    "InstrumentedProgram": "zlens.mock.engine.build",
    "build_instrumented": "zlens.mock.engine.build",
    "StaticCheckResult": "zlens.mock.engine.checks",
    "run_static_checks": "zlens.mock.engine.checks",
    "ConfigError": "zlens.mock.project.config",
    "MockConfig": "zlens.mock.project.config",
    "load_config": "zlens.mock.project.config",
    "TestResult": "zlens.mock.report.results",
    "TestSuiteResult": "zlens.mock.report.results",
    "parse_stdout": "zlens.mock.report.results",
}


__getattr__, __dir__ = _lazy_exports(globals(), _LAZY, dir_globals=False)


def prepare_process() -> None:
    """What a real ``zlens mock`` / ``zlens mcp`` process needs before it runs
    tests: a runner that times this process out must not leave its cobc /
    test binary running, and the old ``~/.zlens/mock`` (or ``~/.mockymock``) moves
    into the per-user state layout when a command first needs it (not here: a ``--help`` never
    moves it). Library callers do not need it."""
    from zlens.mock.runtime._proc import prepare_process as prepare

    prepare()


def main(argv: Sequence[str], prog: str = "zlens mock") -> int:
    """Run one ``zlens mock`` command line (*argv* without the program name)
    as this process's own and return its exit code: 0 passed, 1 a failure,
    2 a usage error. *prog* names the command in usage lines. It calls
    :func:`prepare_process` once the command line parsed."""
    from zlens.mock.cli.main import run_command_line

    try:
        return run_command_line(list(argv), prog, prepare_process=True)
    except SystemExit as exc:
        if exc.code is None or isinstance(exc.code, int):
            return exc.code or 0
        print(exc.code, file=sys.stderr)
        return 1


def command_help() -> dict[str, str]:
    """``{verb: one-line help}`` of every ``zlens mock`` command."""
    from zlens.mock.cli.parser import command_help as helps

    return helps()


__all__ = [
    "BuildOptions",
    "ConfigError",
    "InstrumentedProgram",
    "MockDirective",
    "MockTestCase",
    "MockTestSuite",
    "MockConfig",
    "StaticCheckResult",
    "TestResult",
    "TestSuiteResult",
    "__version__",
    "build_instrumented",
    "command_help",
    "load_config",
    "main",
    "parse_cut",
    "parse_stdout",
    "prepare_process",
    "run_static_checks",
]
