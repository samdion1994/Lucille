"""`lucille mock suites`: which program each suite tests, and where a new one goes."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from lucille.core.exit_codes import FINDINGS, OK
from lucille.mock.cli._args import _suite_name, add_format
from lucille.mock.cli._common import _layout


def _cmd_suites(args: argparse.Namespace) -> int:
    """`lucille mock suites [PROGRAM] [--name NAME] [--json]`: which program
    every suite tests (and by which lookup rule), or with PROGRAM, that
    program's suites plus where a new one would go. Docker-free and
    parse-free; the VS Code extension pairs files with this rather than
    its own copy of the rules. See project/discovery.py."""

    from lucille.core.output import emit
    from lucille.mock.project.discovery import (
        DiscoveryError,
        default_suite_path,
        find_suites,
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
        program = Path(args.program)
        if not program.is_file():
            message = f"lucille mock suites: no such file: {program}"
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
        if args.json:
            emit(payload)
        else:
            for suite in suites:
                print(suite)
            if not suites:
                print(f"lucille mock suites: {program} has no suites yet")
            print(f"lucille mock suites: a new suite would go to {new_path}")
        return OK

    rows: list[dict[str, str | None]] = []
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
    payload["suites"] = rows
    if args.json:
        emit(payload)
    else:
        for row in rows:
            if row["program"]:
                print(f"{row['cut']} -> {row['program']} ({row['rule']})")
            else:
                print(f"{row['cut']} -> ? ({row['error']})")
    return OK


def register_suites(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lucille mock suites` to the top-level parser."""
    suites_parser = subparsers.add_parser(
        "suites",
        help="List which program each .cut suite tests (no Docker)",
        description=(
            "Pair every .cut suite under the project with its program, "
            "or with PROGRAM, list that program's suites and where a new "
            "one would go. A suite names its program with a PROGRAM line, "
            "or by file name: PROG.cut / PROG.<topic>.cut beside the "
            "program, or under tests/ mirroring the program's folder."
        ),
    )
    suites_parser.add_argument("program", nargs="?")
    suites_parser.add_argument(
        "--name",
        type=_suite_name,
        help="With PROGRAM: report the path for <program>.<NAME>.cut",
    )
    add_format(suites_parser, "Machine-readable output")
    suites_parser.set_defaults(func=_cmd_suites)
