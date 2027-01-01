---
type: Module
title: MCP Server
description: Routing page for src/lucille/workspace/agent/ and src/lucille/mcp/ (`lu mcp`) — COBOL/JCL/multi-language agent tools, claims/commands/floorplan ops, Workspace & cross-program indexes, response envelope, server wiring, and plugin packaging.
tags: [mcp, ai, agents, tools, stdio, caveats, source-map]
timestamp: 2026-12-19T00:00:00Z
---

# MCP Server

`lu mcp --root DIR` serves COBOL analysis tools to AI agents over the Model
Context Protocol on stdin/stdout (user guide: `design/cobol/mcp-server.md`).
SDK-free tool logic lives in `src/lucille/workspace/agent/` (`CobolTools` in
`src/lucille/workspace/agent/tools/__init__.py`); the SDK-importing stdio
server and CLI entry point live in `src/lucille/mcp/`. The reference is split
under [mcp/](mcp/) — load only the page the table below names.

## Which file?

| Task / modules | Load |
|---|---|
| Core/analysis/data/navigation tools (`structure.py`, `brief.py`, `callers.py`, `impact.py`, `scope.py`, `overview.py`, `analysis.py`, `data.py`, `navigation.py`, `slicing.py`), PL/I & assembler (`languages.py`), `tool_groups.py`, `prompts.py`, `hints.py`, tool invariants | [mcp/tools.md](mcp/tools.md) |
| JCL tools (`jcl_index.py`, `jcl_common.py`, `jcl_job.py`, `jcl_programs.py`, `jcl_datasets.py`), DFSORT (`sort_layout.py`), `link_decks.py`, `check_claims` (`claims.py`), `floorplan_map.py` (supports `overview`, `find`, `show`, `path`, `impact`, `crud`, `lineage`, and `facts`), maintenance & CLI/scan command runners (`maintenance.py`, `commands.py`, read-only `READ_COMMANDS` including `defs`, `cobol chunks`, `cobol format`, `cobol rename`, `field-impact`, `pr-impact`, `slice`, `spec` with `-o`/`--output`/`--out`/`--scaffold-mocks`/`--run-mocks`/`--fix`/`--in-place` blocked by `WRITE_FLAGS` and `-i` blocked only via `--in-place` alias groups or unknown short clusters, write commands in `COMMANDS` including `mock improve`, glob/path guards, and `lucille.toml`/`pyproject.toml` root, explicit `--config`, and subdirectory search-path / `[preprocess]` / `[scan] db` workspace-root containment in `_check_config_paths` and `_foreign_default_db`) | [mcp/jcl-and-ops.md](mcp/jcl-and-ops.md) |
| `Workspace` & `ParsedProgram` (`workspace.py`: path guard catching `ValueError`/NUL bytes as `ToolError`, refused copybook dirs, bare copybooks, config, parse cache, locking/cancellation, per-file caps, degraded members), cross-program indexes & persistence (`codebase_index.py`, `facts.py`, `facts_json.py`, `scope_store.py`, `warmup.py`) | [mcp/workspace-and-indexes.md](mcp/workspace-and-indexes.md) |
| Response envelope & budget (`envelope.py`, `MCP_SURFACE_VERSION`, `CAVEAT_KINDS`), stdio server & CLI (`src/lucille/mcp/cobol.py`, `src/lucille/mcp/api.py`, `src/lucille/mcp/__main__.py`), plugin packaging (Claude Code & Copilot), coverage floor & tests (`tests/mcp/`, `tests/workspace/agent/`) | [mcp/server-and-envelope.md](mcp/server-and-envelope.md) |

## Facade boundary (`lucille.workspace.agent`)

`lucille.workspace.agent` (`src/lucille/workspace/agent/__init__.py`) is the
only module of the agent other packages import (`.importlinter`; reaches cobol
only through `lucille.cobol.api`, `lucille.cobol.ast`, and `lucille.cobol`;
the removed lucille.cobol.agent alias is pinned by
`tests/test_removed_module_aliases.py`):

* Eager exports: `CobolTools`, `Workspace`, and the `envelope.py` names.
* Lazy exports via module `__getattr__` (`lucille.core.lazy.lazy_exports(...,
  cache=False)`, imported as `_lazy_exports`, uncached so test patches on the
  defining module take effect): config loader, `FactsStore`, tool groups,
  hints, prompts, the cross-program indexes, and `warm_indexes()`.

Seven tools also back CLI question subcommands calling the same `CobolTools`
method (`slice`, `brief`, `callers-of`, `where-from`, `find-statements`,
`dataset-users`, `jobs-running`; see [../workspace/index.md](../workspace/index.md)).

## Architecture at a glance

```text
lu mcp --root DIR  (src/lucille/mcp/api.py -> cobol.py)
  ├─ off_loop + Workspace.lock (or unlocked cancel_scope for scan/cli)
  ├─ CobolTools mixins (src/lucille/workspace/agent/tools/)
  │    ├─ Workspace (guard, lucille.toml, LRU ParsedProgram + ProgramContext)
  │    ├─ FactsStore / ScopeDatabase (SQLite per-user cache + scan DB SQLite/Postgres)
  │    └─ Indexes: programs, lineage, health, statements, jcl, languages, link-decks
  └─ Post-passes in mcp/cobol.py: hints.add_hints() -> envelope.fit_budget() -> wire_text()
```

## See also

* [cli.md](cli.md) — `lucille.toml` configuration
* [analysis/lint.md](analysis/lint.md) — `LintAnalyzer`, source-map origins
* [analysis/data-use.md](analysis/data-use.md) — `XrefAnalyzer`
* [integration.md](integration.md) — other external surfaces
* [../workspace/index.md](../workspace/index.md) — workspace CLI question commands
