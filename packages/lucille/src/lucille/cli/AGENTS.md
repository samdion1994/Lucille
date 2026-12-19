# AGENTS.md — `lucille.cli`

Orientation for coding agents working in `packages/lucille/src/lucille/cli/`.
For repository-wide rules (import layers, ratchets, CI, CLI contracts, release
process), read the root [`AGENTS.md`](../../../../../AGENTS.md).

## OKF Knowledge Bundle

**Load [`.okf/cli/index.md`](../../../.okf/cli/index.md) before editing** — it
documents the `lu` command router, `GROUPS` and `TOP` dispatch tables, retired
and deprecated command aliases, and the `golden_commands.tsv` CLI contract.

## Overview

`src/lucille/cli/__init__.py` is the thin top-level controller behind the `lu`
entry point (`lu = "lucille.cli:run"` in `packages/lucille/pyproject.toml`).
Each language owns its own CLI (`lucille.<lang>.api.main(argv, prog)` and
`command_help()`); `lucille.cli` only routes the top-level group or verb:

- **`GROUPS`**: `cobol`, `jcl`, `pl1`, `asm`, `mock`.
- **`TOP`**: `mcp`, `config` (`config migrate`), `ask`, `init`, `defs`, `scan`,
  `floorplan`, `entry-points`, `call-tree`, `metrics`, `docs`, `testdata`,
  `bench`, `cache` (`cache info`, `cache clear`).
- **Special routing**: `lu jcl analyze programs` dispatches to
  `lucille.workspace` via `_cobol_main` because `lucille.jcl` cannot import
  `lucille.cobol`.

## Layering & Key Invariants

- **Top layer** (`.importlinter`): `cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core`.
  - Reach subpackages **only** through their public `lucille.<lang>.api` modules
    (and `lucille.mcp.api` for `mcp`, enforced by `mcp-public`).
  - Must **never** import the `mcp` SDK (`mcp-sdk` contract).
  - Keep language imports deferred inside each dispatch branch so `lu --help`
    and `lu --version` stay fast.
- **Unified exit codes**: `0` clean, `1` findings / gate failure / diff / failed
  test, `2` usage or parse error.
- **The CLI is a contract**:
  - `tests/cli/golden_commands.tsv` pins every routed command path
    (`tests/cli/test_command_golden.py`). Change it only to add a command.
  - Every new command also needs a real execution case in
    `tests/cli/test_e2e_commands.py`.
  - **Renames**: keep a deprecated alias via `lucille.core.cli_flags.add_deprecated_alias`
    until the next major release, then convert it to a hidden usage error via
    `add_removed_alias` (`tests/test_removed_aliases.py`).
  - **Retirements**: commands superseded by another spelling go in
    `lucille.cli.RETIRED` (and `lucille.cobol.cli.verbs.RETIRED` for COBOL) —
    they keep their golden line, stay runnable, are hidden from help, and print
    the replacement spelling to stderr (`tests/cli/test_retired_commands.py`).
- **Process guards**: `run()` wraps execution with `closed_stdout`, `interrupt`,
  `selfexec`, and `tracing` from `lucille.core`.

## Commands

Run from `packages/lucille/` with the workspace venv (`.venv`):

```bash
pytest tests/cli -n auto --no-cov              # controller, golden commands, retired aliases, e2e
pytest tests/test_removed_aliases.py --no-cov  # removed alias errors
lint-imports --no-cache                        # import contracts
python tools/okf_check.py                      # verify OKF claims, paths, and links
```
