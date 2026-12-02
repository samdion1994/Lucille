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
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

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
Each result gives the command run, its exit code and outcome, the command's
JSON report when it has one, and the tail of its output. "could not run"
outcomes name the missing toolchain: run `lu mock setup --check` to see why.
"""

_RUNS = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True)
_WRITES = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False
)

Files = Annotated[
    list[str] | None,
    Field(description="Changed files, relative to the root"),
]

#: Every tool name, in the order a client lists them.
MOCKY_TOOLS: tuple[str, ...] = (
    "run_tests",
    "affected_tests",
    "init_tests",
    "run_job",
    "app_init",
    "app_run",
    "generate_datasets",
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
    """Register the seven lucille.mock tools over *root* on *server* (a COBOL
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
    ) -> dict[str, Any]:
        """Run a .cut unit-test suite against its COBOL program: splice the
        mocks in, compile, run, and check every EXPECT. With neither program
        nor cut, every .cut suite under the root. report holds each case's
        status, and expected vs actual for each failure."""
        return await off_loop(
            lambda: tools.run_tests(program, cut, cases, tags, timeout)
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
    ) -> dict[str, Any]:
        """Run one JCL job end to end on GnuCOBOL, step by step, with each
        DD bound to a dataset file, and compare its output datasets with the
        expected ones (or record them)."""
        return await off_loop(
            lambda: tools.run_job(jcl, data, expected, record, generate_inputs, src)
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
    ) -> dict[str, Any]:
        """Map a whole batch application into app.toml: its jobs in run
        order, the datasets that come from outside it (written from
        lucille cobol's fixture scenarios), its results, and each program's
        mocks. Then app_run(record=true) once, and app_run after each
        change."""
        return await off_loop(lambda: tools.app_init(folder, rows, seed, mocks, force))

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
    ) -> dict[str, Any]:
        """Run every job of an app.toml in order on GnuCOBOL and compare each
        job's datasets with the recorded ones; report.verdict is passed,
        failed, recorded or incomplete, with each job's differences."""
        return await off_loop(lambda: tools.app_run(app, record, jobs))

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
    return server


def run_stdio(
    root: str | Path, cobol_tools: str = "auto", timeout: int = DEFAULT_TIMEOUT
) -> None:
    """Serve *root* over stdio until the client disconnects (and has had
    every answer it is owed: see :func:`lucille.mcp.cobol._serve_stdio`)."""
    anyio.run(_serve_stdio, build_server(root, cobol_tools, timeout))
