"""`lu mock carve`: carve route-minimized `.cut` unit tests from a recorded trace."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from lucille.core.exit_codes import OK, USAGE
from lucille.core.output import emit
from lucille.mock.cli._args import add_copybook_path, add_format
from lucille.mock.cli._common import _apply_config_to_args


def _cmd_carve(args: argparse.Namespace) -> int:
    """Carve a route-minimized `.cut` suite from a trace (and optional broker
    boundary recording): 0 written, 2 bad arguments."""
    from lucille.mock.jobstream.carve import carve_from_files

    program = Path(args.program)
    if not program.is_file():
        print(f"lu mock carve: program not found: {program}", file=sys.stderr)
        return USAGE
    # The project config's copybook folders, then the program's own.
    _apply_config_to_args(args, program)
    output = (
        Path(args.output)
        if args.output
        else program.with_name(f"{program.stem}.carved.cut")
    )
    if output.exists() and not args.force:
        print(
            f"lu mock carve: {output} exists (use --force to replace it)",
            file=sys.stderr,
        )
        return USAGE
    try:
        result = carve_from_files(
            program,
            trace_path=Path(args.trace) if args.trace else None,
            trace_dir=Path(args.trace_dir) if args.trace_dir else None,
            boundaries_path=Path(args.boundaries) if args.boundaries else None,
            output_path=output,
            max_inline_rows=max(1, int(args.max_inline_rows)),
            copybook_paths=list(args.copybook_path),
        )
    except (ValueError, OSError) as exc:
        print(f"lu mock carve: {exc}", file=sys.stderr)
        return USAGE
    if args.json:
        emit(result.to_dict())
        return OK
    print(f"lu mock carve: wrote {len(result.routes)} route test case(s) -> {output}")
    if result.csv_files:
        print(f"  companion CSV file(s): {', '.join(p.name for p in result.csv_files)}")
    for note in result.notes:
        print(f"  note: {note}")
    return OK


def register_carve(subparsers: argparse._SubParsersAction[Any]) -> None:
    """Add `lu mock carve` to the top-level parser."""
    from lucille.mock.jobstream.carve import DEFAULT_MAX_INLINE_ROWS

    parser = subparsers.add_parser(
        "carve",
        help=(
            "Carve route-minimized standalone .cut unit tests from a job/app "
            "execution trace and optional boundary recording"
        ),
    )
    parser.add_argument("program", help="COBOL program source file (.cbl)")
    parser.add_argument(
        "--trace",
        metavar="FILE",
        help="Statement trace JSON file written by --trace",
    )
    parser.add_argument(
        "--trace-dir",
        metavar="DIR",
        help="Trace directory written by `lu mock app run --trace` or `lu mock job --trace`",
    )
    parser.add_argument(
        "--boundaries",
        metavar="FILE",
        help="Optional recorded boundary events JSON from the runtime broker",
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="FILE",
        help="Output .cut file path (default: <PROGRAM>.carved.cut)",
    )
    parser.add_argument(
        "--max-inline-rows",
        type=int,
        default=DEFAULT_MAX_INLINE_ROWS,
        metavar="N",
        help=(
            f"Inline at most N rows per MOCK ROWS block before spilling to "
            f"FROM CSV (default: {DEFAULT_MAX_INLINE_ROWS})"
        ),
    )
    parser.add_argument(
        "--force", action="store_true", help="Overwrite an existing output .cut file"
    )
    add_copybook_path(
        parser,
        "Folder of the program's COPY members (repeatable), so paragraphs a "
        "copybook brings in are found when working out the entry's PERFORM range",
    )
    add_format(parser, "Machine-readable JSON summary")
    parser.set_defaults(func=_cmd_carve)
