"""Structure-aware chunking subcommand: ``lu cobol chunks``."""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

from .._common import (
    _DEFAULT_PROFILE_TOP_N,
    _DIALECT_MAP,
    _add_compact_arg,
    _add_copybook_args,
    _add_define_args,
    _add_dialect_arg,
    _add_encoding_arg,
    _add_error_recovery_arg,
    _add_output_arg,
    _add_profiling_args,
    _add_program_arg,
    _add_source_format_args,
    _emit_report,
    _fail,
    _get_error_recovery,
    _hint_unexpanded_copybooks,
    _parse_defines,
    _profiling_requested,
    _read_source,
    _select_program_unit,
    _source_format_kwargs,
    _verbatim_out,
    _warn_expansion_conditionals,
)
from .._help import Subparsers


def _build_chunks_parser(subparsers: Subparsers) -> None:
    p = subparsers.add_parser(
        "chunks",
        help="Emit structure-aware paragraph/section chunks with static metadata",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol chunks program.cbl\n"
            "  lu cobol chunks program.cbl --format jsonl --include-data --max-lines 80\n"
            "  lu cobol chunks program.cbl --copybook-path ./copybooks -o chunks.json"
        ),
    )
    p.add_argument("file", help="Path to the COBOL source file")
    p.add_argument(
        "--format",
        dest="output_format",
        choices=["json", "jsonl"],
        default="json",
        help="Output format: json (default) or jsonl (one chunk per line)",
    )
    p.add_argument(
        "--include-data",
        action="store_true",
        help="Also emit chunks for DATA DIVISION sections",
    )
    p.add_argument(
        "--max-lines",
        type=int,
        default=None,
        metavar="N",
        help="Split chunks longer than N lines into linked continuation parts",
    )
    _add_encoding_arg(p)
    _add_compact_arg(p)
    _add_source_format_args(p)
    _add_dialect_arg(p)
    _add_error_recovery_arg(p)
    _add_copybook_args(p, strict_flag=True)
    _add_define_args(p)
    _add_output_arg(p)
    _add_profiling_args(p)
    _add_program_arg(p)
    p.set_defaults(func=_cmd_chunks)


def _expand_and_parse(
    args: argparse.Namespace,
) -> tuple[Any, str, dict[int, tuple[str, int]] | None]:
    """Read, expand copybooks (keeping text & comments), and parse *args.file*."""
    from ...analysis._abend import set_site_abend_programs
    from ...parser import (
        _apply_free_hint_kwargs,
        _attach_pre_expansion_dialect_diagnostics,
        _prepare_source_for_expansion,
        parse_cobol,
    )
    from ...preprocess import PreprocessingError, copybook_expander
    from ...preprocess._system_copybooks import with_system_copybooks

    source = _read_source(args.file, getattr(args, "encoding", None))
    dialect = _DIALECT_MAP[args.dialect]
    error_recovery = _get_error_recovery(args)
    defines = _parse_defines(getattr(args, "define", []))
    set_site_abend_programs(getattr(args, "abend_programs", None))

    lenient_copybooks = not getattr(args, "strict_copybooks", False)
    copybook_paths = with_system_copybooks(list(getattr(args, "copybook_path", [])))
    format_kwargs = _source_format_kwargs(args)
    debug_lines = bool(format_kwargs.get("debug_lines", False))

    (
        pre_source,
        merged_defines,
        source_format,
        pre_diagnostics,
        free_hint,
    ) = _prepare_source_for_expansion(
        source,
        dialect=dialect,
        defined_symbols=defines or None,
        preprocess_fixed=format_kwargs.get("preprocess_fixed"),
    )

    try:
        expansion = copybook_expander.expand_copybooks(
            source_code=pre_source,
            copybook_paths=copybook_paths,
            preserve_source_locations=True,
            preserve_comments=True,
            process_conditionals=True,
            defined_symbols=merged_defines,
            source_file=args.file,
            debug_lines=debug_lines,
            skip_missing_copybooks=lenient_copybooks,
            source_format=source_format,
        )
    except PreprocessingError as exc:
        _fail(f"Copybook expansion failed for {args.file}: {exc}")

    expanded_source: str = expansion.expanded_source
    source_map: dict[int, tuple[str, int]] | None = getattr(
        expansion, "source_location_map", None
    )
    effective_format_kwargs = _apply_free_hint_kwargs(format_kwargs, free_hint)
    result = parse_cobol(
        source=expanded_source,
        filename=args.file,
        dialect=dialect,
        error_recovery=error_recovery,
        **effective_format_kwargs,
    )
    _attach_pre_expansion_dialect_diagnostics(
        result, pre_diagnostics, error_recovery=error_recovery
    )
    located: list[str] = []
    for warning in result.warnings:
        moved = copybook_expander._locate_strip_pass_warning(warning, source_map)
        if moved is warning or moved not in located:
            located.append(moved)
    result.warnings[:] = located
    for warning in getattr(expansion.statistics, "warnings", []) or []:
        if warning not in result.warnings:
            result.warnings.append(warning)
    result.expansion_source_map = source_map
    result.expansion_conditional_warnings = list(
        getattr(expansion, "conditional_warnings", None) or []
    )
    _warn_expansion_conditionals(result, defines)
    return result, expanded_source, source_map


def _parse_for_chunks(
    args: argparse.Namespace,
) -> tuple[Any, str, dict[int, tuple[str, int]] | None, Any]:
    """Expand, parse, and guard *args.file* with optional profiling."""
    from ...analysis.caveats import parse_caveats
    from ...profiling import ProfilerContext

    enable_profiling = _profiling_requested(args)
    prof_output = getattr(args, "profile_output", None)
    if prof_output is not None and os.path.isdir(prof_output):
        _fail(f"--profile-output {prof_output} is a directory; give a .prof file path")

    prof: Any = None
    if enable_profiling:
        top_n = getattr(args, "profile_top_n", _DEFAULT_PROFILE_TOP_N)
        ctx = ProfilerContext(top_n=top_n, prof_output=prof_output)
        with ctx:
            result, expanded_source, source_map = _expand_and_parse(args)
        prof = ctx.result
    else:
        result, expanded_source, source_map = _expand_and_parse(args)

    _hint_unexpanded_copybooks(args, result)
    if result.ast is None:
        error_lines = [str(e) for e in result.errors]
        _fail(f"Parse failed for {args.file}\n" + "\n".join(error_lines))
    if result.errors:
        print(
            f"warning: {args.file} parsed with {len(result.errors)} error(s); "
            "analysis may be incomplete",
            file=sys.stderr,
        )
    _select_program_unit(args, result)
    args._expansion_source_map = source_map
    args._parse_caveats = parse_caveats(
        len(result.errors), getattr(result, "warnings", None)
    )
    return result, expanded_source, source_map, prof


def _cmd_chunks(args: argparse.Namespace) -> None:
    from ...analysis.caveats import merge_caveats
    from ...analysis.chunks import ProgramChunker
    from .._format import CAVEAT_ENVELOPE

    max_lines = getattr(args, "max_lines", None)
    if max_lines is not None and max_lines < 1:
        _fail("--max-lines must be >= 1")

    result, expanded_source, source_map, prof = _parse_for_chunks(args)
    report = ProgramChunker().chunk(
        result.ast,
        expanded_source,
        source_map=source_map,
        source_file=args.file,
        include_data=bool(getattr(args, "include_data", False)),
        max_lines=max_lines,
    )
    output_format = getattr(args, "output_format", "json")
    if output_format == "jsonl":
        report.caveats = merge_caveats(
            report.caveats, getattr(args, "_parse_caveats", None)
        )
        include_envelope = bool(
            getattr(args, "caveat_envelope", False) or CAVEAT_ENVELOPE.get()
        )
        _verbatim_out(
            report.to_jsonl(include_caveat_envelope=include_envelope),
            getattr(args, "output", None),
        )
        return
    _emit_report(report.to_dict(), args, prof, result.ast)


__all__ = ["_build_chunks_parser", "_cmd_chunks"]
