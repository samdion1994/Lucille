"""lu mock CLI entry point: `main()`.

The parser is built in `src/lucille/mock/cli/parser.py`, from each subcommand's
own `register_<name>` in `src/lucille/mock/cli/commands/`, next to its `_cmd_*`
handler. A few names are re-exported here for callers that import them
from `lucille.mock.cli.main`."""

from __future__ import annotations

import argparse
import sys

from lucille.core.exit_codes import FINDINGS, USAGE
from lucille.mock.cli._common import _apply_config_to_args as _apply_config_to_args
from lucille.mock.cli._common import (
    _resolve_program_and_cut as _resolve_program_and_cut,
)
from lucille.mock.cli._common import _write_report_file as _write_report_file
from lucille.mock.cli.commands.collect import (
    _cmd_collect,
    _print_command_error,
)
from lucille.mock.cli.commands.collect import _collect_boundaries as _collect_boundaries
from lucille.mock.cli.commands.environment import _cmd_doctor
from lucille.mock.cli.commands.fixtures import _cmd_fixtures
from lucille.mock.cli.commands.run import _per_pair_report_path as _per_pair_report_path
from lucille.mock.cli.parser import PROG
from lucille.mock.cli.parser import build_parser as build_parser
from lucille.mock.engine.run_suite import (
    _can_rerun_left_over_cases as _can_rerun_left_over_cases,
)
from lucille.mock.engine.run_suite import (
    _compile_failure_diagnosis as _compile_failure_diagnosis,
)
from lucille.mock.engine.run_suite import (
    _merge_rerun_reports as _merge_rerun_reports,
)


def _subcommand_names(parser: argparse.ArgumentParser) -> list[str]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return list(action.choices)
    return []


def _reject_unknown_command(
    parser: argparse.ArgumentParser, argv: list[str], prog: str = "lu mock"
) -> int | None:
    """Exit status 2 with a "did you mean" line when the first word is not a
    command; None when it is (or there is none). argparse's own message
    listed all twenty choices and suggested nothing."""
    import difflib

    first = next((a for a in argv if not a.startswith("-")), None)
    names = _subcommand_names(parser)
    if first is None or first in names:
        return None
    if (
        argv
        and argv[0].startswith("-")
        and argv[0] not in ("-h", "--help", "--version")
    ):
        return None  # a bad top-level flag: argparse's own message names it
    close = difflib.get_close_matches(first, names, n=1, cutoff=0.6)
    hint = f" (did you mean '{close[0]}'?)" if close else ""
    print(
        f"{prog}: unknown command '{first}'{hint}\n"
        f"Run '{prog} --help' for the commands.",
        file=sys.stderr,
    )
    return USAGE


def _parse_command_line(
    parser: argparse.ArgumentParser, argv: list[str] | None
) -> argparse.Namespace:
    """`parser.parse_args`, with a pointer to --cut when the stray argument
    is a .cut file (`lu mock run PROG.cbl PROG.cut`)."""
    args, extras = parser.parse_known_args(argv)
    if extras:
        cut = next((e for e in extras if e.lower().endswith(".cut")), None)
        message = f"unrecognized arguments: {' '.join(extras)}"
        if cut is not None:
            message += f" (to name the test file, use --cut {cut})"
        command = getattr(args, "command", None)
        sub = dict.fromkeys(_subcommand_names(parser))
        if command in sub:
            for action in parser._actions:
                if isinstance(action, argparse._SubParsersAction):
                    action.choices[command].error(message)
        parser.error(message)
    return args


def _warn_legacy_config() -> None:
    """Say so when a ``mockymock.toml`` (or another pre-lucille config) is
    the only config around: it is no longer read."""
    from lucille.core.config import ConfigError as SharedConfigError
    from lucille.core.config import legacy_config_hint

    try:
        hint = legacy_config_hint()
    except SharedConfigError:
        return
    if hint:
        print(f"warning: {hint}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    """`python -m lucille.mock` (*argv* None: the real command line) or an
    in-process run of one command (a list: nothing process-wide is set)."""
    if argv is None:
        return run_command_line(sys.argv[1:], prepare_process=True)
    return run_command_line(argv)


def run_command_line(
    argv: list[str], prog: str = PROG, *, prepare_process: bool = False
) -> int:
    """Parse and run one `lu mock` command line.

    *prepare_process* is for a process's real command line: once the
    command parsed, it gets `lucille.mock.api.prepare_process` (never on
    `--help` or a usage error)."""
    parser = build_parser(prog)
    if not argv:
        parser.print_help()
        return USAGE
    rejected = _reject_unknown_command(parser, argv, prog)
    if rejected is not None:
        return rejected
    try:
        args = _parse_command_line(parser, argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else FINDINGS
    if not hasattr(args, "func"):
        parser.print_help()
        return FINDINGS
    if prepare_process:
        from lucille.mock.runtime._proc import prepare_process as prepare

        prepare()
    from pathlib import Path

    from lucille.core import preprocessors
    from lucille.mock.project.config import selected_config

    config_file = getattr(args, "config", None)
    if config_file is not None and not Path(config_file).is_file():
        return _missing_config_error(args, prog, str(config_file))
    # Resolved here: child processes (`affected`'s suite runs) start in
    # another working directory, where a relative path names nothing (#73).
    disabled = bool(getattr(args, "no_config", False))
    with (
        selected_config(
            None if config_file is None else Path(config_file).resolve(),
            disabled=disabled,
        ),
        preprocessors.suppressed(disabled),
    ):
        if not prepare_process:
            return _run_parsed(args)
        try:
            return _run_parsed(args)
        except KeyboardInterrupt:
            # Ctrl+C lands in the main thread only: the compilers and test
            # binaries that worker threads (parallel suites, `mutate --jobs`)
            # started run in their own sessions and would outlive lu mock.
            from lucille.mock.runtime._proc import kill_active_children

            kill_active_children()
            raise


#: Commands with no --copybook-path or --seed that still read the project
#: config (test_root, staged aliases, the journal's folder): a malformed
#: file is an error for them too, not a silent fall back to defaults.
_READS_CONFIG = frozenset({"suites", "clean", "journal"})


def _missing_config_error(args: argparse.Namespace, prog: str, config_file: str) -> int:
    """Report a missing ``--config`` file in JSON (when ``--json``) or usage text."""
    message = f"--config: no such file: {config_file}"
    if getattr(args, "json", False):
        from lucille.core.output import emit

        if _wants_json_output(args):
            from lucille.mock.cli.json_output import config_error_document

            emit(config_error_document(args.command, message, exit_code=USAGE))
        elif args.func is _cmd_collect:
            emit({"version": 1, "error": message})
        else:
            emit({"ok": False, "error": message, "code": "config_error"})
        return USAGE
    from lucille.core.cli_flags import usage_error

    return usage_error(f"{prog} {args.command}", message)


def _emit_config_error(args: argparse.Namespace, message: str) -> None:
    """Format a top-level ``ConfigError`` in each subcommand's stdout convention."""
    if args.func is _cmd_collect and getattr(args, "json", False):
        # `collect --json` promises machine-readable stdout on
        # every failure (the VS Code extension parses it).
        from lucille.core.output import emit

        emit({"version": 1, "error": message})
    elif args.command == "improve":
        if getattr(args, "json", False):
            from lucille.core.output import emit

            emit({"ok": False, "error": message, "code": "config_error"})
        else:
            print(f"lu mock improve: {message}", file=sys.stderr)
    elif _wants_json_output(args):
        from lucille.core.output import emit
        from lucille.mock.cli.json_output import config_error_document

        emit(config_error_document(args.command, message))
    elif args.func is _cmd_fixtures:
        # `fixtures` keeps stdout JSON-only; errors go to stderr.
        print(message, file=sys.stderr)
    else:
        print(message)


def _run_parsed(args: argparse.Namespace) -> int:
    from lucille.mock.project.config import ConfigError, load_config

    try:
        args._config = load_config()
        if args._config.source is None and not getattr(args, "no_config", False):
            _warn_legacy_config()
    except ConfigError as exc:
        args._config = None
        # Only a subcommand that would actually read the config fails on
        # a malformed one. `collect`/`setup`/`dashboard`/... run on with
        # defaults, and `doctor` re-loads it itself to report the error
        # as a WARN check (that is the situation it exists to explain).
        consumes_config = (
            hasattr(args, "copybook_path")
            or hasattr(args, "seed")
            or args.command in _READS_CONFIG
        ) and args.func is not _cmd_doctor
        if consumes_config:
            _emit_config_error(args, str(exc))
            return USAGE if args.command == "improve" else FINDINGS

    if _wants_json_output(args):
        from lucille.mock.cli.json_output import run_with_json_output

        return run_with_json_output(args, _dispatch)
    return _dispatch(args)


def _wants_json_output(args: argparse.Namespace) -> bool:
    """`lint`/`generate`/`run --json`: see src/lucille/mock/cli/json_output.py.
    Decided here without importing that module, so the plain path never
    loads it."""
    return (
        args.command in ("lint", "generate", "run")
        and getattr(args, "json", False) is True
    )


def _dispatch(args: argparse.Namespace) -> int:
    from lucille.mock._lines import SourceEncodingError
    from lucille.mock.runtime.toolchain import ToolchainNotAvailableError

    try:
        code: int = args.func(args)
        return code
    except SourceEncodingError as exc:
        # A non-UTF-8 .cbl/.cut: one clean line in each command's own
        # error convention instead of a UnicodeDecodeError traceback.
        _print_command_error(args, str(exc))
        return FINDINGS
    except ToolchainNotAvailableError as exc:
        # Most commands report this themselves; one raised before they
        # can (LUCILLE_MOCK_TOOLCHAIN=bogus) was a traceback.
        _print_command_error(args, str(exc))
        return FINDINGS


if __name__ == "__main__":
    sys.exit(main())
