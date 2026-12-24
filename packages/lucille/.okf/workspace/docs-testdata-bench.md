---
type: Topic
title: Workspace docs, testdata, and bench commands
description: lucille.workspace.{docs,testdata,bench} -- deterministic Markdown documentation, cohesive key-linked z/OS test data generation, and offline enterprise self-benchmarking.
tags: [workspace, docs, testdata, bench, ebcdic, pii-mask, benchmark]
timestamp: 2026-12-19T00:00:00Z
---

# `lu docs`, `lu testdata`, and `lu bench`

## `lu docs` (`src/lucille/workspace/docs/`)

Generates deterministic Markdown documentation for a checkout from the scan database without re-parsing source or calling AI by default (member purpose comes from `floorplan/purpose.py`). Opt-in `--enrich` adds AI-generated plain-language overviews and business-rule translations via `lucille.core.ai` (Claude Code or GitHub Copilot CLI), cached per member by content hash under `<out>/.cache/enrich.json`.

```text
lu docs [FOLDER] [--out DIR] [--db FILE] [--repo DIR] [--format text|json] [--enrich] [--no-cache] [--batch-size N] [--engine auto|claude|copilot] [--model MODEL]
```

* Default output is `./.lucille/docs` (or `FOLDER/.lucille/docs`); opens the DB via `lucille.scan.api.open_metrics_database`, loads `Book` inside `read_snapshot`, and closes the connection immediately before any AI calls or file writes (migrating a legacy DB via `workdir.default_db` unless `--db` was passed; refuses linked default DBs, default outputs outside the folder, and symlinks under either default or explicit `--out` escaping the output directory via `lucille.core.paths.is_within_directory`).
* Leaves an older `./lucille-docs` intact with a note (`workdir.note_old_output`).

| Module | Role |
|---|---|
| `book.py` | `load(con)` -> `Book`: loads `files`, `connections`, `summaries`, `business_rules`, `program_overview`, `risk`, `test_status`, and `entry_points` / `entry_point_members` (plus optional `enrichments` populated by `enrich.py`). Splits secondary jobs in multi-job JCL decks (`_split_multijob`, `Member.synthetic=True`, negative synthetic IDs, remapped `batch_job` entry points) so every job gets its own page and link attribution without double-counting files. Maps programs/execs to `programs/` and jobs to `jobs/` (case-insensitive collision disambiguation via `NAME--<dir>`). Combines launcher rows (`DFSRRC00`, `IKJEFT01`) with launched programs (`Book.runs`), filters in-stream CSD rows out of `Book.steps`, folds GDGs via `lucille.jcl.api.dataset_key`, and derives `Book.dd_uses` from `COBOL_DATASET_*` (scoped by job name) + `written_by` using non-mutating `.get()` lookups on `defaultdict` maps. |
| `enrich.py` | `enrich_book(book, out, repo, config, use_cache=, batch_size=)` -> `EnrichReport`: returns early when there are no targets (before `resolve_cli`), enforces symlink containment on `<out>/.cache/enrich.json`, batches paged programs/jobs within `prompt_budget(engine)` to `lucille.core.ai.run_structured` (keying synthetic secondary multi-job JCL members as `path#NAME` via `_member_key` with bare-path fallback in `_pick_member` so each job enriches and caches independently), validates returned paths and rule indices, cleans cached entries through `_clean_text`, persists cache incrementally after each batch keyed by source sha + member-digest hash + business-rules digest + engine + model + `ENRICH_VERSION`, and populates `Book.enrichments` (`MemberEnrichment`). |
| `markdown.py` | `MARKER` header guard, `table`/`cell`/`code`/`href`/`ref`/`nav`, data-use classification (`data_use` honours `uses_view` `detail.table_type == "writes_table"` as `("view", "writes")`; `LIBRARY_DDS` excludes STEPLIB/JOBLIB/SYSLIB/SYSLMOD/PROCLIB/IMS libs; `NAMED_DATA` handles IDCAMS `names_dataset`; skips unresolved PROC symbolics). |
| `diagrams.py` | Escaped Mermaid `flowchart LR` charts (`job_chart` <= 25 steps / 40 datasets, `program_chart` <= 8 per category + `+N more` drawing DL/I calls by direction, `overview_chart` <= 40 items). |
| `xref.py` | Generates `data.md` (datasets, tables, views, CICS files mapped to CSD datasets, IMS segments; up to 15 readers/writers; iterates snapshot of `book.out`) and `copybooks.md` (scanned + unresolved copybooks). |
| `pages.py` | Builds `index.md`, `programs/*.md`, and `jobs/*.md` (including XCTL-free "reached through" entry points, screens, business rules, measures, and "Needs attention"; excludes synthetic secondary job members from file counts and file-top purpose). When `Book.enrichments` is populated, neutralizes raw HTML and Markdown block/fence syntax in AI prose (`_safe_ai_prose`), renders a clearly labeled `## Plain-language overview` section and a `Plain English` column on `## Business rules` with AI provenance, and falls back to enriched summaries on `index.md` when header/scan summaries are absent. Pages carry source-hash prefixes (no timestamps) so unchanged runs rewrite only `index.md`. |
| `cli.py` | Loads `Book` inside `read_snapshot` and closes the DB connection before enrichment/writes, refuses symlinks leading out of `--out` (`leading_out`, exit 2, for both default and explicit `--out`), refuses overwriting unmarked files (`in_the_way`, exit 2), checks containment with `is_within_directory`, validates `--enrich` / `--no-cache` / `--batch-size` and `[ai]` config (`resolve_ai_config`), skips rewriting unchanged pages, prunes stale non-symlink marked pages (guarding `not path.is_symlink()` before `_is_ours`), and prints JSON/text counts (including `enrichment` stats when `--enrich` ran). |

* Example output: `examples/docs/carddemo/`.
* Tests: `tests/workspace/docs/test_docs.py`, `tests/workspace/docs/test_docs_enrich.py`, `tests/workspace/test_bug_hunt_1223_workspace.py`, and `tests/cli/test_e2e_commands.py`.

## `lu testdata` (`src/lucille/workspace/testdata/`)

Generates cohesive, key-linked input files for batch programs from the scan database and copybook record layouts, ready to upload to z/OS (`--encoding ebcdic`, `IBM-037` default) or run locally under GnuCOBOL (`--encoding ascii`). Opt-in `--ai` synthesizes rule-targeted and domain-realistic non-key field values from scanned `business_rules` and copybook layouts via `lucille.core.ai` (Claude Code or GitHub Copilot CLI), cached per dataset by content hash under `<out>/.cache/ai-values.json`.

```text
lu testdata [--out DIR] [--rows N] [--seed N] [--db FILE] [--repo DIR] [--encoding ebcdic|ascii] [--mask] [--format text|json] [--ai] [--no-cache] [--batch-size N] [--engine auto|claude|copilot] [--model MODEL]
```

* Default output: `./.lucille/testdata` (`--rows` 1..100,000 default 100; `--seed` default 1). Loads `Plan` and (with `--ai`) `ai_values.load_db_context` inside `read_snapshot` (refusing a `LUCILLE_DB_URL` / `[scan] db` holding another folder's scan via `_foreign_scan`), then closes the DB connection before running any AI CLI subprocess or writing files. Refuses symlinked default output escaping the checkout, symlinked subpaths leading out (`readable`, `README.md`, `testdata.json`, data/CSV outputs via `leading_out` / `is_within_directory`), an unmarked or symlinked `README.md` (including dangling symlinks), symlinks on `--out` (and intermediate cwd segments for relative paths), `MANIFEST`, `readable/`, dataset outputs, and `<out>/.cache` (`check_safe_dir`, `_check_safe_output`), `--no-cache` without `--ai` (exit 2), and `--batch-size <= 0` (exit 2). Exit 1 if nothing can be generated.
* Writes `testdata.json` (`cli.MANIFEST`, version 1: `encoding`, `code_page`, `rows`, `seed`, per-file metadata, and alternate index `paths`) last after removing the previous manifest and stale generated files; `lu mock screens` reads `testdata.json` for `TESTDATA` lines (the sole link between `workspace` and `mock`).
* `ai_values.py`: `load_db_context(con, plan)` snapshots `business_rules` and `files` hashes for each planned dataset's reading programs; `synthesize_values(...)` skips key-misfit layouts (`_has_key_misfit`), classifies editable vs locked fields (protecting primary keys, cross-file linked columns, alternate/unique keys, FILLER, and unencodable/fixed-size usages), caches validated scenarios per dataset keyed by `(dataset, layout_sha, rules_sha, engine, model, max_scenarios, AI_VALUES_VERSION)` persisted atomically with UTF-8 LF after every batch, chunks batches within `_effective_budget(engine)` (subtracting Copilot instructions+schema overhead) to `lucille.core.ai.run_structured` (`allow_read=False`), and strictly validates/coerces every field value (`validate_field_value`) using a 1000-digit `Decimal` context with overflow/scaling (`PIC PPP99`, `PIC 99PP`, `-0.00`), binary/float bounds, `plan.digits`, and `cobol_api.encode_record` before passing `row_overrides` to `build.build(...)`.
* `plan.py`, `build.py`, and `match.py` are thin re-exports over `src/lucille/scan/testdata/` (via `lucille.scan.api`, shared with `lu mock app init`; see [../scan/flows-metrics-relations.md](../scan/flows-metrics-relations.md)):
  * Plans layouts from `COBOL_DATASET_READS`, `data_items` (requiring `lucille.toml` copybooks during `lu scan`), `file_io_manifest` (`RECORD KEY` and FD LRECL), and `field_flows`; links cross-file keys across batch moves, CICS `RIDFLD` (including REDEFINES and AIX-to-base resolution), `CALL USING`, `SORT`/`MERGE`, and composite keys.
  * Generates fixed-length records via `CopybookDataGenerator`, enforces digit-only fields (`use_digits`), applies optional validated `row_overrides` before key-linking/masking/encoding, preserves primary/foreign/composite key alignment under `--mask` (`lucille.cobol.api.mask_rows`, key derived from `--seed`), settles unique primary and alternate keys without breaking links, and reports `IBM-037` variant characters.
  * `cli.py` writes raw data files (named by `load_from` else dataset), `readable/<name>.csv`, and `README.md` with `MARKER`, sanitized AI scenario provenance when `--ai` ran (`_ai_section`, `_safe_md` escaping `\`, `<`, `>`, `|`, `[`, `]`, `` ` ``, and `_redact_masked_scenarios` replacing masked PII values with `(masked)` under `--mask`), key-link provenance (`_link_place`), and collision-free z/OS FTP upload blocks (GDGs uploaded as `BASE(+1)`, unloaded KSDS given `<dataset>.FLAT`), and emits an `ai` summary block in JSON and text output when `--ai` is enabled.
* Known limits: no COMMAREA-carried keys, CICS-only layouts, DB2/IMS data, variable-length records, or `lu ask` routing.
* Tests: `tests/workspace/testdata/test_testdata.py`, `tests/workspace/testdata/test_testdata_ai.py`, `tests/workspace/testdata/test_match.py`, `tests/workspace/test_testdata_mask.py`, `tests/scan/test_scan_testdata_cics.py`, and `tests/cli/test_e2e_commands.py`.

## `lu bench` (`src/lucille/workspace/bench/`)

Zero-network, read-only offline self-benchmark for enterprise checkouts using Python stdlib + `lucille.scan.api`, `lucille.core.source_io`, `lucille.workspace.agent`, and `lucille.workspace.floorplan`. Uses temporary scratch dirs unless `--keep-db` or `--floorplan` is passed.

* `model.py`: `SCHEMA_VERSION` (1), `BenchOptions`, `BenchReport`, and typed metrics dataclasses (`ColdScanMetrics`, `IncrementalProbe`, `QueryProbe`, `InventorySummary`, `ResolutionSummary`, `MissingTarget`, `EstateSnapshot`).
* `metrics.py`: `PhaseTimer` wrapping `lucille.scan.api.ProgressLine`, single-pass line/byte/encoding stats (`detect_encoding`, EBCDIC `decode_source`, extensionless count), and stdlib `peak_rss_mb()` (`GetProcessMemoryInfo` on Windows; `resource.getrusage` on POSIX).
* `diagnose.py`: per-language parse health, `classify_error`, resolution summaries, top unresolved targets by fan-out, estate snapshot, and recommendations.
* `runner.py`: `run_benchmark(options)` — 4 stages: cold scan, non-destructive incremental probes (`noop`, `single_program`, `hot_copybook`), query/map probes (`entry_points`, `call_tree`, plus `program_brief`, `impact_of_change`, `floorplan_build` unless `--quick`), and diagnosis.
* `redact.py`: `redact_report(report)` anonymizing paths, member/paragraph names, diagnostic samples, and artifact paths (`--redact`).
* `render.py` & `cli.py`: `text`, `markdown`, and `json` renderers and CLI entry point (`lucille.workspace.api.bench_main`).
* Tests: `tests/workspace/bench/` (`test_bench_runner.py`, `test_bench_redact.py`, `test_bench_cli.py`, `test_bench_metrics.py`), `tests/cli/test_controller.py`, and `tests/cli/test_e2e_commands.py`.
