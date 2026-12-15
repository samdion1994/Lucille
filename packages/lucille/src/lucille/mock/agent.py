"""The lu mock MCP tools, as plain methods over a root folder.

Nothing here imports the MCP SDK, so every tool is unit-testable without the
``[mcp]`` extra. Each tool runs one ``lu mock`` subcommand in a child
process rooted at the folder the server serves, and returns a plain dict:
the command it ran, its exit status and what that status means, the
command's JSON report when it writes one, and the tail of its console
output. A child process because these commands compile and run COBOL
(in Docker or a native GnuCOBOL), take minutes, and print as they go: a
crash or a hung case must cost the call, never the server.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from lucille.core.selfexec import module_command

from .runtime._proc import kill_tree

#: Seconds one tool call may run (a whole application run can be long).
DEFAULT_TIMEOUT = 1800

#: Seconds between two looks at the request's cancel flag while a child runs.
_POLL_SECONDS = 0.25

#: Console lines kept from the end of a command's output.
OUTPUT_LINES = 120

#: What each command's exit status means, from its own handler.
EXIT_MEANINGS: dict[str, dict[int, str]] = {
    "run": {
        0: "passed",
        1: "a case failed, or the suite could not run (see messages)",
        2: "bad arguments",
    },
    "affected": {0: "no new failures", 1: "new failures"},
    "init": {0: "written", 1: "not written (see messages)"},
    "app init": {0: "written", 2: "bad arguments or no JCL job"},
    "app run": {
        0: "passed or recorded",
        1: "failed",
        2: "bad arguments",
        3: "incomplete",
    },
    "job": {0: "passed or recorded", 1: "failed", 2: "bad arguments", 3: "incomplete"},
    "datasets": {0: "written", 1: "nothing written", 2: "bad arguments"},
}


class MockyToolError(Exception):
    """A tool call that cannot run (a path outside the root, no such file).
    The server turns it into an MCP error result."""


def _tail(text: str, lines: int = OUTPUT_LINES) -> str:
    rows = text.rstrip().splitlines()
    if len(rows) <= lines:
        return "\n".join(rows)
    return "\n".join([f"... ({len(rows) - lines} earlier lines cut)", *rows[-lines:]])


def _new_process_group() -> dict[str, Any]:
    """Popen keywords that start the child in its own process group, so
    :func:`kill_tree` reaches everything it starts."""
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def _repeat(flag: str, values: Sequence[str] | None) -> list[str]:
    out: list[str] = []
    for value in values or []:
        out += [flag, value]
    return out


class MockyTools:
    """Every lu mock tool the MCP server exposes, bound to one root."""

    def __init__(self, root: str | Path, timeout: int = DEFAULT_TIMEOUT) -> None:
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise MockyToolError(f"no such folder: {root}")
        self.timeout = timeout
        #: Per thread: the cancel flag of the call running in it.
        self._call = threading.local()

    # -- helpers ----------------------------------------------------------------

    def _path(self, value: str, *, must_exist: bool = True) -> str:
        """*value* as a root-relative path; refused outside the root."""
        candidate = Path(value)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        resolved = candidate.resolve()
        if resolved != self.root and self.root not in resolved.parents:
            raise MockyToolError(f"{value} is outside the root ({self.root})")
        if must_exist and not resolved.exists():
            raise MockyToolError(f"not found under the root: {value}")
        rel = resolved.relative_to(self.root).as_posix()
        return rel or "."

    def _paths(self, values: Sequence[str] | None) -> list[str]:
        return [self._path(v) for v in values or []]

    @contextmanager
    def cancel_on(self, cancel: threading.Event) -> Iterator[None]:
        """Calls made in this thread inside the block stop their child run,
        and all it started, once *cancel* is set: the MCP server sets it
        when the client cancels the request (#244)."""
        self._call.cancel = cancel
        try:
            yield
        finally:
            self._call.cancel = None

    def _wait(
        self, command: str, proc: subprocess.Popen[str]
    ) -> subprocess.CompletedProcess[str]:
        """*proc*'s output, waited for in short steps: a cancel or the
        timeout kills its whole tree (cobc, test binaries, a docker client),
        not the child alone."""
        cancel: threading.Event | None = getattr(self._call, "cancel", None)
        deadline = time.monotonic() + self.timeout
        with proc:
            while True:
                try:
                    out, err = proc.communicate(timeout=_POLL_SECONDS)
                    break
                except subprocess.TimeoutExpired:
                    pass
                if cancel is not None and cancel.is_set():
                    kill_tree(proc)
                    proc.communicate()
                    raise MockyToolError(
                        f"lu mock {command} was cancelled; its run was stopped"
                    )
                if time.monotonic() >= deadline:
                    kill_tree(proc)
                    proc.communicate()
                    raise MockyToolError(
                        f"lu mock {command} ran past {self.timeout}s; narrow it "
                        "(one program, one job, fewer cases)"
                    )
        return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)

    def _run(
        self,
        command: str,
        argv: list[str],
        *,
        stdout_json: bool = False,
        report_flag: str | None = None,
    ) -> dict[str, Any]:
        """Run ``mockymock *argv*`` in the root. With *stdout_json* the
        command prints one JSON document; with *report_flag* it writes one
        to the file that flag names."""
        with tempfile.TemporaryDirectory(prefix="lucille-mock-mcp-") as tmp:
            report_file = Path(tmp, "report.json")
            full = [*argv, report_flag, str(report_file)] if report_flag else argv
            try:
                proc = subprocess.Popen(
                    # -P: the cwd is the analysed tree; never import Python planted there (#150).
                    [*module_command("lucille.mock"), *full],
                    cwd=self.root,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    stdin=subprocess.DEVNULL,
                    env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                    **_new_process_group(),
                )
            except OSError as exc:
                raise MockyToolError(f"lu mock could not start: {exc}") from exc
            done = self._wait(command, proc)
            report: Any = None
            if report_flag and report_file.is_file():
                try:
                    report = json.loads(report_file.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    report = None
        output = done.stdout
        if stdout_json:
            try:
                report = json.loads(done.stdout)
                output = ""
            except json.JSONDecodeError:
                report = None
        result: dict[str, Any] = {
            "command": "lu mock " + " ".join(argv),
            "exit_code": done.returncode,
            "outcome": EXIT_MEANINGS.get(command, {}).get(
                done.returncode, "see output"
            ),
        }
        if report is not None:
            result["report"] = report
        if output.strip():
            result["output"] = _tail(output)
        if done.stderr.strip():
            result["messages"] = _tail(done.stderr)
        return result

    # -- unit tests ----------------------------------------------------------------

    def run_tests(
        self,
        program: str | None = None,
        cut: str | None = None,
        cases: list[str] | None = None,
        tags: list[str] | None = None,
        timeout: int | None = None,
    ) -> dict[str, Any]:
        """Run a .cut suite against its COBOL program (splice the mocks,
        compile, run, assert). With neither *program* nor *cut*, every .cut
        suite under the root."""
        argv = ["run"]
        if program:
            argv.append(self._path(program))
        if cut:
            argv += ["--cut", self._path(cut)]
        argv += _repeat("--case", cases) + _repeat("--tag", tags)
        if timeout:
            argv += ["--timeout", str(timeout)]
        return self._run("run", [*argv, "--json"], stdout_json=True)

    def affected_tests(
        self,
        files: list[str] | None = None,
        since: str | None = None,
        list_only: bool = False,
    ) -> dict[str, Any]:
        """Run every .cut suite a change can break (its program, copybooks,
        USE REAL CALL programs or .cut file changed) and list the cases that
        now fail and did not at `since` (default HEAD)."""
        argv = ["affected", *self._paths(files)]
        if since:
            argv += ["--since", since]
        if list_only:
            argv.append("--list")
        return self._run("affected", [*argv, "--json"], stdout_json=True)

    def init_tests(
        self,
        program: str,
        scenarios: str | None = None,
        name: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Write a first .cut suite for *program*: mocks for every boundary,
        generated data, and expected values recorded from a real run."""
        argv = ["init", self._path(program)]
        if scenarios:
            argv += ["--scenarios", scenarios]
        if name:
            argv += ["--name", name]
        if force:
            argv.append("--force")
        return self._run("init", argv)

    # -- jobs and applications -------------------------------------------------------

    def run_job(
        self,
        jcl: str,
        data: str,
        expected: str | None = None,
        record: bool = False,
        generate_inputs: bool = False,
        src: list[str] | None = None,
    ) -> dict[str, Any]:
        """Run one JCL job end to end on GnuCOBOL and compare its output
        datasets with *expected* (or record them there)."""
        argv = ["job", self._path(jcl), "--data", self._path(data, must_exist=False)]
        if expected:
            argv += ["--expected", self._path(expected, must_exist=False)]
        argv += _repeat("--src", self._paths(src))
        if record:
            argv.append("--record")
        if generate_inputs:
            argv.append("--generate-inputs")
        return self._run("job", argv, report_flag="--json-report")

    def app_init(
        self,
        folder: str | None = None,
        rows: int | None = None,
        seed: int | None = None,
        mocks: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        """Map a whole batch application (its jobs in run order, the
        datasets from outside, each program's mocks) into app.toml, and
        write the outside datasets from lucille cobol's fixture scenarios."""
        argv = ["app", "init", self._path(folder or ".")]
        if rows is not None:
            argv += ["--rows", str(rows)]
        if seed is not None:
            argv += ["--seed", str(seed)]
        if not mocks:
            argv.append("--no-mocks")
        if force:
            argv.append("--force")
        return self._run("app init", argv)

    def app_run(
        self,
        app: str | None = None,
        record: bool = False,
        jobs: list[str] | None = None,
    ) -> dict[str, Any]:
        """Run every job of an app.toml in order and compare each job's
        datasets with the recorded ones (or, with *record*, record them)."""
        argv = ["app", "run", self._path(app or "app.toml"), "-q"]
        if record:
            argv.append("--record")
        argv += _repeat("--job", jobs)
        return self._run("app run", argv, report_flag="--json-report")

    def generate_datasets(
        self,
        targets: list[str],
        output: str | None = None,
        rows: int | None = None,
        seed: int | None = None,
        random: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        """Write every dataset a COBOL program or a JCL job reads (and no
        job writes), from the record layout of the program that reads it."""
        if not targets:
            raise MockyToolError("name at least one program, job or folder")
        argv = ["datasets", *self._paths(targets)]
        if output:
            argv += ["--output", self._path(output, must_exist=False)]
        if rows is not None:
            argv += ["--rows", str(rows)]
        if seed is not None:
            argv += ["--seed", str(seed)]
        if random:
            argv.append("--random")
        if force:
            argv.append("--force")
        return self._run("datasets", argv)
