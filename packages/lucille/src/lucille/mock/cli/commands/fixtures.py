"""`lu mock fixtures`: a lu cobol FixtureBundle as JSON for editors."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from lucille.core.exit_codes import FINDINGS, OK
from lucille.mock._lines import read_utf8_source
from lucille.mock.cli._args import add_copybook_path
from lucille.mock.cli._common import _apply_config_to_args, _check_rows_non_negative
from lucille.mock.debugging_lines import activate_debugging_lines


def _print_fixtures_refusals(reasons: Sequence[Any]) -> bool:
    """Print refusal reasons to stderr; return True if any were present."""
    for reason in reasons:
        print(
            f"lu mock fixtures: refused ({reason.code}): {reason.message}",
            file=sys.stderr,
        )
    return bool(reasons)


def _expand_fixtures_copybooks(
    raw_source: str, copybook_paths: list[str]
) -> str | None:
    """Expand copybooks for `lu mock fixtures`, printing errors/refusals to stderr."""
    from lucille.cobol.api import CopybookNotFoundError, expand_copybooks
    from lucille.mock.analysis.refusal import check_expansion_warnings
    from lucille.mock.project.discovery import copybook_not_found_hint

    try:
        expansion = expand_copybooks(raw_source, copybook_paths=copybook_paths)
    except CopybookNotFoundError as exc:
        print(f"lu mock fixtures: {exc}", file=sys.stderr)
        print(copybook_not_found_hint(exc), file=sys.stderr)
        return None
    except Exception as exc:  # noqa: BLE001 -- surfaced verbatim to the caller
        print(f"lu mock fixtures: {exc}", file=sys.stderr)
        return None
    if _print_fixtures_refusals(check_expansion_warnings(expansion)):
        return None
    return expansion.expanded_source


def _cmd_fixtures(args: argparse.Namespace) -> int:
    """Print a lu cobol FixtureBundle as JSON for editor integrations
    (the VS Code tree view consumes this). Unlike every other subcommand,
    stdout must be EXACTLY the JSON document -- every diagnostic, including
    the plain "no such file" gate, goes to stderr instead of the
    `_check_input_files` convention the rest of the CLI uses.

    Runs the same three fail-closed static gates as `_cmd_generate` (minus
    the linkage-layout check, which only matters to the splicer that
    `generate`/`run` feed -- `fixtures` never splices): a lossy copybook
    decode (`check_expansion_warnings`), a clean-looking parse that still
    dropped content (`check_whole_program`'s PARSE_WARNING), and any
    unresolved COPY statement (`check_unresolved_copybooks`). Skipping
    these would let e.g. a COPY-bearing program with no --copybook-path
    silently exit 0 with an empty-fixtures bundle and a coverage summary
    claiming everything resolved -- exactly the input `generate` refuses
    with UNRESOLVED_COPYBOOK, so the two commands must agree."""
    from lucille.cobol import parse_cobol
    from lucille.cobol.api import CopybookNotFoundError
    from lucille.mock.analysis.flow_targets import normalize_flow_targets
    from lucille.mock.analysis.refusal import (
        check_unresolved_copybooks,
        check_whole_program,
    )
    from lucille.mock.project.discovery import copybook_not_found_hint

    source_path = Path(args.program)
    if not source_path.is_file():
        print(f"lu mock fixtures: no such file: {source_path}", file=sys.stderr)
        return FINDINGS

    if not _check_rows_non_negative("fixtures", args.rows):
        return FINDINGS

    _apply_config_to_args(args, source_path)

    # Mirrors _cmd_generate's order: expand copybooks (if any --copybook-path
    # was given) before the parse gate below, so the gate sees the same
    # source generate_with_scenarios_from_file will eventually parse itself
    # -- gating on the raw, unexpanded source would let an unresolvable COPY
    # slide past as a no-op (lucille.cobol tolerates unexpanded COPY under
    # FAIL_FAST) instead of being refused here. generate_with_scenarios_from_file
    # still re-expands and re-parses internally; that duplicate work is the
    # price of a correctness gate rather than one that just happens to work.
    raw_source = read_utf8_source(source_path)
    if args.copybook_path:
        expanded = _expand_fixtures_copybooks(raw_source, args.copybook_path)
        if expanded is None:
            return FINDINGS
        raw_source = expanded

    # ProgramFixtureGenerator only raises when the AST comes back None
    # (missing file, unresolved copybook under strict_copybooks). A source
    # file that merely fails to parse (no recognizable COBOL division, bad
    # syntax) still yields a placeholder AST -- generate_with_scenarios_from_file
    # would happily return an empty bundle for it instead of failing, which
    # would look like a real (if boring) program to the VS Code tree view.
    # Parse the (possibly copybook-expanded) source once up front so that
    # case is refused like every other command.
    raw_source = activate_debugging_lines(raw_source)
    result = parse_cobol(raw_source, filename=source_path.name)
    normalize_flow_targets(result.ast)
    if not result.success:
        print(
            f"lu mock fixtures: {len(result.errors)} parse error(s):",
            file=sys.stderr,
        )
        for error in result.errors:
            print(f"  {error}", file=sys.stderr)
        return FINDINGS

    # success=True is not enough: lucille.cobol reports dropped statements
    # (unsupported verbs, multi-program units, unparsed clause leftovers)
    # as warnings on an otherwise clean parse. A bundle built from an
    # incomplete AST would silently miss boundaries, so refuse -- same
    # check _cmd_generate runs on the same signal.
    if _print_fixtures_refusals(check_whole_program(result)):
        return FINDINGS

    if _print_fixtures_refusals(check_unresolved_copybooks(raw_source)):
        return FINDINGS

    from lucille.mock.dsl.entry_parameters import fixture_generator

    generator = fixture_generator(args.rows)
    try:
        bundle = generator.generate_with_scenarios_from_file(
            str(source_path),
            copybook_paths=args.copybook_path,
            mode=args.scenarios,
            seed=args.seed,
        )
    except CopybookNotFoundError as exc:
        print(f"lu mock fixtures: {exc}", file=sys.stderr)
        print(copybook_not_found_hint(exc), file=sys.stderr)
        return FINDINGS
    except Exception as exc:  # noqa: BLE001 -- surfaced verbatim to the caller
        print(f"lu mock fixtures: {exc}", file=sys.stderr)
        return FINDINGS
    # Version 1's shape (each scenario's fixtures inline), which the VS Code
    # tree view reads; lu cobol 4.0 defaults to version 2's shared table.
    print(bundle.to_json(bundle_version=1))
    return OK


def register_fixtures(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lu mock fixtures` to the top-level parser."""
    fixtures_parser = subparsers.add_parser(
        "fixtures",
        help=(
            "Print a FixtureBundle (scenarios, mock data, expectations) as "
            "JSON for editor integrations"
        ),
    )
    fixtures_parser.add_argument("program")
    fixtures_parser.add_argument(
        "--scenarios",
        choices=["happy", "branches", "all"],
        default="happy",
        help="Which scenario set to generate (default happy)",
    )
    fixtures_parser.add_argument("--seed", type=int, help="Deterministic RNG seed")
    fixtures_parser.add_argument(
        "--rows",
        type=int,
        help=(
            "Rows to generate per data table (generator default). A "
            "scenario family that pins its own row count (e.g. "
            "--scenarios all's fixed 'empty input' family) ignores this "
            "and always generates zero rows for that scenario"
        ),
    )
    add_copybook_path(fixtures_parser)
    fixtures_parser.add_argument(
        "--extra-copybook-path",
        action="append",
        help=(
            "Directory to search for copybooks after the --copybook-path / "
            "config file list (repeatable; adds to it instead of replacing it)"
        ),
    )
    fixtures_parser.set_defaults(func=_cmd_fixtures)
