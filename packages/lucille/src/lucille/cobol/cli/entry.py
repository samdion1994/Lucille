"""``lu cobol`` as a function: :func:`main` (``lucille.cobol.api.main``)
takes the shared verb words (:mod:`.verbs`) and returns the exit code, and
:func:`command_help` lists them for the ``lucille`` help."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Mapping
from functools import partial
from typing import TYPE_CHECKING, Any

from lucille.core.exit_codes import USAGE

from . import _help, verbs

if TYPE_CHECKING:
    from .parse import CommandBuilder

PROG = "lu cobol"


def _exit_code(call: Callable[[], int | None]) -> int:
    """Run *call*, turning ``sys.exit()`` into a return value."""
    try:
        code = call()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 2)
    return 0 if code is None else int(code)


def _lines(items: list[tuple[str, str]]) -> str:
    width = max(len(name) for name, _ in items)
    return "\n".join(f"  {name:<{width}}  {text}" for name, text in items)


def _subcommand_helps(parser: argparse.ArgumentParser) -> dict[str, str]:
    helps: dict[str, str] = {}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for choice in action._choices_actions:
                helps[choice.dest] = choice.help or ""
    return helps


def command_help(
    commands: Mapping[str, CommandBuilder] | None = None,
) -> dict[str, str]:
    """``{verb words: one-line help}`` of every verb ``lu cobol`` lists
    (not the hidden ones, nor ``config``/``ask``/``init``/``defs``, which are
    ``lucille`` verbs of their own). *commands* fills the parser's slots
    (:data:`~lucille.cobol.cli.parse.COMMAND_SLOTS`) as for :func:`main`."""
    from .parse import _build_parser

    helps = _subcommand_helps(_build_parser(commands=commands))
    return {
        " ".join(v.words): v.help or helps.get(v.command, "")
        for v in verbs.VERBS
        if not v.hidden and not v.top_level
    }


def _print_help(prog: str, commands: Mapping[str, CommandBuilder] | None) -> None:
    print(f"usage: {prog} <verb> [options]\n")
    print(verbs.DESCRIPTION + "\n")
    print(_help.ANALYZE_COMMON_QUESTIONS)
    print(_lines(list(command_help(commands).items())))
    print(f"\nRun `{prog} <verb> --help` for a verb's flags.")


def _print_analyze_help(
    prog: str, commands: Mapping[str, CommandBuilder] | None
) -> None:
    print(f"usage: {prog} analyze [NAME] [options]\n")
    print(_help.ANALYZE_COMMON_QUESTIONS)
    print("Analyzers (or omit NAME to run the health report on a file):")
    print(_lines(list(_group_verbs("analyze", commands).items())))
    print(f"\nRun `{prog} analyze <NAME> --help` for an analyzer's flags.")


def _group_verbs(
    word: str, commands: Mapping[str, CommandBuilder] | None
) -> dict[str, str]:
    """The listed verbs whose first word is *word* and that have more words
    (``check`` -> ``check recursion``, ...): empty when *word* is no group."""
    return {
        name: text
        for name, text in command_help(commands).items()
        if name.split()[0] == word and " " in name
    }


def _group(
    argv: list[str], prog: str, commands: Mapping[str, CommandBuilder] | None
) -> int | None:
    """``check`` / ``generate`` alone or with ``--help``: the verbs under it
    (exit 0 for ``--help``, 2 otherwise); None when *argv* names no group."""
    group = _group_verbs(argv[0], commands)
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
    print(f"usage: {prog} {argv[0]} <verb> [options]\n")
    print(_lines(list(group.items())))
    print(f"\nRun `{prog} {argv[0]} <verb> --help` for a verb's flags.")
    return 0 if rest else USAGE


def main(
    argv: list[str],
    prog: str = PROG,
    commands: Mapping[str, CommandBuilder] | None = None,
    stored_graph_parts: Callable[..., dict[str, Any]] | None = None,
) -> int:
    """Run ``lu cobol`` with *argv* (the words after *prog*) and return
    its exit code. A verb's usage line reads ``{prog} {verb words}``; the
    ``lucille`` verbs (``config``, ``ask``, ``init``, ``defs``) are reached with
    ``prog="lu"``. *commands* are the builders of the commands cobol's
    parser holds a slot for (:func:`lucille.workspace.api.cobol_commands`);
    None loads them from ``lucille.workspace`` by name."""
    argv = list(argv)
    if not argv or argv[0] in ("-h", "--help"):
        _print_help(prog, commands)
        return 0 if argv else USAGE
    if argv == ["analyze"] or (
        len(argv) == 2 and argv[0] == "analyze" and argv[1] in ("-h", "--help")
    ):
        _print_analyze_help(prog, commands)
        return 0 if len(argv) == 2 else USAGE
    found = verbs.match(argv)
    if found is None:
        group = _group(argv, prog, commands)
        if group is not None:
            return group
        print(
            f"{prog}: unknown verb {argv[0]!r} (run `{prog} --help`)",
            file=sys.stderr,
        )
        return USAGE
    verb, rest = found
    verb_prog = f"{prog} {' '.join(verb.words)}"
    if verb.command == verbs.DEPS:
        from .commands.deps import run_deps

        return _exit_code(lambda: run_deps(rest, verb_prog))
    from .commands.codebase import (
        get_stored_graph_parts_loader,
        set_stored_graph_parts_loader,
    )
    from .parse import _build_parser, _slots, run

    previous_loader = get_stored_graph_parts_loader()
    if stored_graph_parts is not None:
        set_stored_graph_parts_loader(stored_graph_parts)
    try:
        slots = _slots(commands)
        command = verbs.command_argv(verb, rest, partial(_build_parser, commands=slots))
        return _exit_code(lambda: run(command, {command[0]: verb_prog}, slots))
    finally:
        if stored_graph_parts is not None:
            set_stored_graph_parts_loader(previous_loader)
