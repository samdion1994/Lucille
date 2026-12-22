"""`lu mock job`: run a JCL job stream end to end."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from lucille.core.cli_flags import usage_error
from lucille.core.exit_codes import FINDINGS, OK, USAGE
from lucille.mock.cli._args import add_copybook_path
from lucille.mock.cli._common import (
    INCOMPLETE,
    _apply_config_to_args,
    _write_report_file,
)


def _bad_number(args: argparse.Namespace) -> str | None:
    """The first of --timeout / --rows below 1, as an error message."""
    if args.timeout < 1:
        return f"--timeout must be at least 1 second (got {args.timeout})"
    if args.rows < 1:
        return f"--rows must be at least 1 (got {args.rows})"
    return None


def _cmd_job(args: argparse.Namespace) -> int:
    """`lu mock job`: 0 passed / recorded, 1 failed, 3 incomplete (a gap)."""
    from lucille.core.output import render

    # Each COBOL step is a `lu mock run`, run in process by the engine.
    from lucille.mock.engine.suite_engine import ENGINE
    from lucille.mock.jobstream.runner import (
        JobOptions,
        format_job_console,
        run_job_stream,
        write_execution_path,
    )

    bad = _bad_number(args)
    if bad is not None:
        return usage_error("lu mock job", bad)
    jcl = Path(args.jcl)
    if not jcl.is_file():
        print(f"lu mock job: no such JCL file {jcl}", file=sys.stderr)
        return USAGE
    if args.record and not args.expected:
        print(
            "lu mock job: --record needs --expected (where to write)",
            file=sys.stderr,
        )
        return USAGE
    # The project config fills --copybook-path and --seed the flags left
    # at their defaults, as for every other command.
    _apply_config_to_args(args)
    copybook_paths = list(args.copybook_path)
    options = JobOptions(
        jcl=jcl,
        sources=[Path(p) for p in (args.src or [str(jcl.parent)])],
        data=Path(args.data),
        expected=Path(args.expected) if args.expected else None,
        copybook_paths=[str(p) for p in copybook_paths],
        proc_paths=list(args.proclib),
        record=args.record,
        generate_inputs=args.generate_inputs,
        input_rows=args.rows,
        seed=args.seed if args.seed is not None else 0,
        work_dir=Path(args.work_dir) if args.work_dir else None,
        keep=args.keep,
        timeout=args.timeout,
        engine=ENGINE,
        trace_dir=Path(args.trace) if args.trace else None,
        signs=args.signs,
        allow_degraded=args.allow_degraded,
        ddl=[Path(p) for p in args.ddl],
        db_seed=[Path(p) for p in args.db_seed],
        dbd=[Path(p) for p in args.dbd],
        psb=[Path(p) for p in args.psb],
        ims_data=[Path(p) for p in args.ims_data],
    )
    report = run_job_stream(options)
    if options.trace_dir is not None:
        report["execution_path"] = str(
            write_execution_path(options.trace_dir, [report])
        )
    print(format_job_console(report))
    if args.json_report:
        _write_report_file(
            "job",
            "--json-report",
            args.json_report,
            render(report),
        )
    verdict = report.get("verdict")
    if verdict in ("passed", "recorded"):
        return OK
    if verdict == "failed":
        return FINDINGS
    return INCOMPLETE


def register_job(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lu mock job` to the top-level parser."""
    job_parser = subparsers.add_parser(
        "job",
        help=(
            "Run a whole JCL job end to end: COBOL steps on real files, "
            "IEFBR14/IEBGENER/SORT emulated, COND/IF on the real return codes, "
            "and compare every dataset it wrote with --expected"
        ),
    )
    job_parser.add_argument("jcl", help="The job's JCL member")
    job_parser.add_argument(
        "--src",
        action="append",
        default=[],
        help="Folder (or file) holding the steps' COBOL sources (repeatable)",
    )
    job_parser.add_argument(
        "--data",
        required=True,
        help="Folder of input datasets, one file per dataset name (PROD.CUST.MASTER)",
    )
    job_parser.add_argument(
        "--expected",
        help="Folder of expected datasets the job's outputs are compared with",
    )
    job_parser.add_argument(
        "--record",
        action="store_true",
        help="Write the job's outputs to --expected instead of comparing",
    )
    job_parser.add_argument(
        "--generate-inputs",
        action="store_true",
        help="Generate a missing input dataset from the reading program's record layout (written to --data)",
    )
    job_parser.add_argument(
        "--rows",
        type=int,
        default=10,
        help="Records per generated input dataset (default: 10)",
    )
    add_copybook_path(job_parser)
    job_parser.add_argument(
        "--proclib",
        action="append",
        default=[],
        help="PROC library folder (repeatable)",
    )
    job_parser.add_argument(
        "--ddl",
        action="append",
        default=[],
        metavar="PATH",
        help=(
            "DB2 DDL file or folder (.sql/.ddl) for real SQLite-backed DB2 "
            "execution shared across steps (repeatable)"
        ),
    )
    job_parser.add_argument(
        "--db-seed",
        action="append",
        default=[],
        metavar="PATH",
        help=(
            "Initial DB2 seed file or folder (.json/.csv) loaded into the "
            "shared SQLite DB2 database before step 1 (repeatable)"
        ),
    )
    job_parser.add_argument(
        "--dbd",
        action="append",
        default=[],
        metavar="PATH",
        help=(
            "IMS DBD file or folder (.dbd) for real DL/I execution in "
            "DFSRRC00 batch steps (repeatable)"
        ),
    )
    job_parser.add_argument(
        "--psb",
        action="append",
        default=[],
        metavar="PATH",
        help=(
            "IMS PSB file or folder (.psb) for real DL/I execution in "
            "DFSRRC00 batch steps (repeatable)"
        ),
    )
    job_parser.add_argument(
        "--ims-data",
        action="append",
        default=[],
        metavar="PATH",
        help=(
            "Initial IMS database segment file or folder (<DBD>.seg) loaded "
            "before step 1 (repeatable)"
        ),
    )
    job_parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Seed for generated values (default: lucille.toml's seed, else 0)",
    )
    job_parser.add_argument(
        "--timeout",
        type=int,
        default=60,
        help="Seconds one step's program may run (default: 60)",
    )
    job_parser.add_argument("--json-report", help="Write the job report as JSON here")
    job_parser.add_argument(
        "--work-dir", help="Folder the run's datasets and step suites go in"
    )
    job_parser.add_argument(
        "--keep", action="store_true", help="Keep the work folder (for debugging)"
    )
    job_parser.add_argument(
        "--trace",
        metavar="DIR",
        help=(
            "Record what executed: DIR/path.json lists every step in run "
            "order, and each COBOL step writes its statement trace and its "
            "paragraph, branch and statement coverage in DIR"
        ),
    )
    job_parser.add_argument(
        "--signs",
        choices=("native", "mainframe"),
        default="native",
        help=(
            "How signed DISPLAY fields keep their sign in the job's data: "
            "native (GnuCOBOL's form, the default) or mainframe ({ and A-I "
            "positive, } and J-R negative, as in a z/OS file transcoded to "
            "ASCII); see lu mock run --signs"
        ),
    )
    job_parser.add_argument(
        "--allow-degraded",
        action="store_true",
        help=(
            "On unsupported SORT/IEBGENER control cards, copy input through "
            "instead of refusing, downgrading the run's trust verdict to "
            "degraded and naming every degraded step"
        ),
    )
    job_parser.set_defaults(func=_cmd_job)
