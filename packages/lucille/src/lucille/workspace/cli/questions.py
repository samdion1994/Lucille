"""The MCP server's question tools as subcommands: ``slice``, ``brief``,
``callers-of``, ``where-from``, ``find-statements``, ``change-scope``,
``dataset-users`` and ``jobs-running``.

Each one calls the same :class:`~lucille.workspace.agent.tools.CobolTools` method
the server does, over a :class:`~lucille.workspace.agent.workspace.Workspace` rooted
at ``--root``, so a person gets the answer an agent gets: every location a
file and line under the root, and what could not be checked listed under
caveats. None needs the ``[mcp]`` extra (the tools never import the SDK);
``dataset-users`` and ``jobs-running`` need ``lucille.jcl``.

``--json`` prints the tool's envelope as is (``answer``, ``caveats``,
``truncated``, ``program``), without the server's answer-size budget or its
next-call hints; the default is a text rendering of the same envelope.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

from lucille.cobol.api import (
    ConfigError,
    ProjectConfig,
    Subparsers,
    discover_layout,
    load_project_config,
    render_envelope_text,
)
from lucille.cobol.api import add_compact_arg as _add_compact_arg
from lucille.cobol.api import add_output_arg as _add_output_arg
from lucille.cobol.api import cli_fail as _fail
from lucille.cobol.api import json_out as _json_out
from lucille.cobol.api import main as cobol_main
from lucille.cobol.api import text_out as _text_out
from lucille.cobol.api import widening_text as _widening_text

#: The subcommands this module adds, each with the MCP tool it runs. The
#: ``lucille.toml`` merge treats them as whole-workspace commands: the
#: workspace reads every parse setting from the config itself.
QUESTION_COMMANDS: dict[str, str] = {
    "slice": "slice",
    "brief": "program_brief",
    "callers-of": "callers_of",
    "where-from": "where_from",
    "find-statements": "find_statements",
    "change-scope": "change_scope",
    "dataset-users": "dataset_users",
    "jobs-running": "jobs_running",
}

_ENVELOPE_NOTE = (
    "Locations are files and lines under --root. lucille.toml comes from the "
    "current directory or a parent (as for every subcommand), else from "
    "--root itself; --copybook-path replaces its copybook_path. When neither "
    "sets copybook_path, conventional copybook directories under --root "
    "(copy/, cpy/, copybooks/) are discovered automatically. --json "
    "prints the answer the MCP tool of the same name returns."
)

#: Directory names (lowercased) auto-discovered as copybook search paths under
#: ``--root`` when neither ``lucille.toml`` nor ``--copybook-path`` sets one.
_CONVENTIONAL_COPYBOOK_DIRS: frozenset[str] = frozenset(
    {"copy", "cpy", "copybook", "copybooks", "copylib", "cpylib"}
)
_SKIPPED_WALK_DIRS: frozenset[str] = frozenset(
    {"__pycache__", "node_modules", "venv", "dist", "build"}
)
_PROGRAM_SUFFIXES: frozenset[str] = frozenset({".cbl", ".cob", ".cobol"})

# -- shared flags and the workspace -------------------------------------------


def _add_workspace_args(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--root",
        default=".",
        metavar="DIR",
        help="Directory the question is asked about; files are named relative "
        "to it (default: the current directory)",
    )
    p.add_argument(
        "--copybook-path",
        action="append",
        default=[],
        metavar="DIR",
        help="Directory to search for copybooks (repeatable)",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=None,
        metavar="N",
        help="Processes that parse programs for a cross-program question "
        "(default: the CPUs, at most 8; 1: parse in this process)",
    )
    p.add_argument(
        "--cache-dir",
        default=None,
        metavar="DIR",
        help="Where per-file facts are kept between runs, shared with "
        "`lu mcp` (default: the facts folder `lu cache info` lists)",
    )
    p.add_argument(
        "--no-disk-cache",
        action="store_true",
        help="Keep facts in memory only: every run parses what it needs",
    )
    _add_compact_arg(p)
    _add_output_arg(p)


def _add_program_and_limit(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--program",
        default=None,
        metavar="NAME",
        help="PROGRAM-ID of a unit in a file holding several (default: the outermost)",
    )
    _add_limit(p)


def _add_limit(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--limit",
        type=int,
        default=None,
        metavar="N",
        help="Longest list to show (default: 50, at most 500); a cut list is "
        "named under truncated",
    )


def _add_full_paths(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--depth",
        type=int,
        default=None,
        metavar="N",
        help="Program boundaries to cross at most (0: stay in the program; "
        "default: no limit)",
    )
    p.add_argument(
        "--full-paths",
        action="store_true",
        help="Give every hit its whole path, not one shared with an earlier hit",
    )


def _discover_copybook_dirs(root: Path) -> tuple[str, ...]:
    """Conventional copybook directories under *root* (``copy/``, ``cpy/``,
    ``copybooks/``, case-insensitive) plus any copybook-only directories
    :func:`discover_layout` finds, sorted and resolved; then the program
    directories that hold copybooks too, so a program's own folder is
    searched (ranked nearest first, as the scan ranks them: see
    :func:`_config_for`)."""
    from lucille.core.discovery import fill_exclusions, path_excluded

    excluded = fill_exclusions()
    discovered: set[Path] = set()
    program_dirs: set[Path] = set()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if not d.startswith(".")
            and d.lower() not in _SKIPPED_WALK_DIRS
            and not path_excluded(Path(dirpath) / d, excluded)
        )
        current = Path(dirpath)
        if current != root and current.name.lower() in _CONVENTIONAL_COPYBOOK_DIRS:
            if filenames or dirnames:
                discovered.add(current.resolve())
            dirnames[:] = []
            continue
        if any(Path(name).suffix.lower() in _PROGRAM_SUFFIXES for name in filenames):
            program_dirs.add(current.resolve())
    layout = discover_layout(str(root))
    shared: set[Path] = set()
    for entry in layout.copybook_dirs:
        candidate = Path(entry).resolve()
        if path_excluded(candidate, excluded):
            continue
        if candidate == root or candidate not in program_dirs:
            discovered.add(candidate)
        else:
            shared.add(candidate)
    return tuple(str(p) for p in [*sorted(discovered), *sorted(shared - discovered)])


def _config_for(args: argparse.Namespace, root: Path) -> ProjectConfig:
    """The config the workspace answers with: the one the CLI found or was
    given, else ``--root``'s own ``lucille.toml``; ``--copybook-path`` (merged
    with the file's by the CLI already) wins over the file. When neither a
    config file nor ``--copybook-path`` sets ``copybook_path`` (and
    ``--no-config`` / ``--config`` was not passed), conventional copybook
    directories under ``--root`` are discovered automatically."""
    from lucille.workspace.agent import root_config_file as _root_config_file

    config: ProjectConfig = getattr(args, "_project_config", None) or ProjectConfig()
    explicit = getattr(args, "_config_explicit", False)
    if not explicit and config.source is None:
        found = _root_config_file(root)
        if found is not None:
            try:
                config = load_project_config(path=found)
            except ConfigError as exc:
                _fail(str(exc))
    if args.copybook_path:
        config = replace(config, copybook_path=tuple(args.copybook_path))
    elif not explicit and not config.copybook_path:
        discovered = _discover_copybook_dirs(root)
        if discovered:
            config = replace(config, copybook_path=discovered)
            # Found folders have no order of their own: a COPY takes the
            # namesake nearest the program, as the scan's rows say. Only for
            # this command: _copybook_order takes the value away afterwards.
            if "LUCILLE_COPYBOOK_ORDER" not in os.environ:
                os.environ["LUCILLE_COPYBOOK_ORDER"] = "nearest"
                args._copybook_order_set = True
    from lucille.core.discovery import fill_exclusions, path_excluded

    excluded = fill_exclusions()
    if excluded:
        config = replace(
            config,
            copybook_path=tuple(
                path
                for path in config.copybook_path
                if not path_excluded(root / path, excluded)
            ),
        )
    return config


@contextlib.contextmanager
def _copybook_order(args: argparse.Namespace) -> Iterator[None]:
    """Run one command, then take away the ``LUCILLE_COPYBOOK_ORDER`` that
    :func:`_config_for` set for it (a value set before is never touched), so
    a later in-process command does not inherit the order."""
    try:
        yield
    finally:
        if getattr(args, "_copybook_order_set", False):
            os.environ.pop("LUCILLE_COPYBOOK_ORDER", None)
            args._copybook_order_set = False


def _workspace(args: argparse.Namespace) -> Any:
    from lucille.workspace.agent import (
        FactsStore,
        ToolError,
        Workspace,
        default_cache_dir,
    )

    root = Path(args.root).resolve()
    if not root.is_dir():
        _fail(f"--root is not a directory: {args.root}")
    if args.workers is not None and args.workers < 1:
        _fail("--workers must be 1 or more")
    if args.limit is not None and args.limit < 1:
        _fail("--limit must be 1 or more")
    try:
        workspace = Workspace(root, _config_for(args, root))
    except (ToolError, ConfigError) as exc:
        _fail(str(exc))
    for directory, reason in workspace.refused_copybook_dirs:
        print(
            f"warning: copybook directory {directory} is refused, so it is not "
            f"searched or readable: {reason}",
            file=sys.stderr,
        )
    from lucille.core.db import is_postgres_url

    cache_dir: str | Path | None = None
    scan_db: Path | str | None = None
    if not args.no_disk_cache:
        if args.cache_dir is not None and is_postgres_url(args.cache_dir):
            scan_db = str(args.cache_dir).strip()
            cache_dir = default_cache_dir()
        elif args.cache_dir is not None and Path(args.cache_dir).is_file():
            scan_db = Path(args.cache_dir).resolve()
            cache_dir = default_cache_dir()
        else:
            cache_dir = args.cache_dir or default_cache_dir()
    workspace.scan_db = scan_db
    workspace.facts_store = FactsStore(
        workspace,
        workers=args.workers,
        cache_dir=cache_dir,
    )
    return workspace


def _under_root(path: str | None, root: Path) -> str | None:
    """*path* as the tools name files: relative to *root*. A path typed
    from the current directory that exists there is converted; anything
    else is passed through for the tool to resolve (and refuse)."""
    if path is None:
        return None
    typed = Path(path)
    if typed.exists():
        try:
            return typed.resolve().relative_to(root).as_posix()
        except ValueError:
            return path
    return path


def _run(
    args: argparse.Namespace, title: str, call: Callable[[Any], dict[str, Any]]
) -> None:
    """Build the workspace, run *call* on its tools, print the answer.

    A request the tool cannot answer (unknown file, field, paragraph or
    program) exits 1 -- for an unknown name after printing the answer, whose
    ``found: false`` carries the suggestions (#924); an answer resting on a
    partly parsed program exits 2, the way every parsing subcommand does."""
    from lucille.workspace.agent import CobolTools, ToolError

    with _copybook_order(args):
        workspace = _workspace(args)
        tools = CobolTools(workspace)
        try:
            with workspace.lock:
                result = call(tools)
        except ToolError as exc:
            _fail(str(exc))
    if getattr(args, "output_format", "text") == "json":
        _json_out(result, args.compact, args.output)
    else:
        _text_out(render_envelope_text(title, result), args.output)
    answer = result.get("answer")
    if isinstance(answer, dict) and answer.get("found") is False:
        sys.exit(1)
    if any(c.get("kind") == "partial-parse" for c in result.get("caveats", ())):
        sys.exit(2)


def _parser(
    subparsers: Subparsers,
    name: str,
    help_text: str,
    description: str,
    examples: list[str],
) -> argparse.ArgumentParser:
    p: argparse.ArgumentParser = subparsers.add_parser(
        name,
        help=help_text,
        description=f"{description}\n\n{_ENVELOPE_NOTE}",
        epilog="Examples:\n" + "\n".join(f"  {e}" for e in examples),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    return p


# -- slice -------------------------------------------------------------------


def _build_slice_parser(subparsers: Subparsers) -> None:
    p = _parser(
        subparsers,
        "slice",
        "The statements that can affect one field (or that it affects)",
        "Only the statements of one program that can change a field's value "
        "(backward, the default) or that its value reaches (--forward), with "
        "the IFs, PERFORMs and EVALUATEs they run under, each cited at its "
        "file and line, copybook code included. Also lists the fields joined "
        "on the way and the ports (files, DB2 columns, CALL arguments) the "
        "values enter or leave by.",
        [
            "lu cobol analyze slice PROG.cbl WS-TOTAL",
            "lu cobol analyze slice PROG.cbl 'CUST-ID OF CUST-REC' --forward",
            "lu cobol analyze slice src/PROG.cbl WS-TOTAL --root . --json",
        ],
    )
    p.add_argument("file", help="Source file")
    p.add_argument("field", help="Data item ('X OF Y' when the name repeats)")
    p.add_argument(
        "--forward",
        action="store_true",
        help="What the field's value feeds, rather than what feeds it",
    )
    p.add_argument(
        "--aliases",
        action="store_true",
        help="Also follow inexact REDEFINES / record-area aliases (listed "
        "under aliases_not_followed otherwise)",
    )
    _add_program_and_limit(p)
    _add_workspace_args(p)
    p.set_defaults(func=_cmd_slice)


def _cmd_slice(args: argparse.Namespace) -> None:
    root = Path(args.root).resolve()
    direction = "forward" if args.forward else "backward"
    _run(
        args,
        f"slice {args.field} ({direction})",
        lambda tools: tools.slice(
            _under_root(args.file, root),
            args.field,
            direction,
            args.program,
            args.limit,
            args.aliases,
        ),
    )


# -- brief -------------------------------------------------------------------


def _build_brief_parser(subparsers: Subparsers) -> None:
    p = _parser(
        subparsers,
        "brief",
        "A one-screen summary of a program",
        "A program on one page: its calling interface, files and their "
        "create/read/update/delete use, SQL tables, calls, CICS and DL/I "
        "use, unreachable paragraphs, health grade, worst lint findings, the "
        "JCL steps that run it, control-flow notes and other files declaring "
        "the same PROGRAM-ID. A PL/I or assembler file: its calls and "
        "includes.",
        [
            "lu cobol analyze brief PROG.cbl",
            "lu cobol analyze brief PROG.cbl --follow-calls",
            "lu cobol analyze brief src/PROG.cbl --root . --json",
        ],
    )
    p.add_argument("file", help="Source file")
    p.add_argument(
        "--follow-calls",
        action="store_true",
        help="Also every program it runs through CALL / LINK / XCTL, each "
        "with the files and SQL tables it uses",
    )
    _add_program_and_limit(p)
    _add_workspace_args(p)
    p.set_defaults(func=_cmd_brief)


def _cmd_brief(args: argparse.Namespace) -> None:
    root = Path(args.root).resolve()
    _run(
        args,
        "brief",
        lambda tools: tools.program_brief(
            _under_root(args.file, root), args.program, args.limit, args.follow_calls
        ),
    )


# -- callers-of --------------------------------------------------------------


def _build_callers_of_parser(subparsers: Subparsers) -> None:
    p = _parser(
        subparsers,
        "callers-of",
        "Who PERFORMs a paragraph, or CALLs / LINKs / XCTLs a program",
        "For a paragraph or section (give FILE): every PERFORM, GO TO and "
        "fall-through into it, and whether it is reachable. For a PROGRAM-ID "
        "(no FILE): every CALL, LINK and XCTL to it under --root, each with "
        "how it links (static, dynamic) and whether the caller runs online, "
        "in batch or under IMS, and the load modules a link-edit deck binds "
        "it into.",
        [
            "lu cobol analyze callers-of 2000-READ-INPUT PROG.cbl",
            "lu cobol analyze callers-of CUSTUPD --root src",
        ],
    )
    p.add_argument("name", help="Paragraph, section or PROGRAM-ID")
    p.add_argument(
        "file",
        nargs="?",
        default=None,
        help="File holding the paragraph; omit for a PROGRAM-ID",
    )
    _add_program_and_limit(p)
    _add_workspace_args(p)
    p.set_defaults(func=_cmd_callers_of)


def _cmd_callers_of(args: argparse.Namespace) -> None:
    root = Path(args.root).resolve()
    _run(
        args,
        f"callers-of {args.name}",
        lambda tools: tools.callers_of(
            _under_root(args.file, root), args.name, args.program, args.limit
        ),
    )


# -- where-from --------------------------------------------------------------


def _build_where_from_parser(subparsers: Subparsers) -> None:
    p = _parser(
        subparsers,
        "where-from",
        "Where a field's value comes from, across programs",
        "The fields, datasets, DB2 columns and CALL arguments whose values "
        "flow into a field, followed across programs through CALLs, files "
        "and tables, each hit with its path from the field. trail_ends are "
        "the ultimate sources. With --statements (and FILE): only the "
        "statements of that one program that can change the field, with the "
        "IFs, PERFORMs and EVALUATEs they run under, each at its file and "
        "line.",
        [
            "lu cobol analyze where-from WS-TOTAL PROG.cbl",
            "lu cobol analyze where-from WS-TOTAL PROG.cbl --statements",
            "lu cobol analyze where-from CUST-BALANCE --root src --depth 1",
        ],
    )
    p.add_argument("field", help="Data item ('X OF Y' when the name repeats)")
    p.add_argument(
        "file",
        nargs="?",
        default=None,
        help="File declaring the field (default: every program declaring it)",
    )
    p.add_argument(
        "--program",
        default=None,
        metavar="NAME",
        help="PROGRAM-ID of a unit in a file holding several (default: the outermost)",
    )
    p.add_argument(
        "--statements",
        action="store_true",
        help="The statements of FILE that can change the field, not the "
        "fields across programs (needs FILE)",
    )
    p.add_argument(
        "--aliases",
        action="store_true",
        help="With --statements: also follow inexact REDEFINES / record-area "
        "aliases (listed under aliases_not_followed otherwise)",
    )
    _add_full_paths(p)
    _add_limit(p)
    _add_workspace_args(p)
    p.set_defaults(func=_cmd_where_from)


def _cmd_where_from(args: argparse.Namespace) -> None:
    root = Path(args.root).resolve()
    if args.depth is not None and args.depth < 0:
        _fail("--depth must be 0 or more")
    if args.statements:
        if args.file is None:
            _fail("--statements needs the FILE holding the field")
        _run(
            args,
            f"slice {args.field} (backward)",
            lambda tools: tools.slice(
                _under_root(args.file, root),
                args.field,
                "backward",
                args.program,
                args.limit,
                args.aliases,
            ),
        )
        return
    if args.aliases:
        _fail("--aliases goes with --statements")
    _run(
        args,
        f"where-from {args.field}",
        lambda tools: tools.where_from(
            args.field,
            _under_root(args.file, root),
            args.program,
            args.depth,
            args.limit,
            args.full_paths,
        ),
    )


# -- find-statements ---------------------------------------------------------


def _build_find_statements_parser(subparsers: Subparsers) -> None:
    p = _parser(
        subparsers,
        "find-statements",
        "Parsed statements by verb, operand, text or paragraph",
        "Every parsed statement matching all the filters given (copybook code "
        "included, comments not), in one file or every program under --root. "
        "With --operand (a data item, file or DB2 table), programs_by_role "
        "counts the programs that change it and those that only read it.",
        [
            "lu cobol analyze find-statements --verb 'EXEC CICS LINK'",
            "lu cobol analyze find-statements --operand CUST-BALANCE --role write",
            "lu cobol analyze find-statements PROG.cbl --verb WRITE --paragraph 3000-OUT",
        ],
    )
    p.add_argument(
        "file",
        nargs="?",
        default=None,
        help="Only this file (default: every program under --root)",
    )
    p.add_argument(
        "--verb",
        default=None,
        help="Verb or its start: WRITE, EXEC CICS, EXEC SQL SELECT",
    )
    p.add_argument(
        "--operand", default=None, help="Data or file name the statement uses"
    )
    p.add_argument(
        "--role",
        default=None,
        help="The operand's role: read, write, condition, ...",
    )
    p.add_argument("--literal", default=None, help="Text on the statement's line")
    p.add_argument(
        "--paragraph", default=None, help="Only statements in this paragraph"
    )
    _add_program_and_limit(p)
    _add_workspace_args(p)
    p.set_defaults(func=_cmd_find_statements)


def _cmd_find_statements(args: argparse.Namespace) -> None:
    root = Path(args.root).resolve()
    _run(
        args,
        "find-statements",
        lambda tools: tools.find_statements(
            args.verb,
            args.operand,
            args.role,
            args.literal,
            args.paragraph,
            _under_root(args.file, root),
            args.program,
            args.limit,
        ),
    )


# -- change-scope ------------------------------------------------------------


def _build_change_scope_parser(subparsers: Subparsers) -> None:
    p = _parser(
        subparsers,
        "change-scope",
        "Everything a change to one field touches: lines, records, recompiles",
        "What widening (or any change to the declaration of) one field "
        "touches, in one answer: every line under --root that refers to it "
        "(statements and other data items' clauses, cited in the copybook "
        "when it comes from one; declarations, comments and look-alike names "
        "left out), every 01 / 77 record that holds it and so changes length, "
        "and every program to recompile because its source declares the "
        "field, directly or through nested copybooks. A field a COPY ... "
        "REPLACING renames is found under its member spelling (:P:-AMT) or "
        "any program's (CURR-AMT). With --to PIC: what breaks at that new "
        "size instead, before any edit: a summary first (programs to change, "
        "programs to recompile, records and files that change size, jobs to "
        "rerun, .cut test suites to rerun), then every receiver that "
        "truncates the new value and every record, file, dataset, CALL and "
        "REDEFINES whose layout must change with it, each told once, over "
        "the COBOL under --root. The copybook folders, the job folders and "
        "the PROC library under --root are found without a flag.",
        [
            "lu cobol analyze change-scope CUST-BAL --root .",
            "lu cobol analyze change-scope ':P:-AMT' --copybook-path copy",
            "lu cobol analyze change-scope 'AUD-DATE OF ACCT-REC' --json",
            "lu cobol analyze change-scope CUST-FICO-CREDIT-SCORE --copybook CVCUS01Y",
            "lu cobol analyze change-scope CUST-BAL --to 'S9(11)V99' --root src",
        ],
    )
    p.add_argument(
        "field",
        help="Data item, as a program or its copybook spells it ('X OF Y' "
        "when the name repeats)",
    )
    p.add_argument(
        "--program",
        default=None,
        metavar="NAME",
        help="Only this PROGRAM-ID's declarations (default: every program)",
    )
    p.add_argument(
        "--copybook",
        default=None,
        metavar="MEMBER",
        help="Only the declaration in this copybook, when two copybooks "
        "declare the same name (default: every declaration)",
    )
    p.add_argument(
        "--to",
        default=None,
        metavar="PIC",
        help="The new PICTURE: report what breaks at that size (exit 1 on a "
        "warning or error finding), not what refers to the field",
    )
    p.add_argument(
        "--usage",
        default=None,
        metavar="USAGE",
        help="With --to: the new USAGE (default: the field keeps its own)",
    )
    p.add_argument(
        "--jcl",
        action="append",
        default=[],
        metavar="PATH",
        help="With --to: JCL file or folder whose DD statements bind programs "
        "to datasets, so the change is followed through them (repeatable; "
        "default: the folders of job members under --root)",
    )
    p.add_argument(
        "--proc-path",
        action="append",
        default=[],
        metavar="DIR",
        help="With --to: folder of cataloged PROCs, to expand EXEC PROC= "
        "steps in --jcl (repeatable; default: the PROC library under --root)",
    )
    p.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="log on stderr how far it is: the facts found, a line every 100 "
        "programs, each slow parse",
    )
    p.add_argument(
        "--debug",
        action="store_true",
        help="log everything, with every program's parse time",
    )
    _add_workspace_args(p)
    p.set_defaults(func=_cmd_change_scope, limit=None)


def _widen_copybook_dirs(args: argparse.Namespace, root: Path) -> list[str]:
    """The copybook folders a ``--to`` run is given: the ones typed, else
    (when no config names any) the ones found under ``--root``, as the plain
    form finds them. A config's own folders reach the check by themselves."""
    if args.copybook_path:
        return list(args.copybook_path)
    config: ProjectConfig = getattr(args, "_project_config", None) or ProjectConfig()
    if getattr(args, "_config_explicit", False) or config.copybook_path:
        return []
    return list(_config_for(args, root).copybook_path)


def _widen_jcl(args: argparse.Namespace, root: Path) -> tuple[list[str], list[str]]:
    """``(--jcl, --proc-path)`` for a ``--to`` run: what was typed, else the
    folders of job members and the PROC library found under ``--root``, so
    the datasets and jobs are followed without a flag."""
    if args.jcl or args.proc_path:
        return list(args.jcl), list(args.proc_path)
    from .ask import Checkout

    checkout = Checkout(discover_layout(str(root)))
    return (
        [str(root / d) for d in checkout.job_dirs()],
        [str(root / b) for b in checkout.proc_bases()],
    )


def _widen_extra_flags(args: argparse.Namespace) -> list[str]:
    """Config and cache flags forwarded from ``change-scope`` to ``check widen``."""
    flags: list[str] = []
    if getattr(args, "_config_explicit", False):
        config = getattr(args, "_project_config", None)
        if isinstance(config, ProjectConfig) and config.source is not None:
            flags += ["--config", str(Path(config.source).resolve())]
        else:
            flags.append("--no-config")
    if getattr(args, "cache_dir", None) is not None:
        flags += ["--cache-dir", str(args.cache_dir)]
    if getattr(args, "no_disk_cache", False):
        flags.append("--no-disk-cache")
    return flags


def _widen_argv(args: argparse.Namespace, result: str) -> list[str]:
    """``lu cobol check widen``'s words for ``change-scope FIELD --to PIC``,
    its JSON answer written to the file *result*."""
    root = Path(args.root).resolve()
    argv = [
        "check",
        "widen",
        args.field,
        args.root,
        "--to",
        args.to,
        # `--to`'s help promises exit 1 on a finding: a warning or an error
        "--fail-on",
        "warning",
        *_widen_extra_flags(args),
    ]
    if args.program:
        argv += ["--program", args.program]
    for directory in _widen_copybook_dirs(args, root):
        argv += ["--copybook-path", directory]
    if args.workers is not None:
        argv += ["--workers", str(args.workers)]
    if args.usage:
        argv += ["--usage", args.usage]
    jcl, procs = _widen_jcl(args, root) if root.is_dir() else ([], [])
    for flag, values in (("--jcl", jcl), ("--proc-path", procs)):
        for value in values:
            argv += [flag, value]
    return [*argv, "--json", "--output", result]


def _tests_for(programs: list[str], root: Path) -> list[str]:
    """The ``.cut`` suites under *root* that test one of *programs* (a suite
    is named after its program: ``PAYROLL.cut``, ``PAYROLL.errors.cut``)."""
    # Imported here: the scanner loads every language's parser.
    from lucille.scan.api import find_suites

    wanted = {name.upper() for name in programs}
    return [
        suite.relative_to(root).as_posix()
        for suite in find_suites(root)
        if suite.name.split(".", 1)[0].upper() in wanted
    ]


def _widen(args: argparse.Namespace) -> int:
    """Run the ``--to`` check and print its answer with the tests to rerun
    added to the summary; the check's exit status."""
    import json
    import tempfile

    root = Path(args.root).resolve()
    with tempfile.TemporaryDirectory(prefix="lucille-widen-") as scratch:
        result = Path(scratch, "widen.json")
        try:
            with _copybook_order(args):
                status = cobol_main(_widen_argv(args, str(result)))
        except SystemExit as exc:
            status = exc.code if isinstance(exc.code, int) else 1
        if not result.is_file():
            return status
        data = json.loads(result.read_text("utf-8"))
    if data.get("impact"):
        data["impact"]["tests"] = _tests_for(data["impact"]["recompile"], root)
    if getattr(args, "output_format", "text") == "json":
        _json_out(data, args.compact, args.output)
    else:
        text = _widening_text(data)
        if data.get("problems"):
            text += "Problems:\n" + "".join(f"  - {p}\n" for p in data["problems"])
        _text_out(text, args.output)
    return status


def _typed_proc_path(args: argparse.Namespace) -> list[str]:
    """The ``--proc-path`` folders typed on the command line: the ones
    lucille.toml's ``proc_path`` filled in are not a flag the user gave
    (the parse records which flags were typed; a typed one that names the
    config's own folder is still typed)."""
    provided = getattr(args, "_provided_dests", None)
    if provided is not None:
        return list(args.proc_path or []) if "proc_path" in provided else []
    config: ProjectConfig = getattr(args, "_project_config", None) or ProjectConfig()
    from_config = set(config.proc_path)
    return [p for p in args.proc_path or [] if p not in from_config]


def _log_to_stderr(args: argparse.Namespace) -> None:
    """Send ``lucille``'s log records to stderr at the level ``-v`` or
    ``--debug`` asks for; nothing without either."""
    import logging

    level = (
        logging.DEBUG
        if getattr(args, "debug", False)
        else logging.INFO
        if getattr(args, "verbose", False)
        else None
    )
    if level is None:
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter(
            "lu cobol analyze: %(asctime)s %(levelname)s %(name)s: %(message)s"
        )
    )
    root = logging.getLogger("lucille")
    root.addHandler(handler)
    root.setLevel(level)


def _cmd_change_scope(args: argparse.Namespace) -> None:
    _log_to_stderr(args)
    if args.to is not None:
        if args.copybook:
            _fail("--copybook does not go with --to")
        sys.exit(_widen(args))
    if args.usage or args.jcl or _typed_proc_path(args):
        _fail("--usage, --jcl and --proc-path go with --to")
    _run(
        args,
        f"change-scope {args.field}",
        lambda tools: tools.change_scope(args.field, args.program, args.copybook),
    )


# -- dataset-users / jobs-running (JCL) --------------------------------------


def _build_dataset_users_parser(subparsers: Subparsers) -> None:
    p = _parser(
        subparsers,
        "dataset-users",
        "Every job, step and program that uses a dataset or DB2 table",
        "Every JCL job, step and program under --root that uses a dataset "
        "or DB2 table, and whether it reads, creates, extends or writes it; "
        "jobs_by_effect counts the jobs that change it and those that only "
        "read it. For a table, also the DSNTEP2/4, DSNTIAD and DSNTIAUL "
        "steps' SQL and the COBOL programs whose EXEC SQL uses it. Needs the "
        "lucille.jcl.",
        [
            "lu cobol analyze dataset-users PROD.PAY.MASTER",
            "lu cobol analyze dataset-users 'PROD.PAY.**' --root jcl-and-src",
        ],
    )
    p.add_argument("dataset", help="Dataset name; z/OS wildcards %%, *, ** allowed")
    _add_limit(p)
    _add_workspace_args(p)
    p.set_defaults(func=_cmd_dataset_users)


def _cmd_dataset_users(args: argparse.Namespace) -> None:
    _run(
        args,
        f"dataset-users {args.dataset}",
        lambda tools: tools.dataset_users(args.dataset, args.limit),
    )


def _build_jobs_running_parser(subparsers: Subparsers) -> None:
    p = _parser(
        subparsers,
        "jobs-running",
        "Every JCL step that runs a program, with its DD -> dataset bindings",
        "Every JCL step under --root that runs a program (directly or "
        "through a launcher such as IKJEFT01), each SELECT file bound to its "
        "DD and dataset, the DDs the step does not code, and each job step "
        "by step (datasets read and written, SORT / IDCAMS control cards, "
        "which step feeds which). Needs lucille.jcl.",
        [
            "lu cobol analyze jobs-running PAYCALC",
            "lu cobol analyze jobs-running PAYCALC --follow-calls --json",
        ],
    )
    p.add_argument("program", help="Program name, as PGM= names it")
    p.add_argument(
        "--follow-calls",
        action="store_true",
        help="Also every program it CALLs / LINKs / XCTLs in turn, with its language",
    )
    _add_limit(p)
    _add_workspace_args(p)
    p.set_defaults(func=_cmd_jobs_running)


def _cmd_jobs_running(args: argparse.Namespace) -> None:
    _run(
        args,
        f"jobs-running {args.program}",
        lambda tools: tools.jobs_running(args.program, args.limit, args.follow_calls),
    )


def build_question_parsers(subparsers: Subparsers) -> None:
    """Add every subcommand of this module, in :data:`QUESTION_COMMANDS`
    order."""
    _build_slice_parser(subparsers)
    _build_brief_parser(subparsers)
    _build_callers_of_parser(subparsers)
    _build_where_from_parser(subparsers)
    _build_find_statements_parser(subparsers)
    _build_change_scope_parser(subparsers)
    _build_dataset_users_parser(subparsers)
    _build_jobs_running_parser(subparsers)
