---
type: Module
title: Batch Parsing
description: Many files at once — parse_files() / parse_files_with_copybooks() (batch.py) return ParseResults; scan_files() / cross_file_clone_groups() (portfolio.py) run analyzers inside workers and return report dicts; per-file limits (_file_limits.py) and incremental FactsCache (_facts_cache.py).
tags: [batch, parallel, process-pool, copybook, scan, clones, cache]
timestamp: 2026-12-19T00:00:00Z
---

# Batch Parsing

Two modules parse many COBOL files (500–5,000+) without the caller managing a
process pool or per-file error handling:

| Module | Entry points | Returns | Use when |
|--------|--------------|---------|----------|
| `src/lucille/cobol/batch.py` | `parse_files`, `parse_files_with_copybooks` | `list[BatchResult]` (full `ParseResult` + AST per file) | caller needs the ASTs |
| `src/lucille/cobol/portfolio.py` | `scan_files`, `scan_one`, `store_reports`, `cross_file_clone_groups` | `ScanReport` of JSON-shaped analyzer dicts | portfolio grading (`lu cobol analyze --tree`) |
| `src/lucille/cobol/_file_limits.py` | re-exports `lucille.core.isolated` limits & `run_with_timeouts` | — | per-file byte caps and timeouts |
| `src/lucille/cobol/_facts_cache.py` | `FactsCache`, `stamp`, `stamp_holds`, `directory_stamps`, `reusing_connections`, `batched_writes` | — | incremental disk / SQLite / PostgreSQL cache |

`parse_files`, `parse_files_with_copybooks`, `BatchResult`, `scan_files`,
`ScanOptions`, `ScanReport`, and `cross_file_clone_groups` are re-exported from
`lucille.cobol` (`scan_one` is not). Shared rules: **one poisoned file never
aborts the batch**, and **every worker function is module-level** (no
lambdas/closures) so Windows spawn multiprocessing can pickle it.

## Public API (`batch.py`)

```python
from lucille.cobol.batch import parse_files, parse_files_with_copybooks, BatchResult

results: list[BatchResult] = parse_files(["a.cbl", "b.cbl"], workers=4)
results = parse_files_with_copybooks(files, copybook_paths=["/path/to/cpy"])
```

Both return results **in input order** and perform file I/O inside workers (no
large source strings pickled). Pool workers keep copybook lookups cached for
their lifetime (`_fs_memo.keep_for_worker`, see
[preprocessing.md](preprocessing.md)). `encoding=None` auto-detects encoding via
`read_program_source`; lossy decodes append warnings (`errors="strict"` turns
them into `read_error`). `debug_lines=True` compiles fixed-format column-7 `D`
lines as code (propagated into expansion too).

* **`parse_files(paths, workers=None, error_recovery=COLLECT_ALL,
  dialect=IBM_ENTERPRISE, encoding=None, errors="replace", *,
  enable_profiling=False, top_n=50, prof_output=None, debug_lines=False,
  timeout_seconds=None, max_file_bytes=None)`:**
  `workers=None` uses `os.cpu_count()`; `workers <= 0` raises `ValueError`.
  `timeout_seconds=None` inherits `$LUCILLE_ITEM_TIMEOUT`
  (`lucille.core.isolated.inherited_timeout`, set by `lu scan`). With
  `workers=1` and no timeout, runs sequentially in-process reusing one
  module-level `CobolParser` (`_get_reusable_parser`); otherwise uses
  `lucille.core.isolated.map_isolated` (one file at a time so a dead worker
  costs only its file). The old `executor` parameter was removed in 2.0.0.
* **`parse_files_with_copybooks(paths, copybook_paths, workers=None,
  error_recovery=..., dialect=..., encoding=None, errors="replace",
  max_nesting_depth=100, copybook_cache_size=1024, enable_profiling=False,
  top_n=50, prof_output=None, debug_lines=False, timeout_seconds=None,
  max_file_bytes=None)`:**
  Runs sequentially in-process unless `timeout_seconds` is set (`_CopybookState`
  from picklable `_CopybookJob`; per-file body `_parse_one_with_copybooks`),
  reusing one `PathResolver` and one `CobolParser` plus the expander's LRU file
  cache. Expands with `validate_content=False`, `process_conditionals=True`,
  `preserve_source_locations=True`, `source_file=<path>`, and `debug_lines`.
  Attaches the same artifacts as `parse_cobol_with_expansion`:
  `result.expansion_source_map`, `result.expansion_copybooks` (every opened
  member, including wrapper-only copybooks stamped by caches), merged
  deduplicated `statistics.warnings`, and `warn_dropped_debug_lines`.

**`BatchResult`** (dataclass subclassing `lucille.core.frontend.BatchResult`):
`path: Path`, `result: ParseResult | None`, `read_error: str | None` (plain
pickle-safe `str`), `profiling: ProfilingResult | None`, `copybook_error: str |
None` (`"<ExcType>: <message>"` when expansion failed and fell back to
unexpanded parse).

**Profiling:** `enable_profiling=True` populates `BatchResult.profiling` (top
`top_n` functions). `prof_output=DIR` (must be a directory; ending in `.prof`
raises `ValueError`; created if absent) writes `DIR/<stem>.prof`, disambiguating
colliding stems case-insensitively as `<stem>-2.prof`, … (`_prof_file_names`);
`profiling.prof_file` records each file's path.

## Per-file fault isolation

Each per-file failure becomes `BatchResult(result=None, read_error=...)` rather
than aborting the batch:

* **File read:** `OSError` and `ValueError` (including `UnicodeDecodeError`
  under `errors="strict"`).
* **Parse exception:** `read_error = "parse error: <ExcType>: <message>"`. Any
  read warnings (lossy decode, unseparated EBCDIC records) are appended as
  `"; reading the file warned: ..."`, and the copybook path preserves
  `copybook_error` (`_parse_failure`).
* **Copybook expansion failure:** degrades rather than failing — parses raw
  unexpanded source, logs a warning, sets `BatchResult.copybook_error`, and
  appends a warning to `result.warnings` so callers know every COPY went
  unexpanded (keeping CALL edges and PROGRAM-ID visible for `codebase-graph` /
  `copybook-impact`). `process_conditionals=True` avoids failing on COPYs inside
  inactive `>>IF` branches. IBM stand-ins (`DFHAID`, `DFHBMSCA`) are appended
  last via `with_system_copybooks()` when `copybook_paths` is non-empty.
  `skip_missing_copybooks=True` (default `False`; used by `CodebaseGraphBuilder`
  and `CallInterfaceChecker`) leaves only missing user members unexpanded with
  warnings, reserving `copybook_error` for circular COPYs or limits.

Pinned by `tests/cobol/integration/test_batch_coverage_gaps.py`
(`TestParseFilesWithCopybooksParseException`,
`TestParseFilesWithCopybooksDecodeError`, `TestParseExceptionKeepsReadWarnings`).

## Per-file resource limits

Opt-in caps (`None` by default) live in `src/lucille/core/isolated.py`
(re-exported by `src/lucille/cobol/_file_limits.py`) and are accepted by
`parse_files`, `parse_files_with_copybooks`, and `ScanOptions`:

| Limit | Checked | Failure string (`read_error` / `FileScan.error`) |
|-------|---------|--------------------------------------------------|
| `max_file_bytes: int \| None` | `os.stat` before opening (`oversize_reason`; copybooks unchecked) | `"skipped: file is N bytes, over the max_file_bytes limit of M"` |
| `timeout_seconds: float \| None` | Wall clock per file from worker hand-off (`timeout_reason`) | `"timed out after N s (the worker process was terminated)"` |

`validate_limits` rejects `timeout <= 0`, `max_file_bytes < 1`, or `bool`s with
`ValueError`. Limits produce normal per-file failures (`file_count == scanned +
failed`).

**Timeout enforcement:** `run_with_timeouts(func, tasks, *, timeout_seconds,
workers, failure, warmup, warmup_args)` wraps `lucille.core.isolated.map_isolated`.
When a timeout is set, **every file runs in a worker process even at
`workers=1`** (`parse_files_with_copybooks` uses `workers or 1` to keep caches
shared). Long-lived workers receive one file at a time over a `Pipe`; the parent
waits with `multiprocessing.connection.wait` until the nearest deadline,
terminates/kills and reaps timed-out workers, and spawns replacements only if
work remains. A worker dying mid-file fails only that file (`"the worker process
exited unexpectedly (exit code N)"`); startup death raises `RuntimeError`. Each
worker warms up (`batch._warm_parser`, `batch._warm_copybook_worker`,
`scan._warm_scan_worker` on `batch._WARMUP_PROGRAM`) before reporting ready so
interpreter startup never charges the first file, and reuses one parser
(`_parse_one_reuse` / `_worker_copybook_state`). `scan_one` alone checks
`max_file_bytes` but does not enforce timeouts.

Configured via `lucille.toml`'s `limits:` section (`ProjectConfig.limits`,
`LimitDefaults`; [design/cobol/project-config.md](../../design/cobol/project-config.md))
and CLI `--timeout` / `--max-file-bytes` on `parse`, `scan`, `lint`, and
`lu mcp` ([mcp.md](mcp.md)). Pinned by `tests/cobol/unit/test_file_limits.py`.

## Multi-file analysis (`portfolio.py`)

```python
from lucille.cobol import scan_files, ScanOptions, cross_file_clone_groups

report = scan_files(paths, ScanOptions(analyzers=("health", "redundancy")), workers=8)
report.ok_files / report.failed_files          # list[FileScan]
report.to_dict()                               # `lu cobol analyze --tree` document
groups = cross_file_clone_groups(report)       # across programs, not within one
```

Unlike `batch.py`, `portfolio.py` parses **and** analyzes inside each worker so
only small JSON-shaped report dicts return (peak memory per worker = one AST).

### Entry points & `ScanOptions`

* `scan_files(paths, options=None, workers=None) -> ScanReport`: same pool rules
  as `parse_files`, validates `ANALYZERS` up front, returns in input order. With
  `cache_dir`, reads cached hits in the parent (`_held_scans`) and spawns
  workers only for misses (zero workers when nothing changed).
* `scan_one(path, options) -> FileScan`: single file; **never raises**.
* `store_reports(paths, options)`: behind `field-impact --store-only` (used by
  `lu scan` fill); skips files where `FactsCache.holds(path,
  without='"failed_analyzers"')` is True so stored scans with a failed analyzer
  are still re-read and surfaced. Exits 2 when nothing was held and no file
  produced a report.
* `_stored_lineage.store_lineage_from_facts(paths, options)`: the first phase
  of `reach --store-only` — stores the lineage report of each file the scan's
  `file_facts` already derived, so `store_reports` only scans the remainder.
  `_already_stored` is called **once** for the whole path list (it builds a
  digest per path and runs one `IN (...)` query); calling it per path made the
  phase 1,000 queries and ~5s for a corpus where it stores nothing.
  `_resolves_the_same` compares the extraction's nearest-first COPY resolution
  with the run's: when `LUCILLE_COPYBOOK_ORDER=nearest` (what `lu scan`'s fill
  sets) the run ranks namesakes by nearness too, so the given `--copybook-path`
  order is re-sorted nearest-first before comparing. Without that, every
  program whose COPY resolves to a namesake in a nearer folder than the first
  listed one was left to be re-parsed (962 → 995 of 1,000 on `examples`).
  `_stored_blobs` filters `file_facts` and `connections` by `f.path IN (...)`
  in SQL (`_rows_in`, 500 placeholders per chunk) instead of reading every
  payload in the table and filtering in Python: a run over 1 path went
  0.19s → 0.025s, over 100 paths 0.14s → 0.05s. It selects `ff.lineage` and
  `ff.payload`, and `_stored_lineage._lineage_of(blob)` reads the compact
  `LineagePayload` (`lucille.cobol.analysis.file_facts.read_lineage_payload`)
  first, falling back to unpickling the whole `DerivedFacts` payload for rows
  written before `FACTS_VERSION = "16"` / schema 14 (`lineage` NULL).
* `ANALYZERS` = `("health", "redundancy", "complexity", "dead-code",
  "unused-variables", "lineage", "lint")`; `DEFAULT_ANALYZERS` = `("health",
  "redundancy")`. `health` = `TechnicalDebtAnalyzer`, `redundancy` =
  `RedundancyAnalyzer` (given `min_clone_statements` and `copybook_names` so
  `from_copybook` matches `unused-variables`), `lineage` = `FieldFlowAnalyzer`.
  `lint` is in `FILE_ANALYZERS`: runs once per file into
  `FileScan.reports["lint"]` (with `line-length` run after source-map stamping;
  see [analysis/lint.md](analysis/lint.md)). Analyzer imports are local per
  branch.
* `parse_analyzer_list(raw)`: parses repeatable/comma-separated `--analyzer`,
  deduplicating in first-seen order; empty -> `DEFAULT_ANALYZERS`.

`ScanOptions` (picklable dataclass):

| Field | Default | Meaning |
|-------|---------|---------|
| `analyzers` | `DEFAULT_ANALYZERS` | Analyzers run per unit (or per file for `FILE_ANALYZERS`) |
| `dialect` / `error_recovery` | `IBM_ENTERPRISE` / `COLLECT_ALL` | Parser settings |
| `copybook_paths` | `()` | Non-empty -> expands with `skip_missing_copybooks=True` + IBM stand-ins |
| `min_clone_statements` | `3` | Passed to `RedundancyAnalyzer` |
| `encoding` / `errors` | `None` / `"replace"` | `read_program_source`; lossy decode -> `FileScan.decode_warnings` |
| `free_form` / `preprocess_fixed` | `False` / `None` | Source format hint / forced override (`--source-format`) |
| `debug_lines` | `False` | Compile column-7 `D` lines (`--debug-lines`) |
| `abend_programs` | `()` | Site abend routines (`using_site_abend_programs` around each file; in `cache_settings()`) |
| `defined_symbols` | `()` | `(name, value)` conditional-compilation symbols (`--define`) |
| `cache_dir` | `None` | `FactsCache` directory, SQLite `.db`, or PostgreSQL URL |
| `timeout_seconds` / `max_file_bytes` | `None` / `None` | Per-file caps (`max_file_bytes` checked before cache) |

### Report shape & guarantees

`ScanReport.to_dict()` returns `{scan_version, analyzers, min_clone_statements,
summary, files, failures, caveats}` (`SCAN_VERSION = 2` since lineage reports
carry `written_names`). `summary` holds `{file_count, scanned_file_count,
failed_file_count, degraded_file_count, program_unit_count}` (plus
`cached_file_count` when `cache_dir` is set), always satisfying `file_count ==
scanned + failed`. `degraded_file_count` counts scanned files with
`parse_error_count`, `copybook_error` (grade withheld via
`TechnicalDebtAnalyzer.analyze(parse_error_count=, copybook_error=)`),
`unexpanded_copybooks` (grade kept with caveat), or non-empty `parse_caveats`.

* **`FileScan`**: `path`, `units: list[UnitScan]`, `error` (no units -> listed
  under `failures`), `parse_error_count`, `copybook_error`, `unexpanded_copybooks`
  (deduplicated in source order), `parse_caveats`, `decode_warnings`, `reports`
  (file-level `lint`), `from_cache`. Optional collections serialize only when
  non-empty.
* **`UnitScan`**: `program_name`, `depth` (`CobolProgram.nesting_depth`: 0 =
  outermost/stacked, 1+ = nested), `reports: {analyzer: dict}`,
  `failed_analyzers: {analyzer: "<ExcType>: <message>"}`.
* **Caveats:** `ScanReport.to_dict()["caveats"]` aggregates `FileScan.caveats()`
  sentences; each unit report keeps its own `caveats` (see
  [analysis.md](analysis.md#calling-conventions)).

Guaranteed properties (pinned by `tests/cobol/unit/test_portfolio.py`):

* Per-file fault isolation: read error, parse exception, or `ast is None`
  becomes that file's `error`.
* Every program unit (including contained units) is analyzed with its `depth`
  (`_units_with_depth`).
* Analyzer exceptions are isolated into `failed_analyzers` (never silently
  dropped).
* Origins are stamped with `analysis.lint.stamp_report_origins` (and
  `field_lineage.apply_source_map` for `lineage`).
* Copybook-origin data names (`_copybook_names` ->
  `unused_variables.copybook_item_names`) are passed to `unused-variables`,
  `redundancy`, and `lint` (info severity).
* Missing copybooks are skipped (`skip_missing_copybooks=True` ->
  `unexpanded_copybooks`); hard expansion failures degrade to unexpanded parse
  with `copybook_error`.
* The `scan` CLI exits 2 when `failures` is non-empty (still writing JSON and
  warning on stderr); `scan_files()` itself does not exit.

### Cross-file clone groups

`cross_file_clone_groups(report, *, min_members=2) -> list[CrossFileCloneGroup]`
groups `redundancy.paragraph_fingerprints` (`type1` exact / `type2` renamed)
across programs:

* `CrossFileCloneMember`: `path`, `program_name`, `paragraph`, `line`,
  `origin_file`/`origin_line` (`"origin"`), `body_origin_file`/`body_origin_line`
  (`stamp_body_origins` in `analysis/lint.py` maps `body_lines` through the source map when all lines
  lie in one file, so copybook bodies under per-program headers share one key).
  `source_key` prefers body origin, then header origin, else `(path, line)`.
* `CrossFileCloneGroup`: `clone_type` (`"TYPE_1"`/`"TYPE_2"`),
  `statement_count`, `fingerprint`, `members`, `file_count`, `source_count`
  (distinct `source_key`s).
* **Precedence & deduplication:** Type-1 wins over Type-2; `min_members` counts
  distinct `source_key`s so a shared copybook paragraph/body forms no group on
  its own (but still lists alongside a real copy).
* **Ranking:** `statement_count * source_count` desc, then `source_count`,
  member count, `TYPE_1` before `TYPE_2`, `fingerprint` (never by `file_count`).

Backs `lu cobol analyze --tree` ([cli.md](cli.md)).

## Incremental cache (`_facts_cache.py`)

`FactsCache(directory, namespace, settings)` caches one JSON value per file,
either on disk (`directory/namespace/xx/<sha256>.json`, atomic temp-file
`os.replace`) or in a database (`is_database`: SQLite `.db` path or
`postgresql://`/`postgres://` URL) in `file_results` (`RESULTS_TABLE`: digest,
namespace, path, stamps, zlib-compressed JSON). Corrupt/unreadable entries or
failed writes are misses, never errors.

* **Key:** hashes `CACHE_FORMAT`, `lucille.core.build_fingerprint()` (running
  code, not `__version__`), `LUCILLE_COPYBOOK_ORDER`, `namespace`,
  `repr(settings)` (`ScanOptions.cache_settings()` excludes `cache_dir`,
  `timeout_seconds`, `max_file_bytes`), and absolute path. Pickles from Python
  3.13 (`pathlib._local`) still load.
* **File stamps (`stamp(path)` / `stamp_holds`):** `(content_digest, size)`
  using 1 MiB chunked blake2b (memoized per mtime per process), so `touch` or
  `git checkout` stays a hit. Folds nearest config's preprocessor fingerprint
  (`_with_preprocessors`). Never opens non-regular/non-dir files (e.g. FIFOs),
  giving a fresh special-file stamp `(-1, n)` that never holds in any process.
* **Directory listing stamps (`directory_stamps(dirs)`):** stamps each copybook
  directory and direct subdirectories (`COPY X OF LIB`) by listing (memoized
  by folder mtime), ignoring hidden entries unless `stamp(path, hidden=True)`
  (used by `lucille.workspace`) and skipping default scan DB files
  (`_GENERATED_ENTRY`: `lucille-connections.db`, `-journal`/`-wal`/`-shm`,
  `.lock`, `<db>.<random>.tmp*`; ordinary `COPY "R.db"` / `COPY "tmp1.tmp"`
  still count). Records per entry: filesystem bytes (`os.fsencode`), kind (`/`
  dir, `s` special), symlink target + target's `(inode, mtime_ns, size)`
  (`_target_identity`, never opened), and regular-file program role (`.cpy` too:
  raw PROGRAM-ID plus `_suffixes.head_names_program_id` / `head_starts_program`
  in first 4 KiB via `O_NOFOLLOW | O_NONBLOCK`, memoized by `(mtime, size,
  inode)` via `_entry_key` / `_role`). Replacing a program under its own name
  leaves the folder stamp unchanged; changing role or link target invalidates.
* **Scan-one stamps:** program (taken *before* parsing), every file in the
  expansion source map and `result.expansion_copybooks`, plus
  `directory_stamps(copybook_paths)`. Files with `error` are never cached (scans
  with `failed_analyzers` are). Hits return `FileScan.from_dict()` with
  `from_cache=True`.
* **Database backends & pooling:** SQLite uses `reusing_connections()` (one
  read + one write connection per thread/process, reopened on inode change or
  fork; held by `cli/entry.py` and `portfolio._warm_scan_worker` via
  `reuse_connections_for_process`; `_may_hold()` disables holding on Windows
  unless `LUCILLE_SCAN_FILL` (`FILL_ENV`) is `1`) and `batched_writes()`
  (commits every 256 rows with `synchronous = NORMAL`; rolls back or drops
  writer on lock timeout). PostgreSQL (`self.database` URL) opens per-call
  connections via `lucille.core.db.open_postgres` (`_connect_db` lazily imports
  `psycopg`, bounding connect and `SET lock_timeout` by `_DB_TIMEOUT`) and
  writes via `lucille.core.db.upsert_file_results`; it is never held or batched.
  `FactsCache.holds(path, without=None)` verifies stamps and zlib decompression
  without full JSON decode. `lu scan` populates `file_results`, and CLI
  `--cache-dir` defaults to it (`cli/_common.py` `_cache_dir`, honoring
  `LUCILLE_DB_URL` / `[scan] db`).

Pinned by `tests/cobol/unit/test_facts_cache.py`.

## See also

* [index.md](index.md) — layer order; module-level imports
* [parser.md](parser.md) — `CobolParser`/`parse_cobol`, `ProfilingResult`
* [analysis.md](analysis.md) — analyzers `scan` runs and paragraph fingerprints
* [preprocessing.md](preprocessing.md) — `expand_copybooks`, source map, `warn_dropped_debug_lines`
* [cli.md](cli.md) — `batch` and `scan` subcommands
* [history](history/batch.md) — archived dated notes
