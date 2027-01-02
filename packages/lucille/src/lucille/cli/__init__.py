"""The ``lucille`` command: ``lu <language> <verb>`` plus a few shared verbs.

Each language owns its command line: ``lucille.<lang>.api.main(argv, prog)``
reads its verbs and flags and returns the exit code, and
``lucille.<lang>.api.command_help()`` lists the verbs for the help. This module
only picks the language. Exit codes follow one contract everywhere: 0 clean,
1 findings (a gate, a difference, a failed test), 2 a usage or parse error.

The language imports sit inside each branch, to keep start-up fast.
"""

from __future__ import annotations

import sys
import textwrap
from collections.abc import Sequence

from lucille import __version__
from lucille.core import closed_stdout, interrupt, selfexec, tracing

#: Each language command and its one-line description, in help order.
GROUPS: dict[str, str] = {
    "cobol": "COBOL: parse, lint, analyze, check, generate",
    "jcl": "JCL: parse, analyze, lint, deps",
    "pl1": "PL/I: parse, deps",
    "asm": "HLASM: parse, deps",
    "mock": "COBOL unit tests with mocked boundaries",
}

#: The shared verbs, in help order. ``config migrate`` and ``cache`` are
#: core's; ``mcp`` is lucille.mcp's; ``scan``, ``entry-points``,
#: ``call-tree`` and ``metrics`` are lucille.scan's; ``floorplan``, ``docs``,
#: ``testdata``, ``field-impact``, ``pr-impact``, ``slice``, ``spec`` and
#: ``bench`` are lucille.workspace's, run directly; ``ask``,
#: ``init`` and ``defs`` are lucille.workspace's and ``config`` is cobol's, all
#: run by cobol's command line (:func:`_cobol_main`).
TOP: dict[str, str] = {
    "mcp": "MCP server: the COBOL questions and the mock runners",
    "lsp": "LSP server: editor intelligence for COBOL, JCL, PL/I and HLASM",
    "config": "Show the project configuration (lucille.toml)",
    "config migrate": "Move old config files into lucille.toml",
    "ask": "Ask a question about the code",
    "init": "Write AGENTS.md and CLAUDE.md routing for a checkout",
    "defs": "CICS CSD/BMS, DB2 DDL, IMS DBD/PSB/ACBGEN definitions",
    "scan": "Record a repository's connections in a SQLite database",
    "floorplan": "Draw an interactive map of a checkout",
    "entry-points": "List the batch jobs and transactions of a checkout",
    "call-tree": "Map every program, copybook and file a job or transaction reaches",
    "metrics": "Risk, blast radius, size and test status of a checkout or one item",
    "docs": "Write Markdown pages for every program and job of a checkout",
    "testdata": "Generate input files for a checkout's batch programs, for z/OS",
    "field-impact": "Check what breaks when a COBOL field or copybook changes",
    "pr-impact": "Score pull-request risk, rule diffs, and mock coverage",
    "slice": "Rank extraction candidates and generate OpenAPI contracts",
    "spec": "Generate functional specs and decision tables from code",
    "bench": "Benchmark lucille on a checkout (speed, coverage, resolution)",
    "cache": "Per-user caches, toolchains and plugins",
    "cache info": "Where lucille keeps per-user state, and its size",
    "cache clear": "Remove the caches (--all: toolchains and plugins too)",
}

#: ``lu jcl analyze programs`` maps steps to COBOL programs, so
#: lucille.workspace runs it, through cobol's command line (jcl cannot import
#: cobol).
JCL_PROGRAMS = ("analyze", "programs")
_JCL_PROGRAMS_HELP = "Step to COBOL program and DD map"

#: Command paths another command now covers, and the spelling to use. They
#: still run as before (``tests/cli/golden_commands.tsv`` pins them), but no
#: help lists them and each use says on stderr what replaced it. cobol's are
#: hidden by ``lucille.cobol.cli.verbs.RETIRED`` too, for its own help.
RETIRED: dict[str, str] = {
    "jcl show": "lu jcl analyze",
    "jcl check syntax": "lu jcl analyze FILE --validate",
    "jcl check": "lu jcl analyze FILE --validate",
    "asm lint": "",
    "asm analyze": "",
    "cobol analyze dead-code": "lu cobol analyze unused FILE --inside",
    "cobol analyze unused-variables": "lu cobol analyze unused FILE --inside",
    "cobol analyze redundancy": "lu cobol analyze unused FILE --inside",
    "cobol analyze slice": (
        "lu cobol analyze where-from FIELD FILE --statements"
        " (what the field feeds: lu cobol analyze reach)"
    ),
    "cobol analyze field-impact": (
        "lu cobol analyze reach --all-paths"
        " (where a value comes from: lu cobol analyze where-from)"
    ),
    "cobol analyze le-info": "lu cobol analyze language-env --lookup",
    "cobol check recursion": "lu cobol lint FILE --rule recursion-check",
    "cobol check move-types": "lu cobol lint FILE --rule move-type-check",
    "cobol check linkage": "lu cobol lint FILE --rule linkage-check",
    "cobol check sql-cics": "lu cobol lint FILE --rule sql-cics-check",
    "cobol check widen": "lu cobol analyze change-scope FIELD --to PIC",
    "mock doctor": "lu mock setup --check",
    "mock collect": "lu mock suites --cases",
}


def _retired(argv: Sequence[str]) -> str | None:
    """The longest :data:`RETIRED` path that starts *argv*."""
    for n in (3, 2):
        path = " ".join(argv[:n])
        if len(argv) >= n and path in RETIRED:
            return path
    return None


def _is_flag_prefix(flag: str, full: str) -> bool:
    """Whether *flag* is an argparse-accepted long-option prefix of *full*."""
    return len(flag) >= 3 and full.startswith(flag)


def _wants_json(rest: Sequence[str]) -> bool:
    """Whether *rest* asks for JSON output (``--json``, ``--format json`` or
    ``--format=json``, including argparse-accepted long-option abbreviations),
    without mistaking a file named ``json``."""
    for i, arg in enumerate(rest):
        if arg == "--":
            break
        flag, eq, val = arg.partition("=")
        low_flag = flag.lower()
        if not eq and _is_flag_prefix(low_flag, "--json"):
            return True
        if _is_flag_prefix(low_flag, "--format"):
            chosen = val if eq else (rest[i + 1] if i + 1 < len(rest) else "")
            if chosen.lower() == "json":
                return True
    return False


def _say_retired(argv: Sequence[str]) -> None:
    """One stderr line naming the spelling that replaced a retired command.

    Nothing for ``--help``, nor for a hook or JSON caller (``--hook``,
    ``--json``, ``--format json``), whose output a program reads."""
    path = _retired(argv)
    if path is None or not RETIRED[path]:
        return
    rest = list(argv[len(path.split()) :])
    quiet = {"-h", "--help", "--hook", "--boundaries"}
    if quiet & set(rest) or _wants_json(rest):
        return
    print(
        f"lu: `lu {path}` is now `{RETIRED[path]}`; the old name still works.",
        file=sys.stderr,
    )


USAGE = """\
usage: lu <command> [options]

Languages:
{groups}

Shared:
{top}

Run `lu <command> --help` for a command's verbs and flags.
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

    return cobol_api.main(
        argv,
        prog=prog,
        commands=workspace_api.cobol_commands(),
        stored_graph_parts=workspace_api.stored_graph_parts,
    )


def command_help(group: str) -> dict[str, str]:
    """``{verb words: one-line help}`` that ``lu <group> --help`` lists."""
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
        return _listed(group, helps)
    if group == "pl1":
        from lucille.pl1 import api as pl1_api

        return pl1_api.command_help()
    if group == "asm":
        from lucille.asm import api as asm_api

        return _listed(group, asm_api.command_help())
    from lucille.mock import api as mock_api

    return _listed(group, mock_api.command_help())


def _listed(group: str, helps: dict[str, str]) -> dict[str, str]:
    """*helps* without the :data:`RETIRED` commands of *group*."""
    return {
        words: text
        for words, text in helps.items()
        if f"{group} {words}" not in RETIRED
    }


def _print_group_help(group: str) -> None:
    print(f"usage: lu {group} <verb> [options]\n")
    print(GROUPS[group] + "\n")
    print(_lines(list(command_help(group).items())))
    if group == "mock":
        from lucille.mock import api as mock_api

        more = ", ".join(mock_api.more_commands())
        print("\n" + textwrap.fill(f"More: {more}.", 79, subsequent_indent="  "))
    print(f"\nRun `lu {group} <verb> --help` for a verb's flags.")


def _run_group(group: str, rest: list[str]) -> int:
    prog = f"lu {group}"
    if group == "cobol":
        return _cobol_main(rest, prog)
    if group == "jcl":
        if (
            len(rest) >= 3
            and rest[0] == "analyze"
            and rest[2] == "programs"
            and not rest[1].startswith("-")
        ):
            # ``analyze FILE programs``, the word order ``analyze FILE
            # utilities`` takes too (a lower-case word names no step).
            rest = ["analyze", "programs", rest[1], *rest[3:]]
        if tuple(rest[: len(JCL_PROGRAMS)]) == JCL_PROGRAMS:
            return _cobol_main(["jcl", *rest], "lu")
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


_WORKSPACE_TOP = frozenset(
    {
        "floorplan",
        "docs",
        "testdata",
        "field-impact",
        "pr-impact",
        "slice",
        "spec",
        "bench",
        "lsp",
    }
)


def _run_workspace(head: str, rest: list[str]) -> int:
    from lucille.workspace import api as workspace_api

    dispatch = {
        "floorplan": workspace_api.floorplan_main,
        "docs": workspace_api.docs_main,
        "testdata": workspace_api.testdata_main,
        "field-impact": workspace_api.field_impact_main,
        "pr-impact": workspace_api.pr_impact_main,
        "slice": workspace_api.slice_main,
        "spec": workspace_api.spec_main,
        "bench": workspace_api.bench_main,
        "lsp": workspace_api.lsp_main,
    }
    return dispatch[head](rest, f"lu {head}")


def _run_top(head: str, rest: list[str]) -> int:
    if head == "mcp":
        from lucille.mcp import api as mcp_api

        return mcp_api.main(rest, "lu mcp", prepare_process=True)
    if head == "scan":
        from lucille.scan import api as scan_api

        return scan_api.main(rest, prog="lu scan")
    if head in _WORKSPACE_TOP:
        return _run_workspace(head, rest)
    if head == "entry-points":
        from lucille.scan import api as scan_api

        return scan_api.entry_points_main(rest, prog="lu entry-points")
    if head == "call-tree":
        from lucille.scan import api as scan_api

        return scan_api.call_tree_main(rest, prog="lu call-tree")
    if head == "metrics":
        from lucille.scan import api as scan_api

        return scan_api.metrics_main(rest, prog="lu metrics")
    if head == "config" and rest[:1] == ["migrate"]:
        from lucille.core import config as core_config

        return core_config.migrate_command(rest[1:], "lu config migrate")
    if head == "cache":
        from lucille.core import state

        return state.command(rest, "lu cache")
    return _cobol_main([head, *rest], "lu")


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
        _say_retired(argv)
        return _run_group(head, rest)
    if " " not in head and head in TOP:
        return _run_top(head, rest)
    print(f"lu: unknown command {head!r} (run `lu --help`)", file=sys.stderr)
    return 2


def run() -> None:
    """Console-script wrapper: exit with :func:`main`'s code (130 after
    Ctrl+C, 128 + the signal after SIGTERM or SIGHUP: ``lucille.core.interrupt``)."""
    # the standalone binary started as a child of itself (core.selfexec)
    selfexec.run_module_if_asked()
    # a child command of ``lu scan -v`` logs where it is on stderr (#203)
    tracing.from_env()
    sys.exit(interrupt.guard(lambda: closed_stdout.guard(main)))
