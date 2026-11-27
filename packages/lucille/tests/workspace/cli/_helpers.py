"""Shared by the workspace command tests."""

from __future__ import annotations

import argparse

from lucille.workspace.api import cobol_commands


def workspace_parser() -> argparse.ArgumentParser:
    """A parser holding the workspace commands alone (no cobol commands, no
    format flags), to check what each command's own parser accepts."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command")
    for build in cobol_commands().values():
        build(subparsers)
    return parser
