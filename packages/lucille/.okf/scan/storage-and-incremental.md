---
type: Topic
title: Scan storage, incremental scans, parallel workers, stored results, and PostgreSQL
description: lucille.scan storage & execution -- SQLite schema v13, incremental context fingerprinting and derived-stage input fingerprints, isolated worker pool, locking/logging/heartbeat, stored COBOL results, and PostgreSQL backend.
tags: [scan, schema, sqlite, postgres, incremental, parallel, lock, timing, results]
timestamp: 2026-12-19T00:00:00Z
---

# Storage, incremental scans, workers, stored results, and PostgreSQL

## Schema (`PRAGMA user_version = 13`)

Stored in SQLite `PRAGMA user_version` (and `schema_meta` on PostgreSQL). Any schema mismatch triggers an incremental fallback to full rebuild.

* `scans(id, repo_root, mode, started_at, finished_at, lucille_version, detail_json)` — rebuild keeps one row; incremental appends one. `detail_json` records `reused`/`extracted`/`deleted`, `requested`/`fallback`, `extract_version`, `run_id` (`relations.RUN_ID`), `wrappers_error`, `results_error`, `relations_error`, and `derived_fingerprints` (input fingerprints of the flows/metrics/relations stages, `derived.py`). `store.load_previous` preserves `scans` history across schema upgrades.
* `files(id, path, language, kind, name, sha256, mtime, parse_status, error, names_json, defines_json, context, extract_json, traits_json)` — `parse_status`: `ok`, `partial`, `error`, `not_parsed`. A file whose read/stat failed or whose preprocessor hook failed is stored with no `sha256` so the next scan re-extracts it.
* `connections(id, source_file_id, source_name, source_kind, type, target_name, target_kind, target_file_id, resolution, confidence, line, detail_json, derived)` — indexed on `source_file_id`, `target_file_id`, `target_name`, `type`.
* `connections_all` (view) — forward rows (`inverse = 0`) plus computed inverses (`called_by`, `included_by`, `executed_by`, `main_program`, `inverse = 1`); never stored.
* `copy_members(sha256, members_json)` — cached nested copybook member lists keyed by content hash + version tag (`runner._members_tag`).
* `entry_points`, `flow_nodes`, view `entry_point_members` — stored entry points and flattened call trees (`flows.py`).
* `business_rules`, `program_metrics` — plain-language rules and cyclomatic complexity per COBOL program (`rules.py`).
* `file_metrics`, `program_code`, `field_metrics`, `dataset_metrics`, `dataset_touches`, `mock_needs`, `test_status`, `risk`, `summaries`, view `program_overview` — precomputed metrics (`metrics.py`).
* `lint_findings`, `unused_code` — stored default-config COBOL/JCL lint findings and unused code (`findings.py`).
* `file_results`, `data_items`, `field_flows`, `scope_files` (with compressed `core` & `heavy` JSON), `scope_names`, `field_declarations`, `field_references`, `statements`, `statement_operands`, `program_dd_uses` — stored COBOL analyzer results (`results.py`, `workspace/agent/scope_store.py`).
* `data_relations` — derived directed store-to-store dataflow lineage (`relations.py`).
* `file_facts(file_id, sha256, extract_version, facts_version, payload)` — per-file COBOL facts derived during extraction (`cobol/analysis/file_facts.py`).

## Incremental scans (`context.py`, `runner.py`)

`--incremental` reuses stored extractions whenever `sha256`, discovered `language`/`kind`, and `context` match, then re-runs resolution and the dataset join over the whole scan. The flows, metrics, and relations stages are pure functions of the inserted `files`/`connections` (relations also of the carried `field_flows`; metrics also of the suite/artifact files on disk), so `derived.py` fingerprints those inputs — recorded in the scan's `detail_json` under `derived_fingerprints`, with a `DERIVED_VERSION` — and, when the fingerprint still matches the previous scan's (SQLite only, same schema version), carries the previous rows via ATTACH (`flows.carry_flows`, `metrics.carry_metrics`, `relations.carry_relations`, generic remap in `derived.carry_table`) instead of re-deriving. Any carry failure falls back to recompute. PostgreSQL always recomputes. Incremental output still equals a clean rebuild.

* Every `context` starts with `runner.EXTRACT_VERSION` (currently `35` — bump whenever an extractor's output changes for the same input).
* **COBOL context**: hashes every candidate file for each `COPY`/`EXEC SQL INCLUDE` in search order (following nested copies; shadowing farther namesakes via `lucille.cobol.api.shadows_namesakes` unless escaping symlinks, library-qualified `COPY X OF LIB`, or `COPY ... REPLACING` marks apply), plus `[cobol]` settings (`copybook_path`, `source_format`, `define`, `debug_lines`, `wrappers_tag`). Memoizes canonical path resolution per fingerprint (`CopybookFiles._memo`) and re-verifies before reading (`CopybookFiles._read`). `CopybookFiles._resolved` calls `os.path.realpath` directly (what `Path.resolve` wraps in 3.15) and wraps the result in `Path`: same paths, ~0.04s saved on the 2,346 distinct paths a full pass resolves.
* **JCL context**: fingerprints each looked-up PROC (nearest scanned member, configured `proc_path`, `$JCL_PROCLIB_PATH`), `INCLUDE` members (`inc:`), and attached control members (`ctl:NAME`).
* **Assembler context**: fingerprints every file in checkout macro folders and `$HLASM_MACLIB_PATH`.
* **Preprocessors**: appends `|pp=<fingerprint>` (`lucille.core.preprocessors.fingerprint` per folder, including nested `lucille.toml`); copybook hashes fold their preprocessor fingerprint (`context.content_sha`). Hook failures mark `!failed` and skip caching so the next scan retries. `_note_preprocessors` memoizes the fingerprint per folder in `_Context.preprocess_by_dir`, so a folder's thousands of files pay for the lookup once. `CopybookFiles.__init__` computes the fingerprint once per folder too and passes it to `content_sha(path, sha, tag)`: 2,324 copybooks in one folder stamped the same config, module and dependency 2,324 times (6,972 `_stamp` calls → 90, init 1.55s → 0.58s).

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
* `change-scope` streams scope rows as workers finish (`scope_store._Streamed`); `write_tables` populates `data_items`/`field_flows` (dropping/rebuilding indexes for > 50 files) and, when `derive_relations` is set, derives `data_relations` in the same transaction (`BEGIN IMMEDIATE` on SQLite), aborting cleanly if another scan superseded `run_id` (`_SUPERSEDED`). A scan that stores its results derives the relations exactly once, here with the field flows, and `store.write_database(..., store_results=True)` writes the database without them, marked pending (`relations.mark_relations_pending`); a scan that does not store results derives them in `store._add_relations`. `_insert_table_rows` passes one `seen` memo to `_stamps_current` for the whole pass: every stored result carries the same copybook folders, so a pass over a thousand programs would otherwise stamp each folder a thousand times.
* `ScopeDatabase.write` collects every file's rows of one call into a `_Batch` and inserts them with one `executemany` per table. On SQLite the ids of `scope_files` and `statements` are assigned in Python, one past the table's highest, instead of one `INSERT ... RETURNING` per row (a cold scan of 1,000 programs writes 200,000 statements); PostgreSQL keeps `insert_returning_id`. A file already in `scope_files` has its rows deleted first, as before.
* On fill timeout (`FILL_TIMEOUT`), `_kill_group` kills the child process group/tree and reports its last logged line (`_last_logged` via `os.pread` on POSIX or independent handle on temp file on Windows). A failed or interrupted fill records `results_error` in `scans.detail_json` so readers re-scan.
* `store.write_database` builds a temp SQLite DB with `journal_mode=MEMORY`, `synchronous=OFF`, carries up to 2 newest `file_results` per file/namespace and unchanged `data_items`/`field_flows`/`scope_*` rows via `results.carry`, builds `DEFERRED_INDEXES`, fsyncs, and atomically renames over `<db>` (no WAL to avoid stale `-wal` corruption across replace).

## PostgreSQL backend (`db.py`, `store.py`)

Optional `[postgres]` extra (`psycopg[binary]>=3.1`). Resolved via `lucille.core.db.resolve_db`: `--db postgresql://...` > `LUCILLE_DB_URL` > `[scan] db` (relative to `lucille.toml`) > `.lucille/lucille-connections.db`. Missing extra raises `PostgresUnavailableError` (exit 2).

* `lucille.scan.db` (`connect_database`, `db_exists` on `lucille.scan.api`) delegates to `lucille.core.db.open_postgres` (bounded lock timeout, scrubbed secrets, `read_snapshot` `REPEATABLE READ READ ONLY` for readers, `guarded_read` savepoints for optional tables). Passwords are redacted via `redact_db_url` and passed to fill subprocesses via `PGPASSWORD` (`split_db_password`), never argv.
* **Atomic write (`store._write_postgres`)**: populates a staging schema, carries prior results (`results.carry_postgres`), builds deferred indexes, derives `data_relations` (or marks them pending when results are stored, as `store._write_sqlite` does), and swaps tables/views into the target schema via `ALTER TABLE/VIEW ... SET SCHEMA` in one transaction (falling back to `CREATE TEMP TABLE ... ON COMMIT DROP` in-schema swap when `CREATE SCHEMA` privilege is absent).
* **Foreign-schema guard (`store.check_postgres_target`)**: refuses (`ForeignTablesError`) any target schema lacking a `schema_meta` **base table** that already contains a Lucille table or view name (`list_tables`/`list_relations`).
* **Dialect parity**: `schema_meta` replaces `PRAGMA user_version`, `INTEGER` maps to `BIGINT`, `"offset"` is quoted, `file_results.seq` orders recency, and `reachability._reached_file_ids_postgres` uses `WITH RECURSIVE ... AS MATERIALIZED`.
