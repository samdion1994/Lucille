---
type: Module
title: Workspace commands (cross-language)
description: lucille.workspace -- cross-language commands over a checkout (question subcommands, `ask`, `init`, `defs`, `jcl analyze programs`, `floorplan`, `docs`, `testdata`, `field-impact`, `pr-impact`, `slice`, `spec`, `bench`).
tags: [workspace, cross-language, ask, init, defs, questions, jcl, cli, layers, floorplan, docs, testdata, field-impact, pr-impact, slice, spec, bench]
timestamp: 2026-12-31T00:00:00Z
---

# Workspace commands (cross-language)

`src/lucille/workspace/` holds commands that span a checkout and multiple mainframe languages so `lucille.cobol` stays COBOL-only. Layer order: `cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core`. The `workspace-public` contract in `.importlinter` keeps everything private except `lucille.workspace`, `lucille.workspace.api`, and `lucille.workspace.agent`.

## Which file?

| Topic | File | Source prefix |
|---|---|---|
| `ask`, `init`, question subcommands, `defs`, `jcl analyze programs`, `cobol_commands()` wiring | [cli.md](cli.md) | `src/lucille/workspace/cli/` |
| Interactive checkout map (`lu floorplan build\|describe\|query\|serve`, CRUD, Impact, Lineage, live refresh) | [floorplan.md](floorplan.md) | `src/lucille/workspace/floorplan/` |
| Static Markdown docs (`lu docs`), z/OS test data (`lu testdata`), and offline self-benchmark (`lu bench`) | [docs-testdata-bench.md](docs-testdata-bench.md) | `src/lucille/workspace/{docs,testdata,bench}/` |
| Agent workspace, `FactsStore`, `ScopeDatabase`, and MCP tool handlers | [../cobol/mcp.md](../cobol/mcp.md) | `src/lucille/workspace/agent/` |

## Module summary

| Module / package | Commands / entry point |
|---|---|
| `cli/questions.py` | `slice`, `brief`, `callers-of`, `where-from`, `find-statements`, `change-scope`, `dataset-users`, `jobs-running` (`QUESTION_COMMANDS`, exported on `lucille.workspace.api`) |
| `cli/ask.py`, `cli/init_hooks.py`, `cli/init_languages.py` | `lu ask` (plain-language question router + `--hook` for `UserPromptSubmit`), `lu init` (`AGENTS.md` / `CLAUDE.md` routing block, `lucille.toml`, `.claude/settings.json` hooks, warm-up) |
| `cli/defs.py` | `lu defs` (CICS CSD, BMS, DB2 DDL, IMS DBD/PSB/ACBGEN, MFS via `lucille.defs`; `--link` cross-checks IMS members with `link_ims`) |
| `cli/jcl_programs.py` | `lu jcl analyze programs` (step-to-COBOL program and DD bindings via `lucille.cobol.api.parse_jcl` / `resolve_dd_bindings`) |
| `floorplan/` | `lu floorplan build`, `describe`, `query`, `serve` via `lucille.workspace.api.floorplan_main` |
| `docs/` | `lu docs` via `lucille.workspace.api.docs_main` |
| `testdata/` | `lu testdata` via `lucille.workspace.api.testdata_main` (key-linked generation shared with `lucille.scan.api`; PII masking via `lucille.cobol.api.mask_rows`) |
| `field_impact/` | `lu field-impact` (cross-program COBOL field & record-layout byte-offset shifts, `REDEFINES` collisions, `MOVE`/`LINKAGE` truncations, JCL LRECL, DB2 DDL width, and CICS BMS screen checks) via `lucille.workspace.api.field_impact_main` |
| `pr_impact/` | `lu pr-impact` (pull-request risk, blast radius, COBOL business-rule diffs, `.cut` mock coverage, and CI gates `--fail-on-risk` / `--fail-on-uncovered`) via `lucille.workspace.api.pr_impact_main` |
| `slice/` | `lu slice` (Strangler-Fig extraction readiness scoring by `domain`/`transaction`/`batch`, OpenAPI 3.1 contract synthesis, and characterization mock test plans) via `lucille.workspace.api.slice_main` |
| `spec/` | `lu spec` (living functional specifications and automated `EVALUATE`/`IF` decision tables for COBOL programs, CICS transactions, and JCL jobs) via `lucille.workspace.api.spec_main` |
| `lsp/` | `lu lsp` (zero-dependency stdio Language Server Protocol server for COBOL, JCL, PL/I, and HLASM: diagnostics, document/workspace symbols, hover with PIC/byte offsets, go-to-definition, references, CodeLens, completion, formatting, and safe AST/XREF rename) via `lucille.workspace.api.lsp_main` |
| `bench/` | `lu bench` (plus `lu bench eval generate\|score` offline COBOL reading eval benchmark) via `lucille.workspace.api.bench_main` |

## Database URLs and cross-cutting invariants

* Workspace readers and commands (`floorplan`, `docs`, `testdata`, `slice`, `spec`, `pr_impact`, `cli/ask.py`, `cli/questions.py`) accept both SQLite files and PostgreSQL URLs (`postgresql://` / `postgres://` via `--db`, `--cache-dir`, `LUCILLE_DB_URL`, or `[scan] db`) through `lucille.scan.api.connect_database` and `DB_ERRORS`.
* Read-only commands run inside `lucille.scan.api.read_snapshot` (using `guarded_read` for optional tables on PostgreSQL), set `LUCILLE_READ_ONLY`, and never migrate legacy databases or follow symlinks outside the checkout root.
* `Workspace.program_files()` excludes suffix-less templated JCL members whose in-stream data mentions `PROGRAM-ID`, while keeping programs with leading `//0001* JOB ...` comments or `//0001 PROC.` paragraphs (`tests/workspace/test_issue_197_jcl_members.py`).
* All workspace files written for users (`AGENTS.md`, `CLAUDE.md`, `lucille.toml`, `.claude/settings.json`) are written UTF-8 via `lucille.core.atomic_write`; source text is split via `lucille.core.lines.split_source_lines` (never `str.splitlines()`, preserving form feeds in comments; covered by `tests/workspace/test_bug_hunt_1223_workspace.py`, `tests/workspace/test_wave2_workspace_fixes.py`, and `tests/workspace/test_wave4_fixes.py`).

## See also

* [../scan/index.md](../scan/index.md) — connections database schema (including `lu scan --import-stats` runtime stats), stored results, metrics, and dataflow relations consumed by `floorplan`, `docs`, `testdata`, `slice`, `spec`, `pr_impact`, and `bench`.
* [../cli/index.md](../cli/index.md) — `lu` top-level routing to `lucille.workspace.api`.
