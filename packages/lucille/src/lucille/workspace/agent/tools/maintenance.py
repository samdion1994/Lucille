"""``check_changes``, ``unused_code`` and ``ask``: the edit-time commands.

Each runs the CLI subcommand of the same job (``lu cobol check edits``,
``unused``, ``ask``) in a child process rooted at the workspace, so an agent
in any MCP client gets the answer a Claude Code hook gives: what an edit
broke, what nothing uses, and the routed answer to a plain question.

Why a child process and not an import: those commands live in
:mod:`lucille.cobol.cli`, which imports this package, so importing them back
would be a cycle between layers. ``check`` also shells out to git and builds
a baseline tree, which a child process keeps out of the server's memory.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any

from lucille.cobol.api import ConfigError
from lucille.core.paths import windows_system_program
from lucille.core.selfexec import module_command

from ..envelope import Response, ToolError, clamp_limit
from ..workspace import Cancelled
from .common import BaseTools

#: Seconds one subcommand may run before the tool gives up.
COMMAND_TIMEOUT = 600

#: The ``--config <temp>/lucille.toml`` the child ``ask`` shows on each command.
_TEMP_CONFIG = re.compile(r"^lu cobol --config \S+ ")

#: Lines of ``ask`` output kept per command it runs.
ASK_MAX_LINES = 80

#: Seconds between two looks at the request's cancel flag while a child runs.
_POLL_SECONDS = 0.25

#: Seconds ``taskkill /T`` gets before the child alone is killed.
_TASKKILL_TIMEOUT = 10


def _new_process_group() -> dict[str, Any]:
    """Popen keywords that start the child in its own process group, so
    :func:`_kill_tree` reaches what it starts (``check`` runs git, ``ask``
    runs more ``lu cobol``)."""
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def _kill_tree(proc: subprocess.Popen[str]) -> None:
    """Kill *proc* and every process under it, then reap it."""
    if sys.platform == "win32":
        try:
            subprocess.run(
                [windows_system_program("taskkill"), "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
                timeout=_TASKKILL_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
        proc.kill()
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
    proc.communicate()


#: Set in a child's environment when a read-only tool started it.
READ_ONLY_ENV = "LUCILLE_READ_ONLY"


class MaintenanceTools(BaseTools):
    """``check_changes``, ``unused_code``, ``ask``."""

    # -- helpers ----------------------------------------------------------------

    def _effective_config(self) -> str:
        """The server's config as ``lucille.toml`` text (#102): copybook
        directories the guard refused are already gone, and ``callee_path``
        / ``proc_path`` keep only directories under the root, as the
        server's own tools do."""
        from lucille.cobol.api import config_to_toml

        config = self.workspace.config
        root = self.workspace.root

        def inside(entries: tuple[str, ...]) -> tuple[str, ...]:
            return tuple(p for p in entries if Path(p).resolve().is_relative_to(root))

        try:
            return config_to_toml(
                dataclasses.replace(
                    config,
                    callee_path=inside(config.callee_path),
                    proc_path=inside(config.proc_path),
                )
            )
        except ConfigError as exc:
            raise ToolError(f"the server's config cannot be passed on: {exc}") from exc

    def _dropped_caveats(self, response: Response) -> None:
        """Name the callee / PROC directories the child does not get
        (outside the root), as the server's own tools do."""
        root = self.workspace.root
        config = self.workspace.config
        for key, entries in (
            ("callee_path", config.callee_path),
            ("proc_path", config.proc_path),
        ):
            for entry in entries:
                if not Path(entry).resolve().is_relative_to(root):
                    response.caveat(
                        "incomplete-analysis",
                        f"{key} {entry} is outside the root and was not searched",
                        "programs or PROCs there count as missing",
                    )

    def _run_cli(
        self, argv: list[str], *, read_only: bool = False
    ) -> tuple[int, str, str]:
        """``(exit status, stdout, stderr)`` of ``lu cobol *argv*`` run in
        the workspace root, with the server's effective config (#102): the
        child never reads a ``lucille.toml`` itself, so ``--config`` /
        ``--no-config`` and the copybook guard hold for it too. *read_only*:
        the child reads the scan database as it is (see `_run_child`)."""
        with tempfile.TemporaryDirectory(prefix="lucille-mcp-") as scratch:
            config = Path(scratch) / "lucille.toml"
            config.write_text(self._effective_config(), encoding="utf-8")
            # Before the subcommand: `ask` ends its line with `-- QUESTION`.
            return self._run_child(argv, ["--config", str(config)], read_only=read_only)

    def _run_child(
        self,
        argv: list[str],
        flags: list[str],
        *,
        module: str = "lucille.cobol",
        timeout: int | None = None,
        read_only: bool = False,
    ) -> tuple[int, str, str]:
        """Run ``python -m *module*`` in short waits, so a cancelled
        request (#59) kills it and gives the workspace lock back at once
        (#160) instead of holding it for up to *timeout* seconds (default
        :data:`COMMAND_TIMEOUT`, read per call)."""
        if timeout is None:
            timeout = COMMAND_TIMEOUT
        name = "lu cobol" if module == "lucille.cobol" else "lu"
        try:
            proc = subprocess.Popen(
                # -P: the cwd is the analysed tree; never import Python planted there (#150).
                [*module_command(module), *flags, *argv],
                cwd=self.workspace.root,
                # Over stdio the server's stdin is the protocol channel: a
                # child reading it would eat the client's next request.
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env={
                    **os.environ,
                    "PYTHONIOENCODING": "utf-8",
                    # read_only: a command run for run_command reads the
                    # scan database as it is (`lu ask` then routes to
                    # `lu metrics --db`), never brings it up to date
                    **({READ_ONLY_ENV: "1"} if read_only else {}),
                },
                **_new_process_group(),
            )
        except OSError as exc:
            raise ToolError(f"{name} {argv[0]} could not start: {exc}") from exc
        deadline = time.monotonic() + timeout
        with proc:
            while True:
                try:
                    out, err = proc.communicate(timeout=_POLL_SECONDS)
                    break
                except subprocess.TimeoutExpired:
                    pass
                try:
                    self.workspace.check_cancelled()
                except Cancelled:
                    _kill_tree(proc)
                    raise
                if time.monotonic() >= deadline:
                    _kill_tree(proc)
                    raise ToolError(
                        f"{name} {argv[0]} ran past {timeout}s; narrow "
                        "it (name the files, or a folder)"
                    ) from None
        return proc.returncode, out, err

    def _json_of(self, argv: list[str], ok: tuple[int, ...]) -> dict[str, Any]:
        status, out, err = self._run_cli(argv)
        if status not in ok:
            raise ToolError(
                f"lu cobol {argv[0]} failed (exit {status}): "
                + (err.strip() or out.strip())[-2000:]
            )
        try:
            data = json.loads(out)
        except json.JSONDecodeError as exc:
            raise ToolError(
                f"lu cobol {argv[0]} did not answer in JSON: {out[:500]!r}"
            ) from exc
        if not isinstance(data, dict):
            raise ToolError(f"lu cobol {argv[0]} answered {type(data).__name__}")
        return data

    def _copybook_args(self) -> list[str]:
        args: list[str] = []
        for directory in self.workspace.config.copybook_path:
            # Absolute: the child runs in the root, not the server's cwd.
            args += ["--copybook-path", str(Path(directory).resolve())]
        return args

    def _rooted(self, file: str) -> str:
        """*file* as a path under the root (refused when outside it)."""
        return self.workspace.display(self.workspace.resolve(file))

    @staticmethod
    def _carry(response: Response, caveats: Any, effect: str) -> None:
        for text in caveats or []:
            response.caveat("incomplete-analysis", str(text), effect)

    # -- tools --------------------------------------------------------------------

    def check_changes(
        self,
        files: list[str] | None = None,
        since: str | None = None,
        report_all: bool = False,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Broken references an edit introduced: in each changed program,
        copybook, JCL or PROC, and in every program or job that reads a
        changed copybook or runs a changed program. Inside git only findings
        the baseline (HEAD, or the merge base with *since*) did not have are
        listed, unless *report_all*. With no *files*, what git reports
        changed."""
        argv = ["check", "--format", "json", "--fail-on", "never", "--root", "."]
        argv += self._copybook_args()
        if since:
            argv += ["--since", since]
        if report_all:
            argv.append("--all")
        if files:
            argv += ["--", *(self._rooted(f) for f in files)]
        report = self._json_of(argv, ok=(0, 3))
        response = Response()
        self._dropped_caveats(response)
        self._carry(response, report.pop("caveats", None), "findings may be missing")
        findings = list(report.get("findings") or [])
        report["findings"] = response.cap(findings, clamp_limit(limit), "findings")
        return response.build(report)

    def unused_code(
        self, path: str | None = None, limit: int | None = None
    ) -> dict[str, Any]:
        """Copybooks no program COPYs and programs nothing CALLs, LINKs,
        XCTLs or runs from a JCL step, across *path* (a folder under the
        root; default the whole root). Dead paragraphs inside one program
        are lint's / program_brief's job."""
        folder = (
            self.workspace.display(self.workspace.resolve_dir(path)) if path else "."
        )
        argv = ["unused", "--format", "json", *self._copybook_args()]
        jobs, procs = self._jcl_folders(folder)
        for directory in jobs:
            argv += ["--jcl", directory]
        for directory in procs if jobs else []:
            argv += ["--proc-path", directory]
        argv += ["--", folder]
        report = self._json_of(argv, ok=(0, 1))
        response = Response()
        self._dropped_caveats(response)
        self._carry(response, report.pop("caveats", None), "the lists may be wrong")
        _move_transaction_programs(self.workspace, folder, report, response)
        cap = clamp_limit(limit)
        for key in (
            "unused_copybooks",
            "uncalled_programs",
            "jcl_entry_points",
            "started_by_transaction",
        ):
            report[key] = response.cap(list(report.get(key) or []), cap, key)
        return response.build(report)

    def _jcl_folders(self, folder: str) -> tuple[list[str], list[str]]:
        """``(job folders, PROC folders)`` under *folder*: without the jobs
        every batch main program looks uncalled."""
        if not self.workspace.has_jcl():
            return [], []
        base = (self.workspace.root / folder).resolve()

        def parents(suffixes: tuple[str, ...]) -> set[str]:
            return {
                self.workspace.display(p.parent)
                for p in self.workspace.files_named(suffixes)
                if p.is_relative_to(base)
            }

        procs = parents((".prc", ".proc"))
        procs |= {
            self.workspace.display(p) for p in self.workspace.proc_directories()[0]
        }
        return sorted(parents((".jcl", ".job"))), sorted(procs)

    def ask(self, question: str, max_lines: int | None = None) -> dict[str, Any]:
        """Route a plain question to the command that answers it and run it:
        a field (and an input dataset) to reach, a field being widened to
        change-scope, a program's offsets or dead code, a dataset's job
        lineage. Returns each command with its output; ``ran`` is empty
        when the question names nothing this checkout declares."""
        if not question.strip():
            raise ToolError("no question given")
        keep = ASK_MAX_LINES if max_lines is None else max(0, max_lines)
        # the tool is read-only: `lu ask` must not bring the scan database
        # up to date when it routes to `lu metrics`
        status, out, err = self._run_cli(
            ["ask", "--root", ".", "--max-lines", str(keep), "--", question],
            read_only=True,
        )
        if status != 0:
            raise ToolError(f"lu ask failed (exit {status}): {err.strip()}")
        text = out.strip()
        if text.startswith("lu ask:"):
            response = Response()
            self._dropped_caveats(response)
            return response.build({"question": question, "ran": [], "note": text})
        ran = []
        for block in text.split("\n\n$ "):
            block = block.removeprefix("$ ")
            command, _, output = block.partition("\n")
            # The temporary config is gone by now: show the command without it.
            command = _TEMP_CONFIG.sub("lu cobol ", command, count=1)
            ran.append({"command": command, "output": output})
        response = Response()
        self._dropped_caveats(response)
        return response.build({"question": question, "ran": ran})


def _transaction_programs(
    workspace: Any, folder: str, response: Response
) -> dict[str, list[str]]:
    """Program name -> the CSD transactions that start it, from the CSD
    decks under *folder* (``DEFINE TRANSACTION(T) PROGRAM(P)``)."""
    from lucille.defs.api import parse_csd

    base = (workspace.root / folder).resolve()
    started: dict[str, list[str]] = {}
    for path in workspace.files_named((".csd",)):
        if not path.is_relative_to(base):
            continue
        try:
            deck = parse_csd(workspace.read_text(path))
        except Exception as exc:  # a bad deck: say so, keep the rest
            response.caveat(
                "analyzer-failed",
                f"{workspace.display(path)}: the CSD could not be read: "
                f"{type(exc).__name__}: {exc}",
                "programs its transactions start may read as uncalled",
            )
            continue
        for warning in deck.warnings:
            response.caveat(
                "incomplete-analysis",
                f"{workspace.display(path)} line {warning.get('line')}: "
                f"{warning.get('message')}",
                "a transaction it leaves out is not checked as an entry point",
            )
        for resource in deck.of_type("TRANSACTION"):
            program = str(resource.attributes.get("PROGRAM") or "").upper()
            if program:
                started.setdefault(program, []).append(resource.name.upper())
    return started


def _move_transaction_programs(
    workspace: Any, folder: str, report: dict[str, Any], response: Response
) -> None:
    """A program a CSD transaction in the checkout starts is not uncalled
    (bug hunt 1212: COACCT01, CODATE01, COPAUA0C were listed): move it to
    ``started_by_transaction`` with its transactions."""
    uncalled = list(report.get("uncalled_programs") or [])
    if not uncalled:
        return
    started = _transaction_programs(workspace, folder, response)
    if not started:
        return
    kept, moved = [], []
    for item in uncalled:
        names = {str(item.get("program_id") or "").upper()}
        # the source member is a name a CSD PROGRAM() may use too
        source = str(item.get("path") or item.get("file") or "")
        if source:
            names.add(PurePosixPath(source.replace("\\", "/")).stem.upper())
        transactions = {t for n in names - {""} for t in started.get(n, ())}
        if transactions:
            moved.append({**item, "transactions": sorted(transactions)})
        else:
            kept.append(item)
    report["uncalled_programs"] = kept
    report["started_by_transaction"] = moved
    summary = report.get("summary")
    if isinstance(summary, dict) and "uncalled_programs" in summary:
        summary["uncalled_programs"] = len(kept)
