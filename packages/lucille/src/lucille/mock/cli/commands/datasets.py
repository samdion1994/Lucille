"""`lu mock datasets`: write every dataset a COBOL program or a set of JCL
jobs reads, with records built from the copybooks that map each file
(`lucille.mock.jobstream.datasets`)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from lucille.cobol.api import SOURCE_SUFFIXES as COBOL_SOURCE_SUFFIXES
from lucille.core.exit_codes import FINDINGS, OK, USAGE
from lucille.mock.cli._args import add_copybook_path
from lucille.mock.engine.suite_engine import ENGINE


def _cmd_datasets(args: argparse.Namespace) -> int:
    """`lu mock datasets`: 0 written, 1 nothing written, 2 bad arguments."""
    from lucille.mock.jobstream.app import write_job_datasets
    from lucille.mock.jobstream.datasets import write_program_datasets

    targets = [Path(t) for t in args.target]
    missing = [t for t in targets if not t.exists()]
    if missing:
        print(
            f"lu mock datasets: no such file or folder {missing[0]}",
            file=sys.stderr,
        )
        return USAGE
    programs = [
        t for t in targets if t.is_file() and t.suffix.lower() in COBOL_SOURCE_SUFFIXES
    ]
    jcl = [t for t in targets if t not in programs]
    if programs and jcl:
        print(
            "lu mock datasets: give COBOL programs or JCL, not both",
            file=sys.stderr,
        )
        return USAGE
    out_dir = Path(args.output)
    copybooks = [Path(p) for p in args.copybook_path or []]
    scenarios = "happy" if args.random else "all"
    written, notes = [], []
    if programs:
        if not copybooks:
            copybooks = _copybook_dirs(Path(args.root))
        for program in programs:
            w, n = write_program_datasets(
                program,
                out_dir,
                ENGINE,
                copybook_paths=copybooks,
                rows=args.rows,
                seed=args.seed,
                scenarios=scenarios,
                force=args.force,
            )
            written += w
            notes += n
    else:
        written, notes = write_job_datasets(
            Path(args.root),
            jcl,
            out_dir,
            ENGINE,
            src=[Path(p) for p in args.src] if args.src else None,
            copybook_paths=copybooks or None,
            proclib=[Path(p) for p in args.proclib] if args.proclib else None,
            rows=args.rows,
            seed=args.seed,
            scenarios=scenarios,
            force=args.force,
        )
    for entry in written:
        how = {
            "all": "lu cobol scenarios",
            "happy": "random from the layout",
            "lines": "numbered lines (no record layout)",
        }.get(entry.how, entry.how)
        print(
            f"wrote {out_dir / entry.name}  {entry.size} bytes, {how}, for {entry.source}"
        )
    for note in notes:
        print(f"  note: {note}")
    return OK if written else FINDINGS


def _copybook_dirs(root: Path) -> list[Path]:
    from lucille.mock.jobstream.app import discover

    return discover(root)[3]


def register_datasets(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lu mock datasets` to the top-level parser."""
    p = subparsers.add_parser(
        "datasets",
        help=(
            "Write every dataset a COBOL program or JCL job reads, records built "
            "from the copybooks that map each file"
        ),
        description=(
            "For JCL (job files or folders): every dataset the jobs read and none of "
            "them writes, named by its DSN, from the record layout of the COBOL "
            "program that reads it first (numbered lines when a utility or a "
            "program with no source reads it first). For COBOL programs: every "
            "sequential file the program reads, named by its DD. Records come from "
            "lucille cobol's fixture scenarios (both arms of each IF on the input, "
            "the values either side of each comparison, the smallest and largest "
            "values, and random happy-path records), or with --random only the "
            "random ones."
        ),
    )
    p.add_argument(
        "target", nargs="+", help="JCL job files or folders, or COBOL programs"
    )
    p.add_argument(
        "-o",
        "--output",
        default="datasets",
        help="Folder to write into (default: datasets)",
    )
    p.add_argument(
        "--root",
        default=".",
        help="Where to find the programs, copybooks and PROCs the JCL needs (default: .)",
    )
    p.add_argument("--src", action="append", help="COBOL source folder (repeatable)")
    add_copybook_path(p)
    p.add_argument(
        "--proclib", action="append", help="PROC library folder (repeatable)"
    )
    p.add_argument(
        "--rows", type=int, default=10, help="Records per scenario (default: 10)"
    )
    p.add_argument("--seed", type=int, default=0, help="Seed for generated values")
    p.add_argument(
        "--random",
        action="store_true",
        help="Only random records from the layout, no branch scenarios",
    )
    p.add_argument("--force", action="store_true", help="Replace files already there")
    p.set_defaults(func=_cmd_datasets)
