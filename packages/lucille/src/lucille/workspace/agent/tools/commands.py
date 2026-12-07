"""``run_command``: every ``lu`` command an MCP client can run, in one tool.

The typed tools answer the questions an agent asks most, each shaped for a
model. The CLI has more (``lu scan``, ``entry-points``, ``metrics``, ``docs``,
``testdata``, ``mock screens``, ``defs``, every ``jcl analyze`` report, ...),
and one tool that runs any of them keeps the tool list short (every tool
definition is sent on every model turn) while leaving no command out.

The command runs as ``python -m lucille ARGS`` in a child process rooted at
the workspace, for the reason :mod:`.maintenance` gives: the CLI sits above
this package, so importing it would be a cycle between layers.

:data:`COMMANDS` lists what is offered and :data:`NOT_SERVED` what is not
(servers and debuggers that run until stopped);
``tests/workspace/agent/test_run_command.py`` fails when a command in
``tests/cli/golden_commands.tsv`` is in neither, so a new CLI command
cannot be left off by accident.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..envelope import Response, ToolError
from .maintenance import COMMAND_TIMEOUT, MaintenanceTools

#: Every command path ``run_command`` offers (retired aliases and command
#: groups left out: a group's own ``--help`` still runs).
COMMANDS: tuple[str, ...] = (
    "cobol parse",
    "cobol preprocess",
    "cobol tokenize",
    "cobol lint",
    "cobol deps",
    "cobol convert",
    "cobol analyze program-flow",
    "cobol analyze complexity",
    "cobol analyze io-sequence",
    "cobol analyze dynamic-calls",
    "cobol analyze language-env",
    "cobol analyze ims-dli",
    "cobol analyze data-items",
    "cobol analyze signature",
    "cobol analyze xref",
    "cobol analyze business-rules",
    "cobol analyze lineage",
    "cobol analyze diff",
    "cobol analyze brief",
    "cobol analyze callers-of",
    "cobol analyze where-from",
    "cobol analyze find-statements",
    "cobol analyze change-scope",
    "cobol analyze dataset-users",
    "cobol analyze jobs-running",
    "cobol analyze codebase-graph",
    "cobol analyze copybook-impact",
    "cobol analyze unused",
    "cobol analyze reach",
    "cobol analyze pii",
    "cobol check dclgen",
    "cobol check calls",
    "cobol check edits",
    "cobol check records",
    "cobol generate data",
    "cobol generate decode",
    "cobol generate fixtures",
    "cobol generate schema",
    "jcl parse",
    "jcl analyze steps",
    "jcl analyze procs",
    "jcl analyze detect",
    "jcl analyze metrics",
    "jcl analyze datasets",
    "jcl analyze sql",
    "jcl analyze utilities",
    "jcl analyze paths",
    "jcl analyze lineage",
    "jcl analyze programs",
    "jcl lint",
    "jcl deps",
    "pl1 parse",
    "pl1 deps",
    "pl1 tokenize",
    "asm parse",
    "asm deps",
    "mock init",
    "mock run",
    "mock generate",
    "mock lint",
    "mock suites",
    "mock affected",
    "mock explain",
    "mock dependencies",
    "mock report",
    "mock journal",
    "mock clean",
    "mock mutate",
    "mock export",
    "mock fixtures",
    "mock setup",
    "mock job",
    "mock app",
    "mock carve",
    "mock datasets",
    "mock screens",
    "mock skills",
    "config migrate",
    "ask",
    "init",
    "defs",
    "scan",
    "floorplan build",
    "floorplan describe",
    "floorplan query",
    "cache info",
    "cache clear",
    "entry-points",
    "call-tree",
    "metrics",
    "bench",
    "docs",
    "testdata",
)

#: Commands that are not offered, and why: each runs until it is stopped
#: (a server, a debugger, a CI runner), so a tool call would never answer.
NOT_SERVED: dict[str, str] = {
    "mcp": "is this server",
    "floorplan serve": "serves the map until stopped; open it with "
    "`lu floorplan serve` in a terminal",
    "mock dashboard": "serves the dashboard until stopped",
    "mock debug": "is an interactive debugger (DAP)",
    "mock runner": "polls a CI server until stopped",
}

#: Commands a typed tool answers better: shaped for a model, with
#: locations, caveats and a size budget.
PREFER: dict[str, str] = {
    "cobol analyze brief": "program_brief",
    "cobol analyze callers-of": "callers_of",
    "cobol analyze where-from": "where_from",
    "cobol analyze find-statements": "find_statements",
    "cobol analyze change-scope": "change_scope",
    "cobol analyze dataset-users": "dataset_users",
    "cobol analyze jobs-running": "jobs_running",
    "cobol analyze copybook-impact": "impact_of_change",
    "cobol analyze reach": "value_reach",
    "cobol analyze business-rules": "business_rules",
    "cobol analyze diff": "diff_programs",
    "cobol analyze unused": "unused_code",
    "cobol check edits": "check_changes",
    "cobol lint": "lint",
    "cobol generate decode": "decode_record",
    "cobol generate fixtures": "gen_fixtures",
    "ask": "ask",
    "floorplan query": "floorplan_map",
    "mock run": "run_tests",
    "mock affected": "affected_tests",
    "mock init": "init_tests",
    "mock job": "run_job",
    "mock datasets": "generate_datasets",
}

#: The first word of every command (and the flags ``lu`` itself takes).
_TOP = frozenset(
    {p.split()[0] for p in (*COMMANDS, *NOT_SERVED)} | {"--help", "-h", "--version"}
)

#: The longest run of ``--timeout_seconds`` a call may ask for.
MAX_TIMEOUT = 3600

#: Characters of stderr kept (its end: where an error is).
STDERR_CHARS = 4000


def _command_path(args: list[str]) -> str:
    """The words of *args* before its first flag or operand that name a
    command: ``cobol analyze reach`` of ``cobol analyze reach F X``."""
    words: list[str] = []
    for arg in args[:3]:
        if arg.startswith("-"):
            break
        words.append(arg)
    for n in range(len(words), 0, -1):
        path = " ".join(words[:n])
        if path in NOT_SERVED or path in COMMANDS:
            return path
    return words[0] if words else ""


def _outside(value: str, root: Path) -> bool:
    """Whether *value* reads as a path that leaves *root*: absolute, from
    the home folder, or climbing out with ``..``."""
    if not value or "\n" in value:
        return False
    if value.startswith("~"):
        return True
    candidate = Path(value)
    if not (candidate.is_absolute() or ".." in candidate.parts):
        return False
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        return True
    return not resolved.is_relative_to(root)


class CommandTools(MaintenanceTools):
    """``run_command``."""

    def _check_args(self, args: list[str]) -> str:
        """The command path of *args*, refused when it is not offered or a
        path in it leaves the root."""
        if not args:
            return ""
        if args[0] not in _TOP:
            raise ToolError(
                f"unknown command {args[0]!r}: call run_command with no "
                "args for the list"
            )
        path = _command_path(args)
        if path in NOT_SERVED:
            raise ToolError(f"lu {path} is not offered here: it {NOT_SERVED[path]}")
        root = self.workspace.root
        for arg in args:
            if arg.startswith("--"):
                values = [arg.partition("=")[2]]
            elif arg.startswith("-"):
                # -oFILE, -o=FILE: a short option's value written onto it.
                values = [arg[2:], arg[2:].removeprefix("=")]
            else:
                values = [arg]
            if any(_outside(value, root) for value in values):
                raise ToolError(
                    f"{arg!r} is outside the workspace root; name files relative to it"
                )
        return path

    def run_command(
        self, args: list[str] | None = None, timeout_seconds: int | None = None
    ) -> dict[str, Any]:
        """Run ``lu ARGS`` in the workspace root and return its exit code and
        output (parsed when it is JSON). With no args, the commands offered,
        and the typed tool to prefer for some."""
        argv = [str(a) for a in (args or [])]
        path = self._check_args(argv)
        response = Response()
        if not argv:
            return response.build(
                {
                    "commands": list(COMMANDS),
                    "prefer_tool": dict(PREFER),
                    "not_served": dict(NOT_SERVED),
                    "usage": "args [*command.split(), '--help'] shows a "
                    "command's arguments",
                }
            )
        timeout = COMMAND_TIMEOUT if timeout_seconds is None else timeout_seconds
        timeout = max(1, min(int(timeout), MAX_TIMEOUT))
        status, out, err = self._run_child(argv, [], module="lucille", timeout=timeout)
        answer: dict[str, Any] = {
            "command": "lu " + " ".join(argv),
            "exit_code": status,
        }
        if path in PREFER:
            answer["prefer_tool"] = PREFER[path]
        text = out.strip()
        parsed: Any = None
        if text[:1] in "{[" and text:
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = None
        if parsed is not None:
            answer["json"] = parsed
        else:
            answer["stdout"] = out
        if err.strip():
            tail = err[-STDERR_CHARS:]
            answer["stderr"] = tail
            if len(err) > STDERR_CHARS:
                response.truncated.append(
                    {
                        "field": "stderr",
                        "shown_chars": STDERR_CHARS,
                        "total_chars": len(err),
                    }
                )
        return response.build(answer)
