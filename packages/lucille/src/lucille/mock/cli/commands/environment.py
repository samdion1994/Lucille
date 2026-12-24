"""`lu mock setup`, `doctor` and `dashboard`: the toolchain/status commands."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from lucille.core.exit_codes import FINDINGS, OK
from lucille.mock.cli._args import add_format


def _cmd_setup(args: argparse.Namespace) -> int:
    if args.check:
        return _cmd_doctor(args)
    from lucille.mock.runtime.toolchain import active as active_toolchain

    toolchain = active_toolchain()

    try:
        toolchain.ensure_toolchain(force_rebuild=args.rebuild)
        version = toolchain.cobc_version()
    except toolchain.ToolchainNotAvailableError as exc:
        print(f"lu mock setup: {exc}")
        return FINDINGS
    if toolchain.CONTAINER == "native":
        home = toolchain.gnucobol_home()
        print(
            f"lu mock setup: GnuCOBOL at {home} "
            f"({toolchain.home_source(home)}) ready ({version})"
        )
    else:
        print(f"lu mock setup: container {toolchain.CONTAINER} ready ({version})")
        _report_other_containers(toolchain)
    return OK


def _report_other_containers(toolchain: Any) -> None:
    """Name the containers other lucille versions left; setup removes none,
    since another version's run may be using one (issue #523)."""
    others = toolchain.other_containers()
    if others:
        print(
            "lu mock setup: other lucille versions' toolchain containers are "
            f"still here: {', '.join(others)}. On a shared Docker daemon they "
            "may belong to another user or checkout. Remove one with "
            "`docker rm -f <name>` once no run of that version is going"
        )


def _cmd_dashboard(args: argparse.Namespace) -> int:
    from lucille.mock.web import server

    port = server.DEFAULT_PORT if args.port is None else args.port
    try:
        server.serve(
            port=port,
            open_browser=not args.no_browser,
            reports_root=(
                Path(args.reports_dir).expanduser() if args.reports_dir else None
            ),
        )
    except OSError as exc:
        # Almost always "address already in use" -- a second dashboard, or
        # something else on the port. Actionable message, not a traceback.
        print(f"lu mock dashboard: could not serve on {server.HOST}:{port}: {exc}")
        return FINDINGS
    return OK


def _cmd_doctor(args: argparse.Namespace) -> int:
    from lucille.mock.cli.doctor import (
        format_doctor_json,
        format_doctor_text,
        gather_full_status,
    )

    report = gather_full_status()
    if args.json:
        from lucille.core.output import emit

        emit(format_doctor_json(report))
    else:
        print(format_doctor_text(report))
    return OK if report.ready else FINDINGS


def register_setup(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lu mock setup` to the top-level parser."""
    setup_parser = subparsers.add_parser(
        "setup",
        help=(
            "Ensure GnuCOBOL is ready (uses an existing 3.2+ install, downloads "
            "a pinned GnuCOBOL 3.2 tree on Linux x64/arm64 and Windows, or says "
            "what to install on macOS/other platforms; with Docker selected, "
            "builds its container); --check only reports"
        ),
        description=(
            "Make sure the GnuCOBOL every other command compiles and runs "
            "with is ready. By default that is GnuCOBOL on this machine: the "
            "tree in LUCILLE_MOCK_GNUCOBOL_HOME if set, else a GnuCOBOL 3.2 or "
            "later cobc already on PATH, else a pinned GnuCOBOL 3.2 tree "
            "downloaded from this lucille release on Linux x64/arm64 (needs "
            "gcc on PATH) and Windows (carries its own C compiler). On macOS "
            "and other platforms without a pinned tree, setup says what to "
            "install (macOS: brew install gnucobol; otherwise a GnuCOBOL 3.2 "
            "package or build from source). With "
            "LUCILLE_MOCK_TOOLCHAIN=docker it builds the GnuCOBOL image instead "
            "and starts the long-lived lucille-cobc-<tag> container (one per "
            "lucille version), naming any other versions' containers it finds. "
            "Safe to re-run: a current GnuCOBOL, image or container is left "
            "alone. --check "
            "only reports readiness (the toolchain, lu cobol, the config "
            "file this run would load) and changes nothing: exit 0 when "
            "everything is ready, 1 otherwise."
        ),
    )
    setup_parser.add_argument(
        "--rebuild",
        action="store_true",
        help=(
            "Force re-downloading the pinned native GnuCOBOL tree (an "
            "existing LUCILLE_MOCK_GNUCOBOL_HOME or 3.2+ cobc on PATH is "
            "left as it is), or with Docker force a fresh image build even "
            "if a current one is in place"
        ),
    )
    setup_parser.add_argument(
        "--check",
        action="store_true",
        help=(
            "Report readiness only (toolchain, lu cobol, config file): "
            "read-only, never downloads, builds or starts anything"
        ),
    )
    add_format(setup_parser, "With --check: machine-readable output")
    setup_parser.set_defaults(func=_cmd_setup)


def register_dashboard(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lu mock dashboard` to the top-level parser."""
    dashboard_parser = subparsers.add_parser(
        "dashboard",
        help=(
            "Serve a local web page showing whether Docker and the "
            "GnuCOBOL toolchain are up (read-only; does not build or start "
            "anything), the 'lu mock report' test results found under "
            "the current directory, and whether the cobol-testing skills "
            "are installed for Claude Code and GitHub Copilot (with a button to install them)"
        ),
    )
    dashboard_parser.add_argument(
        "--port",
        type=int,
        # Resolved in _cmd_dashboard rather than here: importing
        # web.server for its DEFAULT_PORT would pull runtime.docker_toolchain
        # (and its Dockerfile read) into every `lu mock --help`, breaking
        # this module's deferred-import rule. test_cli_dashboard.py pins the
        # literal below against web.server.DEFAULT_PORT.
        default=None,
        help="Port to serve on (default 8765; 0 picks a free one)",
    )
    dashboard_parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Don't open a browser window automatically",
    )
    dashboard_parser.add_argument(
        "--reports-dir",
        default=None,
        help=(
            "Where to look for 'lu mock report' HTML pages "
            "(*.report.html; default: the current directory)"
        ),
    )
    dashboard_parser.set_defaults(func=_cmd_dashboard)


def register_doctor(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lu mock setup --check` to the top-level parser."""
    doctor_parser = subparsers.add_parser(
        "doctor",
        help=(
            "Terminal-native readiness report (Docker/GnuCOBOL toolchain, "
            "lu cobol, config file) -- read-only, never builds or "
            "starts anything"
        ),
        description=(
            "Reuses the same read-only probe 'lu mock dashboard' serves "
            "over HTTP, plus two checks of its own: whether lu cobol "
            "is importable, and which project config file (if any) this "
            "invocation would load. Exits 0 when everything checked is "
            "ready, 1 otherwise. Never mutates anything -- suggests "
            "'lu mock setup', never runs it. The same report as "
            "'lu mock setup --check'."
        ),
    )
    add_format(doctor_parser, "Machine-readable output for scripting")
    doctor_parser.set_defaults(func=_cmd_doctor)
