---
type: Module
title: Repository scan (connections database)
description: lucille.scan -- single-pass repository scanner that extracts cross-language connections, entry points, metrics, lint findings, stored COBOL results, and dataflow relations into SQLite or PostgreSQL.
tags: [scan, connections, sqlite, postgres, calls, includes, executes, datasets, sql, ims, rexx, incremental, metrics, relations]
timestamp: 2026-12-19T00:00:00Z
---

# Repository scan (`src/lucille/scan/`)

Answers "what connects to what" across a whole checkout (COBOL, copybooks, JCL, PL/I, HLASM, REXX, and definitions) and stores the result in SQLite (`./.lucille/lucille-connections.db`, zero core dependencies) or optional PostgreSQL (`lucille[postgres]`).

## Which file?

| Topic | File | Modules |
|---|---|---|
| Discovery, per-language extractors, connection types, resolution, IBM system names, extraction edge cases | [extraction.md](extraction.md) | `discover.py`, `cobol*.py`, `pl1.py`, `asm.py`, `rexx.py`, `defs.py`, `jcl*.py`, `nearest.py`, `datasets.py`, `resolve.py`, `systems.py`, `rules.py`, `traits.py` |
| Database schema (v12), incremental scans (`EXTRACT_VERSION` = 35), parallel workers (extraction `iter_isolated` reader threads; the fill commands share the worker budget), logging/heartbeat/trace & leading `/*` JES-card PROC scan (`tests/scan/test_issue_203.py`), lock, stored results, PostgreSQL backend | [storage-and-incremental.md](storage-and-incremental.md) | `store.py`, `db.py`, `runner.py`, `context.py`, `progress.py`, `cli.py`, `timing.py`, `lock.py`, `results.py` |
| Entry points, call trees, metrics, lint/unused findings, derived `data_relations`, shared `testdata/`, test index (`tests/scan/test_bug_hunt_1223_scan.py`, `tests/scan/test_wave2_scan_fixes.py`, `tests/scan/test_scan_analyzer_dedup.py` — one analyzer run per unit through `extract_program`) | [flows-metrics-relations.md](flows-metrics-relations.md) | `entry_points.py`, `call_tree.py`, `flows.py`, `map_cli.py`, `measures.py`, `metrics.py`, `mock_results.py`, `summaries.py`, `findings.py`, `reachability.py`, `metrics_cli.py`, `relations.py`, `testdata/` |
| Allocation-heavy passes with the cyclic collector off (`gc.no_gc`) | [flows-metrics-relations.md](flows-metrics-relations.md) | `gc.py` |

## CLI commands

`[scan] exclude = ["archive"]` in the project config excludes literal paths
relative to the scan root, including directory descendants, from discovery
and the result-fill subprocesses. Incremental scans drop excluded files.

`scan_is_current` checks the recorded repository, schema, extractor, source
and auxiliary stamps, then uses the incremental scanner's content and
dependency checks. A caller requiring stored results only reuses a scan whose
result fill recorded completion; older scans without the marker are refreshed.
Its optional debug callback reports timings for each check; discovery is
included in the metadata check, and input preparation also reports the
included file reading, preprocessor and JCL indexing costs. The discovered
sources are reused for the content and dependency checks.
Incremental reuse and `scan_is_current` are disabled when any applicable
preprocessor hook has undeclared inputs or a declared dependency that is not a
regular file or may be imported Python code; a FIFO's changing contents cannot
be safely fingerprinted, and imported modules can retain old state.
During a floorplan build, JCL decoded while preparing the scan is eligible for
the processed-text cache, shared with the floorplan batch model.

When deriving data relations, field-flow evidence is collected only for
store-name pairs the relations can use. The field-flow table is streamed once
and irrelevant pairs are discarded rather than kept in memory. Relations are
derived only once: candidate scopes are captured during derivation and the
relations that match resolved evidence are patched afterwards
(confidence 0.85 → 0.9, `detail["field_evidence"]`).

```text
lu scan [<repo>] [--db FILE|URL] [--incremental] [--jobs N] [--suffix-only] [--no-results]
                 [--no-progress] [-v|-vv|-vvv|--debug|--trace] [--heartbeat SECONDS] [--log-file FILE]
lu entry-points [--db FILE|URL] [--repo DIR] [--kind K]... [--format text|json]
lu call-tree NAME... | --all [--kind K]... [--db FILE|URL] [--repo DIR] [--depth N] [--summary] [--format text|json]
lu metrics [NAME... | --unreachable] [--by risk|blast|complexity|tokens|fan-in|dead|lint] [--top N] [--min N] [--fields]
           [--db FILE|URL] [--repo DIR] [--format text|json]
```

* Exit codes: `lu scan` exits `0` when the database and all derived sections are written (parse failures are recorded per file, not fatal), `1` when stored results, entry points, metrics, or data relations failed to store (`cli._incomplete`) or `[wrappers]` config failed, and `2` for usage errors (e.g. `--db ""`, bad `--log-file`, directory as `--db`, symlink loops) or unwritable database.
* Without `--db`, default path is `./.lucille/lucille-connections.db` (`lucille.core.workdir.default_db` migrates a legacy root database first; `workdir.ensure_dir` maintains `.lucille/.gitignore`).

## Layering and public API (`lucille.scan.api`)

`lucille.scan` sits above `cobol` and below `mock` / `workspace` (`cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core`). It reads languages only via `lucille.<lang>.api` (and `lucille.cobol.ast` for `parse_exec_sql`).

Other packages reach `lucille.scan` only through `lucille.scan` or `lucille.scan.api` (enforced by `scan-public` in `.importlinter`):

* Scanning & discovery: `scan_repository`, `main`, `ProgressLine`, `discover`, `Source`, `find_suites`, `Connection`, `ScannedFile`, `ScanSummary`, `CONNECTION_TYPES`, `RESOLUTIONS`.
* Database & snapshots: `connect_database`, `db_exists`, `read_snapshot`, `guarded_read`, `open_metrics_database`, `stale_files`.
* Entry points & call trees: `load_graph`, `ScanGraph`, `find_entry_points`, `EntryPoint`, `ims_regions`, `ImsRegion`, `IMS_ONLINE_REGIONS`, `IMS_BATCH_REGIONS`, `build_tree`, `CallTree`, `Node`, `entry_points_main`, `call_tree_main`, `entry_points_reaching`, `metrics_main`.
* Dataflow lineage: `DataRelation`, `LineageNode`, `StoreLineage`, `RelationFile`, `RelationConn`, `derive_relations`, `load_relations`, `list_stores`, `lineage_from_relations`, `query_lineage`, `segment_stores`.
* Cohesive test data (shared by `lu testdata` and `lu mock app init`): `load_testdata_plan`, `build_testdata`, `match_testdata_keys`, `MockDataError`, `program_records`, `TestdataAlternatePath`.
