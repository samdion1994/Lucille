"""`lu mock debug`: splice and compile with -g, then drive a DAP debug session."""

from __future__ import annotations

import argparse
from typing import Any

from lucille.core.exit_codes import FINDINGS, OK
from lucille.core.lines import split_source_lines
from lucille.mock._lines import read_utf8_source
from lucille.mock.cli._args import add_copybook_path
from lucille.mock.cli._common import (
    _apply_config_to_args,
    _print_cics_eib_synthesis,
    _print_linkage_neutralization,
    _resolve_program_and_cut,
)
from lucille.mock.engine.build import BuildOptions, build_instrumented


def _print_debug_checks(checked: Any) -> bool:
    """Print static-check notes, diagnostics, and problems; return True if any problem."""
    for note in checked.notes:
        print(f"lu mock debug: {note}")
    if checked.linkage is not None:
        _print_linkage_neutralization(
            "debug",
            checked.linkage,
            applied=True,
            address_of=checked.linkage_address_of,
        )
    if checked.cics_eib is not None:
        _print_cics_eib_synthesis("debug", checked.cics_eib, applied=True)
    if checked.problems:
        for problem in checked.problems:
            if problem.startswith("  "):
                print(problem)
            else:
                print(f"lu mock debug: {problem}")
        return True
    return False


def _launch_debug_session(
    toolchain: Any,
    instrumented_path: Any,
    instrumented: list[str],
    normalized_lines: list[str],
    original_lines: list[str],
    result: Any,
    source_path: Any,
) -> Any:
    """Compile the instrumented source with -g and start a GDB-backed DebugSession."""
    from lucille.mock.debug.adapter import DebugSession
    from lucille.mock.debug.call_stack import ParagraphIndex, build_generated_c_line_map
    from lucille.mock.debug.gdb_session import GdbSession
    from lucille.mock.debug.line_map import LineMap
    from lucille.mock.debug.variable_map import (
        buffer_layouts,
        declared_data_names,
        parse_local_header,
        unavailable_names,
    )
    from lucille.mock.report.coverage import build_original_line_map

    compiled = toolchain.compile_source(instrumented_path, debug=True)
    if not compiled.success:
        raise RuntimeError(f"compile failed:\n{compiled.stderr}")
    assert compiled.binary_path is not None  # implied by compiled.success

    variable_table = parse_local_header(
        instrumented_path.with_suffix(".c.l.h").read_text(encoding="utf-8")
    )
    generated_c_lines = build_generated_c_line_map(
        instrumented_path.with_suffix(".c").read_text(encoding="utf-8")
    )
    line_map = LineMap.build(instrumented, normalized_lines, original_lines)
    paragraph_index = ParagraphIndex.build(
        result.ast,
        build_original_line_map(normalized_lines, normalized_lines, original_lines),
    )
    gdb = GdbSession(toolchain.start_gdb_session(compiled.binary_path))
    return DebugSession(
        gdb=gdb,
        line_map=line_map,
        variable_table=variable_table,
        generated_c_lines=generated_c_lines,
        paragraph_index=paragraph_index,
        instrumented_file=instrumented_path.name,
        original_file=str(source_path),
        buffer_layouts=buffer_layouts(result.ast),
        unavailable=tuple(
            unavailable_names(declared_data_names(result.ast), variable_table)
        ),
    )


def _cmd_debug(args: argparse.Namespace) -> int:
    """Splices and compiles exactly like `_cmd_run` (with `-g` instead of
    `--coverage`/`-ftraceall`), then instead of calling `run_binary` hands
    a `launch_session` closure to a `DapAdapter` and blocks driving the DAP
    protocol on stdio until the client disconnects. See
    design/mock/2026-07-22-dap-debugger-design.md and
    design/mock/archive/plans/2026-07-22-dap-debugger-cli.md."""

    import sys

    from lucille.mock.debug.adapter import DapAdapter
    from lucille.mock.engine.checks import (
        run_static_checks,
        unsupported_real_features,
    )
    from lucille.mock.runtime.sandbox import sandbox_dir_maybe_kept
    from lucille.mock.runtime.toolchain import active as active_toolchain

    toolchain = active_toolchain()

    # Unlike --trace's plain-text mode, there is no useful human-facing
    # equivalent of a DAP session at a terminal -- refuse rather than
    # half-start a session a human cannot drive (see design doc's CLI
    # surface section).
    if not args.dap_stdio:
        print(
            "lu mock debug: a DAP session has no useful terminal-attached "
            "mode; drive it from the mocky-mock VS Code extension, or pass "
            "--dap-stdio to speak the protocol directly"
        )
        return FINDINGS

    pair = _resolve_program_and_cut("lu mock debug", args)
    if pair is None:
        return FINDINGS
    source_path, cut_path = pair
    _apply_config_to_args(args, source_path)

    if len(args.case or []) != 1:
        print(
            "lu mock debug: requires exactly one --case: the suite runs "
            "as a single binary and one execution stream, so a debug "
            "session cannot be attributed to more than one case"
        )
        return FINDINGS

    checked = run_static_checks(
        source_path, cut_path, args.copybook_path, case_names=args.case
    )
    unsupported = unsupported_real_features(checked, "debug")
    if unsupported is not None:
        print(f"lu mock debug: {unsupported}")
        return FINDINGS
    if _print_debug_checks(checked):
        return FINDINGS

    try:
        toolchain.ensure_toolchain()
    except toolchain.ToolchainNotAvailableError as exc:
        print(f"lu mock debug: {exc}")
        return FINDINGS

    result = checked.parse_result
    suite = checked.suite
    surface = checked.surface
    lines = checked.lines
    scope_map = checked.scope_map
    assert (
        result is not None
        and suite is not None
        and surface is not None
        and lines is not None
        and scope_map is not None
    )  # implied by checked.problems being empty
    normalized_lines = list(lines)

    instrumented = build_instrumented(
        checked, BuildOptions(copybook_paths=args.copybook_path)
    ).source()

    original_lines = split_source_lines(read_utf8_source(source_path))

    # The sandbox stays alive for the entire DAP session (a long-lived
    # conversation, unlike run/trace/coverage's "compile, run, collect,
    # clean up" shape) -- it is only torn down once adapter.run() returns,
    # after the client disconnects.
    with sandbox_dir_maybe_kept(root=toolchain.WORK_ROOT, keep=False) as tmp:
        instrumented_path = tmp / source_path.with_suffix(".cbl").name
        instrumented_path.write_text(
            "\n".join(instrumented) + "\n", encoding="utf-8", newline="\n"
        )

        def launch_session(_dap_arguments: dict[str, Any]) -> Any:
            return _launch_debug_session(
                toolchain,
                instrumented_path,
                instrumented,
                normalized_lines,
                original_lines,
                result,
                source_path,
            )

        adapter = DapAdapter(sys.stdin.buffer, sys.stdout.buffer, launch_session)
        adapter.run()

    return OK


def register_debug(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lu mock debug` to the top-level parser."""
    debug_parser = subparsers.add_parser(
        "debug",
        help=(
            "Start an interactive Debug Adapter Protocol session for a "
            "single test case (breakpoints, stepping, variable inspection)"
        ),
    )
    debug_parser.add_argument(
        "program", nargs="?", help="Omit to infer from --cut's sibling file"
    )
    debug_parser.add_argument(
        "--cut", help="Omit to infer from program's sibling .cut file"
    )
    debug_parser.add_argument(
        "--case",
        action="append",
        help="The single TESTCASE to debug (required, repeatable flag but exactly one value)",
    )
    add_copybook_path(debug_parser)
    debug_parser.add_argument(
        "--extra-copybook-path",
        action="append",
        help=(
            "Directory to search for copybooks after the --copybook-path / "
            "config file list (repeatable; adds to it instead of replacing it)"
        ),
    )
    debug_parser.add_argument(
        "--dap-stdio",
        action="store_true",
        help="Run the DAP adapter on stdio (the mode the VS Code extension spawns)",
    )
    debug_parser.set_defaults(func=_cmd_debug)
