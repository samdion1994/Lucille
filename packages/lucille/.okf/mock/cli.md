---
type: Module
title: CLI
description: Routing page for the lu mock CLI reference -- 27 subcommands, lucille.toml config, discovery, JSON mode, DAP debug, mutation testing, AI mutation-killing test synthesis (improve), mainframe export, reporting, skills, LegacyLens runner, jobstream/app runs, CICS/IMS screens, and MCP server.
tags: [cli, entrypoint]
timestamp: 2026-12-23T00:00:00Z
---

# CLI

## Overview

`src/lucille/mock/cli/main.py` is the single argparse-based entry point (`prog="lu mock"`,
`--version` from `lucille.mock.__version__`). `src/lucille/mock/cli/parser.py` registers
27 subcommands — `setup`, `init`, `generate`, `fixtures`, `run`, `debug`, `lint`, `mutate`,
`improve`, `collect`, `dependencies`, `suites`, `affected`, `explain`, `dashboard`, `doctor`,
`export`, `skills`, `report`, `journal`, `clean`, `runner`, `job`, `app`, `carve`, `datasets`,
`screens`
— each wired via `set_defaults(func=...)` and dispatched from `main()`.

All heavy imports (`lucille.cobol`, `lucille.mock.analysis`, `lucille.mock.splicer`,
`lucille.mock.runtime`, `lucille.mock.dsl`, `lucille.mock.report`, `lucille.mock.debug`,
`lucille.mock.web`) are deferred into each `_cmd_*` handler body rather than imported at
module top or during `build_parser()`, keeping `--version` and `--help` fast and
toolchain-free. The CLI reference is split under [cli/](cli/) — load only the page the
table below names.

```
lu mock setup [--check]   -> runtime.toolchain / cli.doctor
lu mock init              -> engine.generate_suite(--with-data) + engine.run_suite(--record-expectations)
lu mock generate          -> parse -> analysis.mock_surface -> dsl.generator (no Docker)
lu mock fixtures          -> parse -> lucille.cobol.api.ProgramFixtureGenerator -> JSON stdout
lu mock run               -> engine.checks -> engine.build -> runtime -> report
lu mock debug             -> engine.checks -> engine.build -> runtime(debug=True) -> debug.adapter (DAP)
lu mock mutate            -> mutation.operators -> mutation.runner -> mutation.report
lu mock improve           -> mutation.improve (closed-loop local AI CLI + GnuCOBOL judge)
lu mock lint              -> engine.checks only (no Docker, structural guarantee)
lu mock export            -> engine.checks -> engine.build -> engine.mainframe_export (no Docker)
lu mock report / journal  -> report.test_report / report.html_report / report.journal
lu mock job / app / carve / datasets -> jobstream.* (JCL batch steps, whole-app, carving, real data)
lu mock screens           -> dsl.screen_script -> engine.screen_chain / engine.ims_chain
lu mock runner            -> runner.jobs.serve (LegacyLens oracle worker)
lu mcp                    -> lucille.mcp.mock (stdio MCP server over child `lu mock` runs)
```

## Which file?

| Topic / subcommands | Load |
|---|---|
| CLI architecture, `main.py`, `parser.py`, help groups, `lucille.toml` config, discovery, copybook aliasing, `--format json` mode, `setup`, `doctor`, `init`, `lint`, `suites`, `affected`, `collect`, `dependencies`, `explain`, `clean`, sibling `lu cobol` | [cli/core.md](cli/core.md) |
| `generate` (`--with-data`, `--per-paragraph`, `--fixtures`, `--fill`, `--real`, `--real-file`/`--real-files`, entry parameters, CALL args), `fixtures`, `run` (directory mode, reruns, coverage, branch/boundary coverage, trace, `--record-expectations`, `--baseline`, profiles, real files/SQL, 18-step pipeline) | [cli/generate-and-run.md](cli/generate-and-run.md) |
| `debug` (DAP over stdio, `src/lucille/mock/debug/`), `mutate` (`src/lucille/mock/mutation/`, operators, equivalence, zero-baseline hints, `--jobs`, coverage gate), `improve` (`src/lucille/mock/mutation/improve.py`, closed-loop AI synthesis + GnuCOBOL verification), `export` (`engine/mainframe_export.py`, z/OS fixed-format wrapping) | [cli/debug-mutate-export.md](cli/debug-mutate-export.md) |
| `report` (HTML/JSON, reuse, `--execute`/`--mutate`, `--mainframe-output` L4 oracle), `journal`, `dashboard`, `skills` (`install`, `plugin`, `mode`), `runner` (LegacyLens oracle worker, `src/lucille/mock/runner/`) | [cli/reporting-and-skills.md](cli/reporting-and-skills.md) |
| `job` (JCL execution, `COND`/`IF`, SORT/IEBGENER/OUTFIL/JOINKEYS/SYMNAMES, VSAM/IDCAMS, GDG, step PARM & RC, `--trace`, `--allow-degraded`, `catalog_file`), `carve`, `datasets` | [cli/jobstream.md](cli/jobstream.md) |
| `app` (`init`, `run`, `diff`, reachability, `--hook`, scheduler imports), probes & scenario inputs, real data (`--data`), mainframe signs (`--signs`), `--mask-pii`, `--subset`, key-linked synthetic inputs | [cli/app-and-data.md](cli/app-and-data.md) |
| `screens` (CICS & IMS terminal sessions, static CALL/LE linking, `TESTDATA`, `--save-data`), `lu mcp` (`src/lucille/mcp/mock.py`, `src/lucille/mock/agent.py`, 18 tools, process isolation & hardening) | [cli/screens-and-mcp.md](cli/screens-and-mcp.md) |

## Shared conventions and exit codes

- **Shared flags (`lucille.core.cli_flags`):**
  - `--format text|json` (default `text`, permanent alias `--json`, mutually exclusive) on `suites`, `affected`, `generate`, `run`, `lint`, `improve`, `collect`, `explain`, `doctor`, `app diff`, and `skills mode`. `_TopLevelParser.parse_known_args` sets `args.json` from `args.format`.
  - `--config FILE` / `--no-config` on every leaf subcommand (never on command groups). `run_command_line` resolves `FILE` to an absolute path, exits `2` if missing (emitting structured JSON on stdout via `_missing_config_error` when `--json` is active, or a stderr usage error otherwise), and runs inside `project.config.selected_config()` (with `--no-config` also suppressing `[preprocess]` modules via `lucille.core.preprocessors.suppressed()`).
  - `--copybook-path DIR` is `append` with default `[]` everywhere; empty means "use config".
- **Exit codes (`lucille.core.exit_codes`):** every handler returns named constants — `OK` (0), `FINDINGS` (1, test/lint/setup failure), `USAGE` (2, bad arguments, missing `--config`/`--baseline`, or `ConfigError` on `improve`), plus mock-only `INCOMPLETE` (3, `job`/`app run` verdict `incomplete`) and `HOOK_FEEDBACK` (2, `affected --hook` new failures on stderr) in `cli/_common.py`. No arguments prints help and exits `2`.
- **JSON output (`lucille.core.output`):** structured JSON uses `emit(doc)` / `emit(doc, indent=0)` / `render(doc)`. `lint`, `generate`, and `run` with `--json` route through `cli/json_output.py` (`config_error_document(..., exit_code=)` for missing/malformed config) to guarantee a single JSON document on stdout; `improve` emits `{"ok": false, "error": ..., "code": ...}` on JSON errors (including missing `--config`) and prints text-mode errors (including top-level `ConfigError`) to stderr.
- **UTF-8 source policy:** all `.cbl`/`.cut` reads use `lucille.mock._lines.read_utf8_source` (refuses non-UTF-8 with `SourceEncodingError` instead of guessing a code page; `keep_newlines=True` preserves CRLF and leading BOM for in-place rewrites).
- **Parser import guard:** nothing in `build_parser()` may import `_cmd_*` dependencies (`tests/mock/unit/test_cli_dashboard.py`, `tests/mock/unit/test_cli_skills.py`).

## See also

- [index.md](index.md) — package architecture and layering
- [dsl.md](dsl.md) — `.cut` and `.screens` syntax, model, parser, scaffolder
- [analysis.md](analysis.md) — boundary analysis, reachability, refusal gates
- [splicer.md](splicer.md) — instrumentation, driver insertion, real-file/wire splicing
- [runtime.md](runtime.md) — native/Docker toolchains, sandbox, DB2/CICS/IMS emulators
- [report.md](report.md) — console/JUnit/JSON/HTML report builders and baselines
- [coverage.md](coverage.md) — line, branch, and boundary coverage
- [dashboard.md](dashboard.md) — local status web dashboard and doctor checks
- [testing.md](testing.md) — unit/integration test layout and fixtures
