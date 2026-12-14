"""The ``lu mcp`` command: run the MCP server on stdin/stdout.

The parser and help need no ``[mcp]`` extra; the server modules, which import
the SDK, load only when the server starts. Exit codes: 0 after a clean
shutdown, 2 for a usage or setup error (bad flag, root or config).
"""

from __future__ import annotations

import argparse
import logging
import sys
import textwrap
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from lucille.core import selfexec
from lucille.workspace import agent

PROG = "lu mcp"


class _UsageError(Exception):
    pass


def _tool_list() -> str:
    """The server's tools by group, for ``--help``."""
    return "\n".join(
        textwrap.fill(
            ", ".join(names),
            width=78,
            initial_indent=f"  {group}: ",
            subsequent_indent="    ",
        )
        for group, names in agent.TOOL_GROUPS.items()
    )


def build_parser(prog: str = PROG) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=prog,
        # --config / --no-config only in full: an abbreviation such as
        # --conf or --no-c is an error, as lu cobol always made it.
        allow_abbrev=False,
        description=(
            "Run a Model Context Protocol server on stdin/stdout, answering "
            "questions about the COBOL under --root. Every location in an "
            "answer is a file and line on disk, and every answer names what "
            "could not be checked. lucille.toml is read from --root itself "
            "(never from a parent directory); --config FILE reads another "
            "and --no-config none. Under a copybook directory outside --root "
            "only copybook members are readable, and /, the home directory, "
            "their ancestors, hidden and system directories are refused as "
            "copybook directories. Needs the [mcp] extra."
        ),
        epilog=(
            "Tools (--tools picks groups or names; auto is core, edit, scan and "
            "cli, "
            "plus jcl when the root holds JCL and map when it holds a built "
            "floorplan):\n" + _tool_list() + "\n\nExamples:\n"
            "  lu mcp --root /path/to/checkout\n"
            "  lu mcp --root . --config ci/lucille.toml --tools all\n"
            "  claude mcp add cobol -- lu mcp --root /path/to/checkout\n"
            "  copilot mcp add cobol -- lu mcp --root /path/to/checkout"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--root",
        default=".",
        help="Directory the server answers about; files outside it (and its "
        "copybook directories) are refused (default: the current directory)",
    )
    p.add_argument(
        "--config",
        metavar="FILE",
        default=None,
        help="Read this lucille.toml instead of the one in --root",
    )
    p.add_argument(
        "--no-config",
        action="store_true",
        help="Read no lucille.toml at all",
    )
    p.add_argument(
        "--cache-size",
        type=int,
        default=32,
        metavar="N",
        help="Parsed programs to keep in memory (default: 32)",
    )
    p.add_argument(
        "--tools",
        default="auto",
        metavar="SPEC",
        help="Tools to offer: auto (default: core, edit, scan and cli, plus "
        "the JCL tools when the root holds JCL and map when it holds a built "
        "floorplan), all, or a comma-separated list of groups (core, data, "
        "jcl, edit, map, scan, cli) and tool names. scan reads the lu scan "
        "database; cli runs any other lu command (run_command for those that "
        "only print, run_write_command for the rest). Every tool's definition "
        "is sent to the model on every turn, so fewer tools cost fewer tokens",
    )
    p.add_argument(
        "--max-answer-bytes",
        type=int,
        default=None,
        metavar="N",
        help="Size budget of one tool result: longer lists are halved until "
        "it fits, each cut listed under truncated (default: 24000; 0: none)",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=None,
        metavar="N",
        help="Processes that parse programs for the cross-program indexes "
        "(default: the CPUs, at most 8; 1: parse in the server process)",
    )
    p.add_argument(
        "--cache-dir",
        default=None,
        metavar="DIR",
        help="Where per-file facts are kept between server starts, so a "
        "restarted server parses only what changed (default: the facts "
        "folder `lu cache info` lists)",
    )
    p.add_argument(
        "--no-disk-cache",
        action="store_true",
        help="Keep facts in memory only: every start parses the whole root",
    )
    p.add_argument(
        "--no-warm-up",
        action="store_true",
        help="Do not parse the root in the background at start; the first "
        "cross-program question does it instead",
    )
    p.add_argument(
        "--max-file-bytes",
        type=int,
        default=None,
        metavar="N",
        help="Never parse a program larger than N bytes on disk: a tool call "
        "on it fails and the cross-program indexes list it as failed "
        "(default: lucille.toml's limits.max_file_bytes, else 16 MiB; 0: none)",
    )
    p.add_argument(
        "--file-timeout",
        type=float,
        default=None,
        metavar="SECONDS",
        help="Stop a worker still parsing one program for the cross-program "
        "indexes after SECONDS; the file is listed as failed (default: "
        "lucille.toml's limits.timeout_seconds, else 300; 0: none). A parse in "
        "the server process (--workers 1, or a few files) is not stopped",
    )
    p.add_argument(
        "--no-mock",
        action="store_true",
        help="Leave out the lucille.mock runners (run_tests, affected_tests, ...)",
    )
    p.add_argument(
        "--timeout",
        type=int,
        default=1800,
        metavar="SECONDS",
        help="Seconds one lucille.mock runner call may run (default: 1800)",
    )
    p.add_argument(
        "--log-level",
        type=str.upper,
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default="WARNING",
        help="Least severe server log message written (default: WARNING). "
        "Logs go to stderr; stdout is the protocol",
    )
    p.add_argument(
        "--log-file",
        metavar="FILE",
        help="Append the log to FILE instead of stderr",
    )
    return p


class _StderrHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """Writes to whatever ``sys.stderr`` is when a record is emitted, not
    the stream it was when the handler was made."""

    def __init__(self) -> None:
        super().__init__(sys.stderr)

    @property
    def stream(self) -> Any:
        return sys.stderr

    @stream.setter
    def stream(self, value: Any) -> None:
        pass


def configure_logging(level: str, log_file: str | None = None) -> logging.Handler:
    """Send the ``lucille`` loggers at *level* and above to *log_file*, or to
    stderr (never stdout, which carries the protocol); the handler (#65)."""
    handler: logging.Handler = (
        logging.FileHandler(log_file, encoding="utf-8")
        if log_file
        else _StderrHandler()
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    logger = logging.getLogger("lucille")
    for old in [h for h in logger.handlers if getattr(h, "_lucille_mcp", False)]:
        logger.removeHandler(old)
        old.close()
    handler._lucille_mcp = True  # type: ignore[attr-defined]
    logger.addHandler(handler)
    logger.setLevel(level)
    return handler


def _project_config(args: argparse.Namespace) -> agent.ProjectConfig | None:
    """The config the user named, or None to read lucille.toml from --root."""
    if args.no_config:
        if args.config is not None:
            raise _UsageError("--config and --no-config cannot be combined")
        return agent.ProjectConfig()
    if args.config is None:
        return None
    try:
        return agent.load_project_config(path=args.config)
    except agent.ConfigError as exc:
        raise _UsageError(str(exc)) from exc


def _file_limits(
    args: argparse.Namespace, config: agent.ProjectConfig
) -> tuple[int | None, float | None]:
    """``(max_file_bytes, timeout_seconds)`` for the facts pool (#42): the
    flag, else ``lucille.toml``'s ``limits``, else the default; 0 is none."""
    from lucille.core.isolated import timeout_problem

    max_bytes = args.max_file_bytes
    if max_bytes is None:
        max_bytes = config.limits.max_file_bytes or agent.DEFAULT_MAX_FILE_BYTES
    elif max_bytes < 0:
        raise _UsageError("--max-file-bytes must be 0 or more")
    timeout = args.file_timeout
    if timeout is None:
        timeout = config.limits.timeout_seconds or agent.DEFAULT_FILE_TIMEOUT_SECONDS
    elif timeout != 0 and (problem := timeout_problem(timeout)) is not None:
        raise _UsageError(f"--file-timeout {problem}, or 0 for none")
    return (max_bytes or None), (timeout or None)


def _check_root(root: str) -> None:
    """Refuse a root that is the whole disk or the home folder: a client
    that starts the server from ``/`` turns ``--root .`` into an index of
    everything, and the first answer never comes."""
    try:
        found = Path(root).resolve()
    except (OSError, RuntimeError):
        return
    try:
        home: Path | None = Path.home().resolve()
    except (OSError, RuntimeError):
        home = None
    if found == Path(found.anchor) or (home is not None and found == home):
        where = "the root of the disk" if found != home else "the home folder"
        raise _UsageError(
            f"workspace root {found} is {where}: start the server in the "
            "checkout, or name it with --root /path/to/checkout"
        )


def _load_run_stdio() -> Any:
    """The MCP server's entry point, or a usage error naming what is missing."""
    try:
        from lucille.mcp.cobol import run_stdio
    except ImportError as exc:
        if selfexec.frozen():
            raise _UsageError(
                "the standalone lu binary has no MCP server: install Lucille "
                "with its [mcp] extra (uv tool install 'lucille[mcp] @ ...', "
                "see the README) to run `lu mcp`"
            ) from exc
        raise _UsageError(
            f"the MCP server needs lucille's [mcp] extra ({exc})"
        ) from exc
    return run_stdio


def _serve(args: argparse.Namespace) -> None:
    run_stdio = _load_run_stdio()
    if args.timeout < 1:
        raise _UsageError("--timeout must be 1 or more")
    mock_timeout = None if args.no_mock else args.timeout
    try:
        configure_logging(args.log_level, args.log_file)
    except OSError as exc:
        raise _UsageError(f"--log-file: {exc}") from exc
    _check_root(args.root)
    # Checked before any branch, so --tools none rejects a bad config too.
    config = _project_config(args)
    if args.tools.strip().lower() == "none":
        if mock_timeout is None:
            raise _UsageError("--tools none with --no-mock leaves no tool to serve")
        from lucille.mcp.mock import run_stdio as run_mock_stdio

        # The Workspace below checks this on the default path (#103).
        if not Path(args.root).is_dir():
            raise _UsageError(f"workspace root is not a directory: {args.root}")
        run_mock_stdio(args.root, "none", mock_timeout)
        return
    try:
        workspace = agent.Workspace(args.root, config, cache_size=args.cache_size)
    except (agent.ToolError, agent.ConfigError) as exc:
        raise _UsageError(str(exc)) from exc
    for directory, reason in workspace.refused_copybook_dirs:
        # stderr: over stdio, stdout is the protocol channel.
        print(
            f"warning: copybook directory {directory} (from "
            f"{workspace.config.source}) is refused, so it is not searched or "
            f"readable: {reason}",
            file=sys.stderr,
        )
    try:
        agent.select_tools(args.tools, workspace)
    except ValueError as exc:
        raise _UsageError(str(exc)) from exc
    budget = (
        agent.DEFAULT_ANSWER_BYTES
        if args.max_answer_bytes is None
        else args.max_answer_bytes
    )
    if budget < 0:
        raise _UsageError("--max-answer-bytes must be 0 or more")
    if args.workers is not None and args.workers < 1:
        raise _UsageError("--workers must be 1 or more")
    workspace.max_file_bytes, timeout = _file_limits(args, workspace.config)
    workspace.facts_store = agent.FactsStore(
        workspace,
        workers=args.workers,
        timeout_seconds=timeout,
        cache_dir=(
            None
            if args.no_disk_cache
            else (args.cache_dir or agent.default_cache_dir())
        ),
    )
    run_stdio(
        workspace,
        args.tools,
        budget or None,
        warm_up=not args.no_warm_up,
        mock_timeout=mock_timeout,
    )


def main(
    argv: Sequence[str] | None = None,
    prog: str = PROG,
    *,
    prepare_process: bool = False,
) -> int:
    """Run ``lu mcp`` with *argv* (default: ``sys.argv[1:]``).

    *prepare_process* is for a real command line that did not come through
    the ``lucille`` console script (``python -m lucille.mcp``): it installs the
    mock runners' termination handler and the state-directory migration
    unless ``--no-mock`` is given.
    """
    parser = build_parser(prog)
    try:
        args = parser.parse_args(sys.argv[1:] if argv is None else list(argv))
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    if prepare_process and not args.no_mock:
        from lucille.mock.api import prepare_process as prepare

        prepare()
    try:
        _serve(args)
    except _UsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0
