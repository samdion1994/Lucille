"""The rename subcommand: safe AST+XREF+lexer symbol renaming for COBOL."""

from __future__ import annotations

import argparse
import difflib
import sys
from typing import Any

from lucille.core.atomic_write import write_text as atomic_write_text
from lucille.core.exit_codes import USAGE
from lucille.core.lines import split_source_lines

from .._common import (
    _add_compact_arg,
    _add_copybook_args,
    _add_define_args,
    _add_dialect_arg,
    _add_encoding_arg,
    _add_error_recovery_arg,
    _add_output_arg,
    _add_program_arg,
    _add_source_format_args,
    _fail,
    _identification,
    _json_out,
    _parse_result_or_fail,
    _read_source,
    _source_format_kwargs,
    _verbatim_out,
)
from .._help import Subparsers


def _build_rename_parser(subparsers: Subparsers) -> None:
    from ...analysis.rename import RENAME_KINDS

    p = subparsers.add_parser(
        "rename",
        help="Safely rename a COBOL data item, paragraph, section, or file",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol rename prog.cbl WS-OLD WS-NEW\n"
            "  lu cobol rename prog.cbl WS-OLD WS-NEW --in-place\n"
            "  lu cobol rename prog.cbl WS-OLD WS-NEW --in-place --dry-run\n"
            "  lu cobol rename prog.cbl CALC-TAX COMPUTE-TAX --kind paragraph\n"
            "  lu cobol rename prog.cbl WS-OLD WS-NEW --format json\n"
            "  lu cobol rename prog.cbl WS-OLD WS-NEW --format source -o out.cbl\n"
            "\nRefuses to rename when the new name is invalid or reserved, collides\n"
            "with an existing symbol, is ambiguous or declared in a copybook, or\n"
            "would overflow fixed-format column 72.\n"
            "\nExit codes:\n"
            "  0  rename planned (and written if --in-place without --dry-run)\n"
            "  2  invalid arguments, unreadable/unparseable file, or refused rename"
        ),
    )
    p.add_argument("file", metavar="FILE", help="COBOL program to rename a symbol in")
    p.add_argument("old_name", metavar="OLD", help="Existing symbol name to rename")
    p.add_argument("new_name", metavar="NEW", help="Replacement symbol name")
    p.add_argument(
        "--kind",
        choices=list(RENAME_KINDS),
        default="auto",
        help=(
            "Symbol namespace to rename: auto (default), data-item, paragraph, "
            "section, or file"
        ),
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview the rename without writing changes to disk",
    )
    p.add_argument(
        "--in-place",
        "-i",
        action="store_true",
        help="Rewrite FILE atomically in place (no-op when combined with --dry-run)",
    )
    p.add_argument(
        "--format",
        choices=["diff", "source", "json"],
        default="diff",
        dest="output_format",
        help="Output format: diff (default unified diff), source, or json",
    )
    _add_encoding_arg(p)
    _add_compact_arg(p)
    _add_source_format_args(p)
    _add_dialect_arg(p)
    _add_error_recovery_arg(p)
    _add_copybook_args(p, strict_flag=True)
    _add_program_arg(p)
    _add_define_args(p)
    _add_output_arg(p)
    p.set_defaults(func=_cmd_rename)


def _unified_diff(original: str, updated: str, path: str) -> str:
    return "".join(
        difflib.unified_diff(
            split_source_lines(original, keepends=True),
            split_source_lines(updated, keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
    )


def _emit_rename_refusal(args: argparse.Namespace, plan: Any, ast: Any) -> None:
    if args.output_format == "json":
        payload: dict[str, Any] = {
            **_identification(args, ast),
            **plan.to_dict(),
            "dry_run": bool(args.dry_run),
            "written": False,
            "diff": "",
        }
        _json_out(payload, args.compact, getattr(args, "output", None))
    else:
        for err in plan.errors:
            print(f"error: {err}", file=sys.stderr)
    sys.exit(USAGE)


def _cmd_rename(args: argparse.Namespace) -> None:
    from ...analysis.caveats import merge_caveats
    from ...analysis.rename import apply_rename, plan_rename

    if args.in_place and getattr(args, "output", None):
        _fail("--in-place and --output cannot be used together")

    encoding = getattr(args, "encoding", None)
    source = _read_source(args.file, encoding)
    result, _prof = _parse_result_or_fail(args)
    ast = result.ast

    plan = plan_rename(
        source,
        ast,
        args.old_name,
        args.new_name,
        kind=args.kind,
        source_map=getattr(result, "expansion_source_map", None),
        source_file=args.file,
        fixed_format=_source_format_kwargs(args)["preprocess_fixed"],
    )
    plan.caveats = merge_caveats(plan.caveats, getattr(args, "_parse_caveats", None))

    if plan.errors:
        _emit_rename_refusal(args, plan, ast)

    updated = apply_rename(source, plan)
    diff_text = _unified_diff(source, updated, args.file)
    written = False
    if args.in_place and not args.dry_run:
        try:
            atomic_write_text(
                args.file, updated, encoding=encoding or "utf-8", newline=""
            )
        except OSError as exc:
            _fail(f"Cannot write {args.file}: {exc}")
        written = True

    output_path = getattr(args, "output", None)
    if args.output_format == "json":
        payload: dict[str, Any] = {
            **_identification(args, ast),
            **plan.to_dict(),
            "dry_run": bool(args.dry_run),
            "written": written,
            "diff": diff_text,
        }
        _json_out(payload, args.compact, output_path)
    elif args.output_format == "source":
        _verbatim_out(updated, output_path)
    else:
        _verbatim_out(diff_text, output_path)
        if written and not output_path:
            print(
                f"renamed {plan.old_name} -> {plan.new_name} "
                f"({len(plan.edits)} edit(s)) in {args.file}",
                file=sys.stderr,
            )


__all__ = ["_build_rename_parser", "_cmd_rename"]
