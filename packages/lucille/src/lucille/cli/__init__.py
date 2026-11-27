"""The ``lucille`` command: ``lucille <language> <verb>`` plus a few shared verbs.

Each language owns its command line: ``lucille.<lang>.api.main(argv, prog)``
reads its verbs and flags and returns the exit code, and
``lucille.<lang>.api.command_help()`` lists the verbs for the help. This module
only picks the language. Exit codes follow one contract everywhere: 0 clean,
1 findings (a gate, a difference, a failed test), 2 a usage or parse error.

The language imports are static (inside each branch, to keep start-up
fast) so the Nuitka build follows them.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence

from lucille import __version__
from lucille.core import closed_stdout

#: Each language command and its one-line description, in help order.
GROUPS: dict[str, str] = {
    "cobol": "COBOL: parse, lint, analyze, check, generate",
    "jcl": "JCL: parse, analyze, show, lint, check",
    "pl1": "PL/I: parse, deps",
    "asm": "HLASM: parse, deps",
    "mock": "COBOL unit tests with mocked boundaries",
}

#: The shared verbs, in help order. ``config migrate`` and ``cache`` are
#: core's; ``mcp`` is lucille.mcp's; ``scan``, ``entry-points`` and
#: ``call-tree`` are lucille.scan's; ``floorplan`` and ``bench`` are
#: lucille.workspace's, run directly; ``ask``,
#: ``init`` and ``defs`` are lucille.workspace's and ``config`` is cobol's, all
#: run by cobol's command line (:func:`_cobol_main`).
TOP: dict[str, str] = {
    "mcp": "MCP server: the COBOL questions and the mock runners",
    "config": "Show the project configuration (lucille.toml)",
    "config migrate": "Move old config files into lucille.toml",
    "ask": "Ask a question about the code",
    "init": "Write AGENTS.md and CLAUDE.md routing for a checkout",
    "defs": "CICS CSD/BMS, DB2 DDL, IMS DBD/PSB/ACBGEN definitions",
    "scan": "Record a repository's connections in a SQLite database",
    "floorplan": "Draw an interactive map of a checkout",
    "entry-points": "List the batch jobs and transactions a scan recorded",
    "call-tree": "Map every program, copybook and file a job or transaction reaches",
    "bench": "Benchmark lucille on a checkout (speed, coverage, resolution)",
    "cache": "Per-user caches, toolchains and plugins",
    "cache info": "Where lucille keeps per-user state, and its size",
    "cache clear": "Remove the caches (--all: toolchains and plugins too)",
}

#: ``lucille jcl analyze programs`` maps steps to COBOL programs, so
#: lucille.workspace runs it, through cobol's command line (jcl cannot import
#: cobol).
JCL_PROGRAMS = ("analyze", "programs")
_JCL_PROGRAMS_HELP = "Step to COBOL program and DD map"

USAGE = """\
usage: lucille <command> [options]

Languages:
{groups}

Shared:
{top}

Run `lucille <command> --help` for a command's verbs and flags.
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
    """``lucille.cobol.api.main`` with the lucille.workspace commands in its
    parser (the questions, ``ask``, ``init``, ``defs``, ``jcl``)."""
    from lucille.cobol import api as cobol_api
    from lucille.workspace import api as workspace_api

    return cobol_api.main(argv, prog=prog, commands=workspace_api.cobol_commands())


def command_help(group: str) -> dict[str, str]:
    """``{verb words: one-line help}`` that ``lucille <group> --help`` lists."""
    if group == "cobol":
        from lucille.cobol import api as cobol_api
        from lucille.workspace import api as workspace_api

        return cobol_api.command_help(workspace_api.cobol_commands())
    if group == "jcl":
        from lucille.jcl import api as jcl_api

        helps: dict[str, str] = {}
        for words, text in jcl_api.command_help().items():
            if words == "show":
                helps[" ".join(JCL_PROGRAMS)] = _JCL_PROGRAMS_HELP
            helps[words] = text
        return helps
    if group == "pl1":
        from lucille.pl1 import api as pl1_api

        return pl1_api.command_help()
    if group == "asm":
        from lucille.asm import api as asm_api

        return asm_api.command_help()
    from lucille.mock import api as mock_api

    return mock_api.command_help()


def _print_group_help(group: str) -> None:
    print(f"usage: lucille {group} <verb> [options]\n")
    print(GROUPS[group] + "\n")
    print(_lines(list(command_help(group).items())))
    print(f"\nRun `lucille {group} <verb> --help` for a verb's flags.")


def _run_group(group: str, rest: list[str]) -> int:
    prog = f"lucille {group}"
    if group == "cobol":
        return _cobol_main(rest, prog)
    if group == "jcl":
        if tuple(rest[: len(JCL_PROGRAMS)]) == JCL_PROGRAMS:
            return _cobol_main(["jcl", *rest], "lucille")
        from lucille.jcl import api as jcl_api

        return jcl_api.main(rest, prog=prog)
    if group == "pl1":
        from lucille.pl1 import api as pl1_api

        return pl1_api.main(rest, prog=prog)
    if group == "asm":
        from lucille.asm import api as asm_api

        return asm_api.main(rest, prog=prog)
    from lucille.mock import api as mock_api

    return mock_api.main(rest, prog=prog)


def _run_top(head: str, rest: list[str]) -> int:
    if head == "mcp":
        from lucille.mcp import api as mcp_api

        return mcp_api.main(rest, "lucille mcp", prepare_process=True)
    if head == "scan":
        from lucille.scan import api as scan_api

        return scan_api.main(rest, prog="lucille scan")
    if head == "floorplan":
        from lucille.workspace import api as workspace_api

        return workspace_api.floorplan_main(rest, prog="lucille floorplan")
    if head == "bench":
        from lucille.workspace import api as workspace_api

        return workspace_api.bench_main(rest, prog="lucille bench")
    if head == "entry-points":
        from lucille.scan import api as scan_api

        return scan_api.entry_points_main(rest, prog="lucille entry-points")
    if head == "call-tree":
        from lucille.scan import api as scan_api

        return scan_api.call_tree_main(rest, prog="lucille call-tree")
    if head == "config" and rest[:1] == ["migrate"]:
        from lucille.core import config as core_config

        return core_config.migrate_command(rest[1:], "lucille config migrate")
    if head == "cache":
        from lucille.core import state

        return state.command(rest, "lucille cache")
    return _cobol_main([head, *rest], "lucille")


def main(argv: list[str] | None = None) -> int:
    """Entry point of the ``lucille`` script: run *argv* (default:
    ``sys.argv[1:]``) and return the exit code."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        _print_top_help()
        return 0 if argv else 2
    if argv[0] == "--version":
        print(f"lucille {__version__}")
        return 0
    head, rest = argv[0], argv[1:]
    if head in GROUPS:
        if not rest or rest[0] in ("-h", "--help"):
            _print_group_help(head)
            return 0 if rest else 2
        return _run_group(head, rest)
    if head in TOP:
        return _run_top(head, rest)
    print(f"lucille: unknown command {head!r} (run `lucille --help`)", file=sys.stderr)
    return 2


def run() -> None:
    """Console-script wrapper: exit with :func:`main`'s code."""
    sys.exit(closed_stdout.guard(main))
