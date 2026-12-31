---
type: Topic
title: Scan storage, incremental scans, parallel workers, stored results, and PostgreSQL
description: lucille.scan storage & execution -- SQLite schema v13, runtime_stats ingestion, incremental context fingerprinting, isolated worker pool, locking/logging/heartbeat, stored COBOL results, and PostgreSQL backend.
tags: [scan, schema, sqlite, postgres, incremental, parallel, lock, timing, results, runtime-stats]
timestamp: 2026-12-31T00:00:00Z
---

# Storage, incremental scans, workers, stored results, and PostgreSQL

## Schema (`PRAGMA user_version = 13`)

Stored in SQLite `PRAGMA user_version` (and `schema_meta` on PostgreSQL). Any schema mismatch triggers an incremental fallback to full rebuild.

* `scans(id, repo_root, mode, started_at, finished_at, lucille_version, detail_json)` — rebuild keeps one row; incremental appends one. `detail_json` records `reused`/`extracted`/`deleted`, `requested`/`fallback`, `extract_version`, `run_id` (`relations.RUN_ID`), `results_stored`, `runtime_stats`, `wrappers_error`, `results_error`, and `relations_error`. `store.load_previous` preserves `scans` history across schema upgrades.
* `files(id, path, language, kind, name, sha256, mtime, parse_status, error, names_json, defines_json, context, extract_json, traits_json)` — `parse_status`: `ok`, `partial`, `error`, `not_parsed`. A file whose read/stat failed or whose preprocessor hook failed is stored with no `sha256` so the next scan re-extracts it.
* `connections(id, source_file_id, source_name, source_kind, type, target_name, target_kind, target_file_id, resolution, confidence, line, detail_json, derived)` — indexed on `source_file_id`, `target_file_id`, `target_name`, `type`.
* `connections_all` (view) — forward rows (`inverse = 0`) plus computed inverses (`called_by`, `included_by`, `executed_by`, `main_program`, `inverse = 1`); never stored.
* `copy_members(sha256, members_json)` — cached nested copybook member lists keyed by content hash + version/format tag (`runner._copy_members_tag` / `runner._members_tag`, including `free_form`/`debug_lines` when set).
* `entry_points`, `flow_nodes`, view `entry_point_members` — stored entry points and flattened call trees (`flows.py`).
* `business_rules`, `program_metrics` — plain-language rules and cyclomatic complexity per COBOL program (`rules.py`).
* `file_metrics`, `program_code`, `field_metrics`, `dataset_metrics`, `dataset_touches`, `mock_needs`, `test_status`, `risk`, `summaries`, view `program_overview` — precomputed metrics (`metrics.py`).
* `lint_findings`, `unused_code` — stored default-config COBOL/JCL lint findings and unused code (`findings.py`).
* `file_results`, `data_items`, `field_flows`, `scope_files` (with compressed `core` & `heavy` JSON), `scope_names`, `field_declarations`, `field_references`, `statements`, `statement_operands`, `program_dd_uses` — stored COBOL analyzer results (`results.py`, `workspace/agent/scope_store.py`).
* `data_relations` — derived directed store-to-store dataflow lineage (`relations.py`).
* `runtime_stats(name, kind, executions, avg_ms, cpu_ms, last_run, period_days, dynamic_targets, source)` (`PRIMARY KEY (name, kind)`) — imported production execution telemetry (`runtime_stats.py`) loaded via `lu scan --import-stats PATH` (CSV or JSON: SMF, CICS, JCL, DB2). `load_runtime_stats_file` normalizes names/kinds (`program`, `transaction`, `job`, `table`, `dataset`), rejects negative counts or malformed input (`ValueError`, CLI exit 2), and aggregates duplicate `(name, kind)` rows (summing `executions`/`cpu_ms`, weighted `avg_ms`, latest `last_run`, unioning `dynamic_targets`). `write_runtime_stats` and `read_runtime_stats` work on both SQLite and PostgreSQL.

## Incremental scans (`context.py`, `runner.py`)

`--incremental` reuses stored extractions whenever `sha256`, discovered `language`/`kind`, and `context` match, then re-runs resolution, dataset join, flows, metrics, and relations over the whole scan so incremental output equals a clean rebuild. When `--incremental` runs without `--import-stats`, `results.carry` (SQLite) and `results.carry_postgres` (PostgreSQL, including `_CARRY_SNAPSHOT_TABLES` in the in-schema fallback) carry existing `runtime_stats` forward; supplying `--import-stats` replaces them, and a non-incremental rebuild without `--import-stats` starts clean.

* Every `context` starts with `runner.EXTRACT_VERSION` (currently `36` — bump whenever an extractor's output changes for the same input).
* **COBOL context**: hashes every candidate file for each `COPY`/`EXEC SQL INCLUDE` in search order (`runner._copybook_dirs` honours configured `[cobol.project] copybook_path` order via `_configured_copybook_paths` before remaining discovered folders, falling back to `nearest_dirs` when unconfigured; following nested copies via `CopybookFiles.nested` / `context.members(..., free_form=, debug_lines=)`; shadowing farther namesakes via `lucille.cobol.api.shadows_namesakes` unless escaping symlinks, library-qualified `COPY X OF LIB`, or `COPY ... REPLACING` marks apply), plus `[cobol]` settings (`copybook_path`, `source_format`, `define`, `debug_lines`, `wrappers_tag`). Copybooks themselves include `free_form`/`debug_lines` in their incremental context, and `context._files_in` / `_subdirs` catch `OSError` per entry so a single symlink loop never drops sibling copybooks from `CopybookFiles._index`. Memoizes canonical path resolution per fingerprint (`CopybookFiles._memo`) and re-verifies before reading (`CopybookFiles._read`).
* **JCL context**: fingerprints each looked-up PROC (nearest scanned member, configured `proc_path`, `$JCL_PROCLIB_PATH`), `INCLUDE` members (`inc:`), and attached control members (`ctl:NAME`).
* **Assembler context**: fingerprints every file in checkout macro folders and `$HLASM_MACLIB_PATH`.
* **Preprocessors**: appends `|pp=<fingerprint>` (`lucille.core.preprocessors.fingerprint` per folder, including nested `lucille.toml`); copybook hashes fold their preprocessor fingerprint (`context.content_sha`). Hook failures mark `!failed` and skip caching so the next scan retries.

## Parallel extraction, locking, logging, and heartbeat

* **Workers (`runner._extract`)**: uses `lucille.core.isolated.iter_isolated` (`--jobs`, default CPUs max 16) when `>= PARALLEL_MIN` (64) files or large files (`PARALLEL_MIN_BYTES` = 256 KiB) or timeouts apply. Largest files are dispatched first; workers warm up copybook lookup caches (`lucille.cobol.api.cached_copybook_lookups`) and respect `[cobol.limits]` max file size / `DEFAULT_WORKER_TIMEOUT` (600 s). A crashed worker fails only its current file (no hash stored); repeated startup failures fall back to in-process extraction.
* **Locking (`lock.py`)**: `lucille.scan.lock.held(db)` takes an exclusive OS lock on `<db>.lock` (`fcntl.flock` / `msvcrt.locking`) for SQLite databases (not PostgreSQL), closes inherited FDs on fork (`os.register_at_fork`), sweeps dead `<db>.<8 chars>.tmp` leftovers, and refuses databases named `*.lock` (exit 2). Ctrl+C/SIGTERM/SIGHUP cleans up temps (`lucille.core.interrupt`) and kills active `results.fill` child process groups/trees (`_stop_all`).
* **Timing, logging, and heartbeat (`timing.py`, `cli.py`, `progress.py`)**:
  * `ProgressLine` renders weighted stderr progress (extraction 84%, disabled via `--no-progress`).
  * `-v` logs phase timings, top-10 slowest files, and preprocessor stats (including timeout counts); `-vv`/`--debug` logs per-file timings and DEBUG records; `-vvv`/`--trace` (`lucille.core.tracing.TRACE`) logs active preprocessors and timeout, per-file stage transitions (`reading` / `read ... kind=...`, `preprocessing` -> `parsing` -> `extracted` / `finished`), control-member / configured-PROC / copybook reads, preprocessor calls/cache hits, and thread stacks. `timing.flush()` flushes handlers before slow calls, before `fork()` (alongside `preprocessors.stop_idle_runners()`), before spawning `results.fill` commands, and after each heartbeat.
  * `Heartbeat` logs `still working` + up to 8 active items every `--heartbeat` seconds (default 30, `0` disables), covering JCL prepare/classify/`proc_name`, control members, configured external PROCs, copybook nested-COPY scans (`context.py`), file extraction, and running `results.fill` subprocesses. Worker failures/timeouts log immediately as warnings when received.
  * `--log-file` atomically creates a 0600 file via `os.replace` and refuses DB/sidecar/SQLite/directory/non-`.log`/config/symlink-loop/repo-linked targets (exit 2). `runner._resolve_db_path` converts `--db` symlink loops to `OSError(ELOOP)` (exit 2).
* **Benchmarks**: `tools/scan_bench.py` benchmarks `full`, `noop`, `copybook`, and `program` scenarios in an isolated `--work` copy and diffs output databases (`tests/tools/test_scan_bench.py`).

## Stored COBOL results (`results.py`)

Unless `--no-results` is given, `lu scan` populates `file_results`, `data_items`, `field_flows`, and `scope_*` tables so downstream questions (`reach`, `copybook-impact`, `change-scope`, `find-statements`, `dataset-users`, `jobs-running`, `callers-of`, `where-from`, `lu testdata`) skip re-parsing:

* `results.fill(root, db, run_id)` runs `reach --all-paths --store-only` and `change-scope` in parallel (passing copybook dirs via `--copybook-path=DIR`, or a temp `--config=FILE` past `_COPYBOOK_ARGV_LIMIT` = 8192 chars, plus `LUCILLE_ITEM_TIMEOUT`, `LUCILLE_SCAN_FILL=1`, and `LUCILLE_CHILD_LOG`, logging start/finish via `_label(command)`), followed by `copybook-impact` (reusing `change-scope`'s synced call-graph parts).
* `change-scope` streams scope rows as workers finish (`scope_store._Streamed`); `write_tables` populates `data_items`/`field_flows` (dropping/rebuilding indexes for > 50 files) and re-derives `data_relations` in the same transaction (`BEGIN IMMEDIATE` on SQLite), aborting cleanly if another scan superseded `run_id` (`_SUPERSEDED`).
* On fill timeout (`FILL_TIMEOUT`), `_kill_group` kills the child process group/tree and reports its last logged line (`_last_logged` via `os.pread` on POSIX or independent handle on temp file on Windows). `_is_expected_fill_exit` treats `change-scope` exit 1 as expected when stderr is empty or contains only non-fatal `[preprocess]` timeout/fallback warnings (`_only_non_fatal_change_scope_stderr`). A failed or interrupted fill records `results_error` in `scans.detail_json` so readers re-scan.
* `store.write_database` builds a temp SQLite DB with `journal_mode=MEMORY`, `synchronous=OFF`, writes imported `runtime_stats` when provided, carries up to 2 newest `file_results` per file/namespace and unchanged `data_items`/`field_flows`/`scope_*` (plus `runtime_stats` on incremental scans without `--import-stats`) via `results.carry`, builds `DEFERRED_INDEXES`, fsyncs, and atomically renames over `<db>` (no WAL to avoid stale `-wal` corruption across replace).

## PostgreSQL backend (`db.py`, `store.py`)

Optional `[postgres]` extra (`psycopg[binary]>=3.1`). Resolved via `lucille.core.db.resolve_db`: `--db postgresql://...` > `LUCILLE_DB_URL` > `[scan] db` (relative to `lucille.toml`) > `.lucille/lucille-connections.db`. Missing extra raises `PostgresUnavailableError` (exit 2).

* `lucille.scan.db` (`connect_database`, `db_exists` on `lucille.scan.api`) delegates to `lucille.core.db.open_postgres` (bounded lock timeout, scrubbed secrets, `read_snapshot` `REPEATABLE READ READ ONLY` for readers, `guarded_read` savepoints for optional tables). Passwords are redacted via `redact_db_url` and passed to fill subprocesses via `PGPASSWORD` (`split_db_password`), never argv.
* **Atomic write (`store._write_postgres`)**: populates a staging schema, carries prior results and `runtime_stats` (`results.carry_postgres`), builds deferred indexes, derives `data_relations`, and swaps tables/views into the target schema via `ALTER TABLE/VIEW ... SET SCHEMA` in one transaction (falling back to `CREATE TEMP TABLE ... ON COMMIT DROP` in-schema swap via `_CARRY_SNAPSHOT_TABLES` when `CREATE SCHEMA` privilege is absent).
* **Foreign-schema guard (`store.check_postgres_target`)**: refuses (`ForeignTablesError`) any target schema lacking a `schema_meta` **base table** that already contains a Lucille table or view name (`list_tables`/`list_relations`).
* **Dialect parity**: `schema_meta` replaces `PRAGMA user_version`, `INTEGER` maps to `BIGINT`, `"offset"` is quoted, `file_results.seq` orders recency, and `reachability._reached_file_ids_postgres` uses `WITH RECURSIVE ... AS MATERIALIZED`.
