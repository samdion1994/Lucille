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
import logging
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

from .runtime._proc import kill_tree, scrubbed_env

logger = logging.getLogger(__name__)

#: Config filenames inspected for paths that may escape the workspace root.
_CONFIG_FILENAMES: tuple[str, ...] = ("lucille.toml", "pyproject.toml")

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
    "lint": {0: "clean", 1: "findings (see report)", 2: "bad arguments"},
    "generate": {0: "written", 1: "not written (see messages)", 2: "bad arguments"},
    "dependencies": {0: "listed", 1: "could not read the program", 2: "bad arguments"},
    "suites": {0: "listed", 1: "nothing found", 2: "bad arguments"},
    "mutate": {
        0: "mutation score met",
        1: "mutants survived or the suite could not run",
        2: "bad arguments",
    },
    "report": {0: "written", 1: "written with failures", 2: "bad arguments"},
    "carve": {0: "written", 1: "nothing carved", 2: "bad arguments"},
    "app diff": {0: "no difference", 1: "differences", 2: "bad arguments"},
    "screens": {0: "passed", 1: "failed", 2: "bad arguments"},
    "explain": {0: "explained", 1: "unknown code", 2: "bad arguments"},
    "setup": {0: "ready", 1: "not ready (see report)", 2: "bad arguments"},
}

#: The `--signs` values the commands take.
SIGNS = ("native", "mainframe")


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


def _value(value: str) -> str:
    """*value* as one argument of a command: refused when it starts with
    ``-``, which the command would read as a flag of its own (a case named
    ``--keep-sandbox`` must not keep the sandbox)."""
    if value.startswith("-"):
        raise MockyToolError(
            f"{value!r} starts with '-': a value may not look like a flag"
        )
    return value


def _repeat(flag: str, values: Sequence[str] | None) -> list[str]:
    out: list[str] = []
    for value in values or []:
        out += [flag, _value(value)]
    return out


def _option(flag: str, value: str | int | None) -> list[str]:
    """``[flag, value]``, or nothing when *value* is None."""
    if value is None:
        return []
    return [flag, _value(str(value))]


def _switch(flag: str, on: bool) -> list[str]:
    return [flag] if on else []


def _signs(value: str | None) -> list[str]:
    if value is None:
        return []
    if value not in SIGNS:
        raise MockyToolError(f"signs must be one of {', '.join(SIGNS)}, not {value!r}")
    return ["--signs", value]


def _json_file(path: Path) -> Any:
    """The JSON document in *path*, or None when it is missing or not JSON."""
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except json.JSONDecodeError:
        return None


def _resolves_under(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def _config_path_entries(raw: object) -> list[str]:
    if isinstance(raw, str):
        return [raw] if raw.strip() else []
    if isinstance(raw, list):
        return [v for v in raw if isinstance(v, str) and v.strip()]
    return []


def _mock_config_paths(cfg: Any) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    mock = cfg.table("mock") or {}
    for key in ("copybook_path", "test_root", "source_root"):
        for entry in _config_path_entries(mock.get(key)):
            found.append((f"[mock] {key}", entry))
    aliases = mock.get("copybook_aliases")
    if isinstance(aliases, dict):
        for name, entry in aliases.items():
            if isinstance(entry, str) and entry.strip():
                found.append((f"[mock.copybook_aliases] {name}", entry))
    profiles = mock.get("profiles")
    if isinstance(profiles, dict):
        for name, prof in profiles.items():
            if isinstance(prof, dict):
                for entry in _config_path_entries(prof.get("cut")):
                    found.append((f"[mock.profiles.{name}] cut", entry))
    return found


def _cobol_config_paths(cfg: Any) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    cobol = cfg.table("cobol") or {}
    raw_project = cobol.get("project")
    project: dict[str, Any] = raw_project if isinstance(raw_project, dict) else {}
    for table, prefix in ((project, "[cobol.project]"), (cobol, "[cobol]")):
        for key in ("copybook_path", "callee_path", "proc_path"):
            for entry in _config_path_entries(table.get(key)):
                found.append((f"{prefix} {key}", entry))
    prep = cfg.table("preprocess") or {}
    for entry in _config_path_entries(prep.get("modules")):
        found.append(("[preprocess] modules", entry))
    return found


def _resolve_config_entry(raw: str, base: Path) -> Path:
    expanded = Path(os.path.expandvars(os.path.expanduser(raw.strip())))
    return expanded if expanded.is_absolute() else base / expanded


def _check_config_file(config_path: Path, root: Path) -> None:
    """Refuse when *config_path* points to paths outside *root*."""
    from lucille.core.config import ConfigError, read_config

    try:
        if not config_path.is_file():
            return
        cfg = read_config(config_path)
    except (ConfigError, OSError, ValueError):
        logger.debug("config not read from %s", config_path, exc_info=True)
        return
    base = config_path.parent
    for label, entry in (*_mock_config_paths(cfg), *_cobol_config_paths(cfg)):
        candidate = _resolve_config_entry(entry, base)
        if not _resolves_under(candidate, root):
            raise MockyToolError(
                f"{config_path.name} {label} ({entry!r}) leads outside the root "
                f"({root}); name paths under the root"
            )


def _ancestor_configs(start: Path, root: Path) -> list[Path]:
    found: list[Path] = []
    current = start
    while current.is_relative_to(root):
        for name in _CONFIG_FILENAMES:
            candidate = current / name
            if candidate.is_file():
                found.append(candidate)
        if current == root or current.parent == current:
            break
        current = current.parent
    return found


def _check_config_paths(root: Path, argv: Sequence[str]) -> None:
    """Refuse when workspace ``lucille.toml`` / ``pyproject.toml`` (at *root* or
    along any target path in *argv*) points outside *root*."""
    from lucille.core.config import ConfigError, find_config

    candidates: list[Path] = []
    try:
        root_cfg = find_config(root)
    except ConfigError:
        logger.debug("config discovery failed at %s", root, exc_info=True)
        root_cfg = None
    if root_cfg is not None:
        candidates.append(root_cfg)
    for arg in argv:
        if not arg or arg.startswith("-"):
            continue
        try:
            resolved = (root / arg).resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if resolved.is_relative_to(root):
            folder = resolved if resolved.is_dir() else resolved.parent
            candidates.extend(_ancestor_configs(folder, root))
    seen: set[str] = set()
    for config_path in candidates:
        key = os.path.abspath(str(config_path))
        if key not in seen:
            seen.add(key)
            _check_config_file(config_path, root)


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
        _value(value)
        candidate = Path(value)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        try:
            resolved = candidate.resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise MockyToolError(f"cannot resolve {value!r}: {exc}") from exc
        if resolved != self.root and self.root not in resolved.parents:
            raise MockyToolError(f"{value} is outside the root ({self.root})")
        if must_exist and not resolved.exists():
            raise MockyToolError(f"not found under the root: {value}")
        rel = resolved.relative_to(self.root).as_posix()
        # A file named like a flag (`-x.cbl`) is passed as `./-x.cbl`.
        return f"./{rel}" if rel.startswith("-") else rel or "."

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

    def _start(self, full: list[str]) -> subprocess.Popen[str]:
        try:
            return subprocess.Popen(
                # -P: the cwd is the analysed tree; never import Python planted there (#150).
                [*module_command("lucille.mock"), *full],
                cwd=self.root,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                # A COBOL DISPLAY of EBCDIC or binary data is not UTF-8:
                # replace what does not decode rather than fail the call.
                encoding="utf-8",
                errors="replace",
                # No API key, token or password reaches the child (or a
                # suite's own code that prints its environment).
                env=scrubbed_env(PYTHONIOENCODING="utf-8"),
                **_new_process_group(),
            )
        except OSError as exc:
            raise MockyToolError(f"lu mock could not start: {exc}") from exc

    def _run(
        self,
        command: str,
        argv: list[str],
        *,
        stdout_json: bool = False,
        report_flag: str | None = None,
        files: Sequence[tuple[str, str]] = (),
    ) -> dict[str, Any]:
        """Run ``lu mock *argv*`` in the root. With *stdout_json* the
        command prints one JSON document; with *report_flag* it writes one
        to the file that flag names. Each ``(flag, key)`` of *files* is
        another JSON file the command writes, returned under *key*."""
        _check_config_paths(self.root, argv)
        wanted = [*([(report_flag, "report")] if report_flag else []), *files]
        with tempfile.TemporaryDirectory(prefix="lucille-mock-mcp-") as tmp:
            paths = {key: Path(tmp, f"{key}.json") for _, key in wanted}
            full = list(argv)
            for flag, key in wanted:
                full += [flag, str(paths[key])]
            done = self._wait(command, self._start(full))
            written: dict[str, Any] = {}
            for key, path in paths.items():
                data = _json_file(path)
                if data is None:
                    per_suite = sorted(Path(tmp).glob(f"{key}.*.json"))
                    if per_suite:
                        collected = {
                            p.name[len(key) + 1 : -len(".json")]: _json_file(p)
                            for p in per_suite
                        }
                        data = {k: v for k, v in collected.items() if v is not None}
                written[key] = data
        result: dict[str, Any] = {
            "command": "lu mock " + " ".join(argv),
            "exit_code": done.returncode,
            "outcome": EXIT_MEANINGS.get(command, {}).get(
                done.returncode, "see output"
            ),
        }
        output = done.stdout
        if stdout_json:
            try:
                written["report"] = json.loads(done.stdout)
                output = ""
            except json.JSONDecodeError:
                written["report"] = None
        result.update({k: v for k, v in written.items() if v is not None})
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
        coverage: bool = False,
        branch_coverage: bool = False,
        trace: bool = False,
        signs: str | None = None,
    ) -> dict[str, Any]:
        """Run a .cut suite against its COBOL program (splice the mocks,
        compile, run, assert). With neither *program* nor *cut*, every .cut
        suite under the root. *coverage* adds line coverage of the original
        program (gcov), *branch_coverage* each case's paragraph, branch and
        statement coverage (under ``branch_coverage``), *trace* the
        executed path of each case."""
        argv = ["run"]
        if program:
            argv.append(self._path(program))
        if cut:
            argv += ["--cut", self._path(cut)]
        argv += _repeat("--case", cases) + _repeat("--tag", tags)
        argv += _option("--timeout", timeout or None)
        argv += _switch("--coverage", coverage) + _switch("--trace", trace)
        argv += _signs(signs)
        files = [("--branch-coverage", "branch_coverage")] if branch_coverage else []
        return self._run("run", [*argv, "--json"], stdout_json=True, files=files)

    def affected_tests(
        self,
        files: list[str] | None = None,
        since: str | None = None,
        list_only: bool = False,
    ) -> dict[str, Any]:
        """Run every .cut suite a change can break (its program, copybooks,
        USE REAL CALL programs or .cut file changed) and list the cases that
        now fail and did not at `since` (default HEAD)."""
        argv = ["affected", *self._paths(files), *_option("--since", since)]
        argv += _switch("--list", list_only)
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
        argv = ["init", self._path(program), *_option("--scenarios", scenarios)]
        argv += _option("--name", name) + _switch("--force", force)
        return self._run("init", argv)

    def lint_tests(
        self,
        program: str | None = None,
        cut: str | None = None,
        copybook_paths: list[str] | None = None,
        cases: list[str] | None = None,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Check a .cut suite against its program without compiling: every
        mocked boundary, field and paragraph it names must exist. With no
        program, every suite under the root."""
        argv = ["lint", *([self._path(program)] if program else [])]
        if cut:
            argv += ["--cut", self._path(cut)]
        argv += _repeat("--copybook-path", self._paths(copybook_paths))
        argv += _repeat("--case", cases) + _repeat("--tag", tags)
        return self._run("lint", [*argv, "--json"], stdout_json=True)

    def generate_tests(
        self,
        program: str,
        output: str | None = None,
        name: str | None = None,
        scenarios: str | None = None,
        with_data: bool = False,
        copybook_paths: list[str] | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Write a .cut skeleton for *program* (a mock for every boundary),
        without running it: init_tests also records expected values."""
        argv = ["generate", self._path(program)]
        if output:
            argv += ["-o", self._path(output, must_exist=False)]
        argv += _option("--name", name) + _option("--scenarios", scenarios)
        argv += _switch("--with-data", with_data)
        argv += _repeat("--copybook-path", self._paths(copybook_paths))
        argv += _switch("--force", force)
        return self._run("generate", [*argv, "--json"], stdout_json=True)

    def test_dependencies(
        self, program: str, copybook_paths: list[str] | None = None
    ) -> dict[str, Any]:
        """The boundaries a program has (CALLs, files, SQL, CICS, DL/I) and
        the copybooks it reads: what a suite for it must mock."""
        argv = ["dependencies", self._path(program)]
        argv += _repeat("--copybook-path", self._paths(copybook_paths))
        return self._run("dependencies", [*argv, "--json"], stdout_json=True)

    def list_suites(
        self,
        program: str | None = None,
        name: str | None = None,
        cases: bool = False,
    ) -> dict[str, Any]:
        """The .cut suites under the root (or a program's), with their
        cases when *cases* is set."""
        argv = ["suites", *([self._path(program)] if program else [])]
        argv += _option("--name", name) + _switch("--cases", cases)
        return self._run("suites", [*argv, "--json"], stdout_json=True)

    def mutate_tests(
        self,
        program: str,
        cut: str | None = None,
        copybook_paths: list[str] | None = None,
        list_only: bool = False,
        timeout: int | None = None,
    ) -> dict[str, Any]:
        """Mutation testing: change the program one operator or condition
        at a time and run the suite on each; a mutant that survives is a
        behaviour no EXPECT checks."""
        argv = ["mutate", self._path(program)]
        if cut:
            argv += ["--cut", self._path(cut)]
        argv += _repeat("--copybook-path", self._paths(copybook_paths))
        argv += _switch("--list", list_only) + _option("--timeout", timeout or None)
        return self._run(
            "mutate", argv, report_flag=None if list_only else "--json-report"
        )

    def test_report(
        self,
        program: str,
        cut: str | None = None,
        output: str | None = None,
        execute: bool = False,
        mutate: bool = False,
        copybook_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        """Write an HTML report of a program's suite: its boundaries,
        cases and (with *execute*) results and coverage, (with *mutate*)
        its mutation score."""
        argv = ["report", self._path(program)]
        if cut:
            argv += ["--cut", self._path(cut)]
        if output:
            argv += ["-o", self._path(output, must_exist=False)]
        argv += _switch("--execute", execute) + _switch("--mutate", mutate)
        argv += _repeat("--copybook-path", self._paths(copybook_paths))
        return self._run("report", argv, report_flag="--json-report")

    def carve_tests(
        self,
        program: str,
        trace: str | None = None,
        trace_dir: str | None = None,
        boundaries: str | None = None,
        output: str | None = None,
        copybook_paths: list[str] | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Carve a .cut suite from a recorded run: one case per route the
        trace took, with the boundary events it recorded as mocks."""
        argv = ["carve", self._path(program)]
        for flag, value in (
            ("--trace", trace),
            ("--trace-dir", trace_dir),
            ("--boundaries", boundaries),
        ):
            if value:
                argv += [flag, self._path(value)]
        if output:
            argv += ["-o", self._path(output, must_exist=False)]
        argv += _repeat("--copybook-path", self._paths(copybook_paths))
        argv += _switch("--force", force)
        return self._run("carve", [*argv, "--json"], stdout_json=True)

    def explain_code(self, code: str | None = None) -> dict[str, Any]:
        """What a lu mock refusal or finding code means and what to do
        about it; with no code, every code."""
        argv = ["explain", _value(code)] if code else ["explain", "--list"]
        return self._run("explain", [*argv, "--json"], stdout_json=True)

    def check_setup(self) -> dict[str, Any]:
        """Whether a COBOL toolchain (Docker or a native GnuCOBOL) is ready,
        and what is missing when not. Changes nothing."""
        return self._run("setup", ["setup", "--check", "--json"], stdout_json=True)

    # -- jobs and applications -------------------------------------------------------

    def run_job(
        self,
        jcl: str,
        data: str,
        expected: str | None = None,
        record: bool = False,
        generate_inputs: bool = False,
        src: list[str] | None = None,
        signs: str | None = None,
        allow_degraded: bool = False,
        *,
        ddl: list[str] | None = None,
        db_seed: list[str] | None = None,
        dbd: list[str] | None = None,
        psb: list[str] | None = None,
        ims_data: list[str] | None = None,
    ) -> dict[str, Any]:
        """Run one JCL job end to end on GnuCOBOL and compare its output
        datasets with *expected* (or record them there)."""
        argv = ["job", self._path(jcl), "--data", self._path(data, must_exist=False)]
        if expected:
            argv += ["--expected", self._path(expected, must_exist=False)]
        argv += _repeat("--src", self._paths(src))
        argv += _repeat("--ddl", self._paths(ddl))
        argv += _repeat("--db-seed", self._paths(db_seed))
        argv += _repeat("--dbd", self._paths(dbd))
        argv += _repeat("--psb", self._paths(psb))
        argv += _repeat("--ims-data", self._paths(ims_data))
        argv += _switch("--record", record)
        argv += _switch("--generate-inputs", generate_inputs) + _signs(signs)
        argv += _switch("--allow-degraded", allow_degraded)
        return self._run("job", argv, report_flag="--json-report")

    def app_init(
        self,
        folder: str | None = None,
        rows: int | None = None,
        seed: int | None = None,
        mocks: bool = True,
        force: bool = False,
        data: list[str] | None = None,
        mask_pii: bool = False,
        signs: str | None = None,
        *,
        ddl: list[str] | None = None,
        db_seed: list[str] | None = None,
        dbd: list[str] | None = None,
        psb: list[str] | None = None,
        ims_data: list[str] | None = None,
    ) -> dict[str, Any]:
        """Map a whole batch application (its jobs in run order, the
        datasets from outside, each program's mocks) into app.toml, and
        write the outside datasets from lucille cobol's fixture scenarios,
        or from the real files in *data* (masked with *mask_pii*)."""
        argv = ["app", "init", self._path(folder or ".")]
        argv += _option("--rows", rows) + _option("--seed", seed)
        argv += _switch("--no-mocks", not mocks) + _switch("--force", force)
        argv += _repeat("--data", self._paths(data))
        argv += _repeat("--ddl", self._paths(ddl))
        argv += _repeat("--db-seed", self._paths(db_seed))
        argv += _repeat("--dbd", self._paths(dbd))
        argv += _repeat("--psb", self._paths(psb))
        argv += _repeat("--ims-data", self._paths(ims_data))
        argv += _switch("--mask-pii", mask_pii) + _signs(signs)
        return self._run("app init", argv)

    def app_run(
        self,
        app: str | None = None,
        record: bool = False,
        jobs: list[str] | None = None,
        allow_degraded: bool = False,
    ) -> dict[str, Any]:
        """Run every job of an app.toml in order and compare each job's
        datasets with the recorded ones (or, with *record*, record them)."""
        argv = ["app", "run", self._path(app or "app.toml"), "-q"]
        argv += _switch("--record", record) + _repeat("--job", jobs)
        argv += _switch("--allow-degraded", allow_degraded)
        return self._run("app run", argv, report_flag="--json-report")

    def app_diff(
        self,
        folder: str | None = None,
        base: str | None = None,
        inputs: str | None = None,
        all_jobs: bool = False,
    ) -> dict[str, Any]:
        """Run the application's jobs a change reaches at *base* (default
        HEAD) and in the working tree, and list the datasets that differ."""
        argv = ["app", "diff", self._path(folder or ".")]
        argv += _option("--base", base)
        if inputs:
            argv += ["--inputs", self._path(inputs)]
        argv += _switch("--all-jobs", all_jobs)
        return self._run("app diff", [*argv, "--json"], stdout_json=True)

    def run_screens(
        self,
        file: str,
        copybook_paths: list[str] | None = None,
        timeout: int | None = None,
        signs: str | None = None,
        save_data: str | None = None,
    ) -> dict[str, Any]:
        """Run a .screens scenario: a CICS or IMS transaction chain driven
        screen by screen, each screen's fields checked."""
        argv = ["screens", self._path(file)]
        argv += _repeat("--copybook-path", self._paths(copybook_paths))
        argv += _option("--timeout", timeout or None) + _signs(signs)
        if save_data:
            argv += ["--save-data", self._path(save_data, must_exist=False)]
        return self._run("screens", [*argv, "--json"], stdout_json=True)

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
        argv += _option("--rows", rows) + _option("--seed", seed)
        argv += _switch("--random", random) + _switch("--force", force)
        return self._run("datasets", argv)
