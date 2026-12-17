---
type: Module
title: Batch Parsing
description: Many files at once — parse_files() / parse_files_with_copybooks() (batch.py) hand back every ParseResult; scan_files() / cross_file_clone_groups() (portfolio.py) run analyzers inside the workers and hand back only report dicts.
tags: [batch, parallel, process-pool, copybook, scan, clones]
timestamp: 2026-11-06T00:00:00Z
---

# Batch Parsing

Two modules parse many COBOL files (500–5000+) without the caller managing a
process pool or per-file error handling:

| Module | Entry points | Returns | Use when |
|--------|--------------|---------|----------|
| `src/lucille/cobol/batch.py` | `parse_files`, `parse_files_with_copybooks` | `list[BatchResult]`, one `ParseResult` (AST included) per file | the caller wants the trees |
| `src/lucille/cobol/portfolio.py` (lucille.cobol.scan until R12; that alias was removed in 2.0.0) | `scan_files`, `scan_one`, `cross_file_clone_groups` | `ScanReport` of JSON-shaped analyzer report dicts | "grade this whole checkout" (`lu cobol analyze --tree`) |

`parse_files`, `parse_files_with_copybooks`, `BatchResult`, `scan_files`,
`ScanOptions`, `ScanReport` and `cross_file_clone_groups` are also
re-exported from the top-level `lucille.cobol` package (`scan_one` is not). Both modules share two rules: **one poisoned file
never aborts the batch** (it costs its own entry), and **every worker
function is module-level** (no lambdas/closures), so it pickles under Windows
spawn-based multiprocessing.

Start with `parse_files(paths)` if you need ASTs, `scan_files(paths)` if you
need grades/findings across a codebase.

## Contents

* [Public API (`batch.py`)](#public-api-batchpy)
* [Per-file fault isolation](#per-file-fault-isolation)
* [Per-file resource limits](#per-file-resource-limits)
* [Multi-file analysis: `portfolio.py`](#multi-file-analysis-portfoliopy) —
  [entry points and options](#entry-points-and-options),
  [report shape](#report-shape),
  [properties](#properties-it-owes-its-caller-pinned-by-testscobolunittest_portfoliopy),
  [cross-file clone groups](#cross-file-clone-groups)
* [See also](#see-also)

## Public API (`batch.py`)

```python
from lucille.cobol.batch import parse_files, parse_files_with_copybooks, BatchResult

results: list[BatchResult] = parse_files(["a.cbl", "b.cbl"], workers=4)

# Copybook-aware: sequential in the main process, shared resolver cache
results = parse_files_with_copybooks(files, copybook_paths=["/path/to/cpy"])
```

Signatures (all keyword arguments after `paths` have defaults):

* `parse_files(paths, workers=None, error_recovery=COLLECT_ALL,
  dialect=IBM_ENTERPRISE, encoding=None, errors="replace", *,
  enable_profiling=False, top_n=50, prof_output=None, debug_lines=False,
  timeout_seconds=None, max_file_bytes=None)` (the two limits: see
  [Per-file resource limits](#per-file-resource-limits)).
  `workers=None` uses `os.cpu_count()`; `workers <= 0` raises `ValueError`.
  Its pool workers (and `parse_files_with_copybooks`' and
  `portfolio.scan_files` / `store_reports`') keep copybook lookups for their
  life (`_fs_memo.keep_for_worker`, see preprocessing.md).
  `timeout_seconds=None` takes `$LUCILLE_ITEM_TIMEOUT` when set
  (`lucille.core.isolated.inherited_timeout`; `lu scan` sets it for the
  commands that store its results), as does `parse_files_with_copybooks`.
  With one worker (and no timeout) it takes a **sequential fast path** in
  the caller's process (no pickling, clean tracebacks) reusing one
  module-level `CobolParser` (`_get_reusable_parser`, re-created when
  `error_recovery` / `dialect` / `debug_lines` change). Otherwise
  the isolated worker pool (`lucille.core.isolated.map_isolated`, one file at
  a time, so a worker that dies costs only its file, #58). The old
  `executor` parameter, ignored since R9, was removed in 2.0.0: size the
  pool with `workers`.
  File I/O happens inside the workers, so large source strings are never
  pickled. `encoding=None` detects each file's encoding the way a
  copybook's is (`read_program_source`, #522); a lossy decode is appended
  to `result.warnings` (and to `expansion_warnings` with copybooks), and
  `errors="strict"` makes it a `read_error`.
* `parse_files_with_copybooks(paths, copybook_paths, workers=None,
  error_recovery=..., dialect=..., encoding=None, errors="replace",
  max_nesting_depth=100, copybook_cache_size=1024, enable_profiling=False,
  top_n=50, prof_output=None, debug_lines=False, timeout_seconds=None,
  max_file_bytes=None)`. Runs **sequentially** in
  the main process (`workers` is accepted but unused, reserved, unless
  `timeout_seconds` is set) to maximize
  cache hits: one `PathResolver` (resolution + directory-index caches) and
  one `CobolParser` are reused for every file (`_CopybookState`, built from
  the picklable `_CopybookJob` settings; the per-file body is
  `_parse_one_with_copybooks`), and copybook reads go through
  the copybook expander's module-level LRU file cache. Expansion runs with
  `validate_content=False` (speed), `process_conditionals=True`,
  `preserve_source_locations=True, source_file=<path>` and `debug_lines`.

Both return results **in input order**.

`BatchResult` (dataclass; subclasses `lucille.core.frontend.BatchResult`, #69) — `path: Path`, `result: ParseResult | None`,
`read_error: str | None` (always a plain `str`, pickle-safe on Windows
spawn), `profiling: ProfilingResult | None`, `copybook_error: str | None`
(copybook-aware path only: `"<ExcType>: <message>"` when expansion failed and
the file was parsed unexpanded).

**What `parse_files_with_copybooks` attaches to each result** — the same
things `parse_cobol_with_expansion` attaches (#255), so the two entry points
cannot disagree about a line:

* `result.expansion_source_map` — expanded line -> `(file, original line)`.
* `result.expansion_copybooks` — every copybook file the expander opened
  (its `included_copybooks`), including a member that contributed no line
  of its own (one that only COPYs another, or holds only comments), which
  the source map never names; what the caches stamp (#763).
* the expansion's `statistics.warnings`, merged (deduplicated) into
  `result.warnings`.
* the dropped-`D`-lines warning the expansion hid from the parser
  (`warn_dropped_debug_lines`, see [preprocessing.md](preprocessing.md)).

**`debug_lines`** (both functions) is `parse_cobol`'s `debug_lines`: compile
fixed-format `D`-in-column-7 lines as code; the copybook-aware path passes it
through the expansion as well.

**Profiling.** With `enable_profiling=True` each `BatchResult.profiling` is a
`ProfilingResult` (top `top_n` functions). With `prof_output=DIR` (must be a
directory; a value ending in `.prof` raises `ValueError`; created if absent)
each file's cProfile dump is `DIR/<stem>.prof`; inputs sharing a stem
(`a/PROG.cbl` + `b/PROG.cbl`, or `PROG.cbl` + `PROG.cob`) get
`<stem>-2.prof`, `<stem>-3.prof`, ... in input order (`_prof_file_names`,
case-insensitive), so none overwrites another. `profiling.prof_file` names
each result's own file.

## Per-file fault isolation

Both `batch.py` entry points guarantee that **one poisoned file cannot abort
the whole batch** — every other file's result still comes back. Each
per-file stage is wrapped so a failure becomes a
`BatchResult(result=None, read_error=...)` entry instead of an exception
propagating out of the batch call:

* **File read** — `OSError` and `ValueError` (the latter covers
  `UnicodeDecodeError` under `errors="strict"`, a documented `errors=` use
  case).
* **Parsing itself** — `parser.parse(...)` / `parse_cobol(...)` raising;
  `read_error` is then `"parse error: <ExcType>: <message>"`. When reading
  the file warned (a lossy decode, EBCDIC records with no separators), the
  warnings follow as `"; reading the file warned: <w1>; <w2>"`, since a
  misread file is the likeliest cause; the copybook-aware path also keeps
  `copybook_error` (`_parse_failure`, #507: both used to be dropped).
* **Copybook expansion** (`expand_copybooks` raising) — this one *degrades*
  rather than failing: the file is parsed from its raw, unexpanded source, a
  warning is logged (`"Copybook expansion failed for %s..."`), and the reason
  reaches the result as `BatchResult.copybook_error` plus a
  `copybook expansion failed (...); the file was parsed without expanding
  any COPY statement` entry in `result.warnings`. The reason must be visible
  because the fallback un-expands *every* COPY in the file, not just the bad
  one, and the unexpanded parse is usually error-free.

Why degrade instead of failing the file (as `parse_cobol_with_expansion`
does by raising): `codebase-graph` / `copybook-impact` read a file's CALL
edges and program id off the unexpanded parse; failing the file would make it a
`parse_failed` node named after its file. Expansion runs with
`process_conditionals=True` so a COPY inside an excluded `>>IF` block is
never resolved — otherwise a member that only exists for the other branch
(`COPY DFHAID` under `>>IF CICS DEFINED`) would push the whole file onto
this fallback.

The IBM stand-ins (`DFHAID`, `DFHBMSCA`) are always appended last via
`with_system_copybooks()` when `copybook_paths` is non-empty, even in strict
mode (`skip_missing_copybooks=False`). `skip_missing_copybooks=True` (default
False; `_CopybookJob` carries it) narrows the fallback to what it must cover: a
user member that cannot be found is left as written, every other member
expands, and the warnings name the member; `copybook_error` is then only for a
circular COPY or a limit. `CodebaseGraphBuilder` and `CallInterfaceChecker`
pass it.

Pinned by
`tests/integration/test_batch_coverage_gaps.py::TestParseFilesWithCopybooksParseException`,
`::TestParseFilesWithCopybooksDecodeError` and
`::TestParseExceptionKeepsReadWarnings` (#507).

## Per-file resource limits

Fault isolation stops an *exception* costing more than its file; it does
not stop one hostile or pathological input from holding a worker (or the
only process) for an hour. Two opt-in limits, both `None` by default (no
limit, behaviour unchanged), live in `src/lucille/core/isolated.py` (re-exported
by `src/lucille/cobol/_file_limits.py`) and are
taken by `parse_files` / `parse_files_with_copybooks` (keyword arguments)
and by `ScanOptions` (fields):

| Limit | Checked | A file over it becomes |
|-------|---------|------------------------|
| `max_file_bytes: int \| None` | `os.stat` size, before the file is opened (`oversize_reason`); copybooks are not checked | `read_error` / `FileScan.error` = `"skipped: file is N bytes, over the max_file_bytes limit of M"` |
| `timeout_seconds: float \| None` | wall clock per file, from hand-off to a worker | `read_error` / `FileScan.error` = `"timed out after N s (the worker process was terminated)"` (`timeout_reason`) |

Both are the same per-file failure shape as an unreadable file
(`BatchResult(result=None, read_error=...)`; a `FileScan` with `error` and no
units, listed under `failures`, so `file_count == scanned + failed` still
holds), and the rest of the run carries on. `validate_limits` raises
`ValueError` for a timeout `<= 0` or a byte cap `< 1` (bools refused).

**How a timeout is enforced** (`run_with_timeouts(func, tasks, *,
timeout_seconds, workers, failure, warmup, warmup_args)`, a thin wrapper
over `lucille.core.isolated.map_isolated`, which every multi-worker run uses
with or without a timeout, #58). A thread cannot
be killed, nor a `ProcessPoolExecutor` worker without breaking the pool, so
with a timeout set **every file runs in a worker process this module owns,
even at `workers=1`**: `workers` long-lived processes (capped at the file
count; `parse_files_with_copybooks` uses `workers or 1`, so one process
keeps the copybook caches shared), each handed one file at a time over a
`Pipe`. The parent waits on the pipes and process sentinels with
`multiprocessing.connection.wait` until the nearest deadline; a worker past
its deadline is terminated (then killed if still alive) and
joined -- reaped, never leaked -- and a replacement started only if
files are still waiting. A worker that dies mid-file costs that file
(`"the worker process exited unexpectedly (exit code N)"`); one that dies
while starting up raises `RuntimeError` (an environment problem). It uses
the platform's default start method (spawn on Windows/macOS, fork on
Linux); *func*, *warmup* and every task are module-level functions and
picklable tuples. *func* is passed with the process arguments and each
worker runs a **warm-up** (`batch._warm_parser`,
`batch._warm_copybook_worker`, `scan._warm_scan_worker`: parse the tiny
`batch._WARMUP_PROGRAM` and, for scan, run the requested analyzers on it)
before reporting ready, so interpreter start-up and lazy imports (about 2 s
under spawn) never count against the first file. The workers reuse one
parser each (`_parse_one_reuse`; `_worker_copybook_state` for the
copybook path). `scan_one` called on its
own checks `max_file_bytes` but does not enforce the timeout.

Config: `lucille.toml`'s `limits:` section (`timeout_seconds`,
`max_file_bytes`; `ProjectConfig.limits`, a `LimitDefaults`), see
[docs/project-config.md](../../design/cobol/project-config.md). `lint` takes them as
`--timeout` / `--max-file-bytes` (multi-file runs, #58), like `parse` and
`scan`; `lu mcp` reads them too, as defaults for its `--max-file-bytes` / `--file-timeout` (#42, see [mcp.md](mcp.md)). Pinned by `tests/cobol/unit/test_file_limits.py` (process-starting
tests marked `slow`). Its end-to-end tests run real parses under a 5 s
timeout against a ~27 s program, so a machine loaded by parallel test runs
cannot push the small programs past the deadline.

## Multi-file analysis: `portfolio.py`

```python
from lucille.cobol import scan_files, ScanOptions, cross_file_clone_groups

report = scan_files(paths, ScanOptions(analyzers=("health", "redundancy")), workers=8)
report.ok_files / report.failed_files          # list[FileScan]
report.to_dict()                               # the `lu cobol analyze --tree` document
groups = cross_file_clone_groups(report)       # across programs, not within one
```

**A separate module from `batch.py`, deliberately.** `parse_files` hands
every `ParseResult` — and therefore every AST — back to the caller. For
"grade this whole checkout" that is the wrong shape: a 5,000-file shop's ASTs
do not usefully fit in one process, and pickling them out of each worker
costs far more than the analysis does. `portfolio.py` inverts it: parse *and*
analyze inside the worker; only the small report dicts come back, so a
worker's peak memory is one file's AST.

### Entry points and options

* `scan_files(paths, options=None, workers=None) -> ScanReport`
  — same pool rules as `parse_files` (`workers=None` = CPU count, `1` =
  sequential with no pool, `<= 0` raises, otherwise isolated workers). Raises `ValueError` up front naming any
  analyzer not in `ANALYZERS`. Files come back in input order.
* `scan_one(path, options) -> FileScan` — one file; **never raises**. This is
  what runs in each worker.
* `ANALYZERS` = `("health", "redundancy", "complexity", "dead-code",
  "unused-variables", "lineage", "lint")`, each keyed by its single-file subcommand
  name (`health` = `TechnicalDebtAnalyzer`, `redundancy` =
  `RedundancyAnalyzer` honouring `min_clone_statements` and given the
  same `copybook_names` as `unused-variables`, so its unused fields say
  `from_copybook` the same way (CMD-C5), `lineage` =
  `FieldFlowAnalyzer`). `lint` is in `FILE_ANALYZERS`: it runs once per
  file (it lints every unit itself) into `FileScan.reports["lint"]`
  (serialized only when non-empty), not per unit, with the `line-length`
  source rule run after the source map as the `lint` CLI does; see
  [analysis/lint.md](analysis/lint.md#sarif-output), which also covers
  `scan --format sarif`. `DEFAULT_ANALYZERS` = `("health", "redundancy")`:
  `health` is the grade a portfolio sorts on; `redundancy` is the only one
  that emits the paragraph fingerprints cross-file clones need. Analyzer
  imports are local to each branch, so a scan pays only for what it runs.
* `parse_analyzer_list(raw)` — the CLI's `--analyzer` parser: repeatable
  and/or comma-separated, first-seen order, duplicates dropped, empty ->
  `DEFAULT_ANALYZERS`.

`ScanOptions` (dataclass, one picklable object rather than positional worker
arguments, so a worker signature cannot drift from its call site):

| Field | Default | Meaning |
|-------|---------|---------|
| `analyzers` | `DEFAULT_ANALYZERS` | which analyzers run per unit |
| `dialect` | `IBM_ENTERPRISE` | |
| `error_recovery` | `COLLECT_ALL` | |
| `copybook_paths` | `()` | non-empty -> `parse_cobol_with_expansion` |
| `min_clone_statements` | `3` | passed to `RedundancyAnalyzer` |
| `encoding` / `errors` | `None` (detected) / `"replace"` | `read_program_source` (#522); a lossy decode is `FileScan.decode_warnings`, serialized only when non-empty |
| `free_form` | `False` | lexer hint (auto-detection may still normalize) |
| `preprocess_fixed` | `None` | `None` auto-detects, `True`/`False` force/disable fixed-format normalization (CLI `--source-format fixed\|free`, lucille.toml `source_format:`) |
| `debug_lines` | `False` | compile `D`-in-column-7 lines (CLI `--debug-lines`, lucille.toml `project.debug_lines`) |
| `abend_programs` | `()` | site abend routines a static CALL of never returns; `_scan_one` sets them (`using_site_abend_programs`) around each file (CLI `--abend-program`, lucille.toml `project.abend_programs`); part of `cache_settings()` |
| `defined_symbols` | `()` | conditional-compilation `(name, value)` pairs (CLI `--define`, lucille.toml `project.define`): handed to the expander with copybook paths, else evaluated by `preprocess_conditional_compilation` before `parse_cobol` (#324) |
| `cache_dir` | `None` | a `FactsCache` directory (CLI `--cache-dir`): see "Incremental cache" below |
| `timeout_seconds` | `None` | per-file wall-clock limit, enforced by `scan_files` in worker processes ([Per-file resource limits](#per-file-resource-limits)) |
| `max_file_bytes` | `None` | files larger on disk are skipped as failures; `scan_one` checks it before the cache |

### Incremental cache (`_facts_cache.py`)

*directory* may be a SQLite database or PostgreSQL URL instead of a folder (`is_database`: a
`.db` path or `postgresql://` / `postgres://` URL): the entries are then rows of its `file_results` table
(`RESULTS_TABLE`: digest, namespace, path, stamps, and the JSON value
zlib-compressed), read through a read-only connection (`_connect_db`, through `lucille.core.db.open_postgres` for PostgreSQL) and written via `lucille.core.db.upsert_file_results` (`INSERT OR REPLACE` on SQLite, `ON CONFLICT (digest) DO UPDATE` on PostgreSQL). `lu scan` creates that table in the scan database and A PostgreSQL cache connection goes through `lucille.core.db.open_postgres` (`_connect_db` imports `psycopg` itself, allowed in `tests/cobol/contracts/test_local_imports.py` as the optional extra): connection and lock waits are both bounded by `_DB_TIMEOUT` (`SET lock_timeout`), so a lookup stuck behind a writer is a miss, not a hang.
fills it (`lucille.scan.results`), and the commands' `--cache-dir` defaults
to that database when the current folder has one (`cli/_common.py`
`_cache_dir`, also honoring `LUCILLE_DB_URL` / `[scan] db`), so a question after a scan parses nothing. `scan_files` reads
the held results in the calling process first (`_held_scans`) and starts
workers only for the files without one: a run where nothing changed starts
no worker.

Connections to a database store are opened once per thread and process
inside `reusing_connections()` (one for reads, one for writes, reopened when
the file's inode changes because the scan replaced it; a forked child opens
its own) and closed when the outermost block ends; outside one, every read
and write opens and closes its own, as before. `cli/entry.py` holds it for a
whole `lu cobol` run, and `portfolio._warm_scan_worker` for a worker's life
(`reuse_connections_for_process`). `_may_hold()` refuses on Windows, where an
open connection stops `os.replace` of the database, unless
`LUCILLE_SCAN_FILL` (`FILL_ENV`) is `1`, as in the scan's own fill.
`batched_writes()` commits every 256 rows and at its end instead of once a
row; writes use `synchronous = NORMAL`. A batch commit that fails (a
reader held the lock past the timeout) rolls back, so the held writer never
keeps the database locked; one that cannot roll back is closed and dropped.
`FactsCache.holds(path, without=None)` checks the stamps of a stored row and that its
value still decompresses, without decoding the JSON (with `without`, that
text must be absent from the stored JSON): `portfolio.store_reports(paths,
options)` (behind `field-impact --store-only`, which the scan's fill runs)
computes and keeps the lineage reports of only the files it says no to, and
returns how many were held and the scans of the rest (failures included).
It asks `without='"failed_analyzers"'`, so a stored scan where an analyzer
failed is read back each run and its failure is seen again.
The command exits 2 when nothing was held and no file gave a report, as a
full run does. A PostgreSQL cache (`self.database` a URL string) is never held or batched: each read and write opens its own connection through `_connect_db` (`FactsCache._rows`, `_write_row`).

`FactsCache(directory, namespace, settings)` keeps one JSON value per file
under `directory/namespace/xx/<sha256>.json`, next to the `(mtime_ns, size)`
stamp of every file and directory it was computed from (None = the path did
not exist), and `get(path)` returns it only while every stamp still holds.
The key hashes `CACHE_FORMAT`, `lucille.core.build_fingerprint()` (the running
code, not `__version__`, which stays put between releases, so a pull or an
upgrade never serves an old analysis, #61), the namespace, `repr(settings)` and the absolute
path. The project's preprocessors are in each file's stamp instead: `stamp(path)`
folds the fingerprint of those its nearest config names into the content digest
(`_with_preprocessors`, unchanged when none applies, #197), so editing a hook
makes stale every result that read a file under it, a nested config's and a
copybook's included. Writes are a temp file `os.replace`d over the entry (workers share one
directory); a corrupt or unreadable entry, or a failed write, is a miss,
never an error. `directory_stamps(dirs)` stamps each copybook directory and
its direct subdirectories (`COPY X OF LIB`): a member added on the search
path changes a directory mtime though no file the parse read changed.

`scan_one` with `cache_dir`: the key's settings are `ScanOptions.
cache_settings()` (every field but `cache_dir`, `timeout_seconds` and
`max_file_bytes`: a file a limit stops is a failure, never stored), the stamps are the program
(taken *before* the parse, so an edit during it is a later miss), every file
in the expansion source map or `result.expansion_copybooks` (#763: a member
that only COPYs another is in the second only) and
`directory_stamps(copybook_paths)`. A hit is
`FileScan.from_dict()` with `from_cache=True`; a file with an `error` is
never stored (a scan where an analyzer failed is, so its other reports
reach the scan database). `summary.cached_file_count` appears only when `cache_dir` is
set. Pinned by `tests/cobol/unit/test_facts_cache.py`.

### Report shape

`ScanReport(options, files)`; `to_dict()` gives
`{scan_version, analyzers, min_clone_statements, summary, files, failures}`.
`SCAN_VERSION` (currently `2`; 2 since lineage reports carry `written_names`) is bumped whenever the document's shape
changes; the COBOL Analyzer extension reads it before any other key.
`summary` = `{file_count, scanned_file_count, failed_file_count,
degraded_file_count, program_unit_count}`, and `file_count == scanned +
failed` always — a consumer can prove every file it handed over was
accounted for. `degraded_file_count` counts the scanned files with a
`parse_error_count` or a `copybook_error` (their `health` grade is withheld,
`TechnicalDebtAnalyzer.analyze(parse_error_count=, copybook_error=)`) or
any `unexpanded_copybooks` (grade kept, with a caveat naming the members,
#897; a scan with no copybook path counts every file that COPYs), or a
non-empty `parse_caveats` (statements or clauses dropped from the tree, an
`EXEC SQL INCLUDE` member not found; #916).

* `FileScan` — `path`, `units: list[UnitScan]`, `error` (unreadable /
  unparseable / parsed to nothing; a file with an error has no units and is
  listed under `failures`), `parse_error_count` (errors `COLLECT_ALL`
  recovered from — the grade is worth labelling, not dropping),
  `copybook_error` (serialized only when set), `unexpanded_copybooks` (the
  members the parser's "COPY / EXEC SQL INCLUDE X was not expanded" warnings
  name, once each, in source order; every COPY when scanned with no
  copybook path; serialized only when non-empty).
* `UnitScan` — `program_name`, `depth` (the source nesting,
  `CobolProgram.nesting_depth`: 0 = outermost or stacked, 1 = nested in it,
  ..., #532), `reports: {analyzer: dict}`, `failed_analyzers: {analyzer:
  "<ExcType>: <message>"}` (serialized only when non-empty).

### Properties it owes its caller (pinned by `tests/cobol/unit/test_portfolio.py`)

* **Fault isolation is per file.** A scan of a real legacy checkout WILL hit
  files that do not parse (a half-migrated member, a JCL file with a `.cbl`
  extension, an EBCDIC artifact); a read failure, a parse exception or an
  AST of `None` becomes that file's `error`, nothing more.
* **Every program unit is reported**, contained programs included, each with
  its `depth` (`_units_with_depth`; `CobolProgram.program_units()` drops the
  depth). Reporting only the outermost would present a contained program as
  clean because nothing looked at it.
* **Nothing is silently omitted.** An analyzer that raises on one unit lands
  in that unit's `failed_analyzers` (deliberately broad `except Exception`);
  its other reports are intact.
* **Locations say where the code really is.** With `copybook_paths`, every
  report dict's `"location"` counts lines of the expanded text; `scan_one`
  stamps a sibling `"origin": {"file", "line"}` from the expander's source
  map (`analysis.lint.stamp_report_origins`). The `lineage` analyzer is the
  exception to that generic pass — its edges carry a bare `line`, not a
  `location` — so `_run_analyzer` receives the source map and applies
  `field_lineage.apply_source_map` itself.
* **Copybook fields are marked as the CLI marks them.** With copybooks
  expanded, `scan_one` works out the copybook-origin data names once per file
  (`_copybook_names` → `unused_variables.copybook_item_names`, read off the
  source map) and hands them to `unused-variables` (`from_copybook`) and to
  `lint` (an unused copybook field is `info`, not `warning`), as the CLI's
  `unused-variables` and `lint` subcommands do.

**The `scan` CLI exits 2 when any file is in `failures`** (#325, as
`batch`): the JSON is still written, with a `warning: N of M file(s) could
not be scanned` on stderr, so a script gating on `$?` never reads "nothing
scanned" as success. `scan_files()` itself is unchanged.

**A missing member is skipped, not fatal.** `_parse` expands with
`skip_missing_copybooks=True` and the IBM stand-ins searched last, so one
missing member costs only itself; it is listed in
`FileScan.unexpanded_copybooks`.

**Copybook expansion failure degrades, as in `batch.py`.** When expansion
fails outright (a circular COPY, a limit), the file falls
back to the unexpanded parse and keeps the reason as
`FileScan.copybook_error` (the unexpanded parse is usually error-free, so
without it the reports would be indistinguishable from an expanded scan's).
The fallback must never be a bare `pass`. Copybook paths matter more
than they look: an unexpanded program's WORKING-STORAGE is missing whatever
its COPY members declare, so `unused-variables` (and therefore `health`'s
redundancy component, and therefore the portfolio grade) would grade a
program against a record layout it cannot see.

### Cross-file clone groups

`cross_file_clone_groups(report, *, min_members=2) -> list[CrossFileCloneGroup]`
merges every scanned paragraph's `redundancy.paragraph_fingerprints` (the
`type1` exact / `type2` renamed-identifier digests) into groups spanning
programs. Requires the `redundancy` analyzer; a unit without that report
contributes nothing.

* `CrossFileCloneMember` — `path`, `program_name`, `paragraph`, `line`,
  `origin_file` / `origin_line` (where the paragraph really is when
  copybooks were expanded; serialized as `"origin"`), `body_origin_file` /
  `body_origin_line` (the fingerprint's `body_origin`, below). `source_key`
  is the on-disk position: the body's origin when there is one, else the
  copybook position when the header came from one, else `(path, line)`.
* `body_origin` (#470): the scan worker (`_stamp_body_origins`) maps each
  fingerprint's `body_lines` span through the expansion source map and, when
  every expanded line of it lies in one file, stamps that file and the first
  statement's line there. A program that writes `ERR-PARA.` itself and
  `COPY BODY.` under it then shares `BODY.cpy`'s key with every other such
  program; a body mixing the copybook with its own statements gets none, so
  it is still a copy.
* `CrossFileCloneGroup` — `clone_type` (`"TYPE_1"` / `"TYPE_2"`),
  `statement_count`, `fingerprint`, `members`; properties `file_count`
  (distinct files) and `source_count` (distinct `source_key`s).
* **Type-1 wins**: a paragraph claimed by an exact group is not also offered
  as a renamed match (same precedence as `RedundancyAnalyzer` within one
  program).
* **One source, one copy** (#352): `min_members` counts distinct
  `source_key`s, so a PROCEDURE DIVISION copybook paragraph (or paragraph
  body, #470) included by every program is shared code and forms no group
  on its own; its
  inclusions still appear as members of a group that has another real copy.
* **Ranking**: by duplicated volume, `statement_count x source_count`
  descending, then `source_count`, member count, `TYPE_1` before `TYPE_2`,
  fingerprint (stable across runs). Deliberately *not* by `file_count`:
  every shop's near-identical `0000-MAIN-PROCESS` scaffold spans every file
  and would bury a sixteen-statement paragraph copy-pasted into two
  programs — the finding the feature exists for.

Backs `lu cobol analyze --tree` (`--analyzer`, `--clones`, `--min-clone-members`,
`--min-clone-statements`, `--workers`, `--glob`, `--files-from`; see
[cli.md](cli.md)) and the COBOL Analyzer extension's Analyze Workspace.

## Caveats

`ScanReport.to_dict()` has a top-level `caveats`: file-level sentences from `FileScan.caveats()` (not analyzed, parse errors, copybook failure, members not expanded, decode warnings, `parse_caveats`). `FileScan.parse_caveats` (serialized when non-empty) holds what the parse dropped; each unit report keeps its own `caveats`. The shared shape: [analysis.md](analysis.md#calling-conventions) ("Honest reports").

## See also

* [index.md](index.md) -- the layer order; imports go at module level
  (`tests/cobol/contracts/test_local_imports.py`)
* [parser.md](parser.md) — `CobolParser`/`parse_cobol` used per file;
  `ProfilingResult`
* [analysis.md](analysis.md) — the analyzers `scan` runs, and the paragraph
  fingerprints `cross_file_clone_groups` groups on
* [preprocessing.md](preprocessing.md) — `expand_copybooks`, the source map,
  `warn_dropped_debug_lines`
* [cli.md](cli.md) — `batch` and `scan` subcommands
* [history](history/batch.md) — archived dated notes

## Facts cache and listing stamps

`_facts_cache.py` keys a copybook folder by its listing, not the folder's
mtime alone, and leaves out what lucille writes into that folder (the scan
database and SQLite's files, pickles, lock and temporary files; a
`COPY "X.json"` member still counts). A listing is memoised by the folder's
mtime, so one validation pass lists a shared folder once. The cache key
includes `LUCILLE_COPYBOOK_ORDER` (nearest or configured order):
a checkout whose copybooks sit in its root (`--copybook-path=.`) no longer
looks changed after every scan, while a new member there still does. Cached
results pickled under Python 3.13 (`pathlib._local` paths) load again.

A facts-cache directory stamp leaves out only the scan's default database (`_GENERATED_ENTRY`: `lucille-connections.db`, its `-journal`/`-wal`/`-shm`, its lock file `.lock` and its `<db>.<random>.tmp` with that file's own `-journal`/`-wal`/`-shm`; the cache's own temporaries are hidden `.lucille-*.tmp`); any other name, `COPY "R.db"`, `COPY "R.tmp"` or `COPY "tmp1.tmp"` included, can be a member and counts. A database named otherwise with `--db` costs cache hits, never a stale result. The default database now sits in the checkout's hidden `.lucille/` (`lucille.core.workdir`), which a stamp skips like every hidden entry; the name is still left out for a database an older version or `--db` put in a copybook folder.

Second 2026-12-09 install/CLI bug hunt: a file's facts-cache stamp is `(content digest, size)` (blake2b, read once per
mtime per process), not `(mtime_ns, size)`: a `touch` or `git checkout` keeps every stored
result. Directories keep their listing stamp. `stamp_holds` compares a stored stamp.

A listing stamp also records each entry's kind (`/` a folder, `s` neither
a folder nor a regular file), where each symbolic link points and its target's `(inode, mtime_ns, size)`
(`_target_identity`; the target is never opened), and the role of every regular file (`.cpy` too: a
configured program extension may be one): a raw PROGRAM-ID (the workspace's
sniff, which a configured program extension uses too) and the resolver's
`_suffixes.head_names_program_id` and `head_starts_program` (IDENTIFICATION
DIVISION in the first 4 KiB) tests (`_entry_key`, `_role`; `_facts_cache`
is layer 0 and cannot import `path_resolver`), read with `O_NOFOLLOW |
O_NONBLOCK` once per `(mtime, size, inode)`. Names are the file system's
bytes (`os.fsencode`). A link re-pointed, a FIFO or file turned into a
folder or regular file, or a copybook replaced by a program under the same
name changes it; a program replaced by an edited program does not. A file
edited in place may change role unseen until the folder's mtime moves, as
before. `stamp(path, hidden=True)` counts
hidden entries too (not the cache's `.lucille-*.tmp`): `lucille.workspace`
stamps every directory that way, because a hidden `.X.cbl` is a program
there. 2026-12-13: the workspace stamped directories by `(mtime_ns, size)`
until then, so a program replaced under its own name (`sed -i`, an editor's
atomic save) in a folder that also holds copybooks made every program's
change-scope facts stale (h5000: 272 s re-scan, now 47 s; in place 45 s).

CodeRabbit on PR 142 (2026-12-09): `_facts_cache.stamp` never opens a path that is no regular file or directory (a FIFO would block); such a path gets a fresh stamp each time, so no stored stamp holds.

CodeRabbit round 3 on PR 142 (2026-12-10): A special-file stamp (`-1, n`) never holds, in any process.

CodeRabbit round 4 on PR 142 (2026-12-10): The content digest is read in 1 MiB chunks: a huge file never costs its size in memory.
