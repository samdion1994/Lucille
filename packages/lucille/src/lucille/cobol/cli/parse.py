"""The `lu cobol` entry point: builds the top-level parser and dispatches
to the subcommands in `cli/commands/`."""

from __future__ import annotations

import argparse
import importlib
import os
import sys
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import Any, NoReturn

from ...core import closed_stdout, interrupt, preprocessors
from ..config import ConfigError, ProjectConfig, load_project_config
from . import _format, _help, _project_config, verbs
from ._common import _fail
from .commands.analyze import (
    _add_analyzer,
    _build_business_rules_parser,
    _build_le_info_parser,
    _build_program_flow_parser,
    _build_redundancy_parser,
    _build_unused_variables_parser,
)
from .commands.check import _build_check_parser
from .commands.chunks import _build_chunks_parser
from .commands.codebase import (
    _build_call_check_parser,
    _build_codebase_graph_parser,
    _build_copybook_impact_parser,
    _build_diff_parser,
    _build_scan_parser,
    _build_unused_parser,
)
from .commands.data import (
    _build_compare_parser,
    _build_convert_parser,
    _build_decode_parser,
    _build_gen_data_parser,
    _build_gen_fixtures_parser,
    _build_schema_parser,
    _compare_fail,
)
from .commands.format import _build_format_parser
from .commands.lineage import (
    _build_field_impact_parser,
    _build_lineage_parser,
    _build_reach_parser,
    _build_widen_check_parser,
)
from .commands.lint import _build_lint_parser
from .commands.project import _build_config_parser
from .commands.rename import _build_rename_parser
from .commands.source import (
    _build_batch_parser,
    _build_expand_parser,
    _build_parse_parser,
    _build_preprocess_parser,
    _build_tokenize_parser,
)

_SUBCOMMANDS = frozenset(
    {
        "parse",
        "batch",
        "tokenize",
        "preprocess",
        "expand",
        "format",
        "gen-data",
        "gen-fixtures",
        "gen-schema",
        "decode",
        "compare",
        "convert",
        "dclgen-check",
        "analyze",
        "lint",
        "rename",
        "dead-code",
        "unused-variables",
        "program-flow",
        "recursion-check",
        "complexity",
        "health",
        "redundancy",
        "scan",
        "io-sequence",
        "move-type-check",
        "linkage-check",
        "language-env",
        "ims-dli",
        "data-items",
        "le-info",
        "program-signature",
        "xref",
        "chunks",
        "diff",
        "codebase-graph",
        "copybook-impact",
        "call-check",
        "check",
        "unused",
        "sql-cics-check",
        "pii",
        "business-rules",
        "lineage",
        "field-impact",
        "reach",
        "widen-check",
        "jcl",
        "defs",
        "config",
        "ask",
        "init",
        *_project_config.WORKSPACE_COMMANDS,
    }
)


# -- Top-level parser with subcommands ----------------------------------------

#: The program name in usage and help lines.
PROG = "lu cobol"
#: Usage names of subcommands for :func:`main`
#: (``{"dead-code": "lu cobol analyze unused --inside"}``), so a help screen shows
#: the command the user typed. The ``lucille`` controller sets it around a call;
#: :func:`lucille.cobol.api.main` passes the names to :func:`run` instead.
PROG_NAMES: dict[str, str] = {}


def _apply_prog_names(
    parser: argparse.ArgumentParser, prog_names: Mapping[str, str]
) -> None:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                if name in prog_names:
                    sub.prog = prog_names[name]


#: A subparser builder another package adds to this parser.
CommandBuilder = Callable[[_help.Subparsers], None]

#: The places in this parser that ``lucille.workspace`` fills
#: (:func:`lucille.workspace.api.cobol_commands`): the question commands,
#: ``jcl`` (``lu jcl analyze programs``), ``defs``, ``ask`` and ``init``.
#: cobol keeps their names (verbs, help groups, output formats, the
#: ``lucille.toml`` rules) but not their code: they compose COBOL with the other
#: languages, and cobol sits below the workspace layer.
COMMAND_SLOTS = ("questions", "jcl", "defs", "ask", "init")


def _default_commands() -> Mapping[str, CommandBuilder]:
    """The slot builders when the caller gave none (``python -m lucille.cobol``,
    which the agent tools and ``lu ask`` run as a child, or a direct call
    of :func:`lucille.cobol.api.main`): loaded by name, because cobol may not
    import ``lucille.workspace``. The ``lucille`` controller passes them, so the
    import graph of the ``lucille`` command shows the dependency."""
    workspace_api = importlib.import_module("lucille.workspace.api")
    commands: Mapping[str, CommandBuilder] = workspace_api.cobol_commands()
    return commands


def _slots(
    commands: Mapping[str, CommandBuilder] | None,
) -> Mapping[str, CommandBuilder]:
    """*commands*, or :func:`_default_commands` when None. A mapping that
    leaves a slot empty is refused: cobol's tables still name that slot's
    commands, so they would fail as "invalid choice" with an empty help."""
    if commands is None:
        return _default_commands()
    missing = [slot for slot in COMMAND_SLOTS if slot not in commands]
    if missing:
        raise ValueError(f"commands is missing the slot(s) {', '.join(missing)}")
    return commands


def _build_parser(
    prog_names: Mapping[str, str] | None = None,
    commands: Mapping[str, CommandBuilder] | None = None,
) -> argparse.ArgumentParser:
    from .._version import __version__

    parser = _help.TopLevelParser(
        prog=PROG,
        usage=f"{PROG} <command> [options] FILE ...",
        description="Parse, tokenize, preprocess, and analyze COBOL source files.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    # Declared for --help only. main() strips both out of argv before
    # argparse runs (see _project_config.extract_config_flags), so they work
    # on either side of the subcommand and cannot be mistaken for a source
    # file by the legacy "prepend parse" rewrite below.
    parser.add_argument(
        "--config", metavar="FILE", default=None, help=_project_config.CONFIG_FLAG_HELP
    )
    parser.add_argument(
        "--no-config",
        action="store_true",
        help=_project_config.NO_CONFIG_FLAG_HELP,
    )
    subparsers = parser.add_subparsers(
        dest="command",
        metavar="<command>",
        prog=PROG,
        parser_class=_help.SubcommandParser,
    )

    _build_parse_parser(subparsers)
    _build_batch_parser(subparsers)
    _build_tokenize_parser(subparsers)
    _build_preprocess_parser(subparsers)
    _build_expand_parser(subparsers)
    _build_format_parser(subparsers)
    _build_gen_data_parser(subparsers)
    _build_decode_parser(subparsers)
    _build_compare_parser(subparsers)
    _build_convert_parser(subparsers)
    _build_schema_parser(subparsers)
    _build_gen_fixtures_parser(subparsers)
    _add_analyzer(subparsers, "analyze")
    _add_analyzer(subparsers, "dead-code")
    _build_unused_variables_parser(subparsers)
    _build_program_flow_parser(subparsers)
    _add_analyzer(subparsers, "recursion-check")
    _add_analyzer(subparsers, "complexity")
    _add_analyzer(subparsers, "health")
    _add_analyzer(subparsers, "io-sequence")
    _add_analyzer(subparsers, "move-type-check")
    _add_analyzer(subparsers, "linkage-check")
    _add_analyzer(subparsers, "language-env")
    _add_analyzer(subparsers, "ims-dli")
    _add_analyzer(subparsers, "dclgen-check")
    _build_redundancy_parser(subparsers)
    _build_scan_parser(subparsers)
    _build_lint_parser(subparsers)
    _build_rename_parser(subparsers)
    _add_analyzer(subparsers, "data-items")
    _add_analyzer(subparsers, "program-signature")
    _add_analyzer(subparsers, "xref")
    _build_chunks_parser(subparsers)
    _build_diff_parser(subparsers)
    _build_codebase_graph_parser(subparsers)
    _build_copybook_impact_parser(subparsers)
    _build_call_check_parser(subparsers)
    _build_check_parser(subparsers)
    _build_unused_parser(subparsers)
    _add_analyzer(subparsers, "sql-cics-check")
    _add_analyzer(subparsers, "pii")
    _build_business_rules_parser(subparsers)
    _build_lineage_parser(subparsers)
    _build_field_impact_parser(subparsers)
    _build_widen_check_parser(subparsers)
    _build_reach_parser(subparsers)
    slots = _slots(commands)
    for slot in ("questions", "jcl", "defs"):
        if slot in slots:
            slots[slot](subparsers)
    _build_le_info_parser(subparsers)
    _build_config_parser(subparsers)
    for slot in ("ask", "init"):
        if slot in slots:
            slots[slot](subparsers)
    _format.install_format_flags(subparsers)
    _apply_prog_names(parser, PROG_NAMES if prog_names is None else prog_names)

    return parser


def _warn_legacy_config() -> None:
    """Say so when an old ``cobol.yml`` (or another pre-lucille config) is
    the only config around: it is no longer read."""
    from lucille.core.config import ConfigError, legacy_config_hint

    try:
        hint = legacy_config_hint()
    except ConfigError:
        return
    if hint:
        print(f"warning: {hint}", file=sys.stderr)


def _config_fail(message: str, argv: list[str]) -> NoReturn:
    """A config error before the subcommand ran.

    Exit 1 like every other failure -- except for ``compare``, whose exit 1
    means "the files differ": a CI gate reading that status would report a
    missing or malformed ``lucille.toml`` as a data regression.
    """
    subcommand = next((arg for arg in argv if not arg.startswith("-")), None)
    if subcommand == "compare":
        _compare_fail(message)
    _fail(message)


def _warn_missing_search_dirs(args: argparse.Namespace, config: ProjectConfig) -> None:
    """Warn once per ``--copybook-path`` / ``--callee-path`` / ``--proc-path``
    entry typed on the command line that is not a directory.

    A typo there was silently accepted and only showed up later as COPY
    statements that were "not found". Entries that came from lucille.toml are
    already reported by name (with the file) in :func:`main`.
    """
    from_config = {
        entry
        for entries in (config.copybook_path, config.callee_path, config.proc_path)
        for entry in entries
    }
    for dest, flag in (
        ("copybook_path", "--copybook-path"),
        ("callee_path", "--callee-path"),
        ("proc_path", "--proc-path"),
    ):
        value = getattr(args, dest, None)
        entries = [value] if isinstance(value, str) else list(value or [])
        for entry in entries:
            if entry in from_config or os.path.isdir(entry):
                continue
            print(
                f"warning: {flag} {entry} is not an existing directory", file=sys.stderr
            )


def _reject_mistyped_command(word: str) -> None:
    """Exit 2 when *word* reads as a typo of a command, not a file name.

    The legacy ``lu cobol FILE`` form means any unknown first word is
    taken as a source file, so ``lu cobol dead-cod x.cbl`` used to say
    "File not found: dead-cod". A word that exists on disk, or has a path
    separator or an extension, is still a file.
    """
    if os.path.exists(word) or os.sep in word or "/" in word or "." in word:
        return
    suggestion = _help.suggest_command(word, _SUBCOMMANDS)
    if suggestion is None:
        return
    print(
        f"error: unknown command '{word}' (did you mean '{suggestion}'?)\n"
        "Run 'lu cobol --help' to list every command.",
        file=sys.stderr,
    )
    sys.exit(2)


def main() -> None:
    """``python -m lucille.cobol``: cobol's own command names, from ``sys.argv``
    (Ctrl+C and SIGTERM end it cleanly: ``lucille.core.interrupt``)."""
    code = interrupt.guard(lambda: run(sys.argv[1:]))
    if code is not None:
        sys.exit(code)


#: The positional dests that name the files a command reads; the nearest
#: `lucille.toml` to them is the project's when the cwd has none.
_CONFIG_ANCHOR_DESTS = ("file", "files", "old", "new")


def _config_anchor(args: argparse.Namespace) -> Path | None:
    """The directory to search for a project config from, taken from the
    first existing file argument (None: the command names none)."""
    for dest in _CONFIG_ANCHOR_DESTS:
        value = getattr(args, dest, None)
        candidates = value if isinstance(value, list) else [value]
        for candidate in candidates:
            if not isinstance(candidate, (str, Path)):
                continue
            path = Path(candidate)
            if path.is_dir():
                return path
            if path.parent.is_dir():
                return path.parent
    return None


def _load_config(
    args: argparse.Namespace, config_path: Path | str | None
) -> ProjectConfig:
    """The run's project config: ``--config`` exactly, else the walk from
    the cwd, else (nothing anywhere) the walk from the first file argument,
    so `lu cobol dead-code elsewhere/prog.cbl` finds the project the file
    belongs to instead of parsing without the project's copybook path."""
    config = load_project_config(path=config_path)
    if config.source is None and config_path is None:
        anchor = _config_anchor(args)
        if anchor is not None:
            config = load_project_config(start_dir=anchor)
    return config


def _resolve_project_config(
    args: argparse.Namespace,
    argv: list[str],
    config_path: Path | str | None,
    config_disabled: bool,
) -> ProjectConfig:
    """Load the active ProjectConfig, failing on malformed files or warning on legacy config."""
    # Loaded even when nothing is found (an all-default ProjectConfig), so
    # `lu config` can report the "no file anywhere" case, and so a
    # malformed file is an error naming it rather than a silent fallback.
    if config_disabled:
        return ProjectConfig()
    try:
        config = _load_config(args, config_path)
    except ConfigError as exc:
        _config_fail(str(exc), argv)
    if config.source is None and config_path is None:
        _warn_legacy_config()
    return config


def _apply_and_warn_project_config(
    args: argparse.Namespace,
    config: ProjectConfig,
    build_parser: Callable[..., argparse.ArgumentParser],
    argv: list[str],
) -> None:
    """Apply loaded project config defaults and warn on unapplied settings or missing dirs."""
    if config.source is None:
        return
    # The second parse (see cli/_project_config) is what separates a flag
    # the user typed from one that merely defaulted; it only runs when
    # there is a config file with something to say.
    args_provided = _project_config.provided_dests(build_parser, argv)
    # what the user typed, for a command that must tell a typed flag
    # from the config's value (change-scope's --proc-path)
    args._provided_dests = args_provided
    _project_config.apply_project_config(args, config, args_provided)
    for key in _project_config.unapplied_parse_settings(args, config):
        # Silently dropped before: the subcommand then analysed a
        # different program than the single-file ones do (#324).
        print(
            f"warning: {config.source} sets {key}, but "
            f"`{getattr(args, 'command', None) or 'parse'}` has no flag "
            "for it and parses without it",
            file=sys.stderr,
        )
    for key, missing in config.missing_directories():
        # Only for a path this run actually takes from the file: one the
        # subcommand reads and the user did not override (#550).
        dest = key.split(".", 1)[1]
        if hasattr(args, dest) and dest not in args_provided:
            print(
                f"warning: {config.source} {key} entry {missing} is not "
                "an existing directory",
                file=sys.stderr,
            )


def run(
    argv: list[str],
    prog_names: Mapping[str, str] | None = None,
    commands: Mapping[str, CommandBuilder] | None = None,
    stored_graph_parts: Callable[..., dict[str, Any]] | None = None,
) -> None:
    """Run cobol command line *argv*; ends with ``sys.exit`` on an error or a
    gate. *prog_names* (default :data:`PROG_NAMES`) names subcommands in usage
    lines; *commands* fills :data:`COMMAND_SLOTS` (None: loaded from
    ``lucille.workspace`` by name)."""
    if prog_names is None:
        prog_names = PROG_NAMES
    commands = _slots(commands)
    build_parser = partial(_build_parser, commands=commands)

    # --config/--no-config are pulled out first so they may appear on either
    # side of the subcommand, and so the legacy rewrite below cannot mistake
    # a config path for a source file.
    try:
        argv, config_path, config_disabled = _project_config.extract_config_flags(argv)
    except ConfigError as exc:
        _config_fail(str(exc), argv)

    argv = verbs.mode_argv(argv)
    if not argv:
        # A bare `lu cobol` used to fall through to `parse` and print
        # only "the following arguments are required: file". Show the grouped
        # command overview instead; still a usage error (exit 2).
        build_parser().print_help()
        sys.exit(2)

    # Backward compatibility: if the first non-flag argument is not a known
    # subcommand, assume the user is using the legacy syntax and prepend "parse".
    first_positional = next((arg for arg in argv if not arg.startswith("-")), None)
    if first_positional is not None and first_positional not in _SUBCOMMANDS:
        _reject_mistyped_command(first_positional)
        argv = ["parse", *argv]
    elif first_positional is None and not {"-h", "--help", "--version"} & set(argv):
        argv = ["parse", *argv]

    parser = build_parser(prog_names)
    args = parser.parse_args(argv)

    config = _resolve_project_config(args, argv, config_path, config_disabled)
    args._project_config = config
    # The question commands search for lucille.toml from their --root, not the
    # cwd, unless the user named a file or turned config off.
    args._config_explicit = config_path is not None or config_disabled
    args._stored_graph_parts = stored_graph_parts

    _apply_and_warn_project_config(args, config, build_parser, argv)
    _warn_missing_search_dirs(args, config)

    format_error, format_tokens = _format.resolve_format(args, argv)
    try:
        if format_error:
            print(f"error: {format_error}", file=sys.stderr)
            sys.exit(2)

        if not hasattr(args, "func"):
            parser.print_help()
            sys.exit(2)

        # --no-config reads no lucille.toml: its [preprocess] modules run neither
        with preprocessors.suppressed(config_disabled):
            closed_stdout.guard(lambda: args.func(args))
    finally:
        _format.reset_format(format_tokens)


if __name__ == "__main__":
    main()
