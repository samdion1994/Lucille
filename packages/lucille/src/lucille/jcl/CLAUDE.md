# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

> **Docs hooks:** Run `git config core.hooksPath .githooks` once per clone to enable the pre-commit staleness check (a jcl source change needs its `.okf/jcl/` page). The Claude Code `PostToolUse` hook in the root `.claude/settings.json` fires inline on Edit/Write.
>
> **Documentation index:** [`.okf/jcl/index.md`](../../../.okf/jcl/index.md) — OKF knowledge bundle; start here for all reference topics (pipeline, API tiers, PROC chain, invariants, task → file map, backend contract).
>
> **One doc tree only.** `.okf/jcl/` is the only documentation tree. A stale pre-OKF copy
> (`index.md`, `log.md`, `core/`, `api/`, … at the repo root) was deleted on 2026-10-03 after doc
> updates twice landed there instead of the bundle; do not recreate it. Reference pages describe
> current behaviour; `.okf/jcl/log.md` is a closed archive (see "Documentation Conventions" in
> [`.okf/jcl/development/workflow.md`](../../../.okf/jcl/development/workflow.md)).

## Project Overview

**lucille.jcl** is a pure Python library for parsing IBM z/OS JCL (Job Control Language). It builds a structured model of Jobs, Steps, and DD statements; validates JCL syntax and structure; expands PROCs (both inline and external); detects file type heuristically; and provides analysis tools for datasets, SQL usage, metrics, linting, and RC feasibility. No runtime dependencies.

## Backend

The LegacyLens backend still runs the old `jcl-parser` code (a vendored copy in `backend/_vendor/jcl-parser/`) until the backend phase moves it onto lucille, so a change here does not reach it yet.

**Interface contract:** [`design/jcl/interface-contract.md`](../../../design/jcl/interface-contract.md) documents which functions the backend adapter calls, what it reads off the results, and the `program_structure` dict it produces. Read it before changing a public API shape.

## Commands

```bash
# From packages/lucille, with the workspace venv (`uv sync --all-packages` at the repo root)
pytest tests/jcl -n auto --no-cov            # this language (the coverage floors need a full run)
pytest tests/jcl/path/test_x.py::TestY::test_z --no-cov
pytest -n auto                                # everything, with the global coverage floor
python tools/coverage_floors.py               # per-language floors, after a full run
ruff check . && ruff format .                 # one ruff config for the whole package
python tools/mypy_ratchet.py                  # strict mypy against mypy-baseline.txt
pytest tests/jcl -m unit --no-cov                 # by marker: unit, integration, contract, performance
```

The jcl coverage floor (90%) is checked per language by `tools/coverage_floors.py`.

## Architecture

The package is `src/lucille/jcl/` — pure Python, no runtime dependencies. Supports Python 3.11+.

### Parsing pipeline

```
Input (string / file / IO)
  → read_source()                          utils.py
  → resolve_includes_with_origins()        include_loader.py         [optional: expand // INCLUDE]
  → merge_continuation_lines()             continuation_handler.py  [merges column-71 continuations]
  → parse_jcl() core loop                  parser.py                 [JOB/EXEC/DD/SET/IF/PROC/OUTPUT]
  → ParameterParser                        parameter_ast.py          [operand split; DCB/SPACE AST on access]
  → validate_jcl() checks                  parser.py → validators.py [optional: structural rules]
  → explode_job()                          explosion.py              [optional: expand PROCs + &SYMBOLS]
  → Job object
```

See [`.okf/jcl/core/parsing-pipeline.md`](../../../.okf/jcl/core/parsing-pipeline.md) for the full step-by-step data flow, [`.okf/jcl/api/public-api.md`](../../../.okf/jcl/api/public-api.md) for all API tier tables, [`.okf/jcl/advanced/proc-expansion.md`](../../../.okf/jcl/advanced/proc-expansion.md) for the PROC loader chain, and [`.okf/jcl/development/workflow.md`](../../../.okf/jcl/development/workflow.md) for the common task → file map.

### Key modules

| Module | Role |
|--------|------|
| `api.py` | The public API: every public name, in `__all__` (pinned by `tests/jcl/unit/test_public_api.py`); `__init__.py` re-exports it. Other languages import only `lucille.jcl` / `lucille.jcl.api` (`.importlinter`) |
| `parser.py` | Core — `parse_jcl()`, `validate_jcl()`, `parse_statement()` (public API + core loop; re-exports all historical `lucille.jcl.parser` helpers) |
| `_source_scanner.py` | Source pre-scan — `merge_source_lines()` (public; `_merge_source_lines` is an alias) marks in-stream data / CNTL records and merges continuations |
| `_statement_parser.py` | Single-statement line parsing — `parse_statement()`, parameter tokenization, `_STATEMENT_TYPES`, INCLUDE/JCLLIB pre-scans |
| `_job_builder.py` | `JobBuilder` — per-statement-type dispatch state machine for the core loop (re-exports the helpers below for backward compatibility) |
| `_model_factories.py` | `Statement`→model factories (`_create_job/step/dd_from_statement`) and SET-value resolution helpers |
| `_post_parse.py` | Post-parse passes — external PROC loading, `OUTPUT=*.name` refs, SET substitution, strict DD structure |
| `model.py` | Data model — `Job`, `Step`, `DDStatement`, `ConditionalBlock`, `Procedure` |
| `explosion.py` | PROC expansion — `explode_job()`, `SymbolScope` |
| `proc_loader.py` | External PROC loading — `create_default_loader()`, loader chain |
| `continuation_handler.py` | Merges multi-line JCL statements (column-71 breaks) |
| `parameter_ast.py` | Typed parameter string AST (DCB, SPACE, nested parens) |
| `validators.py` / `parameter_validators.py` | Structural + parameter validation rules |
| `condition_parser.py` | `// IF` condition → typed AST |
| `errors.py` | Exception hierarchy |
| `lint/` | Lint rules + SARIF output, `[jcl.lint]` TOML config, `//* jcl-lint: disable=` suppressions |
| `plugins/` | `ParserConfig`, `ValidationLevel`, `SUPPORTED_DIALECTS` (the plugin registry was removed) |
| `program_profiles/` | Known z/OS program analysis (SORT, IEBGENER, IDCAMS, …) |
| `serialization.py` | JSON export — `job_to_dict()`, `JOB_JSON_SCHEMA`, `SCHEMA_VERSION` (also `Job.to_dict()`) |
| `lineage.py` | Cross-job dataset lineage — `load_job_stream()`, `build_lineage()` (run order, dependencies, DOT/Mermaid) |
| `cli.py` | `lu jcl` CLI — `parse`, `analyze` (`steps`, `procs`, `detect`, `metrics`, `datasets`, `sql`, `utilities`, `paths`, `lineage`), `lint`, `--validate` |
| `deps.py` | `lu jcl deps` — programs (including PROC steps, backward `PGM=*.step.dd` refs, and launcher targets) and procedures a job runs |
| `checks.py` | Multi-file lint/validate for CI — `lint_paths()`, `validate_paths()`, SARIF/JSON/text renderers, the `lu jcl lint` script |
| `builtin_procs.py` | Last-resort IBM utility PROC templates (IMS, DB2, COBOL) |

Full inventory with line counts: [`.okf/jcl/development/workflow.md`](../../../.okf/jcl/development/workflow.md).

### Public API tiers

- **Tier 1 (stable):** `parse_jcl`, `validate_jcl`, `parse_statement`, `parse`, core model classes, core error types.
- **Tier 2 (advanced):** `explode_job`, loader classes, `detect_file_type`, `parse_condition`, SQL detection, lint/metrics/RC-analysis APIs, `ParserConfig`, JSON export (`job_to_dict`, `JOB_JSON_SCHEMA`).
- **Tier 3 (internal, not re-exported at top level):** `system_symbols.MockSystemSymbolProvider`, `proc_loader.JCLLIBProcedureLoader`.
- **Profiling results:** `FunctionProfile`/`ProfilingResult` are exported from `lucille.jcl.api` (what `parse_jcl(enable_profiling=True)` returns) but their fields may still change.

Full tables: [`.okf/jcl/api/public-api.md`](../../../.okf/jcl/api/public-api.md).

### External PROC loading

Set `JCL_PROCLIB_PATH` env var or pass `proc_base_path` (one directory or several, searched in order) to `parse_jcl()`. Layout: `<base_path>/SYS1.PROCLIB/MYPROC.jcl`. Inline PROCs always win; builtins are the last-resort fallback.

## Key Invariants

1. **`parse_jcl()` does not expand PROCs** — call `explode_job()` separately when you need explosion.
2. **Column 71 is the continuation boundary** — column 72 is the continuation indicator, 73-80 the sequence field; `normalize_jcl_line()` strips both from fixed-format records and `ContinuationLineHandler` merges what is left. Never pass pre-stripped lines.
3. **`ConditionalBlock.condition` (raw string) is authoritative** — `condition_ast` may be `None` if the expression was unparseable; always use `condition` for display.
4. **`&&` is an escaped ampersand in JCL** — symbol substitution replaces `&NAME` → value and `&&` → `&`, except in a dataset name, where `&&TEMP` is a temporary dataset and is kept. Handled in `explosion.py`.
5. **mypy strict is clean** — `mypy-baseline.txt` is empty, so `tools/mypy_ratchet.py` fails on any new error (the mypy pinned in the dev dependency group). Annotate what you add; never widen the config or grow the baseline.
6. **Coverage floor is 90%** for lucille.jcl — `tools/coverage_floors.py` checks it after a full run. Add tests alongside any new module.
7. **A statement's operand field ends at the first blank** outside quotes/parens — the rest is a comment field, stripped before continuation merging (`split_comment_field()`). `IF`/`THEN`/`ELSE`/`ENDIF` are exempt.

Full list (20 invariants): [`.okf/jcl/development/invariants.md`](../../../.okf/jcl/development/invariants.md).

## Test Structure

```
tests/jcl/
  unit/        # ~140 files — individual component tests
  integration/ # ~16 files — end-to-end JCL parsing with realistic job streams
  benchmarks/  # pytest-benchmark perf tests (excluded from default runs via norecursedirs)
```

Markers (enforced via `pyproject.toml`): `unit`, `integration`, `contract`, `performance`, `slow`, `benchmark`.

## Release & Distribution

lucille.jcl ships inside the one `lucille` distribution (AGPL-3.0-or-later, `LICENSE` at the repository root), with one version. `release-please` (root `release-please-config.json`, Conventional Commits) bumps it and writes `packages/lucille/CHANGELOG.md`. A release publishes it to PyPI (Trusted Publishing, `.github/workflows/release-please.yml`). CI (`.github/workflows/ci.yml`) runs lint, tests and coverage on every push to `main` and pull request (and by hand: Actions > CI > Run workflow, or `gh workflow run ci.yml --ref <branch>`). Run the commands above locally before pushing.

- A few modules keep small Cython-compatibility idioms from the retired closed-source build (`utils.py` calls `builtins.open(...)`, `rc_analysis.py` avoids a mixed-size tuple ternary, `dataset_lifecycle.py` avoids a key-view union). They are harmless in pure Python; leave them unless you are rewriting that code anyway.

## Code Style

- Python 3.11+ type hints on all new/changed signatures.
- `ruff` for linting + formatting (line-length 88). `black` is not used — `ruff format` handles formatting.
- **Complexity gate:** `tools/complexity_ratchet.py` enforces McCabe complexity <= 12 (`C901`) over all of `src/lucille`; `src/lucille/jcl/` has no entry in `complexity-baseline.txt` (the last `# noqa: C901` markers were removed on 2026-10-29), so any jcl function over 12 fails. Extract helpers instead.
- No runtime dependencies; dev tools live in the workspace's dev dependency group.
