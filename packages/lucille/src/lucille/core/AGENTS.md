# AGENTS.md — `lucille.core`

Orientation for coding agents working in `packages/lucille/src/lucille/core/`.
For repository-wide rules (import layers, ratchets, CI, CLI contracts, release
process), read the root [`AGENTS.md`](../../../../../AGENTS.md).

## OKF Knowledge Bundle

**Load [`.okf/core/index.md`](../../../.okf/core/index.md) before editing** — it
routes to the topic pages:

| Area | Load |
|------|------|
| `lucille.toml` discovery, `ProjectFile`, `resolve()`, `migrate` | `.okf/core/config.md` |
| `[wrappers.NAME]` site front ends (`Wrapper`, `load_wrappers`) | `.okf/core/wrappers.md` |
| Shared primitives (`lines`, `errors`, `ast`, `location`, `recovery`, `severity`, `exit_codes`, `paths`, `discovery`, `isolated`, `state`, `profiling`, etc.) | `.okf/core/modules.md` |
| `lucille.core.output` (`Format`, `render`, `emit`) and SARIF writer | `.okf/core/output.md` |
| Shared CLI flag builders and deprecated/removed aliases | `.okf/core/cli-flags.md` |
| `tests/core/` layout and coverage floor | `.okf/core/testing.md` |

## What May Enter `lucille.core`

A module enters `lucille.core` **only when all three hold**:

1. **At least two languages already use the same code today** (not "might later").
2. **Zero language-specific knowledge**: no column rules, file suffixes, or
   dialects — callers pass those in.
3. **Zero runtime dependencies**.

## Layering & Key Invariants

- **Bottom layer** (`.importlinter`): `lucille.core` imports **no** language
  subpackage, **no** controller (`cli`, `mcp`), and **no** optional dependency
  (`mcp`, `psutil`, `psycopg` — enforced by `core-no-optional-deps`).
- **Line splitting (`lines.py`)**: `split_source_lines()` splits strictly on
  `\n`, `\r\n`, and `\r` (never `\f` or `U+2028`, which `str.splitlines()`
  splits on and shifts mainframe line numbers).
- **Atomic writes (`atomic_write.py`)**: protects user-owned files (`AGENTS.md`,
  `CLAUDE.md`, `lucille.toml`, baselines) against partial/corrupted writes.
- **Process & I/O safety**: `interrupt.py` (signal guards), `closed_stdout.py`
  (clean `BrokenPipeError` handling), `isolated.py` (worker pool isolation),
  `selfexec.py` (subprocess launching that works in standalone binaries), and
  `source_io.py` (encoding detection: BOM, UTF-8, EBCDIC, cp1252, latin-1).
- **Compatibility shim**: `src/lucille/config.py` re-exports `lucille.core.config`
  for legacy callers — keep it working when changing config exports.

## Commands

Run from `packages/lucille/` with the workspace venv (`.venv`):

```bash
pytest tests/core -n auto --no-cov             # core tests (--no-cov skips global floor)
lint-imports --no-cache                        # verifies layers + core-no-optional-deps
python tools/okf_check.py                      # verify OKF claims, paths, and links
```

- **Coverage floor**: 90% branch coverage for `lucille.core` (`tools/coverage_floors.py`).
