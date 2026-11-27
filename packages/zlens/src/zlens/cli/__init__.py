"""The ``zlens`` command: ``zlens <language> <verb>`` plus a few shared verbs.

Each language owns its command line: ``zlens.<lang>.api.main(argv, prog)``
reads its verbs and flags and returns the exit code, and
``zlens.<lang>.api.command_help()`` lists the verbs for the help. This module
only picks the language. Exit codes follow one contract everywhere: 0 clean,
1 findings (a gate, a difference, a failed test), 2 a usage or parse error.

The language imports are static (inside each branch, to keep start-up
fast) so the Nuitka build follows them.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence

from zlens import __version__
from zlens.core import closed_stdout

#: Each language command and its one-line description, in help order.
GROUPS: dict[str, str] = {
    "cobol": "COBOL: parse, lint, analyze, check, generate",
    "jcl": "JCL: parse, analyze, show, lint, check",
    "pl1": "PL/I: parse, deps",
    "asm": "HLASM: parse, deps",
    "mock": "COBOL unit tests with mocked boundaries",
}

#: The shared verbs, in help order. ``config migrate`` and ``cache`` are
#: core's; ``mcp`` is zlens.mcp's; ``scan``, ``entry-points`` and
#: ``call-tree`` are zlens.scan's; ``floorplan`` and ``bench`` are
#: zlens.workspace's, run directly; ``ask``,
#: ``init`` and ``defs`` are zlens.workspace's and ``config`` is cobol's, all
#: run by cobol's command line (:func:`_cobol_main`).
TOP: dict[str, str] = {
    "mcp": "MCP server: the COBOL questions and the mock runners",
    "config": "Show the project configuration (zlens.toml)",
    "config migrate": "Move old config files into zlens.toml",
    "ask": "Ask a question about the code",
    "init": "Write AGENTS.md and CLAUDE.md routing for a checkout",
    "defs": "CICS CSD/BMS, DB2 DDL, IMS DBD/PSB/ACBGEN definitions",
    "scan": "Record a repository's connections in a SQLite database",
    "floorplan": "Draw an interactive map of a checkout",
    "entry-points": "List the batch jobs and transactions a scan recorded",
    "call-tree": "Map every program, copybook and file a job or transaction reaches",
    "bench": "Benchmark zlens on a checkout (speed, coverage, resolution)",
    "cache": "Per-user caches, toolchains and plugins",
    "cache info": "Where zlens keeps per-user state, and its size",
    "cache clear": "Remove the caches (--all: toolchains and plugins too)",
}

#: ``zlens jcl analyze programs`` maps steps to COBOL programs, so
#: zlens.workspace runs it, through cobol's command line (jcl cannot import
#: cobol).
JCL_PROGRAMS = ("analyze", "programs")
_JCL_PROGRAMS_HELP = "Step to COBOL program and DD map"

USAGE = """\
usage: zlens <command> [options]

Languages:
{groups}

Shared:
{top}

Run `zlens <command> --help` for a command's verbs and flags.
"""


def _lines(items: Sequence[tuple[str, str]]) -> str:
    width = max(len(name) for name, _ in items)
    return "\n".join(f"  {name:<{width}}  {text}" for name, text in items)


def _print_top_help() -> None:
    print(
        USAGE.format(
            groups=_lines(list(GROUPS.items())), top=_lines(list(TOP.items()))
        ),
        end="",
    )


def _cobol_main(argv: list[str], prog: str) -> int:
    """``zlens.cobol.api.main`` with the zlens.workspace commands in its
    parser (the questions, ``ask``, ``init``, ``defs``, ``jcl``)."""
    from zlens.cobol import api as cobol_api
    from zlens.workspace import api as workspace_api

    return cobol_api.main(argv, prog=prog, commands=workspace_api.cobol_commands())


def command_help(group: str) -> dict[str, str]:
    """``{verb words: one-line help}`` that ``zlens <group> --help`` lists."""
    if group == "cobol":
        from zlens.cobol import api as cobol_api
        from zlens.workspace import api as workspace_api

        return cobol_api.command_help(workspace_api.cobol_commands())
    if group == "jcl":
        from zlens.jcl import api as jcl_api

        helps: dict[str, str] = {}
        for words, text in jcl_api.command_help().items():
            if words == "show":
                helps[" ".join(JCL_PROGRAMS)] = _JCL_PROGRAMS_HELP
            helps[words] = text
        return helps
    if group == "pl1":
        from zlens.pl1 import api as pl1_api

        return pl1_api.command_help()
    if group == "asm":
        from zlens.asm import api as asm_api

        return asm_api.command_help()
    from zlens.mock import api as mock_api

    return mock_api.command_help()


def _print_group_help(group: str) -> None:
    print(f"usage: zlens {group} <verb> [options]\n")
    print(GROUPS[group] + "\n")
    print(_lines(list(command_help(group).items())))
    print(f"\nRun `zlens {group} <verb> --help` for a verb's flags.")


def _run_group(group: str, rest: list[str]) -> int:
    prog = f"zlens {group}"
    if group == "cobol":
        return _cobol_main(rest, prog)
    if group == "jcl":
        if tuple(rest[: len(JCL_PROGRAMS)]) == JCL_PROGRAMS:
            return _cobol_main(["jcl", *rest], "zlens")
        from zlens.jcl import api as jcl_api

        return jcl_api.main(rest, prog=prog)
    if group == "pl1":
        from zlens.pl1 import api as pl1_api

        return pl1_api.main(rest, prog=prog)
    if group == "asm":
        from zlens.asm import api as asm_api

        return asm_api.main(rest, prog=prog)
    from zlens.mock import api as mock_api

    return mock_api.main(rest, prog=prog)


def _run_top(head: str, rest: list[str]) -> int:
    if head == "mcp":
        from zlens.mcp import api as mcp_api

        return mcp_api.main(rest, "zlens mcp", prepare_process=True)
    if head == "scan":
        from zlens.scan import api as scan_api

        return scan_api.main(rest, prog="zlens scan")
    if head == "floorplan":
        from zlens.workspace import api as workspace_api

        return workspace_api.floorplan_main(rest, prog="zlens floorplan")
    if head == "bench":
        from zlens.workspace import api as workspace_api

        return workspace_api.bench_main(rest, prog="zlens bench")
    if head == "entry-points":
        from zlens.scan import api as scan_api

        return scan_api.entry_points_main(rest, prog="zlens entry-points")
    if head == "call-tree":
        from zlens.scan import api as scan_api

        return scan_api.call_tree_main(rest, prog="zlens call-tree")
    if head == "config" and rest[:1] == ["migrate"]:
        from zlens.core import config as core_config

        return core_config.migrate_command(rest[1:], "zlens config migrate")
    if head == "cache":
        from zlens.core import state

        return state.command(rest, "zlens cache")
    return _cobol_main([head, *rest], "zlens")


def main(argv: list[str] | None = None) -> int:
    """Entry point of the ``zlens`` script: run *argv* (default:
    ``sys.argv[1:]``) and return the exit code."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        _print_top_help()
        return 0 if argv else 2
    if argv[0] == "--version":
        print(f"zlens {__version__}")
        return 0
    head, rest = argv[0], argv[1:]
    if head in GROUPS:
        if not rest or rest[0] in ("-h", "--help"):
            _print_group_help(head)
            return 0 if rest else 2
        return _run_group(head, rest)
    if head in TOP:
        return _run_top(head, rest)
    print(f"zlens: unknown command {head!r} (run `zlens --help`)", file=sys.stderr)
    return 2


def run() -> None:
    """Console-script wrapper: exit with :func:`main`'s code."""
    sys.exit(closed_stdout.guard(main))
