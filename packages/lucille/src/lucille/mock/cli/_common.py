"""Helpers shared by more than one `lu mock` subcommand. They live in
`lucille.mock.engine.common` (the engine services use them too) and are
re-exported here under their old names; the exit codes only the CLI uses
stay here."""

from __future__ import annotations

from lucille.mock.engine.common import (
    _apply_config_to_args,
    _check_input_files,
    _check_rows_non_negative,
    _default_output,
    _distinct_case_count,
    _layout,
    _print_cics_eib_synthesis,
    _print_linkage_neutralization,
    _report_broken_claims,
    _report_unsupported_boundaries,
    _resolve_program_and_cut,
    _save_result,
    _several_suites,
    _warn_asserting_nothing,
    _with_copybook_aliases,
    _write_report_file,
)

__all__ = [
    "HOOK_FEEDBACK",
    "INCOMPLETE",
    "_check_input_files",
    "_layout",
    "_resolve_program_and_cut",
    "_apply_config_to_args",
    "_with_copybook_aliases",
    "_check_rows_non_negative",
    "_write_report_file",
    "_save_result",
    "_default_output",
    "_distinct_case_count",
    "_warn_asserting_nothing",
    "_print_linkage_neutralization",
    "_print_cics_eib_synthesis",
    "_report_unsupported_boundaries",
    "_several_suites",
    "_report_broken_claims",
]

#: `lu mock job` / `lu mock app run`: the verdict is neither passed nor
#: failed (``incomplete``: a gap, an abend). Mock's own exit code beside the
#: shared ``OK`` / ``FINDINGS`` / ``USAGE`` of :mod:`lucille.core.exit_codes`;
#: documented in ``.okf/mock/cli.md`` ("Exit 0 / 1 / 3").
INCOMPLETE = 3

#: `lu mock affected --hook`: new failures. A Claude Code hook that exits 2
#: has its stderr shown to the agent, so this is the hook protocol's code, not
#: a usage error (same value as ``lucille.core.exit_codes.USAGE``).
HOOK_FEEDBACK = 2
