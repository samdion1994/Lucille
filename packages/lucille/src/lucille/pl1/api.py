"""The public surface of :mod:`lucille.pl1` for the other lucille packages.

Other packages import PL/I support from here (or from ``lucille.pl1``), never
from the modules below it (``.importlinter``).
"""

from __future__ import annotations

from collections.abc import Sequence

from . import (
    BatchResult,
    ErrorRecoveryMode,
    ParseResult,
    PL1Parser,
    PL1Program,
    parse_files,
    parse_pl1,
)
from ._margins import apply_margins
from ._preprocess import apply_preprocessor
from .models.schema import AST_JSON_SCHEMA, AST_SCHEMA_VERSION

#: The suffixes a PL/I program is kept under on a PC checkout.
SOURCE_SUFFIXES: tuple[str, ...] = (".pli", ".pl1")

#: The suffixes a member a program ``%INCLUDE``s is kept under.
MEMBER_SUFFIXES: tuple[str, ...] = (".inc", ".incl", ".plinc", ".pli", ".pl1")

#: What the parser leaves out, for tools that report on a parsed program.
LIMITS = (
    "the PL/I parser reads procedures, ENTRY, CALL, FETCH and %INCLUDE "
    "only: no DECLARE FILE or record I/O, and no EXEC SQL / EXEC CICS"
)

#: The verbs ``lu pl1`` lists, with their one-line help. ``tokenize`` and
#: ``batch`` work too but are not listed (``parse DIR`` is ``batch``).
_COMMAND_HELP = {
    "parse": "Parse PL/I to a JSON AST (a DIR: every file)",
    "deps": "CALL, FETCH and %INCLUDE dependencies",
}


def main(argv: Sequence[str], prog: str = "lu pl1") -> int:
    """Run the ``lu pl1`` command line *argv* and return its exit code:
    0 clean, 1 a partial AST (collect-all), 2 a usage or parse error.
    ``--help`` returns 0; nothing raises ``SystemExit``."""
    from .cli.parse import main as cli_main

    try:
        return cli_main(list(argv), prog=prog)
    except SystemExit as exc:
        if exc.code is None:
            return 0
        return exc.code if isinstance(exc.code, int) else 2


def command_help() -> dict[str, str]:
    """``{verb: one-line help}`` of the verbs ``lu pl1`` lists."""
    return dict(_COMMAND_HELP)


__all__ = [
    "AST_JSON_SCHEMA",
    "AST_SCHEMA_VERSION",
    "LIMITS",
    "apply_margins",
    "apply_preprocessor",
    "MEMBER_SUFFIXES",
    "SOURCE_SUFFIXES",
    "BatchResult",
    "ErrorRecoveryMode",
    "PL1Parser",
    "PL1Program",
    "ParseResult",
    "command_help",
    "main",
    "parse_files",
    "parse_pl1",
]
