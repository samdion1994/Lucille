"""The lucille MCP server: the lucille.mock runners plus the COBOL questions.

``lu mcp --root DIR`` serves, on stdin/stdout, the lucille.mock runners
(unit suites, the suites a change breaks, a first suite for a program, a JCL
job, a whole batch application, input datasets) to any MCP client: Cursor,
GitHub Copilot, Codex, Claude Code. The COBOL tools of
:mod:`lucille.mcp.cobol` are served by the same process, so one server entry
in a client's config gives an agent both the questions (reach, change scope,
check, unused, ask) and the runs.

Each tool is a typed wrapper over :class:`~lucille.mock.agent.MockyTools`; the argument
annotations and docstrings become the schemas a client sees. A run takes
minutes, so each call runs on a worker thread and the event loop stays free.

Needs the ``[mcp]`` extra: install lucille with its ``[mcp]`` extra.
"""

from __future__ import annotations

import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any, Literal

import anyio
import anyio.to_thread
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from lucille import __version__
from lucille.mcp.cobol import _serve_stdio
from lucille.mcp.cobol import build_server as build_cobol_server
from lucille.mock.agent import DEFAULT_TIMEOUT, MockyToolError, MockyTools
from lucille.workspace.agent import (
    DEFAULT_FILE_TIMEOUT_SECONDS,
    DEFAULT_MAX_FILE_BYTES,
    FactsStore,
    Workspace,
    default_cache_dir,
    warm_indexes,
)

INSTRUCTIONS = """\
lu mock runs COBOL for real (GnuCOBOL, in Docker or a native install) with
every boundary mocked: CALLs, files, EXEC SQL / CICS / DLI. Use it to prove
a change, not just to read code:
- After editing a program or copybook, call affected_tests: it runs every
  .cut suite the change can break and lists only the cases that now fail
  and did not at `since` (default HEAD). An empty list of new failures means the edit kept
  behaviour.
- A program with no suite: init_tests writes one with recorded expected
  values; run_tests runs a suite (or every suite under the root).
- A whole batch module: app_init maps its jobs, outside inputs and mocks
  into app.toml; app_run with record=true records each job's datasets once,
  then app_run compares every later run with them. run_job does the same
  for one JCL job. generate_datasets writes the input datasets a program or
  job reads, from its copybooks.
- Around a suite: lint_tests checks one without compiling, list_suites
  and test_dependencies say what there is and what to mock,
  generate_tests writes a skeleton, mutate_tests finds behaviour no EXPECT
  checks, test_report writes the HTML report, carve_tests turns a recorded
  run into a suite. run_tests takes coverage, branch_coverage, trace and
  signs.
- Around an application: app_diff runs the jobs a change reaches before
  and after it and lists the datasets that differ; run_screens drives a
  CICS or IMS screen chain. app_init takes real data (data, mask_pii).
- explain_code says what a refusal code means; check_setup whether a
  toolchain is ready.
Each result gives the command run, its exit code and outcome, the command's
JSON report when it has one, and the tail of its output. "could not run"
outcomes name the missing toolchain: run `lu mock setup --check` to see why.
"""

_READS = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True)
_RUNS = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True)
_WRITES = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False
)

Files = Annotated[
    list[str] | None,
    Field(description="Changed files, relative to the root"),
]

Program = Annotated[str, Field(description="COBOL program, under the root")]
OptionalProgram = Annotated[
    str | None, Field(description="COBOL program (default: every suite)")
]
Cut = Annotated[
    str | None,
    Field(description=".cut suite (default: the program's sibling .cut)"),
]
CopybookPaths = Annotated[
    list[str] | None,
    Field(description="Folders of the program's COPY members"),
]
Signs = Annotated[
    Literal["native", "mainframe"] | None,
    Field(
        description=(
            "Sign convention of zoned decimal data: native (GnuCOBOL) or "
            "mainframe (EBCDIC overpunch)"
        )
    ),
]
AllowDegraded = Annotated[
    bool,
    Field(
        description=(
            "Run on past SORT/IEBGENER control statements lu mock does not "
            "emulate (copying the input), and say so, instead of stopping"
        )
    ),
]
Force = Annotated[bool, Field(description="Replace a file already there")]
NewFile = Annotated[str | None, Field(description="File to write, under the root")]

#: Every tool name, in the order a client lists them.
MOCKY_TOOLS: tuple[str, ...] = (
    "run_tests",
    "affected_tests",
    "init_tests",
    "run_job",
    "app_init",
    "app_run",
    "generate_datasets",
    "lint_tests",
    "generate_tests",
    "test_dependencies",
    "list_suites",
    "mutate_tests",
    "test_report",
    "carve_tests",
    "explain_code",
    "check_setup",
    "app_diff",
    "run_screens",
)


def _cobol_server(root: Path, spec: str, warm_up: bool) -> FastMCP | None:
    """The COBOL server over *root* offering *spec* tools, or None when
    *spec* is ``none``."""
    if spec == "none":
        return None
    workspace = Workspace(root)
    limits = workspace.config.limits
    workspace.max_file_bytes = limits.max_file_bytes or DEFAULT_MAX_FILE_BYTES
    workspace.facts_store = FactsStore(
        workspace,
        cache_dir=default_cache_dir(),
        timeout_seconds=limits.timeout_seconds or DEFAULT_FILE_TIMEOUT_SECONDS,
    )
    server = build_cobol_server(workspace, spec)
    if warm_up:
        warm_indexes(workspace)
    return server


def build_server(
    root: str | Path,
    cobol_tools: str = "auto",
    timeout: int = DEFAULT_TIMEOUT,
    *,
    warm_up: bool = True,
) -> FastMCP:
    """An MCP server over *root*, not yet running: the lucille.mock tools, plus
    the COBOL tools (*cobol_tools*: a ``--tools`` spec, or ``none``), whose
    indexes are built in the background with *warm_up*."""
    server = _cobol_server(MockyTools(root, timeout).root, cobol_tools, warm_up)
    if server is None:
        server = FastMCP("lucille", instructions="", log_level="WARNING")
    return add_mock_tools(server, root, timeout)


async def _off_loop(
    tools: MockyTools, call: Callable[[], dict[str, Any]]
) -> dict[str, Any]:
    cancel = threading.Event()

    def guarded() -> dict[str, Any]:
        try:
            with tools.cancel_on(cancel):
                return call()
        except MockyToolError as exc:
            raise ToolError(str(exc)) from exc

    # A cancelled request answers at once; the flag makes its thread
    # kill the child run's whole tree within a poll (#244).
    try:
        result: dict[str, Any] = await anyio.to_thread.run_sync(
            guarded, abandon_on_cancel=True
        )
    except anyio.get_cancelled_exc_class():
        cancel.set()
        raise
    return result


def add_mock_tools(
    server: FastMCP, root: str | Path, timeout: int = DEFAULT_TIMEOUT
) -> FastMCP:
    """Register the lucille.mock tools (`MOCKY_TOOLS`) over *root* on *server* (a COBOL
    server, or an empty one) and append their instructions."""
    tools = MockyTools(root, timeout)
    server._mcp_server.name = "lucille"
    server._mcp_server.instructions = (
        (server.instructions or "") + "\n" + INSTRUCTIONS
    ).lstrip("\n")
    server._mcp_server.version = __version__

    async def off_loop(call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        return await _off_loop(tools, call)

    async def run_tests(
        program: Annotated[
            str | None,
            Field(description="COBOL program (default: from cut, else every suite)"),
        ] = None,
        cut: Annotated[
            str | None,
            Field(description=".cut suite (default: the program's sibling .cut)"),
        ] = None,
        cases: Annotated[
            list[str] | None, Field(description="Only these TESTCASE names")
        ] = None,
        tags: Annotated[
            list[str] | None, Field(description="Only TESTCASEs with these tags")
        ] = None,
        timeout: Annotated[
            int | None, Field(description="Seconds one case may run")
        ] = None,
        coverage: Annotated[
            bool,
            Field(description="Line coverage of the original program (gcov)"),
        ] = False,
        branch_coverage: Annotated[
            bool,
            Field(
                description=(
                    "Each case's paragraph, branch and statement coverage, "
                    "returned under branch_coverage"
                )
            ),
        ] = False,
        trace: Annotated[
            bool, Field(description="Print the path each case executed")
        ] = False,
        signs: Signs = None,
    ) -> dict[str, Any]:
        """Run a .cut unit-test suite against its COBOL program: splice the
        mocks in, compile, run, and check every EXPECT. With neither program
        nor cut, every .cut suite under the root. report holds each case's
        status, and expected vs actual for each failure."""
        return await off_loop(
            lambda: tools.run_tests(
                program,
                cut,
                cases,
                tags,
                timeout,
                coverage=coverage,
                branch_coverage=branch_coverage,
                trace=trace,
                signs=signs,
            )
        )

    async def affected_tests(
        files: Files = None,
        since: Annotated[
            str | None,
            Field(
                description=(
                    "Git ref: the files changed since it, and the files a failing "
                    "suite is re-run on (default HEAD)"
                )
            ),
        ] = None,
        list_only: Annotated[
            bool, Field(description="Only list the affected suites, run nothing")
        ] = False,
    ) -> dict[str, Any]:
        """Run every .cut suite a change can break (its program, copybooks,
        USE REAL CALL programs or .cut file changed) and list the cases that
        now fail and did not at `since` (default HEAD). With no files, what
        git reports changed since then. Call it after every edit to COBOL or a copybook."""
        return await off_loop(lambda: tools.affected_tests(files, since, list_only))

    async def init_tests(
        program: Annotated[str, Field(description="COBOL program, under the root")],
        scenarios: Annotated[
            str | None,
            Field(description="happy, branches or all (default happy)"),
        ] = None,
        name: Annotated[
            str | None,
            Field(description="Name a second suite: writes PROGRAM.NAME.cut"),
        ] = None,
        force: Annotated[
            bool, Field(description="Replace an existing .cut file")
        ] = False,
    ) -> dict[str, Any]:
        """Write a first .cut suite for a program: a mock for every CALL,
        file, SQL, CICS and DLI boundary, generated test data, and expected
        values recorded from a real run (when a toolchain is set up)."""
        return await off_loop(lambda: tools.init_tests(program, scenarios, name, force))

    async def run_job(
        jcl: Annotated[str, Field(description="The job's JCL member")],
        data: Annotated[
            str,
            Field(description="Folder of input datasets, one file per DSN"),
        ],
        expected: Annotated[
            str | None,
            Field(description="Folder of expected datasets to compare with"),
        ] = None,
        record: Annotated[
            bool, Field(description="Write the outputs to expected instead")
        ] = False,
        generate_inputs: Annotated[
            bool,
            Field(description="Generate missing inputs from the record layout"),
        ] = False,
        src: Annotated[
            list[str] | None,
            Field(description="Folders holding the steps' COBOL sources"),
        ] = None,
        signs: Signs = None,
        allow_degraded: AllowDegraded = False,
    ) -> dict[str, Any]:
        """Run one JCL job end to end on GnuCOBOL, step by step, with each
        DD bound to a dataset file, and compare its output datasets with the
        expected ones (or record them)."""
        return await off_loop(
            lambda: tools.run_job(
                jcl,
                data,
                expected,
                record,
                generate_inputs,
                src,
                signs=signs,
                allow_degraded=allow_degraded,
            )
        )

    async def app_init(
        folder: Annotated[
            str | None,
            Field(description="The application's folder (default: the root)"),
        ] = None,
        rows: Annotated[
            int | None, Field(description="Records per generated input")
        ] = None,
        seed: Annotated[int | None, Field(description="Seed for values")] = None,
        mocks: Annotated[
            bool, Field(description="Generate each program's mock bodies")
        ] = True,
        force: Annotated[bool, Field(description="Replace app.toml")] = False,
        data: Annotated[
            list[str] | None,
            Field(
                description=(
                    "Folders of real data files, one per dataset name, used "
                    "for the outside datasets instead of generated ones"
                )
            ),
        ] = None,
        mask_pii: Annotated[
            bool,
            Field(description="Redact personal data in the data files brought in"),
        ] = False,
        signs: Signs = None,
    ) -> dict[str, Any]:
        """Map a whole batch application into app.toml: its jobs in run
        order, the datasets that come from outside it (written from
        lucille cobol's fixture scenarios), its results, and each program's
        mocks. Then app_run(record=true) once, and app_run after each
        change."""
        return await off_loop(
            lambda: tools.app_init(
                folder,
                rows,
                seed,
                mocks,
                force,
                data=data,
                mask_pii=mask_pii,
                signs=signs,
            )
        )

    async def app_run(
        app: Annotated[
            str | None, Field(description="The app.toml (default: ./app.toml)")
        ] = None,
        record: Annotated[
            bool,
            Field(description="Record each job's datasets instead of comparing"),
        ] = False,
        jobs: Annotated[
            list[str] | None, Field(description="Run only these jobs")
        ] = None,
        allow_degraded: AllowDegraded = False,
    ) -> dict[str, Any]:
        """Run every job of an app.toml in order on GnuCOBOL and compare each
        job's datasets with the recorded ones; report.verdict is passed,
        failed, recorded or incomplete, with each job's differences."""
        return await off_loop(
            lambda: tools.app_run(app, record, jobs, allow_degraded=allow_degraded)
        )

    async def generate_datasets(
        targets: Annotated[
            list[str],
            Field(description="JCL job files or folders, or COBOL programs"),
        ],
        output: Annotated[
            str | None, Field(description="Folder to write into (default datasets)")
        ] = None,
        rows: Annotated[int | None, Field(description="Records per scenario")] = None,
        seed: Annotated[int | None, Field(description="Seed for values")] = None,
        random: Annotated[
            bool, Field(description="Only random records, no branch scenarios")
        ] = False,
        force: Annotated[
            bool, Field(description="Replace files already there")
        ] = False,
    ) -> dict[str, Any]:
        """Write every dataset a COBOL program or JCL job reads and no job
        writes, from the record layout of the program that reads it first:
        both arms of each IF on the input, values either side of each
        comparison, smallest and largest values, and random records."""
        return await off_loop(
            lambda: tools.generate_datasets(targets, output, rows, seed, random, force)
        )

    for tool, hints in (
        (run_tests, _RUNS),
        (affected_tests, _RUNS),
        (init_tests, _WRITES),
        (run_job, _WRITES),
        (app_init, _WRITES),
        (app_run, _WRITES),
        (generate_datasets, _WRITES),
    ):
        server.add_tool(tool, annotations=hints, structured_output=True)
    _add_suite_tools(server, tools, off_loop)
    _add_app_tools(server, tools, off_loop)
    return server


OffLoop = Callable[[Callable[[], dict[str, Any]]], Awaitable[dict[str, Any]]]


def _add_suite_tools(server: FastMCP, tools: MockyTools, off_loop: OffLoop) -> None:
    """The suite tools beyond running one: lint, generate, dependencies,
    the suites there are, mutation, the HTML report, carve, explain, and
    the toolchain check."""

    async def lint_tests(
        program: OptionalProgram = None,
        cut: Cut = None,
        copybook_paths: CopybookPaths = None,
        cases: Annotated[
            list[str] | None, Field(description="Only these TESTCASE names")
        ] = None,
        tags: Annotated[
            list[str] | None, Field(description="Only TESTCASEs with these tags")
        ] = None,
    ) -> dict[str, Any]:
        """Check a .cut suite against its program without compiling: every
        mocked boundary, field and paragraph it names must exist. Fast;
        call it before run_tests after editing a suite."""
        return await off_loop(
            lambda: tools.lint_tests(program, cut, copybook_paths, cases, tags)
        )

    async def generate_tests(
        program: Program,
        output: NewFile = None,
        name: Annotated[
            str | None,
            Field(description="Name a second suite: writes PROGRAM.NAME.cut"),
        ] = None,
        scenarios: Annotated[
            str | None, Field(description="happy, branches or all")
        ] = None,
        with_data: Annotated[
            bool, Field(description="Generate MOCK ROWS data for each boundary")
        ] = False,
        copybook_paths: CopybookPaths = None,
        force: Force = False,
    ) -> dict[str, Any]:
        """Write a .cut skeleton for a program, a mock for every boundary,
        without running it (init_tests also records expected values)."""
        return await off_loop(
            lambda: tools.generate_tests(
                program, output, name, scenarios, with_data, copybook_paths, force
            )
        )

    async def test_dependencies(
        program: Program, copybook_paths: CopybookPaths = None
    ) -> dict[str, Any]:
        """A program's boundaries (CALLs, files, SQL, CICS, DL/I) and the
        copybooks it reads: what a suite for it must mock."""
        return await off_loop(lambda: tools.test_dependencies(program, copybook_paths))

    async def list_suites(
        program: OptionalProgram = None,
        name: Annotated[str | None, Field(description="Only this suite")] = None,
        cases: Annotated[bool, Field(description="List each suite's cases")] = False,
    ) -> dict[str, Any]:
        """The .cut suites under the root (or a program's), and their cases."""
        return await off_loop(lambda: tools.list_suites(program, name, cases))

    async def mutate_tests(
        program: Program,
        cut: Cut = None,
        copybook_paths: CopybookPaths = None,
        list_only: Annotated[
            bool, Field(description="Only list the mutants, run nothing")
        ] = False,
        timeout: Annotated[
            int | None, Field(description="Seconds one mutant's run may take")
        ] = None,
    ) -> dict[str, Any]:
        """Mutation testing: change the program one operator or condition
        at a time and run its suite on each. A surviving mutant is a
        behaviour no EXPECT checks; report lists them."""
        return await off_loop(
            lambda: tools.mutate_tests(program, cut, copybook_paths, list_only, timeout)
        )

    async def test_report(
        program: Program,
        cut: Cut = None,
        output: NewFile = None,
        execute: Annotated[
            bool, Field(description="Run the suite: results and coverage")
        ] = False,
        mutate: Annotated[
            bool, Field(description="Run mutation testing too (slow)")
        ] = False,
        copybook_paths: CopybookPaths = None,
    ) -> dict[str, Any]:
        """Write an HTML report of a program's suite: boundaries, cases and,
        when run, results, coverage and mutation score."""
        return await off_loop(
            lambda: tools.test_report(
                program, cut, output, execute, mutate, copybook_paths
            )
        )

    async def carve_tests(
        program: Program,
        trace: Annotated[
            str | None,
            Field(description="Statement trace JSON written by run --trace"),
        ] = None,
        trace_dir: Annotated[
            str | None,
            Field(description="Trace folder written by app_run or run_job"),
        ] = None,
        boundaries: Annotated[
            str | None, Field(description="Recorded boundary events JSON")
        ] = None,
        output: NewFile = None,
        copybook_paths: CopybookPaths = None,
        force: Force = False,
    ) -> dict[str, Any]:
        """Carve a .cut suite from a recorded run: one case per route the
        trace took, its recorded boundary events as mocks."""
        return await off_loop(
            lambda: tools.carve_tests(
                program, trace, trace_dir, boundaries, output, copybook_paths, force
            )
        )

    async def explain_code(
        code: Annotated[
            str | None,
            Field(description="A refusal or finding code (default: list all)"),
        ] = None,
    ) -> dict[str, Any]:
        """What a lu mock refusal or finding code means and what to do."""
        return await off_loop(lambda: tools.explain_code(code))

    async def check_setup() -> dict[str, Any]:
        """Whether a COBOL toolchain (Docker or native GnuCOBOL) is ready to
        compile and run suites, and what is missing. Changes nothing."""
        return await off_loop(tools.check_setup)

    for tool, hints in (
        (lint_tests, _READS),
        (generate_tests, _WRITES),
        (test_dependencies, _READS),
        (list_suites, _READS),
        (mutate_tests, _RUNS),
        (test_report, _WRITES),
        (carve_tests, _WRITES),
        (explain_code, _READS),
        (check_setup, _READS),
    ):
        server.add_tool(tool, annotations=hints, structured_output=True)


def _add_app_tools(server: FastMCP, tools: MockyTools, off_loop: OffLoop) -> None:
    """The application tools beyond app_run: app_diff and run_screens."""

    async def app_diff(
        folder: Annotated[
            str | None,
            Field(description="The application's folder (default: the root)"),
        ] = None,
        base: Annotated[
            str | None, Field(description="Git ref to compare with (default HEAD)")
        ] = None,
        inputs: Annotated[
            str | None, Field(description="Folder of the outside datasets")
        ] = None,
        all_jobs: Annotated[
            bool, Field(description="Run every job, not only those reached")
        ] = False,
    ) -> dict[str, Any]:
        """Run the jobs a change reaches at base and in the working tree,
        and list the datasets that differ: what the change does to data."""
        return await off_loop(lambda: tools.app_diff(folder, base, inputs, all_jobs))

    async def run_screens(
        file: Annotated[str, Field(description="The .screens scenario")],
        copybook_paths: CopybookPaths = None,
        timeout: Annotated[
            int | None, Field(description="Seconds one transaction may run")
        ] = None,
        signs: Signs = None,
        save_data: Annotated[
            str | None,
            Field(description="Folder to save the files the chain left behind"),
        ] = None,
    ) -> dict[str, Any]:
        """Run a .screens scenario: a CICS or IMS transaction chain driven
        screen by screen, each screen's fields checked."""
        return await off_loop(
            lambda: tools.run_screens(file, copybook_paths, timeout, signs, save_data)
        )

    for tool, hints in ((app_diff, _RUNS), (run_screens, _WRITES)):
        server.add_tool(tool, annotations=hints, structured_output=True)


def run_stdio(
    root: str | Path, cobol_tools: str = "auto", timeout: int = DEFAULT_TIMEOUT
) -> None:
    """Serve *root* over stdio until the client disconnects (and has had
    every answer it is owed: see :func:`lucille.mcp.cobol._serve_stdio`)."""
    anyio.run(_serve_stdio, build_server(root, cobol_tools, timeout))
