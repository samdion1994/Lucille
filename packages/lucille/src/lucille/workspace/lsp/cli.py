"""CLI entry point for ``lu lsp``."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from lucille.workspace.lsp.server import LspServer


def _build_parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Start the Lucille Language Server Protocol (LSP) server over stdio "
            "for VS Code, Neovim, Emacs, and other editors (COBOL, JCL, PL/I, HLASM)."
        ),
    )
    parser.add_argument(
        "--stdio",
        action="store_true",
        default=True,
        help="Communicate over standard input/output (default).",
    )
    parser.add_argument(
        "--root",
        metavar="DIR",
        help="Workspace root directory (overrides client rootUri if set).",
    )
    parser.add_argument(
        "--log-file",
        metavar="PATH",
        help="Write LSP server debug logs to PATH (never writes logs to stdout).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable verbose debug logging to stderr or --log-file.",
    )
    return parser


def _configure_logging(log_file: str | None, verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.WARNING
    if log_file:
        logging.basicConfig(
            filename=log_file,
            level=level,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
            force=True,
        )
    elif verbose:
        logging.basicConfig(
            stream=sys.stderr,
            level=level,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
            force=True,
        )


def main(argv: Sequence[str], prog: str = "lu lsp") -> int:
    """Parse ``lu lsp`` arguments and run the stdio LSP server."""
    parser = _build_parser(prog)
    try:
        args = parser.parse_args(list(argv))
    except SystemExit as exc:
        if exc.code is None:
            return 0
        return exc.code if isinstance(exc.code, int) else 2

    _configure_logging(args.log_file, args.verbose)
    root = Path(args.root).resolve() if args.root else None
    server = LspServer(sys.stdin.buffer, sys.stdout.buffer, root=root)
    return server.run()
