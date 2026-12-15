"""`lu mock generate`: scaffold (or `--fill`) a .cut file for a program.
The work is `lucille.mock.engine.generate_suite`; this module is the
flags."""

from __future__ import annotations

import argparse
from typing import Any

from lucille.mock.cli._args import _suite_name, add_copybook_path, add_format
from lucille.mock.engine.generate_suite import GenerateSuiteRequest, generate_suite


def _cmd_generate(args: argparse.Namespace) -> int:
    """Run the scaffold in process, its lines straight to stdout."""
    return generate_suite(
        GenerateSuiteRequest.from_namespace(args),
    ).exit_code


def register_generate(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lu mock generate` to the top-level parser."""
    generate_parser = subparsers.add_parser(
        "generate", help="Scaffold a starter .cut file from a COBOL program"
    )
    generate_parser.add_argument("program")
    generate_parser.add_argument(
        "-o",
        "--output",
        help=(
            "Where to write the .cut file (default: tests/<folder>/<program>.cut, "
            "mirroring the program's folder; beside the program when it "
            "already has a <program>.cut there)"
        ),
    )
    generate_parser.add_argument(
        "--name",
        type=_suite_name,
        help="Name a second suite for the program: writes <program>.<NAME>.cut",
    )
    generate_parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite the output .cut file if it already exists",
    )
    generate_parser.add_argument(
        "--fill",
        metavar="CUT_FILE",
        help=(
            "Insert only the missing MOCK blocks an existing .cut file's "
            "test cases need (from the same UNMOCKED_* analysis 'lint' "
            "runs), writing back to CUT_FILE in place. Every existing "
            "directive, EXPECT, VERIFY, and comment is left untouched -- "
            "an existing MOCK block is never edited even if its body is "
            "empty or wrong. Mutually exclusive with -o/--output, "
            "--with-data, and --fixtures."
        ),
    )
    add_copybook_path(generate_parser)
    generate_parser.add_argument(
        "--extra-copybook-path",
        action="append",
        help=(
            "Directory to search for copybooks after the --copybook-path / "
            "config file list (repeatable; adds to it instead of replacing it)"
        ),
    )
    generate_parser.add_argument(
        "--with-data",
        action="store_true",
        help=(
            "Data-driven mode, the default: one TESTCASE per scenario from "
            "a lu cobol fixture bundle, mock bodies built from its own "
            "generated data. Passing it explicitly makes a generator "
            "failure fatal instead of falling back to --per-paragraph. "
            "Calls lucille cobol's Python API directly unless --fixtures is "
            "also given. See "
            "design/cobol/plans/2026-08-02-program-data-generation-implementation.md's "
            "Phase 8"
        ),
    )
    generate_parser.add_argument(
        "--per-paragraph",
        action="store_true",
        help=(
            "One TESTCASE per paragraph that touches a boundary, with "
            "placeholder mock bodies, instead of one per scenario. Useful "
            "for isolating a leaf paragraph. Not valid with --with-data or "
            "--fixtures"
        ),
    )
    generate_parser.add_argument(
        "--fixtures",
        help=(
            "Consume a pre-generated fixture bundle JSON file (e.g. from "
            "lucille cobol's own 'gen-fixtures --format json') instead of "
            "calling lucille cobol's Python API. Implies --with-data"
        ),
    )
    generate_parser.add_argument(
        "--seed",
        type=int,
        help=(
            "Seed for the fixture bundle's random data generation "
            "(--with-data only, ignored with --fixtures). Omit to draw one; "
            "the bundle always reports which seed it used"
        ),
    )
    generate_parser.add_argument(
        "--scenarios",
        choices=["happy", "branches", "all"],
        default="happy",
        help=(
            "Scenario strategy for the fixture bundle (--with-data only, "
            "ignored with --fixtures): happy (one unconstrained scenario, "
            "default), branches (one scenario per reachable/satisfiable "
            "branch arm), all (branches + fixed empty-input/error-status/"
            "boundary-values families). Mirrors lucille cobol's own "
            "gen-fixtures --scenarios flag"
        ),
    )
    generate_parser.add_argument(
        "--rows",
        type=int,
        help=(
            "Rows to generate per data table on the --with-data "
            "self-generating path (generator default; invalid together "
            "with --fixtures, whose row count is already baked into the "
            "bundle). A scenario family that pins its own row count "
            "(e.g. --scenarios all's fixed 'empty input' family) ignores "
            "this and always generates zero rows for that scenario"
        ),
    )
    generate_parser.add_argument(
        "--placeholder",
        action="append",
        default=[],
        metavar="CATEGORY:KEY",
        help=(
            "Downgrade this boundary's mock body to its ordinary "
            "placeholder instead of bundle-seeded data (repeatable; the "
            "fixture stays mocked, just without generated data; valid "
            "with --with-data or --fixtures; an unmatched pair warns on "
            "stderr rather than silently doing nothing)"
        ),
    )
    generate_parser.add_argument(
        "--real",
        action="append",
        default=[],
        metavar="SUBPROGRAM.cbl",
        help=(
            "Load-module suite: run this subprogram for real instead of "
            "mocking its CALL (repeatable; USE REAL CALL). Its CALL "
            "mocks become USE REAL CALL lines and every boundary of the "
            "subprogram gets a placeholder MOCK in BEFORE-EACH"
        ),
    )
    generate_parser.add_argument(
        "--real-files",
        action="store_true",
        help=(
            "Integration tests level 2: make every sequential file real. "
            "Each scenario's generated READ records are written to a data "
            "file (encoded with the FD record layout) and staged with USE "
            "REAL FILE ... FROM; each output file gets an EXPECT FILE "
            "recorded by run --record-expectations. Indexed and relative "
            "files stay mocked (see design/mock/2026-11-06-real-files-and-job-runs-"
            "design.md)"
        ),
    )
    generate_parser.add_argument(
        "--real-file",
        action="append",
        default=[],
        metavar="FILE",
        help=(
            "Like --real-files, for the named file only (repeatable; the FD "
            "name, e.g. CUST-IN): the other files stay mocked. A file named "
            "in the same OPEN or CLOSE as another must be real together "
            "with it. 'lu mock dependencies PROG.cbl' lists the files "
            "that can be real"
        ),
    )
    add_format(
        generate_parser,
        (
            "Print one JSON document on stdout instead of text: exit code, "
            "the .cut file written and its test case count, structured "
            "problems (refusal code, message), and the text output as messages"
        ),
    )
    generate_parser.set_defaults(func=_cmd_generate)
