"""The `lu mock` argument parser.

`build_parser` creates the top-level parser and asks each subcommand
module in `cli/commands/` to add its own subparser (`register_<name>`),
in the order `lu mock --help` lists them. Each command's flags live
next to its handler; this module holds only the top-level parser and the
help polish applied to all of them."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from lucille.core.cli_flags import add_config
from lucille.mock import __version__
from lucille.mock.cli.commands import (
    affected,
    app,
    carve,
    clean,
    collect,
    datasets,
    debug,
    dependencies,
    environment,
    export,
    fixtures,
    generate,
    improve,
    init,
    job,
    journal,
    lint,
    mutate,
    report,
    run,
    runner,
    screens,
    skills,
    suites,
)

#: The commands `lu mock --help` describes: the path from a program to tests
#: that run, and the two whole-application runs. Their one-line help is
#: written here, shorter than each command's own description.
MAIN_COMMANDS: dict[str, str] = {
    "setup": "Check GnuCOBOL is ready (--check only reports)",
    "init": "Write a first .cut test suite for a program",
    "run": "Compile and run a program's .cut suites",
    "report": "One HTML report: results, coverage, mutation score",
    "app": "Map a batch application's jobs and run it end to end",
    "screens": "Run a CICS or IMS terminal session, screen by screen",
}

#: Commands `lu mock --help` names on one line, without a description: each
#: still runs and has its own --help.
MORE_COMMANDS: tuple[str, ...] = (
    "generate",
    "lint",
    "suites",
    "affected",
    "mutate",
    "improve",
    "job",
    "datasets",
    "carve",
    "dependencies",
    "explain",
    "export",
    "clean",
    "skills",
    "dashboard",
)

#: Commands an editor, an assistant or a backend calls, not a person: they
#: run as before, and no help lists them (design/mock/options-reference.md
#: and docs/mock/README.md do).
TOOL_COMMANDS: tuple[str, ...] = ("fixtures", "debug", "journal", "runner")

#: Commands another one now covers (``lucille.cli.RETIRED`` names the
#: replacement): they run, and no help lists them.
RETIRED_COMMANDS: tuple[str, ...] = ("doctor", "collect")


def _more_line(prefix: str = "More: ", width: int = 79) -> str:
    """`MORE_COMMANDS` as one wrapped sentence."""
    import textwrap

    return textwrap.fill(
        prefix + ", ".join(MORE_COMMANDS) + ".",
        width=width,
        subsequent_indent="  ",
        break_on_hyphens=False,
    )


_NAME_WIDTH = max(len(name) for name in MAIN_COMMANDS)

_COMMAND_GROUPS_EPILOG = (
    "commands:\n"
    + "".join(
        f"  {name:<{_NAME_WIDTH}}  {text}\n" for name, text in MAIN_COMMANDS.items()
    )
    + "\n"
    + _more_line()
    + """
Each has its own --help.

Quick start:
  lu mock setup --check              is GnuCOBOL ready?
  lu mock init PROG.cbl              a first .cut suite with real assertions
  lu mock run PROG.cbl               run PROG.cut beside it
  lu mock run                        every .cut suite under this folder
  lu mock report PROG.cbl            one HTML page for the suite

Toolchain: commands that compile use GnuCOBOL on this machine: the tree in
LUCILLE_MOCK_GNUCOBOL_HOME, else a GnuCOBOL 3.2 or later cobc on PATH (an
older or -dev/-rc one is ignored), else the pinned GnuCOBOL 3.2 tree
'lu mock setup' downloads on Linux x64/arm64 and Windows (other platforms
install GnuCOBOL 3.2). LUCILLE_MOCK_TOOLCHAIN=docker uses the hardened
lucille-cobc Docker container instead (auto, the default, is native when a
GnuCOBOL is found or can be downloaded here, else Docker).

Defaults: the nearest lucille.toml (or pyproject.toml [tool.lucille.mock]),
searched from this folder up, supplies copybook paths, test_root and
per-command defaults; flags always win.

Run 'lu mock <command> --help' for a command's own options.
"""
)


#: Every command, in the order of the groups above; a test pins it against
#: the registered subcommands so a new one cannot be left out.
_GROUPED_COMMANDS = (
    *MAIN_COMMANDS,
    *MORE_COMMANDS,
    *TOOL_COMMANDS,
    *RETIRED_COMMANDS,
)


class _TopLevelParser(argparse.ArgumentParser):
    """`lu mock` itself: the commands are listed once, grouped (the
    epilog), not a second time as argparse's flat `{setup,init,...}`
    block. Only the help screen changes; the subparsers action keeps
    every choice."""

    def format_help(self) -> str:
        formatter = self._get_formatter()
        formatter.add_usage(self.usage, self._actions, self._mutually_exclusive_groups)
        formatter.add_text(self.description)
        for group in self._action_groups:
            actions = [
                a
                for a in group._group_actions
                if not isinstance(a, argparse._SubParsersAction)
            ]
            if actions:
                formatter.start_section(group.title)
                formatter.add_arguments(actions)
                formatter.end_section()
        formatter.add_text(self.epilog)
        return formatter.format_help()

    def parse_known_args(  # type: ignore[override]
        self,
        args: Sequence[str] | None = None,
        namespace: argparse.Namespace | None = None,
    ) -> tuple[argparse.Namespace, list[str]]:
        parsed, extras = super().parse_known_args(args, namespace)
        # The handlers read `args.json`; `--format` (add_format) is the
        # spelling the command line shares with the other languages.
        if isinstance(getattr(parsed, "format", None), str):
            parsed.json = parsed.format == "json"
        return parsed, extras


class _WrapDescriptionRawEpilog(argparse.HelpFormatter):
    """Rewraps a one-paragraph description as usual, but keeps text with
    its own line breaks (an examples epilog) as written."""

    def _fill_text(self, text: str, width: int, indent: str) -> str:
        if "\n" in text:
            return "".join(indent + line for line in text.splitlines(keepends=True))
        return super()._fill_text(text, width, indent)


_COMMAND_EXAMPLES = {
    "init": """\
examples:
  lu mock init PROG.cbl
  lu mock init PROG.cbl --copybook-path ./copybooks
""",
    "run": """\
examples:
  lu mock run PROG.cbl                     PROG.cut beside it
  lu mock run PROG.cbl --cut tests/PROG.happy.cut
  lu mock run                              every .cut under this folder
  lu mock run PROG.cbl --case "valid customer" --junit-xml junit.xml
  lu mock run PROG.cbl --coverage-fail-under 80

exit codes:
  0  every selected test case passed
  1  a case failed, or the suite could not run (refusal, compile error,
     no Docker / GnuCOBOL); the reason is printed
  2  a --baseline file could not be read, or a bad command line
""",
    "lint": """\
examples:
  lu mock lint PROG.cbl
  lu mock lint PROG.cut
  lu mock lint                             every .cut under this folder

exit codes:
  0  no problems found
  1  a refusal was reported, or a file could not be read
""",
    "generate": """\
examples:
  lu mock generate PROG.cbl                PROG.cut, one case per scenario
  lu mock generate PROG.cbl --per-paragraph  one case per paragraph
""",
    "improve": """\
examples:
  lu mock improve PROG.cut
  lu mock improve PROG.cut --dry-run --max-cases 3
  lu mock improve PROG.cut --program src/PROG.cbl --out PROG.improved.cut
""",
}


def _polish_help(parser: argparse.ArgumentParser) -> None:
    """Help-text touches applied after every subparser is built: an
    examples epilog on the everyday commands, and FILE / DIR metavars
    instead of argparse's upper-cased dest (`--json-report JSON_REPORT`)."""
    for action in parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        for name, sub in action.choices.items():
            if name in _COMMAND_EXAMPLES:
                sub.epilog = _COMMAND_EXAMPLES[name]
                sub.formatter_class = _WrapDescriptionRawEpilog
            for option in sub._actions:
                _tidy_metavar(option)


_DIR_DESTS = ("copybook_path", "callee_path", "tests_dir", "work_dir", "root")


_FILE_SUFFIXES = ("_xml", "_json", "_report", "_out", "output", "_file", "cut")


def _tidy_metavar(option: argparse.Action) -> None:
    if not option.option_strings or option.metavar is not None:
        return
    if option.nargs == 0 or option.choices is not None:
        return
    dest = option.dest
    if dest.endswith(_DIR_DESTS):
        option.metavar = "DIR"
    elif dest.endswith(_FILE_SUFFIXES):
        option.metavar = "FILE"
    elif dest == "timeout" or dest.endswith("_timeout"):
        option.metavar = "SECONDS"


PROG = "lu mock"


def build_parser(prog: str = PROG) -> argparse.ArgumentParser:
    parser = _TopLevelParser(
        prog=prog,
        usage=f"{prog} <command> [options]",
        description=(
            "Unit-test COBOL programs: .cut suites mock their files, SQL,\n"
            "CICS and CALLs, then GnuCOBOL compiles and runs them."
        ),
        epilog=_COMMAND_GROUPS_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=__version__)
    subparsers = parser.add_subparsers(dest="command", metavar="<command>", prog=prog)

    environment.register_setup(subparsers)
    init.register_init(subparsers)
    suites.register_suites(subparsers)
    affected.register_affected(subparsers)
    generate.register_generate(subparsers)
    fixtures.register_fixtures(subparsers)
    run.register_run(subparsers)
    debug.register_debug(subparsers)
    lint.register_lint(subparsers)
    mutate.register_mutate(subparsers)
    improve.register_improve(subparsers)
    collect.register_collect(subparsers)
    collect.register_explain(subparsers)
    dependencies.register_dependencies(subparsers)
    environment.register_dashboard(subparsers)
    environment.register_doctor(subparsers)
    report.register_report(subparsers)
    journal.register_journal(subparsers)
    clean.register_clean(subparsers)
    runner.register_runner(subparsers)
    job.register_job(subparsers)
    app.register_app(subparsers)
    carve.register_carve(subparsers)
    datasets.register_datasets(subparsers)
    screens.register_screens(subparsers)
    export.register_export(subparsers)
    skills.register_skills(subparsers)

    _add_config_flags(parser)
    _polish_help(parser)
    return parser


def _add_config_flags(parser: argparse.ArgumentParser) -> None:
    """`--config FILE` / `--no-config` on every command that runs (not on
    a group such as `app`, whose actions each get their own): the
    top-level parser's value would be overwritten by the subcommand's
    default."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for sub in dict.fromkeys(action.choices.values()):
                _add_config_flags(sub)
            return
    if "--config" not in parser._option_string_actions:
        add_config(parser)


def command_help() -> dict[str, str]:
    """`{command: one-line help}` of the commands `lu mock --help`
    describes (`MAIN_COMMANDS`), in help order."""
    return dict(MAIN_COMMANDS)


def more_commands() -> tuple[str, ...]:
    """The commands `lu mock --help` names without a description."""
    return MORE_COMMANDS
