---
type: Development Workflow
title: Development Workflow
description: Install, test, lint, mypy ratchet, version, release, module inventory and task-to-file map for lucille.jcl contributors.
tags: [development, workflow, testing, tooling]
timestamp: 2026-11-26T00:00:00Z
---

# Overview

Python 3.11+, no runtime dependencies. Dev toolchain: `pytest`, `ruff`, `mypy`. lucille.jcl ships inside the one `lucille` distribution (AGPL-3.0-or-later, `LICENSE` at the repository root).

# Diagnostic Logging

The package emits INFO/DEBUG diagnostics via the standard `logging` module under the `lucille.jcl` logger (parser, continuation handling, PROC/INCLUDE resolution, explosion, validators, parameter AST). A `NullHandler` is attached by default so consuming applications see no output unless they opt in:

```python
import logging

logging.getLogger("lucille.jcl").setLevel(logging.DEBUG)
logging.basicConfig()
```

All call sites use lazy `%`-formatting; `parameter_validators.py` is intentionally left quiet (hot path). Covered by `tests/jcl/unit/test_logging.py`.

# Install

```bash
uv sync --all-packages        # at the repository root; creates .venv
```

# Testing

Run from `packages/lucille`.

```bash
pytest tests/jcl --no-cov                                  # this language
pytest tests/jcl -m integration --no-cov                   # integration tests only
pytest tests/jcl/unit/test_parser_api.py::Class::method --no-cov
pytest -n auto                                             # everything, with the global coverage floor
python tools/coverage_floors.py                            # the jcl floor (90%), after a full run
```

Coverage: the jcl floor is 90% (`[tool.lucille.coverage-floors]`), branch coverage enabled. Benchmarks excluded via `norecursedirs`.

A name added to `lucille.jcl.api.__all__` is added to `EXPECTED` in `tests/jcl/unit/test_public_api.py` too: `test_api_surface_is_pinned` compares the two (and `tests/jcl/unit/test_lint_ci.py` pins what `lu jcl lint` reports, `JCL-VALID-000` included, with its `--proc-path` and `jcl-lint: disable` behaviour) (so a renamed export, as `idcams_dataset_uses` to `idcams_command_uses`, changes both; a new one, as `idcams_relations` with `tests/jcl/unit/test_idcams_relations.py` (operands in full and abbreviated), `idcams_aix_keys` in the same file (KEYS, UNIQUEKEY / NUNQK, the defaults, a dataset name spelled like the operand), and `GdgReference` / `gdg_reference` / `GdgDefinition` / `idcams_gdg_definitions` / `iehprogm_gdg_indexes` in `tests/jcl/unit/test_gdg.py`, and `dataset_dds` for scan unexpanded-PROC override reading, too; `invalid_jcl_findings`, `PARSE_ERROR_CODE`, `INVALID_JCL_CODE` and `parse_suppressions`, which the scan's stored JCL lint uses, are covered by `tests/jcl/unit/test_lint_ci.py` and `tests/scan/test_scan_findings.py`; a placeholder name (`@jobname@`) as a WARNING by `tests/jcl/unit/test_issue_197_placeholders.py`, which also pins that `validate_jcl_levels` answers as separate `validate_jcl` calls that recovery stays fast with many rejected statements, that an operand conflict on a placeholder-named step stays an error, and that a quoted placeholder program with a space is a warning).

Layout: `tests/jcl/unit/` (125 `test_*.py` files; `test_lineage.py` pins branch-aware scratch-lifecycle exclusion in cross-job lineage — `THEN` scratch does not mask `ELSE` readers or post-`ENDIF` deletes, while same-branch `PASS`+`DELETE` and complete `IF`/`ELSE` joins before a post-`ENDIF` delete stay scratch — `test_symbols.py` pins per-step `SYMBOLS=` in-stream substitution across `explode_job`, `test_cond_paths_and_idcams_notes.py` pins combined `IF`+`COND=` feasibility and `failure_only_steps` `RC NE 0` / preceding-step semantics, `test_job_parameters.py` pins PROC/EXEC first-wins vs SET last-wins duplicate symbolic parameters, and `test_issue_203_jcl_stalls.py` pins linear-time SET-heavy job parsing and repeated INCLUDE expansion), `tests/jcl/integration/` (16), `tests/jcl/benchmarks/` (pytest-benchmark, not collected by default), `tests/jcl/fixtures/`. Markers (strict): `unit`, `integration`, `contract`, `performance`, `slow`, `benchmark`.

# Lint / Format / Type-check

```bash
ruff check .      # lint (line-length=88, no C901; see below)
python tools/complexity_ratchet.py   # McCabe complexity <= 12 over src/lucille (jcl has no baselined function)
ruff format .     # format (do not use black)
python tools/mypy_ratchet.py           # strict mypy over src/lucille; fails only on errors missing from mypy-baseline.txt
python tools/mypy_ratchet.py --update  # after fixing errors, shrink the baseline (mypy as pinned in the dev group)
```

When touching a file, add type annotations where missing. Do not widen the mypy config. The ratchet drops line/column numbers when comparing, so code that merely moves does not count as a new error.

# CI

`.github/workflows/ci.yml` runs its `lint` job (ruff, the mypy ratchet, import contracts, OKF content) on every push to `main` and pull request, and with it the `tests` matrix (one job per area, large areas split with `--shard`) and the `coverage` job. It can also be started by hand: Actions > CI > Run workflow, or `gh workflow run ci.yml --ref <branch>`.

The pre-commit hook (`.githooks/pre-commit` → `tools/okf_staleness_check.py`, map in `tools/okf_maps/jcl.py`) maps source paths to their `.okf/jcl/` pages; a change is covered when any mapped page is staged (`.okf/jcl/log.md` no longer counts; `tests/jcl/unit/proc_loader/test_loaders.py::TestOkfStalenessHook` checks that every mapped page exists and that no archive is mapped).

# Documentation Conventions

`.okf/jcl/` is the only documentation tree for lucille.jcl. Reference pages (`core/`, `api/`, `advanced/`, `integration/`, `development/invariants.md`) describe **current** behaviour in the present tense, with at most an issue number (`#123`) as a pointer; what changed and when goes in the commit message (`.okf/jcl/log.md` is a closed archive since 2026-11-25). Release notes go in `packages/lucille/CHANGELOG.md` (written by release-please). Keep invariant counts in `src/lucille/jcl/AGENTS.md`, `development/index.md` and `development/invariants.md` in step, and refresh the module inventory's line counts below when a module grows or shrinks noticeably.

# Backend

The backend still vendors the old `jcl-parser` repository until the backend phase moves it onto lucille, so a change here does not reach it yet. There is no sync step from this repository.

# Version and Release

One version for the whole distribution: `src/lucille/__init__.py` holds `__version__` and `lucille.jcl` re-exports it. release-please, at the repository root (`release-please-config.json`, Conventional Commits), bumps it with `packages/lucille/pyproject.toml`. A release publishes lucille to PyPI (`.github/workflows/release-please.yml`).

# Module Inventory

Line counts as of 2026-10-29 (`wc -l`).

| Module | Lines | Role |
|--------|------:|------|
| `__init__.py` | 319 | Public API re-exports, `parse()` alias, `__version__` |
| `__main__.py` | 5 | `python -m lucille.jcl` |
| `parser.py` | 786 | `parse_jcl()`, `validate_jcl()`, parse loop and its phases (`_expand_includes`, `_build_job`, `_resolve_references`, …), line-by-line validation fallback |
| `_source_scanner.py` | 441 | `merge_source_lines()` (public through `api.py`; `_merge_source_lines` alias) (`_RecordClassifier` marks in-stream data / CNTL records, then continuation merge), `_instream_delimiter`, `_expects_continuation` |
| `_statement_parser.py` | 904 | Single-statement parsing, `_STATEMENT_TYPES`, `split_comment_field()`, INCLUDE/JCLLIB pre-scans (`jcllib_order()`, public through `api.py`; `_extract_jcllib_order` alias) |
| `_job_builder.py` | 1042 | `JobBuilder` per-statement-type dispatch (`JobBuilder._HANDLERS` table) |
| `_model_factories.py` | 253 | `Statement` → `Job`/`Step`/`DDStatement` factories, SET-value helpers |
| `_post_parse.py` | 585 | External PROC loading, `OUTPUT=*.name` refs, SET substitution (DD/EXEC values and job-level IF conditions), strict DD structure |
| `_instream_symbols.py` | 58 | `SYMBOLS=JCLONLY/EXECSYS/CNVTSYS` in-stream data: exported-symbol substitution |
| `_semantic_checks.py` | 455 | Operand checks (PARM, COND, SYSOUT, GDG) and cross-statement reference checks for `job.validate()` |
| `model.py` | 1101 | `Job`, `Step`, `DDStatement`, `ConditionalBlock`, `Procedure`, `Statement`, `OutputStatement`, `Parameter` |
| `explosion.py` | 1975 | `explode_job()`, `SymbolScope`, DD/EXEC overrides, `DEFAULT_MAX_STEPS` |
| `proc_loader.py` | 439 | Loader chain, `create_default_loader()`, `JCLLIBProcedureLoader` (library folders, direct-base fallback, `searched_locations()`, `list_all_procedures()`; tests: `tests/jcl/unit/proc_loader/`) |
| `builtin_procs.py` | 246 | `BUILTIN_UTILITY_PROCS` last-resort templates |
| `include_loader.py` | 518 | `resolve_includes()`, `resolve_includes_with_origins()` / `LineOrigin`, member loaders |
| `_include_origins.py` | 129 | `IncludeLineMap` — translates INCLUDE-expanded line numbers back to the main source (#118) |
| `continuation_handler.py` | 503 | `ContinuationLineHandler` |
| `parameter_ast.py` | 400 | Typed parameter AST (`DCBParameter`, `SPACEParameter`, …) |
| `parameter_validators.py` | 270 | Parameter value validators |
| `validators.py` | 653 | Structural validation |
| `condition_parser.py` | 559 | `// IF` condition AST, `NOT_RUN` |
| `dataset_lifecycle.py` | 595 | Cross-step dataset lifecycle analysis |
| `disposition.py` | 100 | The one `DISP=` reader: `parse_disposition`, `effective_disposition`, `disposition_role` (`tests/jcl/unit/test_disposition.py`, a string padded with spaces included) |
| `rc_analysis.py` | 555 | RC feasibility (`compute_feasible_paths`) |
| `metrics.py` | 170 | `compute_metrics` |
| `lineage.py` | 498 | Cross-job dataset lineage: `load_job_stream()`, `build_lineage()`, DOT / Mermaid |
| `serialization.py` | 330 | JSON export: `job_to_dict()`, `JOB_JSON_SCHEMA`, `SCHEMA_VERSION` |
| `sql_detector.py` | 324 | SQL / DB2 detection |
| `jes_statements.py` | 382 | Typed JES2/JES3 control statements |
| `jcl_file_type.py` | 279 | JCL vs PROC detection |
| `system_symbols.py` | 253 | System symbol providers |
| `utils.py` | 415 | `read_source()`, `split_source_lines()`, `normalize_jcl_line()` / `normalize_jcl_lines()`, `is_card_image()` / `control_card_text()`, `instream_delimiter()`, `library_dirs()` / `library_member_paths()` (where the PROC and INCLUDE loaders look for a library and its members; folder listings kept per process in `_LISTINGS`, keyed on inode, mtime and ctime; tests: `test_nested_library_folders.py::TestLibraryFolderListings`), `MAX_LIBRARY_MEMBER_BYTES`, `MAX_SYMBOL_VALUE_LENGTH` |
| `errors.py` | 197 | Exception hierarchy |
| `profiling.py` | 30 | `FunctionProfile`, `ProfilingResult` from `lucille.core.profiling`; `ProfilerContext` with `reset_peak=True` by default |
| `entry.py` | 141 | `api.main` / `command_help`: the `lu jcl` verb words (`VERBS`) and dispatch |
| `cli.py` | 1454 | `FILE [QUERY]` command (`run_query`; `python -m lucille.jcl`) |
| `deps.py` | 135 | `lu jcl deps` (`deps`, `deps_main`) |
| `checks.py` | 444 | Multi-file lint / validate (`lint_paths`, `validate_paths`, renderers) and the `lu jcl lint` console script |
| `lint/` (6 files) | 896 | `LintRule`, built-in rules, runner, SARIF, TOML config, `//* jcl-lint:` suppressions |
| `plugins/` (1 file) | 90 | `ParserConfig`, `ValidationLevel`, `SUPPORTED_DIALECTS` |
| `program_profiles/` (27 files) | 2654 | Known-program profiles (SORT, ICETOOL, IDCAMS, IEBGENER, DFSRRC00, …) and registry (tests: `tests/jcl/unit/test_program_profiles_catalogue.py`, the DB2 precompiler's outputs included) |

# Common Task → File Map

| Task | Files |
|------|-------|
| New JCL statement type | `_statement_parser.py` (keyword in `_STATEMENT_TYPES`), `_job_builder.py` (`JobBuilder._on_<type>(stmt, line_num)` handler + its `JobBuilder._HANDLERS` entry — a test fails if a type is missing), `model.py`, `__init__.py` |
| In-stream data / CNTL / continuation pre-scan bug | `_source_scanner.py` (`_RecordClassifier`, `_weave_lines`) |
| Statement/parameter tokenization bug | `_statement_parser.py` (`parse_statement`, `_parse_parameters`) |
| Parse-loop / model-assembly bug | `_job_builder.py` (`JobBuilder` dispatch), `_model_factories.py` (`Statement`→model factories), `parser.py` (core loop) |
| Post-parse pass bug (external PROCs, OUTPUT refs, SET substitution) | `_post_parse.py` |
| New DD parameter | `parameter_ast.py`, `parameter_validators.py` |
| New validation rule | `validators.py` or `parameter_validators.py` |
| New lint rule | `lint/rules.py`, `lint/runner.py` |
| Lint config key / suppression syntax | `lint/config.py`, `lint/suppress.py` |
| `lu jcl lint`, directory lint/validate, pre-commit hook, GitHub Action | `checks.py`, the root `.pre-commit-hooks.yaml`, the root `actions/jcl-lint/action.yml` |
| New builtin PROC template | `builtin_procs.py:BUILTIN_UTILITY_PROCS` |
| New program profile | new file in `program_profiles/`, register in `program_profiles/registry.py:_register_builtins()` |
| New CLI subcommand | `cli.py` |
| PROC expansion bug | `explosion.py`, `proc_loader.py` |
| Continuation line bug | `continuation_handler.py` |
| New condition operator | `condition_parser.py` |
| Change `parse_jcl()` signature | `parser.py:parse_jcl()`, update `__init__.py` |
| Version bump | `pyproject.toml`, `src/lucille/jcl/__init__.py:__version__` |


# Bug hunt regression tests

`tests/jcl/unit/test_bug_hunt_1207.py` holds one test per JCL finding of the
2026-12-07 bug hunt (lineage, lint, dataset lifecycle, IDCAMS, paths), and
for the CodeRabbit review of that PR (IDCAMS command order, EXPORT of a name
holding TEMP, JOINKEYS on a SORTOFnn DD, the JobStream constructor), and its
second round (REPRO through a DUMMY or a volume-naming DD, two unnamed calls
of one PROC, a malformed file sharing an INCLUDE member's name) and its
third (an INCLUDE read during PROC explosion, a library link out of the
checkout).

# Citations

[1] [development/workflow.md](workflow.md) — full workflow doc
[2] [development/invariants.md](invariants.md) — non-obvious behaviors
[3] [integration/backend-contract.md](../integration/backend-contract.md) — backend interface contract

## Bug hunt regression file

`tests/jcl/unit/test_bug_hunt_1208.py` pins the GDG old-generation delete,
IDCAMS DEFINE after reads, utility outputs coded OLD, backward-reference
REPRO, same-job read-back and `FILE utilities` fixes, and the review's
cases: `G(0)` after `G(+1)`, append then read, THEN/ELSE branches, deleting
one generation, and a quoted `TO()` in ICETOOL report text. The DISP validator
tests expect an error for a four-part DISP.

It also pins one-pass literal and comment handling and a delete-then-recreate of one generation in one job. It pins an IDCAMS write in THEN against a read in ELSE, and IEBGENER SYSUT2 `(OLD,DELETE)` on one generation.

`tests/jcl/unit/test_bug_hunt_1208.py` also pins an IDCAMS DEFINE in THEN with only SYSIN against a read in ELSE.

`tests/jcl/unit/test_bug_hunt_1208.py` also pins a THEN delete against an ELSE read of one generation.

`tests/jcl/unit/test_bug_hunt_1208.py` also pins recreation in both branches (no cycle) and in one branch only.

2026-12-09: the bug hunt 1209 repros live in `tests/jcl/fixtures/bug_hunt_1209/` (one folder per finding) and run from `tests/jcl/unit/test_bug_hunt_1209.py`; `test_public_api.py` lists the new `api` names.

CodeRabbit on PR 140 (2026-12-09): Regression tests for the CodeRabbit review of PR 140 are in tests/jcl/unit/test_bug_hunt_1209.py (fixture 08-validation-gaps/J.jcl now codes TIME=357913).

CodeRabbit on PR 140, second review (2026-12-09): Second-review regression tests are in tests/jcl/unit/test_bug_hunt_1209.py.

CodeRabbit on PR 140, third review (2026-12-09): Third-review regression tests are in tests/jcl/unit/test_bug_hunt_1209.py.

Second 2026-12-09 bug hunt: tests/jcl/unit/test_bug_hunt_1209b.py scans through `lucille.scan.api.scan_repository`
(the public module), not `lucille.scan.runner`.

CodeRabbit on PR 142 (2026-12-09): `tests/jcl/unit/test_bug_hunt_1209b_review.py` covers the JCL review points; the 03 fixture's TSO and DSS deletes now name different datasets, each asserted.

CodeRabbit on PR 142 (2026-12-09): test_public_api pins `is_system_symbol_name`.

CodeRabbit round 3 on PR 142 (2026-12-10): tests/jcl/unit/test_bug_hunt_1209b_review.py covers the round-3 lineage and ADRDSSU points.

CodeRabbit round 4 on PR 142 (2026-12-10): test_bug_hunt_1209b_review adds the failure-only generation cleanup case.

2026-12-10 (bug hunt 1210): `tests/jcl/unit/test_bug_hunt_1210_jcl.py` covers 21 real bugs fixed across parsing, continuation, INCLUDE/JCLLIB pre-scan, explosion, JOBLIB/in-stream SET scoping, condition parsing, file-type detection, backward references, GDG lifecycle, RC feasibility, SQL detection, lint suppressions, validation, and parameter AST validation.

2026-12-12 (bug hunt 1212): regression tests in `tests/scan/test_bug_hunt_1212_jcl.py` (fixtures `tests/scan/fixtures/bug_hunt_1212_jcl/`, the hunt's repros); `test_condition_parser_*` now expect `ABENDCC` to parse, the IDCAMS summary to count REPRO/ALTER writes, a kept symbol at the end of a name to have no period, and IKJEFT01 notes to list TSO DELETE.

2026-12-12 (bug hunt 1212): `tests/jcl/test_bug_hunt_1212.py` holds the ABENDCC condition tests that read `lucille.jcl.condition_parser`; the scan side of the hunt is `tests/scan/test_bug_hunt_1212_jcl.py`.

2026-12-13: `tests/jcl/test_bug_hunt_1212.py` holds the PR 152 review regressions (command uses, UNCATLG, utility outputs, INTRDR parents, control members by folder).

2026-12-13: `tests/jcl/test_bug_hunt_1212.py` also covers a RESTORE with a generic INCLUDE and an EXCLUDE.

2026-12-13 (PR 152 review): `tests/jcl/test_bug_hunt_1212.py` checks a RESTORE exclusion through `load_job_stream(...).lineage()` (PROD.WORK written, PROD.KEEP not).

2026-12-13 (PR 152 review, third round): `tests/jcl/test_bug_hunt_1212.py` adds EXCLUDE vs generic INCLUDE, RENAMEU with excludes, a backtracking guard, quoted shell separators, DUMMY/unread STDPARM, empty SYSIN member, generation-keyed and command-only internal steps.

2026-12-13 (PR 152 review, fourth round): `test_bug_hunt_1212` covers a ctl folder linked outside the checkout.

2026-12-13 (bug hunt 1213): the scan side of the hunt is `tests/scan/test_bug_hunt_1213_jcl.py` (fixtures `bug_hunt_1213_jcl/`); the 1208 tests and the public API list follow the new IDCAMS and lineage exports.

CodeRabbit round 2 on PR 154 (2026-12-13): `tests/jcl/test_bug_hunt_1212.py` checks that DSNTIAUL needs a TSO launcher.

2026-12-13 (PR 155, CodeRabbit's last review of PR 152): `test_bug_hunt_1212` covers two scratch lifetimes side by side, a PATH SYSIN and `cp` with redirections.

- 2026-12-13 (PR 155 review): tests/jcl/test_bug_hunt_1212.py: IF/ELSE NEW lifetimes, cp redirections.

- 2026-12-13 (PR 155, second review): tests/jcl/test_bug_hunt_1212.py: a delete in one branch, escaped and dangling cp redirections.

- 2026-12-13 (PR 155, third review): tests/jcl/test_bug_hunt_1212.py: a new allocation in one branch, `>&` forms, stacked operators.

- 2026-12-13 (PR 155, fourth review): tests/jcl/test_bug_hunt_1212.py: descriptor after an operator, `>&word` targets, ambiguous redirects.

- 2026-12-13 (PR 155, fifth review): tests/jcl/test_bug_hunt_1212.py: escaped and unclosed descriptor words.

- 2026-12-13 (PR 155, follow-up): tests/jcl/test_bug_hunt_1212.py: side-by-side lifetimes with a bare DISP=NEW.

- 2026-12-14 (CodeRabbit on PR 165): tests/jcl/unit/test_public_api.py pins `utility_output_sources`.

2026-12-14: `tests/jcl/unit/test_public_api.py` pins the new `db2_step_tables`, `Db2TableUse` and `idcams_repro_links` exports.

CodeRabbit on PR 192 (2026-12-15): `tests/jcl/test_bug_hunt_1212.py` also holds the IEBCOPY copy-group test of that review (a tests/scan file may not import `lucille.jcl.utility_outputs`).

2026-12-15: tests/jcl/test_bug_hunt_1212.py also covers composed IEBCOPY groups and REPROs fed by an unknown-source target (CodeRabbit on PR 192).

2026-12-15 (PR 192 review, round 4): tests/jcl/test_bug_hunt_1212.py covers an IEBCOPY OUTDD reused across groups.

2026-12-23 (Wave 2): `tests/jcl/unit/test_bug_hunt_1223_jcl.py` covers positional/replacing `EXPORT SYMLIST=`, abended-step `RC` evaluation, `JOB COND=` with `EXEC COND=EVEN`, `^`/`~` NOT and value-first RC in `failure_only_steps`/`abend_only_steps`, ordering ops on `ABENDCC`, concatenated `SYSTSIN`, `DDNAME=` forward refs on control DDs, `ICETOOL` remark/comment continuations, and `IDCAMS` `ALTER` member/parens, `END ELSE DO`, and `idcams_repro_links` `ALTER NEWNAME` pairing.

2026-12-29 (Wave 3): `tests/jcl/unit/test_wave3_regressions.py` covers `DFSRRC00` IMS utility regions (`ULU`/`UDR`/`UPB`), DD-position `SET`/`EXPORT` snapshots for `DD *,SYMBOLS=JCLONLY` (direct, via `// INCLUDE`, and inside `PROC`), `resolve_includes_with_origins` `too_deep` symbol expansion at `max_depth`, value-first `ABENDCC` conditions, and unwrapped multi-`COND` validation on `EXEC` and `JOB`.

2026-12-31 (Wave 4): `tests/jcl/unit/test_wave4_regressions.py` covers `IEBCOPYProfile` `DDNAME=` forward-ref and concatenated `SYSIN`, `DSNUTILBProfile` underscored DB2 schema/table/index names, `db2_step_tables` option-line guards (`REPORT NO`, `REORG` `UNLOAD CONTINUE`), and `utility_output_dds` `REORG` `UNLOAD CONTINUE|PAUSE|ONLY|EXTERNAL|NONE` classification.



