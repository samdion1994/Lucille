---
type: Reference
title: Test Corpora, Coverage, CI & Self-Checking Guards
description: Sample/NIST/shamrice/enterprise/open-source corpora, coverage floors and large-program performance lane, CI/CD jobs, and the nested-bodies, OKF, caveats, README, and AST schema guards.
tags: [tests, corpus, nist, enterprise, coverage, ci, okf, performance]
timestamp: 2026-12-19T00:00:00Z
---

# Test Corpora, Coverage, CI & Self-Checking Guards

Covers the COBOL corpora, coverage & performance gates, CI jobs, and the
automated guards that prevent drift. See [../tests.md](../tests.md) for the
routing page.

## Example corpora

| Path | Contents & verification |
|------|-------------------------|
| `tests/cobol/samples/` | 48 top-level `*.cbl` programs covering all statement types, smoke-tested by `test_all_samples.py` (incl. col-72 non-whitespace check) |
| `tests/cobol/samples/enterprise/` | 22 IBM Enterprise COBOL program types + `copybooks/` (see below) |
| `examples/cobol/cobol/` | NIST COBOL-85 suite (459 `.CBL` + 51 `.CPY`); **all 459** parse error-free (`test_nist_cobol85_support.py`; strict-xfail `KNOWN_ISSUES` ratchet is empty; `SM101A` runs through `REQUIRES_COPYBOOK_EXPANSION`). Minimal repros live in `unit/copybook_expansion/`, `unit/parser/`, `unit/test_arithmetic_size_error.py` |
| `examples/cobol/cobol/shamrice/` | 24 IBM COBOL programs (`test_shamrice_examples.py` under `FAIL_FAST`; swept by `gen-fixtures` phases 1–7 corpus tests) |
| `tools/cobol/corpus/` | Fetched open-source COBOL corpus for the AST completeness harness (see below) |

## Open-source corpus (AST completeness)

`tools/cobol/corpus/manifest.toml` pins public COBOL repositories (CardDemo,
GenApp, IBM DBB / zappbuild / Z Open Editor, Open Mainframe COBOL course &
cobol-check, proleap tests, GnuCOBOL `run_*`/`data_*` autotests, NIST, IBM
Bank-of-Z, CICS CBSA, zECS, NAV DSF, DGFiP tax programs, Che4z, cobol-rekt,
CobolCraft) with licenses.

* `fetch.py` shallow-clones into git-ignored `.corpus/` and unpacks GnuCOBOL
  `.at` files.
* `run.py` expands copybooks, parses with `COLLECT_ALL`, and diffs the AST
  (`ast_census.py`) against an independent tokenizer census (`census.py`:
  verbs, paragraphs/sections, data entries, including headerless `PROGRAM-ID`/
  `FUNCTION-ID` units; pinned by `tests/cobol/unit/test_corpus_census.py`).
* Per-file status: `crash`, `timeout`, `errors`, `dropped`, `mismatch` (silent
  loss), `unchecked` (`REPLACE` / unexpanded `COPY`), or `clean`.
* `baseline.json` ratchets non-clean files (`--check-baseline` and
  `tests/cobol/integration/test_open_source_corpus.py`, `slow`: always runs
  NIST, runs fetched corpus when `.corpus/` or `$COBOLPARSER_CORPUS` exists).
  Known census blind spots in baseline: NIST OBNC1M comment-entry fake code and
  SM101A/SM201A `C`-column copybook lines.
* `findings.json` maps every baseline entry to `"ID: reason"`
  (`test_every_baseline_entry_names_a_finding` fails on missing or stale
  entries). `history.json` / `HISTORY.md` record per-release trends.

## Enterprise program-type corpus

`tests/cobol/samples/enterprise/` holds 22 programs + `copybooks/` (matrix in
`design/cobol/enterprise-program-types.md`).
`tests/cobol/integration/test_enterprise_program_types.py` (`integration`)
asserts per program:

* `FAIL_FAST` parse with zero errors and only the informational multi-unit
  warning (parsed with `debug_lines=True` for `COMPDIR`'s `WITH DEBUGGING MODE`).
* JSON round trip; every analyzer runs without raising; `LintReport.failed_rules == []`.
* `gen-fixtures --scenarios all` and `scan` succeed; per-type traits hold.
* `TestCorpusShape` verifies `PROGRAM_TYPES` matches the directory;
  `test_all_samples.py` covers it too; `tests/mock/unit/test_enterprise_corpus.py`
  reads it in place to pin `lu mock generate` (`EXPECTED` table).

Related syntax/column/debug pins:

* `tests/cobol/unit/test_enterprise_syntax.py` — isolated Enterprise constructs
  (PROGRAM-ID attrs, OO units, DECLARATIVES, `USE BEFORE REPORTING`, 6.x data
  clauses, `OCCURS UNBOUNDED`, JSON `CONVERTING`, `RETURNING`, `SET ADDRESS OF`,
  default conditional compilation, REPLACE partial words; tolerated missing
  period after `PROGRAM-ID`, mandatory-ID message naming CLASS-ID/METHOD-ID,
  unknown `>>` directives blanked).
* `tests/cobol/unit/test_debugging_mode_lines.py` — `debug_lines` default
  (dropped + warning) and flag across every API/CLI/config/scan/tokenize/batch/
  expansion surface plus `debug_line_numbers`.
* `tests/cobol/unit/test_fixed_format_columns.py` — `code_area`, `indicator`,
  `is_fixed_comment_line` on full and short lines ([../preprocessing.md](../preprocessing.md)).

## Coverage floor & performance lane

From `pyproject.toml`:

```toml
addopts = [
    "--import-mode=importlib",
    "--strict-markers",
    "--cov=lucille",
    "--cov-report=term-missing:skip-covered",
    "--cov-fail-under=92",
]
```

* Global floor: **92%** over `lucille` with `[tool.coverage.run] branch = true`;
  cobol floor: **90%** (`[tool.lucille.coverage-floors]`, enforced by
  `tools/coverage_floors.py`). No coverage baselines exist.
* Profiling tests: `tests/core/test_profiling.py` tests `lucille.core.profiling`
  (patching `lucille.core.profiling.cProfile`); `tests/cobol/unit/test_profiling.py`
  verifies cobol re-exports; `tests/jcl/unit/test_profiling.py` checks
  `ProfilerContext`'s `reset_peak=True` default.
* **Large-program performance lane (`tests/cobol/performance/test_large_program.py`,
  skipped under a tracer):** `generate_program(lines)` generates fixed-format
  10-line paragraphs within col 72. `BUDGETS` defines CPU-second budgets
  (`time.process_time`, best of `ATTEMPTS=3`) at 40,000 lines; default runs
  4,000 lines scaled down (floor 1 s, ~3 s total). `COBOLPARSER_PERF=1` runs
  40,000 lines plus `test_scales_linearly` (10k vs 40k, ratio <
  `MAX_SCALING_RATIO=8`, ~80 s). `test_every_analyzer_has_a_budget` enforces a
  budget for every new analyzer.

## CI/CD

`.github/workflows/ci.yml` runs on every push to `main`, PR, and manual
dispatch (`gh workflow run ci.yml --ref <branch>`):

* **`lint` job:** ruff check/format, `tools/mypy_ratchet.py`,
  `tools/complexity_ratchet.py`, `tools/silent_except_ratchet.py`,
  `lint-imports`, `tools/okf_check.py`.
* **`tests` matrix:** per-area jobs (`cobol-unit` and `cobol-integration`
  sharded with `--shard`).
* **`coverage` job:** combines shards, verifies 92% global + per-language
  floors (`tools/coverage_floors.py`), and checks `tools/ci_test_count.py`.
* Releases: `release-please` at repo root bumps versions and `CHANGELOG.md`;
  merging tags `vX.Y.Z` and publishes to PyPI.

## Automated guards & contracts

* **Nested statement bodies guard (`tests/cobol/unit/test_statement_bodies.py`):**
  pins `models/statements/base.py`: every annotated or corpus-populated
  statement-list attribute is in `NESTED_BODY_ATTRS`, `ClauseAttr` matches
  `NESTED_BODY_ATTRS` exactly, probe statements in every `CobolStatement`
  subclass body are reached by `iter_clause_bodies` / `walk_statements`, and no
  module outside `cobol/models/` or `cobol/parsers/` spells a clause attribute
  name as a string literal.
* **OKF staleness map guard (`tests/cobol/test_okf_staleness_map.py`):** every
  tracked `.py` under `src/lucille/cobol/` matches at least one `OKF_MAP` entry
  in `tools/okf_maps/cobol.py`, every mapped OKF file exists, and directory
  prefixes end with `/` (so `parsers/` never swallows `parser.py`).
* **OKF claims guard (`tests/cobol/test_okf_claims.py`):** runs
  `tools/okf_check.py` over every cobol OKF page and `EXTRA_FILES` (imports,
  dotted names, repo paths, links/anchors, bare counts, CLI table, `<!-- okf:gen -->`
  spans via `--write`), plus paths/links on all other bundles
  (`test_other_bundles_paths_and_links_hold`). `TestCheckerCatchesDrift`
  verifies each check still catches drift.
* **README examples guard (`tests/cobol/test_readme_examples.py`, `integration`,
  `slow`, ~15 s):** builds a scratch project (`_build_project()`) from
  `tests/cobol/eval/shop/`, `samples/enterprise/`, `samples/definitions/`, and
  `tests/defs/samples/`, running every `lu cobol ...` bash line and Python
  block in the README in order.
* **Report caveats & output contracts:**
  * `tests/cobol/contracts/test_report_caveats.py` — every analyzer in
    `test_analyzer_protocol.py` returns a `caveats` list (quiet on clean
    program, populated on `GAPS_SOURCE`).
  * `tests/cobol/contracts/test_cli_report_caveats.py` — every report
    subcommand is tested or listed in `NOT_REPORTS`.
  * `tests/cobol/contracts/test_cli_output_format.py` — pins `--format` /
    `--json`, `caveats` in JSON, and text-vs-JSON caveat parity.
* **AST JSON schema (`tests/test_ast_schemas.py`):** validates sample ASTs
  against `AST_JSON_SCHEMA` / `AST_SCHEMA_VERSION` (pinned in
  `tests/cobol/contracts/test_public_api_snapshot.py` along with
  `widening_text`, `mask_rows`, `PlacedField`, `decode_field`,
  `classify_fields`, `classify_view_fields`, `mask_record_dicts`,
  `set_mask_key`, `facts_stamp_holds`).

## See also

* [../tests.md](../tests.md) — routing page
* [structure-and-conventions.md](structure-and-conventions.md) — layout, markers, fixtures, writing tests
* [behavior-pins.md](behavior-pins.md) — where specific behaviors are pinned
* [../../../design/cobol/enterprise-program-types.md](../../../design/cobol/enterprise-program-types.md) — enterprise corpus matrix
