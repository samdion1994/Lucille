"""The ``lucille jcl`` command line: one entry point for every verb.

:func:`main` reads the shared verb words itself (``parse``, ``analyze
[NAME]``, ``show``, ``lint``, ``check syntax``, ``deps``) and hands the rest to
the command behind them, which takes its flags and ``FILE`` in any order.
It returns the exit code and never raises ``SystemExit``: 0 clean, 1
findings, 2 a usage, file or parse error.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from lucille import __version__
from lucille.core.exit_codes import OK, USAGE


@dataclass(frozen=True)
class _Verb:
    words: tuple[str, ...]
    help: str
    #: Query words put before the ones after FILE (``analyze steps`` ->
    #: ``steps``), and flags added, for a ``FILE [QUERY]`` verb.
    query: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()
    #: Another command line than ``FILE [QUERY]``: ``lint`` or ``deps``.
    command: str | None = None


def _v(
    words: str,
    help: str,
    query: str = "",
    flags: tuple[str, ...] = (),
    command: str | None = None,
) -> _Verb:
    return _Verb(tuple(words.split()), help, tuple(query.split()), flags, command)


#: Every verb, its one-line help, and what it runs. The order is the help's.
VERBS: tuple[_Verb, ...] = (
    _v("parse", "Parse JCL to JSON (--json-schema: the schema)", flags=("--json",)),
    _v("analyze", "Job summary; analyze NAME runs one analysis"),
    _v("analyze steps", "Steps and programs", "steps"),
    _v("analyze procs", "PROCs used (--list-available)", "procs"),
    _v("analyze detect", "Detect the file type", "detect"),
    _v("analyze metrics", "Size and complexity metrics", "metrics"),
    _v("analyze datasets", "Datasets read and written", "datasets"),
    _v("analyze sql", "SQL usage", "sql"),
    _v("analyze utilities", "Utility steps (SORT, IDCAMS, ...)", "analyze"),
    _v("analyze paths", "Return-code paths", "paths"),
    _v("analyze lineage", "Cross-job dataset lineage of a DIR", "lineage"),
    _v("show", "One STEP, STEP.DD or DD of a job"),
    _v("lint", "Lint files and directories (--list-rules)", command="lint"),
    _v("check syntax", "Validate files or a directory", flags=("--validate",)),
    _v("deps", "Programs and PROCs the job runs", command="deps"),
)

GROUP_HELP = "JCL: parse, analyze, show, lint, check"


def command_help() -> dict[str, str]:
    """``{verb words: one-line help}`` for every verb :func:`main` takes."""
    return {" ".join(v.words): v.help for v in VERBS}


def _match(argv: Sequence[str]) -> _Verb | None:
    """The verb with the most words that starts *argv*."""
    best: _Verb | None = None
    for verb in VERBS:
        n = len(verb.words)
        if tuple(argv[:n]) == verb.words and (best is None or n > len(best.words)):
            best = verb
    return best


def _print_help(prog: str) -> None:
    helps = command_help()
    width = max(len(name) for name in helps)
    print(f"usage: {prog} <verb> [options]\n")
    print(GROUP_HELP + "\n")
    for name, text in helps.items():
        print(f"  {name:<{width}}  {text}")
    print(f"\nRun `{prog} <verb> --help` for a verb's flags.")


def _lint(argv: list[str], prog: str) -> int:
    if "--list-rules" in argv:
        from .cli import _cmd_lint_list

        return _cmd_lint_list()
    from .checks import lint_main

    return lint_main(argv, prog=prog)


def _deps(argv: list[str], prog: str) -> int:
    from .deps import deps_main

    return deps_main(argv, prog)


_COMMANDS: dict[str, Callable[[list[str], str], int]] = {"lint": _lint, "deps": _deps}


def _group(argv: list[str], prog: str) -> int | None:
    """A first word that only starts longer verbs (``check``), alone or with
    ``--help``: the verbs under it (exit 0 for ``--help``, 2 otherwise); None
    when *argv* names no group."""
    group = {
        name: text
        for name, text in command_help().items()
        if name.split()[0] == argv[0] and " " in name
    }
    if not group:
        return None
    rest = argv[1:]
    if rest and rest[0] not in ("-h", "--help"):
        print(
            f"{prog}: unknown verb {' '.join(argv[:2])!r} "
            f"(run `{prog} {argv[0]} --help`)",
            file=sys.stderr,
        )
        return USAGE
    width = max(len(name) for name in group)
    print(f"usage: {prog} {argv[0]} <verb> [options]\n")
    for name, text in group.items():
        print(f"  {name:<{width}}  {text}")
    print(f"\nRun `{prog} {argv[0]} <verb> --help` for a verb's flags.")
    return OK if rest else USAGE


def _run(argv: list[str], prog: str) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        _print_help(prog)
        return OK if argv else USAGE
    if argv[0] == "--version":
        print(f"{prog} {__version__}")
        return OK
    verb = _match(argv)
    if verb is None:
        group = _group(argv, prog)
        if group is not None:
            return group
        print(
            f"{prog}: unknown verb {argv[0]!r} (run `{prog} --help`)", file=sys.stderr
        )
        return USAGE
    rest = argv[len(verb.words) :]
    verb_prog = f"{prog} {' '.join(verb.words)}"
    if verb.command is not None:
        return _COMMANDS[verb.command](rest, verb_prog)
    from .cli import run_query

    return run_query(rest, verb_prog, verb.query, verb.flags)


def main(argv: Sequence[str] | None = None, prog: str = "lucille jcl") -> int:
    """Run ``lucille jcl`` with *argv* (default: ``sys.argv[1:]``); *prog* is the
    command name usage lines print. Returns the exit code."""
    try:
        return _run(list(sys.argv[1:] if argv is None else argv), prog)
    except SystemExit as exc:
        if exc.code is None:
            return OK
        return exc.code if isinstance(exc.code, int) else USAGE


__all__ = ["GROUP_HELP", "VERBS", "command_help", "main"]
