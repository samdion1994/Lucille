"""`lu mock screens`: run a `.screens` scenario, one user session at a CICS
terminal, against the real compiled programs (`lucille.mock.engine.screen_chain`)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from lucille.core.exit_codes import FINDINGS, OK, USAGE
from lucille.mock.cli._args import _timeout_seconds, add_copybook_path, add_format
from lucille.mock.cli._common import _apply_config_to_args

_COMMAND = "lu mock screens"


def _screen_lines(grid: list[str]) -> list[str]:
    """`grid` in a frame, without the blank rows at its end."""
    rows = [row.rstrip() for row in grid]
    while rows and not rows[-1]:
        rows.pop()
    width = max((len(row) for row in rows), default=0)
    edge = "+" + "-" * width + "+"
    return [edge, *(f"|{row.ljust(width)}|" for row in rows), edge]


def _turn_lines(turn: dict[str, Any], show_screens: bool) -> list[str]:
    if not turn["ran"]:
        return [f'  SKIP  TURN "{turn["name"]}" (the session ended before it)']
    ran = " ".join(turn["programs"]) or "no program"
    verdict = "PASS" if turn["passed"] else "FAIL"
    lines = [f'  {verdict}  TURN "{turn["name"]}" ({turn["transaction"]}: {ran})']
    for check in turn["checks"]:
        mark = "ok  " if check["passed"] else "FAIL"
        lines.append(f"          {mark}  line {check['line']}: {check['text']}")
    if turn["screen"] and (show_screens or not turn["passed"]):
        lines.extend(f"          {row}" for row in _screen_lines(turn["screen"]))
    return lines


def _text_report(document: dict[str, Any], show_screens: bool) -> str:
    lines = [f'SCREENS "{document["name"]}"']
    for turn in document["turns"]:
        lines.extend(_turn_lines(turn, show_screens))
    for note in document.get("data", []):
        lines.append(f"  data  {note}")
    if document["problems"]:
        lines.append("problems:")
        lines.extend(f"  {problem}" for problem in document["problems"])
    turns = document["turns"]
    if not turns:
        return "\n".join([*lines, "the scenario did not run"])
    passed = sum(1 for turn in turns if turn["passed"])
    skipped = sum(1 for turn in turns if not turn["ran"])
    count = "1 turn" if len(turns) == 1 else f"{len(turns)} turns"
    summary = f"{count}, {passed} passed, {len(turns) - passed} failed"
    if skipped:
        summary += f" ({skipped} never ran)"
    lines.append(summary)
    return "\n".join(lines)


def _emit(args: argparse.Namespace, document: dict[str, Any]) -> int:
    if getattr(args, "json", False):
        from lucille.core.output import emit

        emit(document)
    else:
        print(_text_report(document, args.show_screens))
    return OK if document["passed"] else FINDINGS


def _cmd_screens(args: argparse.Namespace) -> int:
    """`lu mock screens`: 0 every turn passed, 1 a check failed or the
    scenario could not run, 2 the file is missing or cannot be read."""
    from lucille.mock._lines import read_utf8_source
    from lucille.mock.dsl.screen_script import ScreenScriptError, parse_screens
    from lucille.mock.engine.screen_chain import (
        ProgramBuilder,
        ScreensResult,
        prepare_session,
        run_screens,
    )
    from lucille.mock.runtime.sandbox import sandbox_dir_maybe_kept
    from lucille.mock.runtime.toolchain import active as active_toolchain

    path = Path(args.file)
    if not path.is_file():
        print(f"{_COMMAND}: no such file {path}", file=sys.stderr)
        return USAGE
    try:
        script = parse_screens(read_utf8_source(path))
    except ScreenScriptError as exc:
        print(f"{_COMMAND}: {path}: {exc}", file=sys.stderr)
        return USAGE
    base = path.resolve().parent
    # The file's own COPYBOOKS first, then the command line's; the project
    # config fills in only when neither names one.
    args.copybook_path = [str(base / folder) for folder in script.copybooks] + list(
        args.copybook_path or []
    )
    _apply_config_to_args(args)

    # What the file names is checked before any compiler is looked for.
    data: list[str] = []
    session: Any  # a CicsSession, or an ImsSession for an IMS scenario
    if script.is_ims:
        from lucille.mock.engine.ims_chain import prepare_ims_session

        session, problems = prepare_ims_session(script, base)
    else:
        session, problems = prepare_session(
            script, base, mainframe_signs=args.signs == "mainframe", data=data
        )
    if args.save_data and script.testdata is None:
        problems.append(
            "--save-data writes a TESTDATA folder: the file has no TESTDATA line"
        )
    if problems:
        return _emit(args, ScreensResult(script, problems=problems).to_dict())

    toolchain = active_toolchain()
    try:
        toolchain.ensure_toolchain()
    except toolchain.ToolchainNotAvailableError as exc:
        print(f"{_COMMAND}: {exc}")
        return FINDINGS
    with sandbox_dir_maybe_kept(
        root=toolchain.WORK_ROOT, keep=args.keep_sandbox
    ) as work:
        if args.keep_sandbox:
            print(f"{_COMMAND}: keeping sandbox {work}", file=sys.stderr)
        builder = ProgramBuilder(
            toolchain,
            work,
            [base / folder for folder in script.programs],
            args.copybook_path,
            mainframe_signs=args.signs == "mainframe",
            ims=script.is_ims,
        )
        if script.is_ims:
            from lucille.mock.engine.ims_chain import run_ims_screens

            result = run_ims_screens(script, builder, session, timeout=args.timeout)
        else:
            result = run_screens(
                script, base, builder, timeout=args.timeout, session=session, data=data
            )
    if args.save_data:
        _save_data(args, script, base, session, result)
    return _emit(args, result.to_dict())


def _save_data(
    args: argparse.Namespace, script: Any, base: Path, session: Any, result: Any
) -> None:
    """`--save-data DIR`: the TESTDATA folder as the scenario left it."""
    from lucille.mock.engine.screen_testdata import save_files

    assert script.testdata is not None
    if not result.passed:
        # A failed run (an abend or rollback CICS would have backed out
        # included) never replaces a snapshot a later run starts from.
        result.data.append(
            f"--save-data {args.save_data}: not written, the scenario failed"
        )
        return
    try:
        saved = save_files(
            base / script.testdata[0],
            Path(args.save_data),
            session.vsam_store,
            session.data_sources,
        )
    except OSError as error:
        # The scenario's own report still comes out, with this as a problem.
        saved = f"--save-data {args.save_data}: cannot write it: {error}"
    if isinstance(saved, str):
        result.problems.append(saved)
    else:
        result.data.extend(saved)


def register_screens(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lu mock screens` to the top-level parser."""
    p = subparsers.add_parser(
        "screens",
        help=(
            "Run a .screens scenario: a user session at a CICS or IMS terminal, "
            "turn by turn, against the real compiled programs"
        ),
        description=(
            "Runs one user session at a CICS terminal. The .screens file names "
            "where the programs, copybooks and BMS maps are, which program each "
            "transaction runs (a CSD file, or TRANSACTION <t> RUNS <program> "
            "lines), the keyed files the programs read (FILE ... [FIXED|LINES], "
            "or TESTDATA <folder> for the files `lu testdata --encoding ascii` "
            "wrote), and the transaction the "
            'user starts with. Each TURN is one press of a key: TYPE "<text>" '
            "INTO <field> lines, PRESS <key> (ENTER when none), then EXPECT "
            "lines on the map, a field, the screen text, the programs that ran, "
            "the next transaction or an abend. The real programs are compiled "
            "and run; EXEC CICS commands are answered by a CICS session that "
            "keeps the screen, the COMMAREA and the files from one turn to the "
            "next, across XCTL and RETURN TRANSID. With MFS, PSB and DBD lines "
            "the session is an IMS terminal instead: transactions come from "
            "TRANSACTION lines or an IMS system definition (APPLCTN/TRANSACT), "
            "DATABASE <dbd> FROM <file> loads the DL/I databases, the screen "
            "follows the MFS MID and MOD, and CALL 'CBLTDLI' is answered by "
            "an IMS session that keeps the databases, the conversation's SPA "
            "and the message queue, and backs out an abended transaction."
        ),
    )
    p.add_argument("file", help="The .screens scenario file")
    add_copybook_path(p, "Copybook folder, added to the file's COPYBOOKS (repeatable)")
    p.add_argument(
        "--show-screens",
        action="store_true",
        help="Print the screen at the end of every turn (a failed turn always does)",
    )
    p.add_argument(
        "--timeout",
        type=_timeout_seconds,
        default=30,
        help="Seconds one program may run (default: 30)",
    )
    p.add_argument(
        "--signs",
        choices=("native", "mainframe"),
        default="native",
        help=(
            "How signed zoned-decimal data in the FILE records is encoded: "
            "native (GnuCOBOL's ASCII form, the default) or mainframe (EBCDIC "
            "overpunch letters)"
        ),
    )
    p.add_argument(
        "--save-data",
        metavar="DIR",
        help=(
            "After the run, write the TESTDATA folder to DIR with the files the "
            "scenario served as it left them (what WRITE, REWRITE and DELETE did)"
        ),
    )
    p.add_argument(
        "--keep-sandbox",
        action="store_true",
        help="Keep the folder with the instrumented sources and binaries",
    )
    add_format(p, "The scenario's result as JSON: each turn, its checks and screen")
    p.set_defaults(func=_cmd_screens)
