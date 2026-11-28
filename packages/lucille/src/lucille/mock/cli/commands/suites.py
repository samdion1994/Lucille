"""`lu mock suites`: which program each suite tests, and where a new one goes."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from lucille.core.exit_codes import FINDINGS, OK
from lucille.mock.cli._args import _suite_name, add_format
from lucille.mock.cli._common import _layout


def _cases(cut: Path) -> list[dict[str, Any]] | None:
    """The test cases of *cut* (name, line, tags); None when it does not
    parse."""
    from lucille.mock._lines import read_utf8_source
    from lucille.mock.dsl.parser import CutParseError, parse_cut

    try:
        suite = parse_cut(read_utf8_source(cut))
    except (CutParseError, OSError):
        return None
    return [
        {"name": case.name, "line": case.line, "tags": list(case.tags)}
        for case in suite.test_cases
    ]


def _print_cases(cases: list[dict[str, Any]] | None) -> None:
    if cases is None:
        print("  (the suite does not parse; run `lu mock lint`)")
        return
    for case in cases:
        tags = f"  [tags: {', '.join(case['tags'])}]" if case["tags"] else ""
        print(f"  TESTCASE {case['name']!r} (line {case['line']}){tags}")


def _program_suites(
    args: argparse.Namespace, layout: Any, payload: dict[str, Any]
) -> int:
    """`lu mock suites PROGRAM`: its suites and where a new one would go."""
    from lucille.core.output import emit
    from lucille.mock.project.discovery import default_suite_path, find_suites

    program = Path(args.program)
    if not program.is_file():
        message = f"lu mock suites: no such file: {program}"
        if args.json:
            emit({**payload, "error": message}, indent=0)
        else:
            print(message)
        return FINDINGS
    suites = find_suites(program, layout)
    new_path = default_suite_path(program, layout, args.name)
    payload.update(
        program=str(program.resolve()),
        suites=[str(p.resolve()) for p in suites],
        newSuitePath=str(new_path.resolve()),
    )
    cases = {str(p.resolve()): _cases(p) for p in suites} if args.cases else {}
    if args.cases:
        payload["cases"] = cases
    if args.json:
        emit(payload)
        return OK
    for suite in suites:
        print(suite)
        if args.cases:
            _print_cases(cases[str(suite.resolve())])
    if not suites:
        print(f"lu mock suites: {program} has no suites yet")
    print(f"lu mock suites: a new suite would go to {new_path}")
    return OK


def _cmd_suites(args: argparse.Namespace) -> int:
    """`lu mock suites [PROGRAM] [--name NAME] [--json]`: which program
    every suite tests (and by which lookup rule), or with PROGRAM, that
    program's suites plus where a new one would go. Docker-free and
    parse-free; the VS Code extension pairs files with this rather than
    its own copy of the rules. See project/discovery.py."""

    from lucille.core.output import emit
    from lucille.mock.project.discovery import (
        DiscoveryError,
        project_cut_files,
        resolve_program,
    )

    layout = _layout(args)
    payload: dict[str, Any] = {
        "version": 1,
        "root": str(layout.root),
        "testsDir": str(layout.tests_dir),
        "sourceRoot": str(layout.source_root),
    }
    if args.program is not None:
        return _program_suites(args, layout, payload)

    rows: list[dict[str, Any]] = []
    for cut in project_cut_files(layout):
        try:
            program, rule = resolve_program(cut, layout)
            rows.append(
                {
                    "cut": str(cut.resolve()),
                    "program": str(program.resolve()),
                    "rule": rule,
                }
            )
        except DiscoveryError as exc:
            rows.append({"cut": str(cut.resolve()), "program": None, "error": str(exc)})
        if args.cases:
            rows[-1]["cases"] = _cases(cut)
    payload["suites"] = rows
    if args.json:
        emit(payload)
    else:
        for row in rows:
            if row["program"]:
                print(f"{row['cut']} -> {row['program']} ({row['rule']})")
            else:
                print(f"{row['cut']} -> ? ({row['error']})")
            if args.cases:
                _print_cases(row["cases"])
    return OK


def register_suites(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lu mock suites` to the top-level parser."""
    suites_parser = subparsers.add_parser(
        "suites",
        help="List which program each .cut suite tests; --cases: their test cases too (no Docker)",
        description=(
            "Pair every .cut suite under the project with its program, "
            "or with PROGRAM, list that program's suites and where a new "
            "one would go. A suite names its program with a PROGRAM line, "
            "or by file name: PROG.cut / PROG.<topic>.cut beside the "
            "program, or under tests/ mirroring the program's folder. "
            "--cases also lists each suite's test cases (name, line, tags) "
            "without running anything."
        ),
    )
    suites_parser.add_argument("program", nargs="?")
    suites_parser.add_argument(
        "--name",
        type=_suite_name,
        help="With PROGRAM: report the path for <program>.<NAME>.cut",
    )
    suites_parser.add_argument(
        "--cases",
        action="store_true",
        help="Also list each suite's test cases (name, line, tags)",
    )
    add_format(suites_parser, "Machine-readable output")
    suites_parser.set_defaults(func=_cmd_suites)
