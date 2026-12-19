# AGENTS.md — `lucille.jcl`

Orientation for coding agents working in `packages/lucille/src/lucille/jcl/`.
For repository-wide rules (import layers, ratchets, CI, CLI contracts, release
process), read the root [`AGENTS.md`](../../../../../AGENTS.md).

## OKF Knowledge Bundle

**Load [`.okf/jcl/index.md`](../../../.okf/jcl/index.md) before editing** — it is
the single documentation tree for `lucille.jcl` (pipeline, API tiers, PROC chain,
invariants, task → file map, backend contract). `.okf/jcl/log.md` is a closed
archive — never add entries to it; update the relevant reference topic page
instead (see [`.okf/jcl/development/workflow.md`](../../../.okf/jcl/development/workflow.md)).

## Overview & Contract

**`lucille.jcl`** is a pure-Python IBM z/OS JCL parser (no runtime dependencies).
It builds a structured model of Jobs, Steps, and DD statements; validates syntax
and structure; expands inline and external PROCs; detects file type heuristically;
and provides dataset, SQL, metrics, lint, lineage, and RC feasibility analysis.

- **Layering**: standalone peer of `pl1`, `asm`, and `defs`
  (`cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core`).
  Imports only `lucille.core`. Other subpackages import only `lucille.jcl` and
  `lucille.jcl.api` (enforced by `.importlinter`).
- **Interface contract**: [`design/jcl/interface-contract.md`](../../../design/jcl/interface-contract.md)
  documents the public functions and `program_structure` dict shape consumed by
  adapters. Read it before changing a public API shape.

## Commands

Run from `packages/lucille/` with the workspace venv (`.venv`):

```bash
pytest tests/jcl -n auto --no-cov            # jcl tests only (--no-cov skips global floor)
pytest tests/jcl/path/test_x.py::TestY::test_z --no-cov
pytest tests/jcl -m unit --no-cov            # markers: unit, integration, contract, performance
lint-imports --no-cache                      # import contracts
python tools/okf_check.py                    # verify OKF claims, paths, and links
```

## Architecture

### Parsing pipeline

```text
Input (string / file / IO)
  -> read_source()                         utils.py
  -> resolve_includes_with_origins()       include_loader.py         [optional: expand // INCLUDE]
  -> merge_continuation_lines()            continuation_handler.py   [merges column-71 continuations]
  -> parse_jcl() core loop                 parser.py                 [JOB/EXEC/DD/SET/IF/PROC/OUTPUT]
  -> ParameterParser                       parameter_ast.py          [operand split; DCB/SPACE AST on access]
  -> validate_jcl() checks                 parser.py -> validators.py [optional: structural rules]
  -> explode_job()                         explosion.py              [optional: expand PROCs + &SYMBOLS]
  -> Job object
```

Deep dives: [`.okf/jcl/core/parsing-pipeline.md`](../../../.okf/jcl/core/parsing-pipeline.md),
[`.okf/jcl/api/public-api.md`](../../../.okf/jcl/api/public-api.md),
[`.okf/jcl/advanced/proc-expansion.md`](../../../.okf/jcl/advanced/proc-expansion.md),
and [`.okf/jcl/development/workflow.md`](../../../.okf/jcl/development/workflow.md).

### Key modules

| Module | Role |
|--------|------|
| `api.py` | Public API: every public name in `__all__` (pinned by `tests/jcl/unit/test_public_api.py`); re-exported by `__init__.py` |
| `parser.py` | Core `parse_jcl()`, `validate_jcl()`, `parse_statement()` (re-exports historical `lucille.jcl.parser` helpers) |
| `_source_scanner.py` | `merge_source_lines()` marks in-stream data / CNTL records and merges continuations |
| `_statement_parser.py` | Single-statement line parsing, parameter tokenization, `_STATEMENT_TYPES`, INCLUDE/JCLLIB pre-scans |
| `_job_builder.py` | `JobBuilder` per-statement-type dispatch state machine |
| `_model_factories.py` | `Statement` → model factories and SET-value resolution helpers |
| `_post_parse.py` | Post-parse passes: external PROC loading, `OUTPUT=*.name` refs, SET substitution, strict DD structure |
| `model.py` | Data model: `Job`, `Step`, `DDStatement`, `ConditionalBlock`, `Procedure` |
| `explosion.py` | PROC expansion: `explode_job()`, `SymbolScope` |
| `proc_loader.py` | External PROC loading: `create_default_loader()`, loader chain |
| `continuation_handler.py` | Merges multi-line JCL statements (column-71 breaks) |
| `parameter_ast.py` | Typed parameter string AST (`DCB`, `SPACE`, nested parens) |
| `validators.py`, `parameter_validators.py` | Structural and parameter validation rules |
| `condition_parser.py` | `// IF` condition → typed AST |
| `errors.py` | Exception hierarchy |
| `lint/` | Lint rules, SARIF output, `[jcl.lint]` TOML config, `//* jcl-lint: disable=` suppressions |
| `plugins/` | `ParserConfig`, `ValidationLevel`, `SUPPORTED_DIALECTS` |
| `program_profiles/` | Known z/OS program analysis (`SORT`, `IEBGENER`, `IDCAMS`, …) |
| `serialization.py` | JSON export: `job_to_dict()`, `JOB_JSON_SCHEMA`, `SCHEMA_VERSION` (also `Job.to_dict()`) |
| `lineage.py` | Cross-job dataset lineage: `load_job_stream()`, `build_lineage()` (run order, deps, DOT/Mermaid) |
| `cli.py` | `lu jcl` CLI (`parse`, `analyze`, `lint`, `--validate`) |
| `deps.py` | `lu jcl deps` — programs (incl. PROC steps, `PGM=*.step.dd`, launchers) and procedures |
| `checks.py` | Multi-file CI checks: `lint_paths()`, `validate_paths()`, SARIF/JSON/text renderers |
| `builtin_procs.py` | Last-resort IBM utility PROC templates (IMS, DB2, COBOL) |

### Public API tiers

- **Tier 1 (stable)**: `parse_jcl`, `validate_jcl`, `parse_statement`, `parse`, core model classes, core error types.
- **Tier 2 (advanced)**: `explode_job`, loader classes, `detect_file_type`, `parse_condition`, SQL detection, lint/metrics/RC-analysis APIs, `ParserConfig`, JSON export (`job_to_dict`, `JOB_JSON_SCHEMA`).
- **Tier 3 (internal, not top-level)**: `system_symbols.MockSystemSymbolProvider`, `proc_loader.JCLLIBProcedureLoader`.
- **Profiling**: `FunctionProfile` / `ProfilingResult` exported from `lucille.jcl.api` (fields may evolve).

### External PROC loading

Set `JCL_PROCLIB_PATH` or pass `proc_base_path` (directory or list, searched in
order) to `parse_jcl()`. Layout: `<base_path>/SYS1.PROCLIB/MYPROC.jcl`. Inline
PROCs always win; builtins are the last-resort fallback.

## Key Invariants

1. **`parse_jcl()` does not expand PROCs** — call `explode_job()` separately when explosion is needed.
2. **Column 71 is the continuation boundary** — column 72 is the continuation indicator, 73–80 the sequence field; `normalize_jcl_line()` strips both from fixed-format records and `ContinuationLineHandler` merges what remains. Never pass pre-stripped lines.
3. **`ConditionalBlock.condition` (raw string) is authoritative** — `condition_ast` may be `None` if unparseable; always use `condition` for display.
4. **`&&` is an escaped ampersand in JCL** — symbol substitution replaces `&NAME` → value and `&&` → `&`, except in dataset names where `&&TEMP` is a temporary dataset and is kept (`explosion.py`).
5. **A statement's operand field ends at the first blank outside quotes/parens** — the rest is a comment field stripped before continuation merging (`split_comment_field()`). `IF`/`THEN`/`ELSE`/`ENDIF` are exempt.
6. **Zero complexity baseline**: `src/lucille/jcl/` has no entry in `complexity-baseline.txt`, so any function over McCabe 12 fails `tools/complexity_ratchet.py`.
7. **Legacy Cython-safe idioms**: `utils.py` (`builtins.open`), `rc_analysis.py`, and `dataset_lifecycle.py` keep harmless Cython-compatibility idioms; leave them unless rewriting those modules.

Full list (20 invariants): [`.okf/jcl/development/invariants.md`](../../../.okf/jcl/development/invariants.md).

## Tests & Coverage

```text
tests/jcl/
  unit/        # individual component tests
  integration/ # end-to-end JCL parsing with realistic job streams
  benchmarks/  # pytest-benchmark tests (excluded by default via norecursedirs)
```

- **Coverage floor**: 90% branch coverage for `lucille.jcl` (`tools/coverage_floors.py`).
