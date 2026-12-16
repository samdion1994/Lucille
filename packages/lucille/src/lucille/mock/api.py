"""lucille mock's public Python API.

Everything importable from this module is supported for library use and
changes only with a deprecation period. Every other module under
`lu mock` is internal: importable, but free to move or change in any
release (the `lu mock` command line is the other supported surface).

    from lucille.mock.api import BuildOptions, build_instrumented, run_static_checks

    checked = run_static_checks(program, cut, copybook_paths=None)
    if not checked.problems:
        program_lines = build_instrumented(checked, BuildOptions()).source()

Typical uses:

* parse a `.cut` suite: `parse_cut(text) -> MockTestSuite`;
* run the same static checks `lu mock lint` / `run` start with:
  `run_static_checks(program, cut, copybook_paths) -> StaticCheckResult`;
* build the instrumented COBOL a run compiles:
  `build_instrumented(checked, BuildOptions(...)) -> InstrumentedProgram`;
* read a test binary's output back: `parse_stdout(stdout) -> TestSuiteResult`;
* read the project config: `load_config(start_dir) -> MockConfig`;
* run a `lu mock` command line: `main(argv, prog) -> int`, and list its
  commands: `command_help() -> dict[str, str]`;
* set up a process that runs tests from a command line: `prepare_process()`.

The names load lazily: importing this module is cheap.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from typing import TYPE_CHECKING

from lucille import __version__
from lucille.core.lazy import lazy_exports as _lazy_exports

if TYPE_CHECKING:
    # Imported on first use (``__getattr__`` below), so the command line can
    # import ``prepare_process`` without loading the engine.
    from lucille.mock.dsl.parser import parse_cut
    from lucille.mock.engine.build import (
        BuildOptions,
        InstrumentedProgram,
        build_instrumented,
    )
    from lucille.mock.engine.checks import StaticCheckResult, run_static_checks
    from lucille.mock.model import MockDirective, MockTestCase, MockTestSuite
    from lucille.mock.project.config import ConfigError, MockConfig, load_config
    from lucille.mock.report.results import TestResult, TestSuiteResult, parse_stdout

_LAZY: dict[str, str] = {
    "MockDirective": "lucille.mock.model",
    "MockTestCase": "lucille.mock.model",
    "MockTestSuite": "lucille.mock.model",
    "parse_cut": "lucille.mock.dsl.parser",
    "BuildOptions": "lucille.mock.engine.build",
    "InstrumentedProgram": "lucille.mock.engine.build",
    "build_instrumented": "lucille.mock.engine.build",
    "StaticCheckResult": "lucille.mock.engine.checks",
    "run_static_checks": "lucille.mock.engine.checks",
    "ConfigError": "lucille.mock.project.config",
    "MockConfig": "lucille.mock.project.config",
    "load_config": "lucille.mock.project.config",
    "TestResult": "lucille.mock.report.results",
    "TestSuiteResult": "lucille.mock.report.results",
    "parse_stdout": "lucille.mock.report.results",
}


__getattr__, __dir__ = _lazy_exports(globals(), _LAZY, dir_globals=False)


def prepare_process() -> None:
    """What a real ``lu mock`` / ``lu mcp`` process needs before it runs
    tests: a runner that times this process out must not leave its cobc /
    test binary running, and the old ``~/.lucille/mock`` (or ``~/.mockymock``) moves
    into the per-user state layout when a command first needs it (not here: a ``--help`` never
    moves it). Library callers do not need it."""
    from lucille.mock.runtime._proc import prepare_process as prepare

    prepare()


def main(argv: Sequence[str], prog: str = "lu mock") -> int:
    """Run one ``lu mock`` command line (*argv* without the program name)
    as this process's own and return its exit code: 0 passed, 1 a failure,
    2 a usage error. *prog* names the command in usage lines. It calls
    :func:`prepare_process` once the command line parsed."""
    from lucille.mock.cli.main import run_command_line

    try:
        return run_command_line(list(argv), prog, prepare_process=True)
    except SystemExit as exc:
        if exc.code is None or isinstance(exc.code, int):
            return exc.code or 0
        print(exc.code, file=sys.stderr)
        return 1


def command_help() -> dict[str, str]:
    """``{verb: one-line help}`` of the ``lu mock`` commands its help
    describes; :func:`more_commands` names the others it lists."""
    from lucille.mock.cli.parser import command_help as helps

    return helps()


def more_commands() -> tuple[str, ...]:
    """The ``lu mock`` commands its help names without a description."""
    from lucille.mock.cli.parser import more_commands as more

    return more()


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
    "more_commands",
    "parse_cut",
    "parse_stdout",
    "prepare_process",
    "run_static_checks",
]
