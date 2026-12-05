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

# argparse has no native notion of subcommand groups, so this is a
# formatted epilog block rather than a real grouping structure --
# purely presentational, and updated by hand whenever a subcommand is
# added or removed. See design/mock/2026-09-15-cli-ergonomics-design.md.
_COMMAND_GROUPS_EPILOG = """\
commands, grouped by how often you'll reach for them:

  Everyday:
    init       one command from a program to a .cut file with real assertions
    run        splice, compile, run, and assert a program against a .cut file
    generate   scaffold a starter .cut file from a COBOL program
    lint       static checks only, no Docker
    collect    list a .cut file's suite and test cases
    dependencies  what a program depends on, and what generate can keep real
    suites     which program each .cut suite tests, no Docker
    affected   run the suites a change to programs or copybooks can break

  Diagnosing a failure:
    doctor     one-shot terminal readiness report (start here)
    explain    what a refusal code means and how to fix it
    debug      interactive Debug Adapter Protocol session
    dashboard  local status page for Docker/GnuCOBOL readiness

  Reporting:
    report     one HTML/JSON report: every step, a proof level per test
    journal    record an assistant's step for the report's timeline
    clean      remove the reports and saved results lu mock wrote

  Advanced:
    mutate     mutation-test a program against its .cut suite
    export     write mainframe-ready instrumented source
    fixtures   print a FixtureBundle as JSON for editor integrations
    skills     manage the packaged agent skills (Claude Code, GitHub Copilot)
    setup      build the GnuCOBOL image and start the toolchain container
    runner     run LegacyLens change-impact oracle jobs for the backend
    job        run a whole JCL job end to end and compare its datasets
    app        map a whole batch application (jobs, inputs, mocks) and run it end to end
    carve      carve route-minimized .cut unit tests from a job/app trace
    datasets   write every dataset a program or JCL job reads, from its copybooks
    screens    run a CICS user session, screen by screen, against the real programs

Quick start:
  lu mock setup --check                     is GnuCOBOL ready?
  lu mock init PROG.cbl              a first .cut suite with real assertions
  lu mock run PROG.cbl               run PROG.cut beside it
  lu mock run                        every .cut suite under this folder
  lu mock lint PROG.cbl              static checks only, no Docker

Toolchain: commands that compile use GnuCOBOL on this machine: the tree in
LUCILLE_MOCK_GNUCOBOL_HOME, else a GnuCOBOL 3.2 or later cobc on PATH (an
older or -dev/-rc one is ignored), else the one 'lu mock setup' downloads where
this lucille pins one (none yet: install GnuCOBOL 3.2). LUCILLE_MOCK_TOOLCHAIN=docker uses the hardened lucille-cobc
Docker container instead (auto, the default, is native when a GnuCOBOL is
found or can be downloaded here, else Docker).

Defaults: the nearest lucille.toml (or pyproject.toml [tool.lucille.mock])
and lucille.toml, searched from this folder up, supply copybook paths,
test_root and per-command defaults; flags always win.

Run 'lu mock <command> --help' for a command's own options.
"""


#: Every command the epilog above names, in order; a test pins it against
#: the registered subcommands so a new one cannot be left out.
_GROUPED_COMMANDS = tuple(
    line.split()[0]
    for line in _COMMAND_GROUPS_EPILOG.split("Quick start:")[0].splitlines()
    if line.startswith("    ") and not line.startswith("     ")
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
  lu mock generate PROG.cbl                PROG.cut with empty mock bodies
  lu mock generate PROG.cbl --with-data    generated rows in the mocks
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
    """`{command: one-line help}` of every `lu mock` command, in help
    order."""
    for action in build_parser()._actions:
        if isinstance(action, argparse._SubParsersAction):
            helps = {c.dest: c.help or "" for c in action._choices_actions}
            return {name: helps.get(name, "") for name in action.choices}
    return {}  # pragma: no cover - the parser always has subcommands
