"""The ``lucille asm`` command line: ``parse`` and ``deps`` of HLASM programs.

``lint`` and ``analyze`` are listed by the shared command set but not yet
supported for HLASM: they exit 2 whatever their arguments (``--help``
included). Output is JSON (``--format json``, ``--json``), on stdout or in
the file ``-o`` names.

Exit codes: 0 every file parsed cleanly; 1 every file gave output, but
``--error-recovery collect-all`` (the default) skipped statements in at
least one, or the parse warned (a macro or COPY left unexpanded, a COPY
member missing from the macro library, statements
after END ignored, a ``--macro-path`` or ``$HLASM_MACLIB_PATH`` entry that
is not a directory, a file that decoded lossily or is EBCDIC with no record
separators and a length that is not a multiple of 80), so the output may
miss what they held (each error and warning is on stderr); 2 a usage
error, a missing or unreadable file, or a parse that produced no AST
(``fail-fast``).
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from lucille.core.cli_flags import (
    add_error_recovery,
    add_output,
    add_search_path,
    usage_error,
)
from lucille.core.exit_codes import FINDINGS, OK
from lucille.core.output import emit
from lucille.core.recovery import ErrorRecoveryMode
from lucille.core.source_io import read_source

from .macros.library import MACLIB_PATH_ENV
from .parser import parse_hlasm

#: The verbs ``lucille asm`` lists, with their one-line help.
COMMAND_HELP = {
    "parse": "Parse HLASM to a JSON AST",
    "deps": "Subprogram, CICS, IMS, MQ, Db2 and COPY dependencies",
    "lint": "Not yet supported",
    "analyze": "Not yet supported",
}

_NOT_SUPPORTED = ("lint", "analyze")


def build_parser(prog: str = "lucille asm") -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog=prog, description="Parse IBM High Level Assembler (HLASM) source."
    )
    sub = ap.add_subparsers(dest="command", required=True, metavar="<verb>")
    for name, help_text, description in (
        ("parse", COMMAND_HELP["parse"], "Parse HLASM programs to a JSON AST"),
        ("deps", COMMAND_HELP["deps"], "The dependencies of HLASM programs"),
    ):
        p = sub.add_parser(name, help=help_text, description=description)
        p.add_argument("files", nargs="+", metavar="FILE", help="Source files")
        add_output(p, ("json",), "json")
        add_search_path(p, "--macro-path", what="macros (searched in order)")
        add_error_recovery(p)
    for name in _NOT_SUPPORTED:
        p = sub.add_parser(name, help=COMMAND_HELP[name], add_help=False)
        p.add_argument("rest", nargs=argparse.REMAINDER)
    return ap


def main(argv: Sequence[str] | None = None, prog: str = "lucille asm") -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in _NOT_SUPPORTED:
        return usage_error(f"{prog} {argv[0]}", "not yet supported for HLASM")
    args = build_parser(prog).parse_args(argv)
    return _run(args, f"{prog} {args.command}")


def _missing_library_dirs(macro_path: list[str] | None) -> list[str]:
    """One warning per macro library entry that is not a directory.

    The library skips such an entry without a word, so a mistyped path
    would silently drop every library macro and COPY member.
    """
    if macro_path:
        return [
            f"--macro-path {entry} is not an existing directory"
            for entry in macro_path
            if not os.path.isdir(entry)
        ]
    env = os.environ.get(MACLIB_PATH_ENV, "")
    return [
        f"${MACLIB_PATH_ENV} entry {entry} is not an existing directory"
        for entry in env.split(os.pathsep)
        if entry.strip() and not os.path.isdir(entry)
    ]


def _run(args: argparse.Namespace, prog: str) -> int:
    entries: list[dict[str, Any]] = []
    missing = _missing_library_dirs(args.macro_path)
    for message in missing:
        print(f"{prog}: warning: {message}", file=sys.stderr)
    partial = bool(missing)
    recovery: ErrorRecoveryMode = args.error_recovery
    for f in args.files:
        path = Path(f)
        if not path.is_file():
            return usage_error(prog, f"file not found: {f}")
        decode_warnings: list[str] = []
        try:
            source = read_source(path, warnings=decode_warnings)
        except OSError as exc:
            return usage_error(prog, f"cannot read {f}: {exc}")
        result = parse_hlasm(
            source,
            filename=f,
            macro_paths=args.macro_path or None,
            recovery_mode=recovery,
        )
        if decode_warnings:
            # Ahead of the parse's own: a misread file explains them.
            result.warnings[:0] = decode_warnings
            result.statistics.warning_count += len(decode_warnings)
        for index, message in enumerate(result.warnings):
            # What reading the file warned names it already.
            where = "" if index < len(decode_warnings) else f"{f}: "
            print(f"{prog}: warning: {where}{message}", file=sys.stderr)
        for err in result.errors:
            print(f"{prog}: error: {f}: {err}", file=sys.stderr)
        if result.ast is None:
            return 2
        partial = partial or not result.success or bool(result.warnings)
        if args.command == "deps":
            entries.append(
                {
                    "file": f,
                    "program_name": result.ast.program_name,
                    "dependencies": [
                        d.to_dict() for d in result.ast.get_dependencies()
                    ],
                    "warnings": list(result.warnings),
                }
            )
        else:
            entries.append(result.to_dict())
    try:
        emit(
            entries[0] if len(entries) == 1 else entries,
            output=args.output,
            indent=args.indent,
        )
    except OSError as exc:
        return usage_error(prog, f"cannot write {args.output}: {exc}")
    return FINDINGS if partial else OK
