"""`lu mock collect` (test discovery for editors) and `explain` (refusal codes).

Also holds `_print_command_error`, the per-command fatal-error printer
`main` and `collect` share (it compares `args.func` against
`_cmd_collect`/`_cmd_fixtures`, so it lives next to them)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from lucille.core.exit_codes import FINDINGS, OK
from lucille.mock._lines import read_utf8_source
from lucille.mock.cli._args import add_copybook_path, add_format
from lucille.mock.cli._common import _apply_config_to_args, _check_input_files
from lucille.mock.cli.commands.fixtures import _cmd_fixtures
from lucille.mock.debugging_lines import activate_debugging_lines


def _collect_boundaries(
    source_path: Path, copybook_paths: list[str] | None
) -> list[dict[str, Any]]:
    """Every genuinely mockable boundary site in `source_path` (category
    is not None), whole-program -- NOT reachability-filtered by any one
    TESTCASE's PERFORM target, since this feeds editor completion for
    "every key this program could ever need mocked," not one particular
    test case's own reachable set (that's what `lint`'s refusal gate is
    for). Sites are returned in source order. See
    design/mock/2026-09-15-cut-editor-intelligence-design.md."""
    from lucille.mock.dsl.generator import directive_snippet

    _ast, surface, origin_line, _source = _parse_program(source_path, copybook_paths)
    boundaries = []
    for site in surface.boundary_sites:
        if site.category is None:
            continue
        # `directive` is the exact MOCK header a scaffold would write for
        # this site (quoted key for CALL/MQ/SQL/CICS/DLI, the shortest
        # unique text prefix for SQL/CICS/DLI whose `key` is null) -- so
        # a consumer inserts what the DSL parses rather than re-deriving
        # the quoting rules. None when the scaffold itself would skip it.
        snippet = directive_snippet(site, surface)
        boundaries.append(
            {
                "category": site.category.value,
                "key": site.keys[0] if site.keys else None,
                "keys": list(site.keys),
                "directive": snippet.splitlines()[0].strip() if snippet else None,
                "label": site.label,
                "paragraph": site.paragraph_name,
                "line": origin_line.get(site.line, site.line),
                "matchText": site.match_text,
            }
        )
    return sorted(boundaries, key=lambda b: b["line"])


def _parse_program(
    source_path: Path, copybook_paths: list[str] | None
) -> tuple[Any, Any, dict[int, int], str]:
    """(AST, boundary surface, expanded line -> program line, expanded
    source) of the program as `lint`/`run` see it: copybooks expanded,
    debugging lines active, flow targets normalized. Raises ValueError when
    it does not parse. Shared by `collect --boundaries` and
    `dependencies`."""
    from lucille.cobol import parse_cobol
    from lucille.cobol.api import expand_copybooks
    from lucille.mock.analysis.flow_targets import normalize_flow_targets
    from lucille.mock.analysis.mock_surface import analyze

    raw_source = read_utf8_source(source_path)
    # `line` is shown against the .cbl the user has open, but sites are
    # numbered in the EXPANDED source: every COPY above a site shifted it
    # by the copybook's length (a 4-line WORKING-STORAGE copybook put a
    # line-9 CALL at "line 12"). Map back through lucille cobol's source map
    # where the installed release fills one in (1.8.x returns it empty,
    # and the expanded numbering is then kept as before).
    origin_line: dict[int, int] = {}
    if copybook_paths:
        expansion = expand_copybooks(
            raw_source, copybook_paths=copybook_paths, preserve_source_locations=True
        )
        raw_source = expansion.expanded_source
        origin_line = _main_file_lines(expansion.source_location_map or {})

    raw_source = activate_debugging_lines(raw_source)
    result = parse_cobol(raw_source, filename=source_path.name)
    normalize_flow_targets(result.ast)
    if result.errors or result.ast is None:
        raise ValueError(
            "; ".join(str(error) for error in result.errors) or "parse failed"
        )
    return result.ast, analyze(result.ast), origin_line, raw_source


def _main_file_lines(source_map: dict[int, tuple[str, int]]) -> dict[int, int]:
    """Expanded line -> line of the program file itself, from a
    `CopybookExpansion.source_location_map` (`<main>` entries are the
    program's own lines). A line that came from a copybook maps to the
    COPY statement that pulled it in: the first program line after the
    last one emitted before it."""
    mapping: dict[int, int] = {}
    last_main = 0
    for expanded in sorted(source_map):
        origin_file, origin = source_map[expanded]
        if origin_file == "<main>":
            last_main = origin
            mapping[expanded] = origin
        else:
            mapping[expanded] = last_main + 1
    return mapping


def _cmd_explain(args: argparse.Namespace) -> int:
    """`lu mock explain <CODE>`: print (or list) the catalogued
    explanation for a refusal code, so `.cut` authors and editor
    tooltips get one shared source of truth instead of re-deriving what
    a code means from the message text alone. See
    design/mock/2026-09-15-cut-editor-intelligence-design.md."""
    from lucille.core.output import emit
    from lucille.mock.analysis.refusal import REFUSAL_EXPLANATIONS

    if args.code is None or args.list:
        codes = sorted(REFUSAL_EXPLANATIONS)
        if args.json:
            emit({"version": 1, "codes": codes})
        else:
            print(f"{len(codes)} catalogued refusal code(s):")
            for code in codes:
                print(f"  {code}")
        return OK

    code = args.code.upper()
    explanation = REFUSAL_EXPLANATIONS.get(code)
    if explanation is None:
        if args.json:
            emit(
                {
                    "version": 1,
                    "code": code,
                    "error": "not catalogued",
                    "knownCodes": sorted(REFUSAL_EXPLANATIONS),
                }
            )
        else:
            print(f"lu mock explain: {code!r} is not a catalogued refusal code.")
            print("Run 'lu mock explain --list' to see every code this covers.")
        return FINDINGS

    if args.json:
        emit({"version": 1, "code": code, "explanation": explanation})
    else:
        print(code)
        print(f"  {explanation}")
        print("  See .okf/analysis.md's refusal table for the full picture.")
    return OK


def _validate_collect_inputs(
    args: argparse.Namespace,
) -> tuple[Path | None, Path | None] | None:
    """Validate `lu mock collect` flags and input files; return `(cut, program)` or None."""
    if args.boundaries and not args.json:
        print("lu mock collect: --boundaries requires --json")
        return None
    if args.boundaries and not args.program:
        # With --json every failure is a JSON error object on stdout: the
        # VS Code extension parses it (issue #309).
        _print_command_error(args, "--boundaries requires a program argument")
        return None
    if args.cut is None and not args.boundaries:
        _print_command_error(
            args, "--cut is required (it may be omitted only with --boundaries)"
        )
        return None

    cut_path = Path(args.cut) if args.cut is not None else None
    check_paths = [cut_path] if cut_path is not None else []
    program_path = Path(args.program) if args.program else None
    if program_path is not None:
        check_paths.append(program_path)
    if args.json:
        missing = [path for path in check_paths if not path.is_file()]
        if missing:
            _print_command_error(
                args, "; ".join(f"no such file: {path}" for path in missing)
            )
            return None
    elif not _check_input_files("lu mock collect", *check_paths):
        return None
    return cut_path, program_path


def _parse_collect_cut(
    cut_path: Path, args: argparse.Namespace
) -> tuple[Any, str | None, bool]:
    """Parse *cut_path* for `collect`; return `(suite, error, fatal)`."""
    from lucille.core.output import emit
    from lucille.mock.dsl.parser import CutParseError, parse_cut

    try:
        return parse_cut(read_utf8_source(cut_path)), None, False
    except CutParseError as exc:
        if not args.boundaries:
            if args.json:
                emit({"version": 1, "error": str(exc)})
            else:
                print(f"lu mock collect: invalid .cut file {cut_path}: {exc}")
            return None, str(exc), True
        return None, str(exc), False


def _emit_collect_output(
    args: argparse.Namespace,
    cut_path: Path | None,
    suite: Any,
    suite_error: str | None,
    boundaries: list[dict[str, Any]] | None,
) -> int:
    """Emit JSON or human-readable output for `lu mock collect`."""
    from lucille.core.output import emit

    if args.json:
        payload: dict[str, object] = {
            "version": 1,
            "cutFile": str(cut_path) if cut_path is not None else None,
            "suite": (
                {"name": suite.name, "line": suite.line} if suite is not None else None
            ),
            "cases": [
                {"name": case.name, "line": case.line, "tags": list(case.tags)}
                for case in (suite.test_cases if suite is not None else [])
            ],
        }
        if suite_error is not None:
            payload["error"] = suite_error
        if boundaries is not None:
            payload["boundaries"] = boundaries
        emit(payload)
        return FINDINGS if suite_error is not None else OK

    assert suite is not None  # --cut is required without --boundaries
    print(f"TESTSUITE {suite.name!r} (line {suite.line})")
    for case in suite.test_cases:
        tag_note = f"  [tags: {', '.join(case.tags)}]" if case.tags else ""
        print(f"  TESTCASE {case.name!r} (line {case.line}){tag_note}")
    print(f"{len(suite.test_cases)} test case(s)")
    return OK


def _cmd_collect(args: argparse.Namespace) -> int:
    """Authoritative test discovery for editor integrations: parse a .cut
    file (no .cbl, no Docker, no toolchain) and report its suite/cases with
    line numbers and tags. --json emits the machine-readable form the VS
    Code extension consumes; the default is a human-readable listing.

    --boundaries (2026-09-15) additionally reports every mockable boundary
    site in the paired program -- see design/mock/2026-09-15-cut-editor-intelligence-design.md.
    Requires --json and a program argument (no human-readable form is
    planned for it). The boundaries are the program's, whatever state the
    suite is in: --cut may be omitted, and a .cut that fails to parse (a
    half-written MOCK block in an editor) still gets them, beside the
    `error` (mocky-mock-vscode#100)."""
    from lucille.core.output import emit

    paths = _validate_collect_inputs(args)
    if paths is None:
        return FINDINGS
    cut_path, program_path = paths

    suite = None
    suite_error: str | None = None
    if cut_path is not None:
        suite, suite_error, fatal = _parse_collect_cut(cut_path, args)
        if fatal:
            return FINDINGS

    boundaries = None
    if args.boundaries:
        assert program_path is not None  # checked above
        # Same copybook lookup lint/run use (config file + the program's
        # copybooks/ folder): without it a site inside a copybook vanished
        # from the list and completion offered nothing for it (issue #200).
        _apply_config_to_args(args, program_path)
        try:
            boundaries = _collect_boundaries(program_path, args.copybook_path)
        except Exception as exc:  # noqa: BLE001 -- surfaced verbatim to the caller
            emit({"version": 1, "error": str(exc)})
            return FINDINGS

    return _emit_collect_output(args, cut_path, suite, suite_error, boundaries)


def _print_command_error(args: argparse.Namespace, message: str) -> None:
    """Print a fatal error the way `main`'s config-error path does:
    `collect --json` as a JSON error object on stdout (the VS Code
    extension parses it), `fixtures` on stderr (its stdout is JSON-only),
    everything else as a plain `lu mock <command>:` line on stdout."""
    if args.func is _cmd_collect and getattr(args, "json", False):
        from lucille.core.output import emit

        emit({"version": 1, "error": message})
    elif args.func is _cmd_fixtures:
        print(f"lu mock fixtures: {message}", file=sys.stderr)
    else:
        print(f"lu mock {args.command}: {message}")


def register_collect(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lu mock collect` to the top-level parser."""
    collect_parser = subparsers.add_parser(
        "collect",
        help=(
            "List a .cut file's suite and test cases (names, line numbers, "
            "tags) without running anything"
        ),
    )
    collect_parser.add_argument(
        "program",
        nargs="?",
        help="Required only with --boundaries",
    )
    collect_parser.add_argument(
        "--cut",
        help="The .cut file to list (required, except with --boundaries)",
    )
    add_format(
        collect_parser, "Emit machine-readable JSON instead of the human listing"
    )
    collect_parser.add_argument(
        "--boundaries",
        action="store_true",
        help=(
            "Also report every mockable boundary site in program "
            "(category, key, paragraph, line) -- for editor completion. "
            "Requires --json and program."
        ),
    )
    add_copybook_path(
        collect_parser,
        "directory to search for copybooks (repeatable; --boundaries only)",
    )
    collect_parser.add_argument(
        "--extra-copybook-path",
        action="append",
        help=(
            "Directory to search for copybooks after the --copybook-path / "
            "config file list (repeatable; adds to it instead of replacing it)"
        ),
    )
    collect_parser.set_defaults(func=_cmd_collect)


def register_explain(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lu mock explain` to the top-level parser."""
    explain_parser = subparsers.add_parser(
        "explain",
        help="Print the catalogued explanation for a refusal code",
        description=(
            "One shared source of truth for what a refusal code means, "
            "backing both this CLI and the mocky-mock-vscode extension's "
            "hover."
        ),
    )
    explain_parser.add_argument(
        "code", nargs="?", help="A refusal code, e.g. UNSUPPORTED_DECLARATIVES"
    )
    explain_parser.add_argument(
        "--list",
        action="store_true",
        help="List every catalogued code instead of explaining one",
    )
    add_format(explain_parser, "Machine-readable output")
    explain_parser.set_defaults(func=_cmd_explain)
