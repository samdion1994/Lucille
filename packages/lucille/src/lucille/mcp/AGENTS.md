# AGENTS.md — `lucille.mcp`

Orientation for coding agents working in `packages/lucille/src/lucille/mcp/`.
For repository-wide rules (import layers, ratchets, CI, CLI contracts, release
process), read the root [`AGENTS.md`](../../../../../AGENTS.md).

## OKF Knowledge Bundle

- **COBOL / JCL MCP server, envelope, tools, prompts, CLI flags**:
  load [`.okf/cobol/mcp.md`](../../../.okf/cobol/mcp.md) (routing page; server & envelope specifics live in [`.okf/cobol/mcp/server-and-envelope.md`](../../../.okf/cobol/mcp/server-and-envelope.md)).
- **Mock MCP runner tools**:
  load [`.okf/mock/cli/screens-and-mcp.md`](../../../.okf/mock/cli/screens-and-mcp.md) (routed from [`.okf/mock/cli.md`](../../../.okf/mock/cli.md)).

Note: `tools/okf_maps/cobol.py` maps `src/lucille/mcp/cobol.py`, `src/lucille/mcp/api.py`,
`src/lucille/mcp/__main__.py`, and `tests/mcp/` to `.okf/cobol/mcp/server-and-envelope.md`,
and `tools/okf_maps/mock.py` maps `src/lucille/mcp/mock.py` to `.okf/mock/cli/screens-and-mcp.md`.

## Overview & Modules

`lucille.mcp` exposes `lu mcp` — a single stdio Model Context Protocol server
serving both COBOL/JCL analysis tools (`lucille.workspace.agent.CobolTools`)
and `lucille.mock` unit-test runners (`lucille.mock.agent.MockyTools`).

| Module | Role |
|---|---|
| `api.py` | `lu mcp` CLI (`main()`, `build_parser()`); `--help` lists tools from `lucille.workspace.agent.tool_groups` without importing the `[mcp]` extra |
| `cobol.py` | `build_server()`, `run_stdio()`, `TOOLS` table (`ToolSpec` → async wrappers via `off_loop`), `PROMPTS`, `serverInfo.version = lucille.__version__` |
| `mock.py` | Registers `MockyTools` runners on the same MCP server |
| `__main__.py` | `python -m lucille.mcp` entry point (passes `prepare_process=True`) |

## Layering & Key Invariants

- **Exclusive MCP SDK owner**: `lucille.mcp` is the **only** subpackage allowed
  to import the `mcp` SDK (`[mcp]` optional extra), enforced by `.importlinter`'s
  `mcp-sdk` contract. Tool logic lives in `lucille.workspace.agent` and
  `lucille.mock.agent` and must stay SDK-free.
- **Import layers & public surface** (`.importlinter`):
  `cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core`.
  Only `lucille.mcp.api` is reachable from `lucille.cli` (`mcp-public`).
- **Golden tool surface**: `tests/mcp/golden_tools_list.json` and
  `tests/mcp/test_surface_golden.py` pin the exact MCP tools/list schema
  (names, descriptions, parameter schemas). Whenever you intentionally change a
  tool signature or description, inspect and update the golden via
  `python tools/mcp_surface.py`.
- **No SDK needed for `--help`**: `build_parser()` and `--help` must work
  without the `[mcp]` extra installed; keep `mcp` SDK imports deferred until
  serving.
- **stdio hygiene**: stdout is the JSON-RPC wire protocol — never print logs or
  diagnostics to stdout (redirect child/analysis output to stderr).

## Commands

Run from `packages/lucille/` with the workspace venv (`.venv`):

```bash
pytest tests/mcp -n auto --no-cov              # MCP server & golden surface tests
python tools/mcp_surface.py                    # inspect / update tests/mcp/golden_tools_list.json
lint-imports --no-cache                        # enforces mcp-sdk and mcp-public contracts
python tools/okf_check.py                      # verify OKF claims, paths, and links
```

- **Coverage floor**: 87% branch coverage for `lucille.mcp` (`tools/coverage_floors.py`).
