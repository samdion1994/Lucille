"""Subcommand ``format`` — AST-based pretty-printer for COBOL source files."""

from __future__ import annotations

import argparse
import difflib
import sys

from lucille.core import atomic_write
from lucille.core.exit_codes import FINDINGS, OK
from lucille.core.lines import split_source_lines

from .._common import (
    _add_copybook_args,
    _add_define_args,
    _add_dialect_arg,
    _add_encoding_arg,
    _add_error_recovery_arg,
    _add_output_arg,
    _add_source_format_args,
    _do_parse,
    _fail,
    _read_source,
)
from .._help import Subparsers


def _build_format_parser(subparsers: Subparsers) -> None:
    """Register the ``format`` subcommand on *subparsers*."""
    p = subparsers.add_parser(
        "format",
        help="Format a COBOL source file from its parsed AST",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol format program.cbl\n"
            "  lu cobol format program.cbl --style free --indent 2\n"
            "  lu cobol format program.cbl --check --diff\n"
            "  lu cobol format program.cbl --in-place"
        ),
    )
    p.add_argument("file", help="Path to the COBOL source file")
    _add_encoding_arg(p)
    _add_source_format_args(p)
    _add_dialect_arg(p)
    _add_error_recovery_arg(p)
    _add_copybook_args(p, strict_flag=True)
    _add_define_args(p, analysis=False)
    p.add_argument(
        "--style",
        choices=["fixed", "free"],
        default="fixed",
        help="Output source layout: fixed (cols 8/12/72) or free (default: fixed)",
    )
    p.add_argument(
        "--indent",
        type=int,
        default=4,
        metavar="N",
        help="Spaces per indentation level (default: 4)",
    )
    p.add_argument(
        "--keyword-case",
        choices=["upper", "lower"],
        default="upper",
        help="Case for COBOL keywords (default: upper)",
    )
    p.add_argument(
        "--identifier-case",
        choices=["preserve", "upper", "lower"],
        default="preserve",
        help="Case for user-defined identifiers (default: preserve)",
    )
    p.add_argument(
        "--line-length",
        type=int,
        default=72,
        metavar="N",
        help="Maximum line length before wrapping (default: 72)",
    )
    p.add_argument(
        "--check",
        action="store_true",
        help="Exit with code 1 if formatting would change the file (no write)",
    )
    p.add_argument(
        "-i",
        "--in-place",
        action="store_true",
        help="Rewrite the input file atomically in place",
    )
    p.add_argument(
        "--diff",
        action="store_true",
        help="Show a unified diff between original and formatted output",
    )
    _add_output_arg(p)
    p.set_defaults(func=_cmd_format)


def _validate_mode_flags(args: argparse.Namespace) -> None:
    if args.in_place and args.output:
        _fail("Cannot combine --in-place with --output/-o")
    if args.in_place and args.check:
        _fail("Cannot combine --in-place with --check")
    if args.diff and args.in_place:
        _fail("Cannot combine --diff with --in-place")
    if args.diff and args.output:
        _fail("Cannot combine --diff with --output/-o")


def _unified_diff_text(filename: str, original: str, formatted: str) -> str:
    orig_lines = split_source_lines(original, keepends=True)
    fmt_lines = split_source_lines(formatted, keepends=True)
    return "".join(
        difflib.unified_diff(
            orig_lines,
            fmt_lines,
            fromfile=f"a/{filename}",
            tofile=f"b/{filename}",
        )
    )


def _normalized_equal(original: str, formatted: str) -> bool:
    return split_source_lines(original) == split_source_lines(formatted)


def _cmd_format(args: argparse.Namespace) -> None:
    """Execute ``lu cobol format``."""
    from ...generators.formatter import FormatOptions, format_program

    _validate_mode_flags(args)

    try:
        options = FormatOptions(
            style=args.style,
            indent=args.indent,
            keyword_case=args.keyword_case,
            identifier_case=args.identifier_case,
            line_length=args.line_length,
        )
    except ValueError as exc:
        _fail(str(exc))

    result, _prof = _do_parse(args)
    if result.ast is None or result.errors:
        error_lines = [str(e) for e in result.errors]
        _fail(f"Parse failed for {args.file}\n" + "\n".join(error_lines))

    formatted = format_program(result.ast, options)
    encoding = getattr(args, "encoding", None) or "utf-8"

    if args.diff or args.check:
        original = _read_source(args.file, encoding=getattr(args, "encoding", None))
        changed = not _normalized_equal(original, formatted)
        if args.diff and changed:
            sys.stdout.write(_unified_diff_text(args.file, original, formatted))
        if args.check:
            raise SystemExit(FINDINGS if changed else OK)
        if args.diff:
            return

    if args.in_place:
        atomic_write.write_text(args.file, formatted, encoding=encoding, newline="\n")
        return

    if args.output:
        atomic_write.write_text(args.output, formatted, encoding=encoding, newline="\n")
        return

    sys.stdout.write(formatted)
