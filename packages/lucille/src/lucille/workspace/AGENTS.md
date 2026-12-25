# AGENTS.md — `lucille.workspace`

Orientation for coding agents working in `packages/lucille/src/lucille/workspace/`.
For repository-wide rules (import layers, ratchets, CI, CLI contracts, release
process), read the root [`AGENTS.md`](../../../../../AGENTS.md).

## OKF Knowledge Bundle

- **Workspace commands (`cli/`, `floorplan/`, `docs/`, `testdata/`, `bench/`)**:
  load [`.okf/workspace/index.md`](../../../.okf/workspace/index.md).
- **Agent tools (`agent/` — `CobolTools`, `Workspace`, envelope, prompts, indexes)**:
  load [`.okf/cobol/mcp.md`](../../../.okf/cobol/mcp.md).

`.okf/workspace/log.md` is a closed archive — never add entries to it.

## Overview & Layout

`lucille.workspace` holds cross-language workflows that span a checkout (COBOL,
JCL, PL/I, HLASM, definitions, scan DB), keeping `lucille.cobol` focused on
COBOL.

| Subpackage / module | Role |
|---|---|
| `api.py` | Public facade: `cobol_commands()`, `QUESTION_COMMANDS`, `floorplan_main`, `docs_main`, `bench_main`, `testdata_main` |
| `agent/` | SDK-free MCP tool implementations (`CobolTools`, `Workspace`, `FactsStore`, indexes, prompts, `tool_groups.py`); public facade at `lucille.workspace.agent` |
| `cli/questions.py` | `slice`, `brief`, `callers-of`, `where-from`, `find-statements`, `change-scope`, `dataset-users`, `jobs-running` |
| `cli/ask.py` | `lu ask` (plain-language routing + `--hook` for `UserPromptSubmit`) and `lu init` (`AGENTS.md`/`CLAUDE.md` routing block, `lucille.toml`, warm-up) |
| `cli/init_hooks.py`, `cli/init_languages.py` | Claude Code project hooks merged into `.claude/settings.json`; non-COBOL fallback routing block for `lu init` |
| `cli/defs.py`, `cli/jcl_programs.py` | `lu defs` (`lucille.defs` CLI) and `lu jcl analyze programs` |
| `floorplan/` | `lu floorplan build|describe|query|serve` interactive checkout map |
| `docs/` | `lu docs` Markdown documentation generator from the scan DB |
| `testdata/` | `lu testdata` cohesive multi-file test-data generation + format-preserving PII `--mask` |
| `bench/` | `lu bench` offline self-benchmark and `--redact` scorecards |

## Layering & Key Invariants

- **Import layers** (`.importlinter`): `cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core`.
  - **Independent of `lucille.mock`**: never import `lucille.mock` (`cli/init_hooks.py` references `lu mock ...` only as shell strings).
  - **Public surface**: outside this package, only `lucille.workspace`, `lucille.workspace.api`, and `lucille.workspace.agent` may be imported (`workspace-public`).
  - **No MCP SDK**: `agent/` must never import `mcp` (`mcp-sdk` contract); `lucille.mcp` wraps `CobolTools` separately.
  - Reach lower languages only through their public `lucille.<lang>.api` (and `lucille.cobol.ast`).
- **Command wiring**: `cobol_commands()` registers the `questions`, `jcl`, `defs`, `ask`, and `init` slots into `lu cobol`'s parser; `floorplan`, `docs`, `testdata`, and `bench` are dispatched directly by `lucille.cli`.
- **Subprocess isolation**: `ask` and `agent/tools/maintenance.py` spawn children via `python -P -m lucille...` (`-P` keeps untrusted checkout files off `sys.path`).
- **Safe user-file writes & hook budgets**: `lu init` writes UTF-8 atomically between `MARK_START`/`MARK_END` markers without clobbering user text; `lu ask --hook` respects `ASK_HOOK_BUDGET` (60 s) and always exits 0 so prompts are never blocked.
- **Lazy agent facade**: `lucille.workspace.agent` uses `lucille.core.lazy.lazy_exports(..., cache=False)` so CLI commands avoid paying server startup costs and test monkeypatches remain visible.

## Commands

Run from `packages/lucille/` with the workspace venv (`.venv`):

```bash
pytest tests/workspace -n auto --no-cov        # workspace tests (--no-cov skips global floor)
lint-imports --no-cache                        # import contracts (workspace-public, layers, mcp-sdk)
python tools/okf_check.py                      # verify OKF claims, paths, and links
```

- **Coverage floor**: 90% branch coverage for `lucille.workspace` (`tools/coverage_floors.py`).
