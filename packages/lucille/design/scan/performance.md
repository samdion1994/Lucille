# `lu scan` performance: stage breakdown

Stage-by-stage cost of a full `lu scan` of `packages/lucille/examples`
(5,855 files, 126,204 connections), measured with
`tools/scan_bench.py` (instrumented stage timings via `_STAGES` in
`tools/scan_bench.py`) at `--jobs 1 --repeat 1 --warmup 0 --scenarios full`
(`store_results=False`, so stage 8 is not included). Sub-buckets marked
`*` come from a Tachyon (`python -m profiling.sampling`) profile of a
real scan, taken before the copybook-expansion fix, so they do not sum
exactly to the bench medians and overlap their parents.

**Rule: update this table (and the history below) whenever a scan
optimization lands** — re-benchmark against the parent commit with the
same `--work` folder and record the medians, not a single run.

## Current baseline: `8cbfae28`

| # | Step | Time | Multiprocessable? | Disk I/O | DB I/O |
|---|---|---|---|---|---|
| 0 | `scan_repository` wrapper — lock file, resolve paths, `ensure_dir` | ~1s (in residual) | No — single scan of a DB at a time | Lock file, `.lucille/` creation | No |
| 1 | `discover()` — walk tree, classify by suffix, sniff extensionless files | ~3.8s | No (sequential walk; small anyway) | Yes — directory walk + reads extensionless files to sniff them | No |
| 2 | `_prepare()` — read + SHA-256 every file, JCL PROC/kind indexing, preprocessor fingerprints, copybook/ASM-macro library fingerprints | ~10.3s | No — single loop; parallelizable in principle | Yes — **reads every source file once** (then extract reads them again) | No |
| 3 | `_add_configured_procs()` + `_load_wrappers()` (config stage) | ~0.1–1s (in residual) | No | Yes — config files only | No |
| 4 | `load_previous()` / `load_copy_members()` | ~0 in full scan | No | No | **Reads** — incremental only; skipped when `incremental=False` |
| 5 | `_scan_all()` → `_extract()` — per file: read, hash, decode, dispatch | **132.7s** | **Yes — already parallel** via isolated worker processes (`_worth_workers`: ≥64 files, or ≥256 KiB total, or `timeout_seconds` set; default jobs = CPU count, max 16). Bench used `jobs=1`, so this is the serial cost | Yes — reads every file again + copybook/macro members on demand | No |
| 5a | ↳ COBOL: `_parse` (copybook expansion + parse) * | ~37.4s* | Via 5 | Yes — copybook reads | No |
| 5b | ↳ COBOL: `expand_copybooks` * | ~18.6s* | Via 5 | Yes — member reads, mostly first-touch per distinct member | No |
| 5c | ↳ COBOL: `cobol_lint` (all analyzers on shared `ProgramContext`) * | ~24.8s* | Via 5 | No (text already in memory) | No |
| 5d | ↳ JCL: `_extract_jcl` * | ~8.8s* | Via 5 | No (text already in memory) | No |
| 5e | ↳ `dump_extract` per file (main process, after workers) | in 5 | No | No | No |
| 6 | `_resolve_all()` — name resolution, external copybook/PROC marks, `asm.link_copy_blocks`, `datasets.resolve_datasets` (~0.06s) | ~0.1s | No — global cross-file graph, in-memory | Negligible (config reads) | No |
| 7 | `write_database()` — temp SQLite (`journal MEMORY`, `synchronous OFF`), then `fsync` + atomic `os.replace` | **48.0s** | No — one connection, sequential phases | Yes — temp DB file, final `fsync` | **Writes** (to temp file, not the target) |
| 7a | ↳ `_insert_files` | ~0.5s | No | No | Writes |
| 7b | ↳ `_insert_connections` | ~0.9s | No | No | Writes |
| 7c | ↳ `_insert_rules` | not separately reported (small) | No | No | Writes |
| 7d | ↳ `flows.write_flows` — load graph, find/walk entry points, insert | ~16.9s | No (single `con`) | No | Reads + writes |
| 7e | ↳ `metrics.write_metrics` — metrics + lint/unused-code rows | ~8.0s | No | No | Reads + writes |
| 7f | ↳ `results.carry` + `create_deferred_indexes` | residual (~2–3s) | No | No | **Reads old DB**, writes indexes |
| 7g | ↳ `relations.write_relations` (1st pass, in `_add_relations`) * | ~18.4s* | No (single `con`) | No | Reads + writes |
| 8 | `results.fill()` — subprocess `cobol analyze reach` + `change-scope` (concurrently), then `copybook-impact`, then `write_tables` + `write_relations` (2nd pass) | **not in bench** (`store_results=False`) | Partially — command-level subprocess parallelism; each command has its own workers | Yes — subprocesses re-read sources | **Reads + writes** |
| — | Uninstrumented gaps (preprocessors probe, config re-checks, timing/summary) | ~8s residual (wall 202.6 − stages ≈ 194.9) | — | — | — |

Wall: **202.6s** (median of two runs; connections 126,204, files 5,855).

## Key takeaways

- **Extract is ~65% of wall** and the only stage already built for
  parallelism — with `jobs > 1` on a multicore box it should shrink
  roughly linearly until copybook-read contention bites.
- **The write phase (48s) is fully serial and single-connection**, but
  its cost is mostly CPU (JSON parse/serialize, graph walks in
  `write_flows`/`write_relations`), not I/O — the temp-DB trick already
  removed per-transaction syncs. `write_relations` alone (~18.4s) is
  the biggest single write sub-step, and it runs **twice** per scan
  whenever `store_results=True` (second pass in `write_tables`).
- **Disk I/O is duplicated by design**: `_prepare` hashes every file,
  then `_extract` reads every file again. The first read keeps only the
  JCL text, so the second read is unavoidable without holding the whole
  corpus in memory.
- `load_previous`/`load_copy_members` only matter for incremental
  scans, where `_reuse` can shrink stage 5 dramatically.

## History

| Commit | Change | Benchmark (median wall / extract) |
|---|---|---|
| `72495086` | COBOL lint source post-processing caching | 223.4s / — (first measured baseline) |
| `7d5a1326` | Lint `_using_parameter_names` direct metadata read + `_Context` caches | 213.9s / 143.2s — within noise vs `72495086` (2-run medians 212.5s vs 210.5s; 3rd run 213.9s) |
| `8cbfae28` | `split_source_lines` LF fast path + `_is_program_source` memoization | **202.6s / 132.7s** (−3.7% wall, −5.6% extract vs `7d5a1326`) |
| `9b11550e` | Defer `data_relations`/`flow_nodes` indexes until after the bulk insert (`flows.py`, `relations.py`) | 190.6s / 132.7s median wall (−3.8% vs `6f3a2aed`); **write 47.8s → 39.3s (−17.7%)**, `write.flows` 16.8s → 15.2s |
| `cb9c5ce5` | Derive relations once, patch field-evidence matches in place instead of re-deriving (`relations.py`) | 199.2s / 136.2s median wall vs `9b11550e` 196.8s / 134.5s (+1.3%, within noise); write 40.2s vs 40.5s (−0.9%). No measurable delta on this corpus: `resolve()` finds no corroborating field flows, so the double-derive never triggers here — the win is for corpora where field flows actually match |
| `8f66ca11` | Load `connections` once into a parsed snapshot for all metrics row builders (`metrics.py`, `summaries.py`) | 192.0s / 128.8s median wall vs `cb9c5ce5` 196.4s / 133.4s (−2.3%, extract noise); **write.metrics 7.9s vs 7.7s (neutral)** — the re-scans were not the cost; `closure()`/`_blast_datasets`/`_field_rows` dominate. Snapshot also removes repeated `json.loads` and 8 table scans per write |
| `d1b44b9e` | Phase 0 instrumentation: `write_tables` sub-timings + per-command facts summary in `fill` (no behavior change) | — (see Phase 0 baselines below) |
| `ec254134` | Workstream 1: derive `data_relations` once per scan — `write_database(..., store_results=True)` skips `_add_relations` (marked pending) and `results.write_tables(..., derive_relations=True)` derives them with the field flows | Full `--jobs 16` storing scan vs parent: **writing the database 35.50s → 22.99s (−35%)**; first `data relations` pass (13.80s) gone, single `deriving relations` 15.44s → 14.34s. Relations tables byte-identical (1,001,375 rows, same digest) |
| `f091c245` | Walk call trees in isolated worker processes, serializing `flow_nodes` rows in the worker (`flows.py`) | 85.9s / 27.1s median wall at `--jobs 16` vs `8f66ca11` 90.0s / 27.2s; **write.flows 13.4s vs 15.3s (−13%)**, write 36.9s vs 41.0s. Workers capped at 8 (warmup stampede at 16); a first version returning whole `CallTree`s was 2–3× slower and used +550 MB RSS, so workers return relative rows and the parent only offsets ids and inserts |

## Phase 0 baselines (`d1b44b9e`, full `lu scan -v --jobs 16` with results)

One unprofiled run into a throwaway DB, plus Tachyon
(`python -m profiling.sampling`, wall mode) runs at `--jobs 16`
(`--subprocesses`) and `--jobs 1`. The second relations pass costs the
same as the first, and facts are computed once, inside `change-scope`:

| Measurement | Value |
|---|---|
| `results: inserting table rows` | 8.44s |
| `results: deriving relations` (second pass) | **16.51s** (first pass: 16.19s) |
| `writing the tables` total | 25.07s |
| `change-scope` facts | **1000 files in 35.0s** of its 46.12s total |
| `reach` facts | none logged (reads stored `file_results`) |
| Extraction, `--jobs 1` summed work | 150.27s (158.38s wall) |
| Extraction, `--jobs 16` summed work | 251.80s unprofiled (31.57s wall) to 309.43s profiled (37.46s wall) — **1.67–2.06× more work than serial** (per-worker cache thrashing) |
| Serial extraction profile hotspots (CPU samples, waits excluded) | `ntpath.realpath` ~11.3s, `preprocessors._read_regular` ~9s cumulative (copybook member reads), `CopyStatementLexer._skip_to_candidate` 5.0s, `Path.stat` 2.5s |

Notes: the `--subprocesses` profile's 30s in `lock.py:_acquire` is a
profiling artifact (unprofiled runs acquire instantly); its merged
pstats are dominated by parent `Condition.wait` samples, so the serial
run was profiled separately for worker hotspots. Tachyon samples are
wall-mode: `threading.Condition.wait` (66% of serial samples) is
waiting, not CPU. These baselines drive
[architecture-plan.md](architecture-plan.md) workstreams 1–3:
relations are derived twice at full cost; facts should be pre-computed
concurrently with `reach`, not duplicated; extraction's duplicate work
is path resolution and per-worker member reads, not raw file reading.

## Phase 1 baselines (Workstream 1, `ec254134`)

One unprofiled full `lu scan -v --jobs 16` storing results into a
throwaway DB, current commit vs parent (`0a801b6e`) in a worktree,
same `examples` tree and separate DBs so both facts caches start cold.
Relations are derived once now, in `results: deriving relations`; the
`data relations` row is the first pass that no longer runs. Single runs,
so only the relations/write rows are signal; the rest is context:

| Measurement | `ec254134` | parent `0a801b6e` |
|---|---|---|
| `writing the database` | **22.99s** | 35.50s (−35%) |
| `data relations` (first pass) | — (skipped) | 13.80s |
| `results: deriving relations` | 14.34s | 15.44s |
| `results: inserting table rows` | 8.09s | 7.94s |
| `writing the tables` total | 22.45s | 23.61s |
| `storing each program's analysis results` | 83.81s | 74.97s |
| `extracting (rebuild)` | 33.56s | 33.26s |
| `reading files` | 10.65s | 23.70s (noise: unchanged code) |
| `data_relations` rows | 1,001,375 (digest `dc4d03c4d9556a38`, 0 `field_evidence`) | identical |

The relations tables are byte-identical, so the saving is purely the
removed duplicate derivation; no row, confidence, or `field_evidence`
changed. The `results:` footer counts are the same on both runs
(107,463 data items, 193,635 field flows).

## Phase 2 baselines (Workstream 3, copybook manifest)

One unprofiled `lu scan -v --jobs 16 --no-results` each, current tree
vs parent (`500555ee`) in a worktree, same `examples` tree:

| Measurement | manifest | parent `500555ee` |
|---|---|---|
| `extracting (rebuild)` | 32.95s | 32.85s |
| extraction summed work | 261.69s | 260.13s |
| `finding files` | 8.95s | (not captured) |
| `reading files` | 23.41s | (not captured) |

Neutral: the per-worker directory index was already memoized per
directory tuple and this corpus has few distinct ones. The manifest
removes the listing work for corpora with many origin directories; it
does not move extraction on `examples`. See Workstream 3 in
[architecture-plan.md](architecture-plan.md).

## Phase 3 baselines (Workstream 4, metrics, `8ecf2576`)

One unprofiled `scan_bench.py examples --jobs 16` each, current tree
vs parent (`9b58351c`) in a worktree, same `--work` folder:

| Stage | WS4 `8ecf2576` | parent `9b58351c` |
|---|---|---|
| wall | 91.18s | 90.06s |
| write | 41.20s | 40.29s |
| write.metrics | **7.44s** | 8.75s |
| write.flows | 16.39s | 14.43s |

Isolated measurements (real scan DB): `entry_points_reaching`
3.95s → 2.64s sharded across 8 workers (identical result);
`reached_file_ids` 3.54s → 0.13s replacing the recursive CTE with a
BFS over the loaded `temp._lu_edges` (identical reached set).
Relations batch parallelization was tried and reverted: returning
1,001,375 `DataRelation` dataclasses across the process boundary
cost 29.69s vs 8.26s serial. See Workstream 4 in
[architecture-plan.md](architecture-plan.md).

## Tier 1 investigations (2026-12-29, all measured neutral)

- **Benchmark**: `scan_bench` gained a `full-results` scenario
  (`store_results=True`, `results.fill` + `results.write_tables` stages,
  `f9a53fb8`), so the fill phase is now measurable.
- **`_prepare` threading**: read/hash on 8 threads, sequential
  fingerprint/JCL phases preserved. `prepare` 9.55s vs 9.76s at
  `--jobs 1` — the sequential JCL decoding phase dominates, not
  read/hash. Reverted.
- **Shared copybook-expansion cache**: serial Tachyon profile shows
  `expand_copybooks` 16.85s cumulative of 182s, of which actual member
  expansion compute (`_compute_shared_member`/`_expand_member`) is
  ~8s (the per-worker LRU already serves hits). A cross-process pickle
  store would save <1s wall at 16 jobs. Not built.
- **Facts during extraction**: not attempted. Fact derivation is
  ~250 lines of workspace-coupled code (`UnitFacts`, `ScopeRow`,
  `_flow`/`_calls`, navigation, `jcl_common`) producing
  workspace-only types, and `scan` may not import `workspace`.
  Doing it means moving the derivation down into `cobol`/`scan` with a
  schema-version bump — a design pass of its own, not an incremental
  step. The cheaper alternative (store expanded text) still leaves
  `change-scope` re-parsing and re-deriving everything.

## Early `copybook-impact` experiment (rejected)

Starting `copybook-impact` at once with `reach` and `change-scope`
instead of after `change-scope` ends, one full `--jobs 16` storing
scan each on the examples corpus, cold facts caches:

| First wave | Sequenced (current) | All at once |
|---|---|---|
| `reach` | 46.92s | 54.69s |
| `change-scope` | 46.90s | 54.69s |
| `copybook-impact` | 7.65s | **136.92s** |
| `storing each program's analysis results` | 78.11s | **161.18s** |
| data items / field flows | 107,463 / 193,635 | 107,342 / 193,421 |

`copybook-impact` snapshots stored graph parts once at start and
parses only the missing ones itself: started early, it found no parts
kept yet and parsed the whole corpus while contending with the other
two pools. The sequenced order in `results.fill` stays.

## Facts moved down into extraction (Tier 1.1)

Fact derivation moved from `lucille.workspace.agent.facts` into
`lucille.cobol.analysis.file_facts`; `lu scan` workers derive facts
once during extraction and store them in the new `file_facts` table
(schema version 13), which `change-scope` and the agent tools read
back instead of re-parsing. One unprofiled
`scan_bench.py examples --jobs 16 --repeat 1 --warmup 0 --scenarios
full-results` each, current tree vs parent (`7d6a1c0d`) in a worktree,
same `--work` folder:

| Stage | Fact move-down | parent `7d6a1c0d` |
|---|---|---|
| wall | 152.82s | 156.09s |
| extract | 43.06s | 27.15s |
| results.fill | 67.56s | 83.18s |
| results.write_tables | 22.54s | 24.97s |
| write | 21.53s | 23.66s |
| write.flows | 13.37s | 14.71s |
| prepare | 9.87s | 10.60s |
| write.metrics | 6.70s | 7.19s |
| discover | 3.51s | 3.81s |

Wall is within noise (−2.1% on a single run each), but the stage trade
is the design: extraction pays the derivation once (+15.9s) and
`results.fill` stops re-deriving it (−15.6s). The durable win is
downstream: `change-scope` and the agent tools now read stored facts
instead of re-parsing and re-deriving per file.

## Incremental derived stages carried by input fingerprint (Tier 2.1)

Flows, metrics, and relations are pure functions of the inserted
`files`/`connections` (relations also of the carried `field_flows`,
metrics also of the suite/artifact files on disk), so `lucille.scan.derived`
fingerprints those inputs, records them in `scans.detail_json` as
`derived_fingerprints`, and carries the previous scan's rows instead of
re-deriving when the fingerprint still matches (SQLite only; any carry
failure falls back to recompute). One unprofiled
`scan_bench.py examples --jobs 16 --repeat 1 --warmup 0 --scenarios
noop,full-results` each, current tree vs parent (`4e18a101`) in a
worktree, same `--work` folder:

| Scenario / stage | Tier 2.1 | parent `4e18a101` |
|---|---|---|
| noop wall | 43.19s | 56.46s |
| noop write | 26.02s | 37.50s |
| noop write.flows | — (carried) | 14.21s |
| noop write.metrics | — (carried) | 6.98s |
| full-results wall | 163.42s | 171.29s |
| full-results write | 26.20s | 26.10s |

A no-change incremental scan is 23.5% faster; the remaining write time
is deferred indexes, results carry, fingerprinting, and sync. A fresh
scan has nothing to carry, so `full-results` is unchanged within noise.

## Blob store for the double read/hash (Tier 2.2, measured no-op)

`_prepare` reads and SHA-256-hashes every file; `_scan_file` reads and
hashes it again. A content-addressed blob store written once by
`_prepare` (workers read blobs by hash) would remove the second pass.
Measured on `examples` (5,855 files, 35.6 MB corpus): a targeted timing
of one full read+hash pass costs **1.27s serial** (read alone 0.57s) —
the whole saving available. A serial Tachyon profile of a full scan
confirms it: `_scan_file`'s 215s cumulative is 201s inside
`_dispatch_extract`, and `read_bytes`/hashing never reach the top-80
cumtime cutoff. The blob store would have to *add* a 35.6 MB write pass
in `_prepare` plus blob-dir reads in workers, and at jobs=16 the second
pass is parallel anyway. Net: neutral-to-negative, so not built —
same conclusion as Workstream 3's byte-handoff variant. The corpus is
too small for IO to matter; the real costs are `Path.is_dir` /
`_copybook_directories`, `_derive_facts`, and `decode`.

## Covering index (Tier 3, measured no-op)

Every write-phase read of `files`, `connections`, `field_flows`, and
`flow_nodes` is a full scan in `id` order, which a covering index
cannot speed up. The one filtered write-phase query — metrics'
sharded `_reaching_for` (`WHERE entry_point_id IN (...) ORDER BY id`,
2.69M `flow_nodes` rows) — was measured on a copy of a real scan
database: a covering index on
`(entry_point_id, id, parent_id, file_id, detail_json)` cut it from
2.65s to 2.39s serial (−10%), and it already runs sharded across
workers, so the wall saving is ~0.03s. The remaining filtered queries
are consumer-side (`findings`, `metrics_cli`, `testdata`) on small
tables, where extra indexes cost more in build time than they save.
Not built. The other two Tier 3 suggestions were not pursued either:
Postgres parallel reads cannot be validated without a Postgres server,
and typed detail columns are a schema migration with no measured
bottleneck behind them.

## `_copybook_directories` memoized by search order

`_derivation_stamps` listed every copybook base's subdirectories (a
stat per entry) for every program, although programs in one directory
search the same order (`runner._copybook_dirs`). Timed over the real
`examples` bases: 21 ms per call × 1,166 programs = 24.6 s serial.
`_copybook_directories` now memoizes by its `copybook_dirs` tuple for
the worker's lifetime (directory stamps stay mtime-keyed in
`facts_stamp`). One unprofiled
`scan_bench.py examples --jobs 1 --repeat 1 --warmup 0 --scenarios
full` each, current tree vs parent (`483d2dc1`) in a worktree, same
`--work` folder:

| Stage | Memoized | parent `483d2dc1` |
|---|---|---|
| wall | 271.29s | 290.93s |
| extract | 207.62s | 227.76s |
| write | 42.83s | 42.63s |

## `change-scope` fingerprint validation cached per chain

Profiling `results.fill`'s `change-scope` against a scan DB with the
scope tables emptied (stored `file_facts` present): serial, profiled,
40.52s. Stored facts are used (no re-parse), but every stamp's
preprocessor folding re-ran `preprocessors.fingerprint`, which
re-stamps (re-reads and hashes) the config and every hook file —
~10s of the profile in `stamp`/`_stamp`/`_fingerprint_chain`.
`_facts_cache._with_preprocessors` now caches the fingerprint by
`(directory, preprocessors.chain_key(directory))`, a stat-only
description of the chain — the same mtime-based envelope the digest
cache already trades in. `preprocessors._stamp` and `fingerprint`
themselves still re-read content (a metadata-keyed `_stamp` cache was
tried first and broke the same-stat content-change tests).
Re-profiled the same way: **32.02s (−21%)**; the remaining cost is
serial scope-table writes (`synced`, `_keep_graph_parts`,
`ScopeDatabase.write`) and `FactsStore.facts` stamp validation.

## `reach --all-paths` re-analyzes everything (profiling, no change yet)

`results.fill`'s `reach --all-paths LUCILLE-SCAN-FILL . --store-only`
against a `--no-results` scan DB (`file_results` empty, `file_facts`
present): 20.6s unprofiled. The parent spends ~1.6s (`FactsCache.holds`,
`_rows`); the rest is 16 isolated workers running `store_reports` →
`scan_one` per file, which parses and runs the lineage analyzers
(`FieldFlowAnalyzer`, `XrefAnalyzer`, `DynamicCallAnalyzer`) and stores
the report. Stored `file_facts` are not consulted: only `file_results`
rows are. A serial probe of `store_reports(..., workers=1)` on the
100 largest programs puts parse at ~48% and analyzers at ~36% (the
probe passed no `copybook_paths`, so expansion is understated). The
win, if any, is structural: serve the lineage reports from the
`file_facts` the scan already derived, without a second parse — needs
an equivalence design first, since `scan_one`'s analyzer settings
differ from scan extraction's. Concurrent fill already beats
sequential (reach and `change-scope` finish together in ~37s), so
staggering the two is not the lever.

## `reach --store-only` served from stored `file_facts`

`results.fill`'s `reach --all-paths LUCILLE-SCAN-FILL . --store-only`
now stores the lineage report of every program the scan's `file_facts`
already derived, without re-parsing (`lucille.cobol._stored_lineage`).
`store_reports` then scans only the remainder. Guards: the facts must
carry a lineage report with no problems, the extraction's stamps must
lie inside the scan root, and every COPY the file made must resolve to
the same file under the run's search order as under extraction's
nearest-first order (the two orders differ on namesake copybooks —
`test_bug_hunt_1209`). Stamps are not revalidated at synthesis time:
every reader (`FactsCache.holds`/`get`, `results.write_tables`) checks
them before trusting an entry, so a file edited since the scan is
rescanned then.

On `examples` (1,000 programs) 549 are synthesized; the other 449 fail
the resolution-order guard and 2 have stamps outside the root. Cold
`reach --store-only` on a fresh DB copy: 21.8–22.8s vs 20.6s before —
the synthesis pass (8.1s, dominated by unpickling the full
`DerivedFacts` blobs) roughly cancels the workers it saves. The win is
in the full scan, where fill runs concurrently with the rest of the
write phase: `full-results@j16` **143.58s (fill 55.00s)** vs parent
`89a9d7f7` **152.89s (fill 64.38s)** — fill −9.4s, wall −6.1%.

## Serial extraction hotspots (workstream 1)

Profiling 1,000 COBOL programs in one process (568s profiled) showed the
extraction cost is serial CPU work, not worker cache misses: 16 cold
worker slices over the same 1,000 programs cost 193s vs 180.5s warm
(7%). Three fixes, all behaviour-preserving:

* `scan/cobol.py::_display_for` computed `_scan_root` and
  `Path.relative_to` on every report location (40,398 calls for 40
  programs). It now computes the root once, uses a `str` prefix fast
  path, and memoizes per file.
* `cobol/analysis/redundancy.py::_normalize_text` split every operand
  and detail string on quoted literals even when it held none. Text
  without a quote character now normalizes in one pass.
* `scan/runner.py::_note_preprocessors` called
  `preprocessors.fingerprint` per file (5,855 calls for 89 folders).
  `_Context.preprocess_by_dir` memoizes the fingerprint per folder.

40-program slice: 6.53s → 5.36s. `full-results@j16` on `examples`:
**131.5–131.7s (fill 53.0–53.8s)** vs parent `25db5c35` **138.72s
(fill 53.85s)** — wall −5.1%, extract 39.9s → 36.5s, prepare 10.0s →
6.6s.

## change-scope: copybook folder stamps once per build

`change-scope` (run by `results.fill`) stores each program's call-graph
part through `CodebaseGraphBuilder.keep` → `_store_part`, which called
`directory_stamps(self.copybook_paths)` for every file: 1,000 programs
re-listed the same copybook folders 1,000 times. `_copybook_stamps`
caches the stamps for the build (reset by `begin_build`).

Cold `change-scope` on `examples` (scope tables cleared, same DB copy):
**24.4–24.6s** vs parent `3980fb77` **34.24s** — −28%. `full-results@j16`
**139.2–139.7s (fill 55.1–55.2s)** vs parent **144.48s (fill 60.24s)** —
fill −5.1s, wall −3.7%.

## write.flows: walk the call trees with the cyclic collector off

`write_flows` was ~16.3s of the scan: `load_graph` 0.8s, `find_entry_points`
0.12s, the tree walk 8.5s, inserting 2.69M `flow_nodes` rows 5.3s, deferred
indexes 2.8s. Profiling the walk put `~:0(<GC>)` at **4.59s (34%)** — the
top entry. `build_tree` + `_tree_rows` allocate millions of short-lived
`Node`s and row tuples that are acyclic, so the collector finds nothing to
free and only pays for the traversal.

`flows._walk_entry` now runs `build_tree` + `_tree_rows` inside
`flows._no_gc` (a `gc.disable()`/`gc.enable()` context manager), and every
walk site goes through it: the serial path, the worker path, the
non-SQLite/in-memory fallbacks and the worker-failure retry.

Interleaved A/B on the `examples` DB (5 rounds, min):

| walk | GC on | GC off |
|---|---|---|
| serial (1,757 entry points) | 8.40s | **5.65s** (−33%) |

The insert loop is unaffected (3.85–3.96s off vs 3.90–3.99s on): the rows
are tuples of primitives, so it was left alone. Its breakdown is offset
0.72s, `executemany` 4.49s, deferred indexes 2.86s.

With the collector off the worker pool's balance changed: a worker's
warm-up loads the whole `ScanGraph` (spawn ~1.7s, 8 warm-ups ~3.7s), which
8 workers no longer earn back. Serial 7.16s min / 7.23s median, 4 workers
**6.40s / 6.53s**, 8 workers 7.30s / 7.38s — so `_MAX_TREE_WORKERS` is now
4.

`full-results@j16` on `examples` (machine loaded, two runs each, best pair):
**166.30s (write.flows 17.47s)** vs parent `b2d298e8` **172.74s
(write.flows 20.64s)** — `write.flows` −3.2s (−15%), wall −3.7%.

## results.fill: stamp memo and relation detail cache

`results.fill` was 53.0s of a 134.7s scan. Two passes inside
`results.write_tables` were re-doing the same work per row:

* **`_stamps_current` re-stamped the same paths thousands of times.** The
  1,000 stored results carry 39,943 stamp entries over only 3,354 distinct
  paths — 32 copybook folders stamped 30,784 times, once per program.
  `_stamps_current` now takes an optional `seen` memo dict and
  `_insert_table_rows` passes one for the whole pass.
* **`json.dumps(r.detail, sort_keys=True)` ran 1,001,375 times for 2,414
  distinct detail dicts** (empty for most, a few keys for the rest).
  `relations._relation_rows` serializes each distinct detail once, the same
  trick `flows._tree_rows` uses.

Interleaved A/B on the `examples` DB (3 rounds each, parent `0bbbc5ff` in a
worktree, same DB copy):

| pass | parent | branch |
|---|---|---|
| `_insert_table_rows` | 7.53–7.64s | **6.00–6.04s** (−21%) |
| `write_relations` | 20.68–20.94s | **18.24–18.41s** (−12%) |
| both, in one transaction | 30.18–30.50s | **25.95–26.48s** (−14%) |

The cyclic collector stays on for the relations write. Turning it off
around `derive_relations` measured 2.1s faster in isolation (9.9s → 7.8s)
but 1.2s *slower* end to end — a 2×2 A/B of GC on/off × plain/cached rows
(5 rounds, medians):

| | plain rows | cached rows |
|---|---|---|
| GC on | 14.47s | **12.95s** |
| GC off | 15.78s | 14.12s |

The million `DataRelation`s and row tuples pile up with the collector off
and it then runs during the insert. `flows.py` keeps its collector-off walk
(measured a clear win there); the shared helper is `scan/gc.py::no_gc`.

`full-results@j16` on `examples` could not be paired this round: the machine
load swung between runs (parent 132.11s and 171.41s, branch 156.47s and
149.84s, with untouched `write.flows` moving 12.6s → 18.5s), so the stage
numbers above are the measurement.

## results.fill: `chain_key` reads the config by stat alone

The two fill commands run concurrently and `change-scope` is the longer one.
During a scan the scope tables are empty, so it takes the **cold** path
(26.8s), not the warm one (7.3s): `ScopeDatabase.files()` finds no current
row and every program is written from the facts store.

Profiling the cold path put `preprocessors._stamp` at the top: 39,979 calls
for the same `lucille.toml` (2 distinct configs). The chain is
`_facts_cache._preprocessor_tag(directory)` → `preprocessors.chain_key` →
`_chain_for` → `_read_chain` → `_stamp`, and on Windows `_stamp` reads the
file and SHA-256s it on every call. `chain_key`'s own docstring says it
"never reads content, so a change under identical metadata is not seen here
— unlike `fingerprint` itself", so the read was never part of its contract.

`_chain_for` and `_read_chain` now take `content=False`, which `chain_key`
passes: the config is trusted by `_stat_key` alone and the chain is held
without a content stamp. A later content-checked read (`fingerprint`,
`cache_safe`, `apply`) stamps it and still sees a same-size edit under
identical metadata — the four tests that enforce that contract
(`test_dependency_content_change_with_unchanged_stat`,
`test_fingerprint_tracks_declared_hook_dependencies`,
`test_fileaid_card_dependency_invalidates_hook_and_card_caches`,
`test_an_edit_of_the_same_size_within_a_second_is_run`) pass.

Interleaved A/B of the cold `change-scope` command (3 rounds, parent
`65e43417` in a worktree, same DB copy with the scope tables emptied):

| round | parent | branch |
|---|---|---|
| 0 | 32.40s | **22.27s** |
| 1 | 24.22s | **19.35s** |
| 2 | 22.84s | **19.13s** |

`reach --all-paths --store-only` is unchanged (0.73–0.90s vs 0.82–0.84s): it
does not stamp the config per file. In a full `lu scan -v --jobs 16` the
fill command reports `change-scope: done within 22.27s` on the branch
against `31.86s` on the parent.

Two things measured and dropped:

* **Batching `ScopeDatabase._write_statements`** (one `executemany` per file
  instead of one `INSERT` + one `executemany` per statement): A/B on
  `ScopeDatabase.write` gave parent 10.52 / 9.27 / 9.45s against branch
  10.29 / 9.60 / 10.95s — noise. The 1.2s the profile shows there is
  `json.dumps` of the operands, not the round trips.
* **zlib level 1 for the heavy payload** (198.4MB of JSON → 14.5MB at level
  1 in 0.17s, against 8.9MB at level 6 in 0.87s): a 0.7s saving for 5.6MB
  more on disk per scan, not taken.

The remaining cold-path cost is `ScopeDatabase.stored_facts` (2.9s, of which
`pickle.loads` is 3.2s over 115MB of unpickled objects) and `_blob`'s
`json.dumps` + zlib (2.8s).

## reach --store-only: `_already_stored` called once, not once per path

`reach --all-paths --store-only` is the other half of `results.fill`'s first
wave, and after the `chain_key` fix it finishes within 0.01s of
`change-scope` (24.16s vs 24.15s), so the fill's critical path is
`max` of the two.

`store_lineage_from_facts` (the first phase of `--store-only`) took 4.3–5.6s
and stored **0 of 1,000** files. The cause was a list comprehension:

```python
todo = [
    p
    for p in unique
    if p not in _already_stored(str(options.cache_dir), unique, options)
]
```

`_already_stored` builds a digest for every path and runs one
`SELECT digest FROM file_results WHERE digest IN (...)` — so the
comprehension ran that 1,000-digest query **once per path**, 1,000 times.
Instrumenting the call showed exactly 1,000 calls of ~5ms each per
invocation. Hoisting it out of the comprehension:

```python
already = _already_stored(str(options.cache_dir), unique, options)
todo = [p for p in unique if p not in already]
```

Interleaved A/B of the `reach --all-paths --store-only` command (3 rounds,
parent `957d2300` in a worktree, same DB copy with `file_results` emptied):

| round | parent | branch |
|---|---|---|
| 0 | 17.87s | **16.12s** |
| 1 | 20.30s | **15.72s** |
| 2 | 19.56s | **16.50s** |

The phase itself went 4.5–5.6s → 0.82s (one call, 0.006s). The command's
remaining ~15s is interpreter startup and imports, which this does not
touch.

## Empty-database scan: `reached_file_ids` seed query

A scan into an empty database skips the carry paths entirely (no previous
`flows`/`metrics` fingerprint), so the write phase is `write_flows` +
`write_metrics` + `write_relations` + `results.fill`. Profiling it put
`reachability.reached_file_ids` at 2.5s inside `write_metrics` →
`findings.unused_rows` → `_unreached_programs`.

The cost was the seed query, not the walk:

```sql
SELECT n.file_id FROM flow_nodes n
JOIN entry_points e ON e.id = n.entry_point_id
WHERE n.file_id IS NOT NULL AND e.kind != 'program_entry'
UNION SELECT file_id FROM entry_points
WHERE kind != 'program_entry' AND file_id IS NOT NULL
```

`flow_nodes` holds 2.7M rows and `entry_points` 1,757; the join made
SQLite probe the entry table per row. Reading the root ids into a
subquery instead:

```sql
SELECT n.file_id FROM flow_nodes n
WHERE n.file_id IS NOT NULL AND n.entry_point_id IN
  (SELECT id FROM entry_points WHERE kind != 'program_entry')
UNION SELECT file_id FROM entry_points
WHERE kind != 'program_entry' AND file_id IS NOT NULL
```

Same 4,859 seeds, 2.4s → 0.7s; `reached_file_ids` 3.07s → 1.04s.

Interleaved A/B of a full `lu scan . --jobs 16 --db <empty>` (2 rounds,
parent `21d8ca35` in a worktree, fresh DB each run):

| round | parent | branch |
|---|---|---|
| 0 | 128.33s | **119.14s** |
| 1 | 120.17s | **117.90s** |

The rest of the empty-DB write phase, unchanged: `write_flows` 9.6s
(`_store` 4.5s, `_build_trees_parallel` 3.8s), `write_metrics` 6.7s
(`findings.unused_rows` 2.6s, `_store` 2.7s), `write_relations` 6.5s
(`derive_relations` 5.5s), `results.write_tables` 4.6s
(`_insert_table_rows_indexed` 4.3s, `_stamps_current` 2.2s).

## derive_relations: `emitted_batch` keyed by edge, not by (edge, program)

`_derive_batch_relations` records the edges a batch step emitted so
`_emit_program_relations` can skip them. It was a
`set[tuple[str, str, str, str, int]]` — one 5-tuple per (edge, program) —
which on the examples corpus is **1,535,661 keys over 162,151 edges**.

It is now a `dict[tuple[str, str, str, str], set[int]]`: one set per edge,
`setdefault(edge, set()).update(reachable)` at the emit site and
`info.id in emitted_batch.get(edge, ())` at the skip site. A micro-benchmark
of the build alone: 0.50s → 0.23s, 162k objects instead of 1.5M.

In-process A/B of `_derive_batch_relations` on the examples DB (4 rounds
per process, two interleaved processes, parent `9e600ba1` in a worktree):

| | parent | branch |
|---|---|---|
| rounds 1–3 | 5.40–5.79s | **4.30–4.45s** |

End-to-end `derive_relations` (subprocess, 3 interleaved rounds):
parent 13.96 / 14.46 / 14.13s → branch **11.82 / 12.02 / 11.75s** (−16%).

Two other candidates measured and dropped:

* **Comparing `_feeds` fields instead of the `(name, kind)` tuple** in
  `_emit_step_relations`: 5.10s vs 5.07s — noise.
* **Skipping `_FieldEvidence` when there are no field flows**: the profile
  shows 2.7s there, but `_FieldPairs` is lazy — it only collects candidates
  and returns `False`, so the 2.7s is the candidate collection itself, not
  a check that could be skipped without changing what `resolve()` sees.

## derive_relations: outputs indexed by paired input DD

`_emit_step_relations` tested every `(src, dst)` pair with `_feeds`, which
is `src.name/kind != dst.name/kind and src.fed_into(dst.written_from)`.
Only 1 of 7,994 steps on the examples corpus has paired outputs
(`written_from`, ICETOOL `FROM`), so the test is almost always just the
same-store check — but the loop still walks every output for every input.

`_step_outputs_by_dd` splits a step's outputs into the paired ones (by DD)
and the rest, and `_fed_outputs` returns, for one input, the unpaired
outputs (unless the input is `paired_only`) plus the paired ones whose
`written_from` names one of the input's DDs, in the original order. The
unpaired case returns `outs` unchanged.

In-process A/B of `_derive_batch_relations` (3 interleaved processes, 3
rounds each, parent `7dd487c6` in a worktree):

| | parent | branch |
|---|---|---|
| median | 4.38s | **4.26s** |

The relation rows are byte-identical (same 1,001,375 rows, same digest).

The line-level timing that motivated this: `_feeds` 0.31s, `_is_sort_pair`
0.13s, `_FieldEvidence.check` 0.34s, `_edge_detail` 0.75s, `DataRelation`
construction 2.27s — the dataclass construction is the real cost, and it
is not addressed here.

## derive_relations: `_FieldPairs.resolve` reads only the programs in scope

`_FieldPairs.resolve` scanned the whole `field_flows` table and filtered
in Python:

```sql
SELECT file_id, source, target FROM field_flows
WHERE source != '' AND target != '' AND source != target
```

On the examples corpus that is 184,676 rows, of which only 3,559 belong to
the 342 programs the derivation collected candidates for. The query now
filters by `file_id IN (...)` with the collected program ids.

`resolve()` alone: 0.124s → 0.004s. End-to-end `derive_relations` is
unchanged within noise (6 interleaved processes, 6 rounds each: branch
median 6.30–6.42s vs parent 6.27–6.48s) — 0.12s is 2% of 6.2s. The
relation rows are byte-identical (1,001,375 rows, same digest).

Also measured while looking at this: `_FieldEvidence` costs 0.47s in total
(init 0.03s, `check` 0.37s over 972,706 calls, `finish` 0.07s) — not the
2.7s an earlier profile suggested, which was the whole evidence loop
including the pair scan.

## flows carry: one executemany per table, ids assigned arithmetically

`flows._carry_rows` copied the previous scan's `entry_points` (1,757 rows)
and `flow_nodes` (2,694,080 rows) with one `insert_returning_id` per row —
2.69M individual `INSERT` statements, each needing its generated id back so
the next row could point at it as `parent_id`. The profile put
`insert_returning_id` at 5.35s of the 6.84s `_carry_rows`.

Both tables are now inserted with one `executemany` each. The ids are the
block's, consecutive from the first, so `entry_map` and `parent_map` are
arithmetic (`len(values) + 1`) instead of a `lastrowid` read per row.

Interleaved A/B of `carry_flows` on the examples DB (3 rounds per process,
two interleaved processes, parent `f9359c1b` in a worktree):

| | parent | branch |
|---|---|---|
| rounds 1–2 | 12.50–12.88s | **10.87–10.91s** |

The carried rows are byte-identical: 2,694,080 `flow_nodes` and 1,757
`entry_points`, same digests, same counts per kind.

## CopybookFiles: the preprocessor fingerprint once per folder

`CopybookFiles.__init__` folded each copybook's preprocessor fingerprint
into its hash through `content_sha(path, sha)`, which called
`preprocessors.fingerprint(dirname)` per file. The examples corpus has
2,324 copybooks in one folder, so the same `lucille.toml`, module and
dependency were stamped **6,972 times** (2,324 × 3) for 3 distinct files.

`content_sha` now takes an optional `tag`, and `__init__` computes the
fingerprint once per folder and passes it. `_stamp` calls 6,972 → 90.

Interleaved A/B of `CopybookFiles.__init__` on the examples corpus (4
rounds per process, two interleaved processes, parent `33e52b43` in a
worktree):

| | parent | branch |
|---|---|---|
| rounds 1–2 | 1.55–1.61s | **0.58–0.67s** |

The 2,324 folded hashes are byte-identical (same digest).

Also measured and dropped: batching `derived._feed_rows` into one
`hasher.update` per cursor (a micro-benchmark said 1.6s → 1.0s, but
end-to-end `base_fingerprint` was 1.21–1.30s vs 1.19–1.28s — neutral).

## CopybookFiles: resolve with os.path.realpath, not Path.resolve

`CopybookFiles._resolved` called `Path(path).resolve()`. In Python 3.15
`Path.resolve` is `self.with_segments(os.path.realpath(self, strict=strict))`
— the same resolution plus the `Path` wrapper. Calling `os.path.realpath`
directly and wrapping the result in `Path` keeps the contract (same paths,
same TOCTOU re-check before a read) and drops the wrapper.

The first measurement (0.93s → 0.54s over 200 programs) was an artifact:
the second pass ran with the OS cache warm. Re-measured with the order
controlled (fresh `CopybookFiles` per variant, alternating which variant
goes first, 3 rounds):

| | `Path.resolve` | `os.path.realpath` |
|---|---|---|
| round 0 | 7.49s | 8.90s |
| round 1 | 7.54s | 7.41s |
| round 2 | 7.41s | 7.29s |

The first variant in a process pays ~1.4s of cold-cache cost, whichever it
is. On the 2,346 distinct paths the pass resolves (20,654 `realpath` calls
after the per-lookup memo), alternating A/B gives 0.318–0.328s vs
0.359–0.368s — **~0.04s saved**, 0.5% of the 8.8s pass. The 200
fingerprints are identical. The tests that simulate a symlink swap now
patch `os.path.realpath` instead (`test_scan_context_memo.py`,
`test_scan_shadowed_members.py`).

## reach --store-only: honour LUCILLE_COPYBOOK_ORDER=nearest in the guard

`store_lineage_from_facts` serves `reach --store-only` from the scan's
`file_facts` instead of re-parsing, but only for a file whose COPYs resolve
to the same members under the run's search order as under the extraction's
nearest-first order (`_resolves_the_same`). `lu scan`'s fill sets
`LUCILLE_COPYBOOK_ORDER=nearest`, so the run ranks namesakes by nearness
too — yet the guard compared against the raw `--copybook-path` order, which
is path-sorted. Every program whose COPY resolved to a namesake in a nearer
folder than the first listed one was therefore left to be re-parsed.

The guard now re-sorts the run's folders nearest-first when that variable is
set. On the examples corpus (1,000 programs, `LUCILLE_COPYBOOK_ORDER=nearest`):

| | synthesized | `store_lineage_from_facts` |
|---|---|---|
| parent | 962 / 1,000 | 3.55–3.97s |
| branch | **995 / 1,000** | 3.79–4.14s |

The 5 left are 3 real stem ambiguities (a `.bms` and a `.cpy` share a stem)
and 2 files whose stamps lie outside the root. The extra 33 files no longer
reach the isolated re-parse workers: `reach --all-paths --store-only` on the
same database went 8.24–8.93s → 6.48–6.58s.

## reach --store-only: filter file_facts by path in SQL

`_stored_blobs` read every `file_facts` payload in the scan database and
filtered to the wanted paths in Python. It now filters with
`f.path IN (...)` in SQL (`_rows_in`, 500 placeholders per chunk for
SQLite's variable limit), for both `file_facts` and the `includes`
connections.

`_stored_blobs` on the examples database, by number of wanted paths:

| wanted | parent | branch |
|---|---|---|
| 1 | 0.193s | **0.025s** |
| 10 | 0.164s | **0.045s** |
| 100 | 0.140s | **0.049s** |
| 1,000 | 0.150s | **0.132s** |

A full fill wants all 1,000 programs, so the end-to-end saving there is
small (~0.02s); the win is for partial runs (`reach` on a few files, a
`change-scope` over one program). The remaining cost of
`store_lineage_from_facts` is unpickling the payloads (2.38s of 3.8s).

## change-scope: batch ScopeDatabase.write

`ScopeDatabase.write` wrote each file on its own: six `DELETE`s, one
`INSERT ... RETURNING id` for `scope_files`, one per statement (200,000 on
the examples corpus) and one `executemany` per table per file. It now
collects the rows of the whole call into a `_Batch` and inserts them with
one `executemany` per table; on SQLite the ids of `scope_files` and
`statements` are assigned in Python, one past the table's highest, as
`flows._store` does for `flow_nodes`. PostgreSQL keeps
`insert_returning_id`.

Cold `change-scope` on the examples corpus (scope tables emptied, 3 rounds
per variant, interleaved):

| | parent | branch |
|---|---|---|
| rounds 1–3 | 22.92–23.06s | **19.47–20.55s** |

**−3.0s** (22.97s → 20.05s). The rows written are identical: 1,000
`scope_files`, 201,755 `statements`, 163,710 `statement_operands`. The
remaining cost is `stored_facts` (2.8s unpickling `file_facts`), `_blob`
(2.5s `json.dumps` + zlib) and the stamp pass.

## file_facts: a compact lineage column

`file_facts.payload` is `zlib.compress(pickle.dumps({"derived": DerivedFacts,
"stamps": ...}))`. `reach --store-only`'s `store_lineage_from_facts` and
`change-scope` both unpickled the whole `DerivedFacts` for 1,000 programs
(2.48–2.89s) just to read `derived.lineage` (reach) or `facts.scope` /
`facts.statements` (change-scope).

`lucille.cobol.analysis.file_facts` now defines a `LineagePayload` (the
lineage report plus its stamps), built by `lineage_payload(facts, stamps)` and
read back by `read_lineage_payload(blob)` (zlib-pickled; JSON was slower).
`ScannedFile.lineage_blob` carries it out of `runner._extract_cobol` and
`store._insert_facts` writes it into a new `file_facts.lineage BLOB` column
(`SCHEMA_VERSION` 13 → 14, `FACTS_VERSION` "15" → "16"). `_stored_lineage`
selects `ff.lineage, ff.payload` and prefers `lineage`; a NULL `lineage` (a
row written by an older lucille, or a `file_facts` row rebuilt without it)
falls back to unpickling `payload`.

On the examples database (1,000 programs):

| | payload | load | build |
|---|---|---|---|
| whole `DerivedFacts` | 14,087,441 B | 2.48–2.89s | — |
| lineage only | **5,429,973 B** | **0.76–1.2s** | **0.71s** |

`store_lineage_from_facts` (fresh cache copy, `file_results` emptied, 3
rounds, 995 stored either way):

| | parent | branch |
|---|---|---|
| rounds 1–3 | 3.63–4.01s | **2.59–2.74s** |

`reach --all-paths --store-only` (5 interleaved rounds, fresh database
copies):

| | parent | branch |
|---|---|---|
| rounds 1–5 | 6.47–6.93s | **5.15–5.51s** |

**−1.2s** (~18%) on reach. What remains in `store_lineage_from_facts` is
`cache.put` (1.95s: JSON + zlib + SQLite writes) and the copybook guard pass
(0.63s); the compact load is now 0.76s of it. The schema bump makes the next
`--incremental` run fall back to a full rebuild once (as every schema bump
does).

`change-scope` still unpickles `payload` (it needs `derived.scope` and
`derived.statements`), so it does not benefit from this column yet; the same
trick would need a second compact column for the scope/statement facts.

## Equivalence check: the optimised tree against the baseline

Full rebuilds of `examples` (`lu scan --jobs 16`, one with `--no-results`)
at the pre-optimisation commit (`7f54c340`) and at the branch tip were
diffed table by table, normalising only the worktree's own
`src/lucille/.../system_copybooks` path (it shows up in 70
`lint_findings.path` values and 2 `extract_json` rows when the baseline is
checked out elsewhere).

* `--no-results`: every table identical.
* With results: 25 of 29 shared tables byte-identical, including
  `data_relations` (1,001,375 rows, digest `dc4d03c4d9556a38`),
  `flow_nodes` (2,694,080) and `field_flows` (193,635); `data_items`
  107,463. The `scope_*` tables match row for row once keyed by
  `scope_files.path` (the batching assigns ids in a different order).
  `file_facts` is new (schema 14, expected).
* Found and fixed here: 1,601 `statements.text` values were `""` for
  copybook-sourced statements when the scan ran from a cwd other than the
  root (`bd9b6758`). `scan/cobol.py::_read_lines_for` resolved only the main
  file's display spelling against `path`, so a copybook's root-relative
  name was read relative to the process cwd. With the fix the branch's
  `statements` matches the baseline exactly (0 empty rows).
* `file_results.facts` (2,000 rows) differs in presentation only: path and
  `source_file` spellings (`C:\...\examples\cobol\...` vs `./cobol/...`),
  the copybook search-path text inside `unresolved` messages (absolute vs
  relative), 3 `parse_caveats` and 2 `unexpanded_copybooks` keys the
  baseline's per-question parse emitted and `file_facts` does not, and the
  `origin` field on nested COPY edges in the `graph` namespace (382 of 1,000
  rows): the scan's `CodebaseGraphBuilder` is built without
  `LUCILLE_COPYBOOK_ORDER=nearest`, so `CopyEdge.origin` is left unset. The
  assembled graph answers identically — `programs_using(transitive=True)`
  matches for all 2,570 members of the `scan-speed` corpus, and the edge
  count is unchanged (30,566); the field only disambiguates chains resolved
  under nearest order.

So: the database is equivalent. `SCHEMA_VERSION` (12 -> 14) and
`FACTS_VERSION` ("15" -> "16") mean the next `--incremental` scan after
either bump falls back to a full rebuild once.

## Extraction context computed in the workers

`_scan_all` used to fingerprint every extracted file in the scanning
process after the pool finished: `for source in todo: record.extract =
store.dump_extract(record, context_of(source, ctx, record.reads))`. On
`examples` that loop was 6.6s of the 44.1s `extracting` stage (5,855
`context_of` calls; `CopybookFiles.members` 3.1s, `extract_copy_statements`
3.0s, `preprocessors._stamp` 2.5s, `ntpath.realpath` 2.1s), all serial
while 16 workers sat idle.

The work now happens where the file is extracted. Each worker's warm-up
receives `runner._ContextData` — the slice of `_Context` that `context_of`
reads (`sha`, `CopybookFiles`, `jcl_library`, `asm_context`,
`wrappers_tag`, `preprocess`) — and `scan_file(source, inputs, context)`
sets `ScannedFile.extract_context` and `extract_members` before returning.
`_scan_all` only calls `context_of` for a file no worker extracted (the
pool could not start, or the worker died on it) and merges each record's
`extract_members` back into `ctx.copybooks` (`CopybookFiles.merge_members`)
so `copy_members` still holds every member list the scan read.

`CopybookFiles` also stopped walking `_nested` in `used_members`: it keeps
the hashes it read in `_used` (a list, so the order is the read order) and
`used_members` is a dict comprehension over it.

Cost of shipping the context: pickling `_ContextData` is 0.006s and 2.66 MB
(16 workers: 0.09s to pickle, 0.12s to unpickle), paid once per worker in
its warm-up. Each worker parses the copybooks its own files reach, so the
summed worker time for the fingerprinting is 7.4s against 6.4s serial
(2,292 copybooks parsed once per worker that needs them instead of once in
the parent) — but it is spread over 16 processes.

`lu scan --jobs 16 examples`, full rebuild, interleaved runs:

| stage | before | after |
|---|---|---|
| extracting (rebuild, 16 workers) | 43.6–47.6s | **39.4–39.7s** |
| writing the database | 23.1–24.3s | 20.3–20.5s |
| storing each program's analysis results | 40.4–42.4s | 37.4–37.8s |
| total | 116–124s | **106s** |

The extraction stage is the only one the change touches; the other two
moved with machine noise (they are unchanged code).

Equivalence: a full rebuild at the branch tip was diffed against one at
`76705d6a` (stashed, same checkout, same corpus). 27 of 31 tables are
byte-identical, including `copy_members` (2,292 rows), `files` (5,855),
`connections` (126,204), `data_relations` (1,001,375) and `flow_nodes`
(2,694,080). `file_facts.payload` and `file_facts.lineage` differ in pickle
bytes only (all 1,000 rows unpickle equal); `file_results.facts`,
`scope_files.rows` and `scope_files.stamps` are equal as JSON. An
`--incremental` scan straight after reuses all 5,855 files (`extracted 0,
reused 5855`), so the worker-computed fingerprints match the parent's
exactly.

## Copybook member lists shared between workers

Each worker's `CopybookFiles` parsed a copybook's text once per worker
that reached it (2,292 distinct copybook contents on `examples`, up to
16 parses each). `nested()` now consults an optional `shared` dict keyed
by content hash: the first worker to parse a copybook writes its member
list back, and the others take it from there. `runner._shared_members_cache`
starts a `multiprocessing.Manager` for the extraction and attaches its
dict to the parent's `CopybookFiles`, so the dict pickles to each worker
with `_ContextData`; `_extract` shuts the manager down after the pool
closes and detaches it from the parent's lookup, so the `_scan_all`
fallback still computes in-process. Containment is still checked before
a shared hit is used, and a list read while a preprocessor hook failed
is still not kept (locally or shared). The parent also seeds
`members_by_sha` from the previous database's `copy_members` on every
scan, not just `--incremental`: the rows are keyed by content hash and
extractor version, so a changed member simply misses. Only the member
lists are shared — `_sha` is seeded from `known` and hashing a file is
cheap next to parsing it, and `_index` crosses once per worker.

`lu scan --jobs 16 examples`, full rebuild (extraction stage only; the
other stages moved with machine noise on unchanged code):

| run | before | after |
|---|---|---|
| fresh database (cold) | 43.59s | 41.48s, 42.13s |
| rebuild, database present | 40.30s | 39.94s |

The cold gain is ~4%: the duplicated parses were ~7.4s of summed worker
CPU against a 0.54s worst-worker critical path, so sharing removes CPU
work more than wall time. Pre-warming the parent by parsing every
indexed path was measured at 13.0s serially (2,868 paths, most never
reached by a fingerprint), so it was not done.

Equivalence: `tests/scan/test_scan_parallel.py` (serial vs parallel DB
equality, dead-worker fallback) and `test_scan_incremental.py` pass; the
member lists have the same values, only their source changed.

## Expansion results shared between workers

`memo_expansion` in `lucille.cobol.preprocess._fs_memo` kept each
worker its own LRU of expanded members (512 entries / 32 MB), so a
member every program copies was expanded once per worker. A shared
`Manager` dict now sits behind the local LRU: `_shared_caches` starts
one for the extraction, `_init_worker` attaches it with
`set_shared_expansions`, and `memo_expansion` takes a shared hit only
after the entry's `valid` check (the `(mtime_ns, size)` stamps of every
transitively included file, as before), dropping a stale hit for
recomputation. The store is capped at 2,048 entries (oldest evicted)
and degrades to local-only when it stops answering.

`lu scan --jobs 16 examples`, fresh database (extraction stage):

| | extracting |
|---|---|
| before | 39.58s |
| after | 39.62s |

No measurable gain: a two-worker probe on 70 programs copying the same
member made only 3 shared takes in total (2 stores, 1 hit) — each
worker's local LRU absorbs nearly every repeat, so cross-worker
first-touch is rare and the Manager round-trip offsets it. The change
is correctness-preserving and removes the duplicate CPU work where it
occurs, but it is not a wall-time lever on this corpus; the local LRU
was already doing the work.

## Duplicated analyzers run once per program unit

`extract_program` built one root `ProgramContext` for the call rows,
`rules.program_rules`, `measures.program_measures` and
`findings.cobol_lint`, but `_derive_facts` then built a fresh
`CobolParseView` (fresh contexts) and a fresh `CodebaseGraphBuilder`, so
xref, ProgramFlow, DynamicCall, DeadCode and UnusedVariables each ran
2-3 times per file. The view is now seeded with the extraction root
(`CobolParseView(root=ctx)`), `derive_facts` passes that context into
`CodebaseGraphBuilder.absorb`, and `ProgramContext.unused_variables(...)`
memoizes the unused-variable run per
`(include_copybook_variables, copybook_item_names)` provenance key, so
lint, measures and redundancy share one build. `RedundancyAnalyzer`,
`BusinessRuleExtractor` and `FieldFlowAnalyzer` take a context and reuse
its procedure index, dead-code report and dynamic calls; the value
tracker reuses the unit's `.xref` when given a context. One duplication
stays by design: xref folds a contained program's GLOBAL references into
its parent's report using analyzer-internal data-item identity that
`XrefEntry` drops, so a parent's xref runs once per contained program on
top of its own.

`lu scan --jobs 16 examples`, full rebuild (interleaved stash A/B on one
checkout, fresh database):

| | extracting | wall |
|---|---|---|
| before | 39.545s | 82.88s |
| after | 36.905s, 36.915s | 80.01s, 79.86s |

Extraction is down ~6.7%. Counting analyzer runs through `extract_program`
now gives one per unit (xref: one per unit plus one containment fold per
contained program; pinned in `tests/scan/test_scan_analyzer_dedup.py` and
`tests/cobol/unit/analysis/test_program_context.py`). Equivalence: a fresh
`lu scan` before/after produced content-identical databases (27 of 31
tables byte-identical; `file_facts` blobs differ only in pickle byte
layout, `scope_files.key` and `file_results.digest` are build-fingerprint
stamps, the rest is timestamps) and unchanged health scores.

## Compact `file_facts` blobs for the fill (item 3)

`change-scope`'s fill used to unpickle every whole `DerivedFacts`
payload (`stored_facts`) and re-encode core + heavy JSON/zlib in
`_Batch._file`, and the facts store paid the same unpickle on a cold
start. Extraction now also stores three compact columns in
`file_facts` (schema 15): `core` (`core_payload`, the `facts_json`
shape without heavy fields), `heavy` (`heavy_payload`, the
`encode_heavy` shape) and `scope` (`scope_payload`, a zlib-pickled
`ScopePayload` of scope, scope rows, statements and uses). `synced()`
writes `scope_files` rows straight from the scope blobs
(`stored_scope` + `write_stored`, core and heavy copied verbatim);
`stored_core` / `heavy_facts` serve the facts store from `core` /
`heavy` instead of unpickling `payload`. Graph parts are kept from
the `core` blobs (`_keep_stored_graph_parts`), so `copybook-impact`
still reuses them. Stale or unreadable blobs fall back to computing
the file.

`lu scan --jobs 16 examples`, full rebuild (stash A/B on one checkout,
fresh database, single runs):

| | change-scope | reach | storing results | wall |
|---|---|---|---|---|
| before | 16.56s | 16.57s | 39.61s | 87.9s |
| after | 12.63s | 12.64s | 35.80s | 70.4s |

The fill's pair is down ~24%; the rest of the remaining change-scope
time is stamp validation over every file (`files()`). Equivalence: a
fresh `lu scan` before/after produced databases with identical row
counts on all 31 tables, identical content on every table compared
(`connections`, `data_items`, `field_flows`, `scope_files` rows,
`statements`, `scope_names`, …) and `file_results` facts identical
after stamp normalization; only `file_facts` gained the three new
columns, and `scope_files.key` / `file_results.digest` carry the new
build fingerprint.

## Item 4: file-only layout index for the scan path

`derive_facts`' field lineage (`FieldFlowAnalyzer.analyze`) and its
file facts only ever read `ProgramLayoutIndex.file_names()`,
`records_for_file()` and `file_facts()`, yet both went through the
full `ProgramLayoutIndex.build` — whose `flatten_record` pass over
every DATA-section record is ~86% of the build. Instrumenting the
phases over 120 `examples` programs (serial `extract_program`):
`analyze` 1.28s, of which `_index_file_records` 0.59s was entirely
the first `context.layout` build; `flatten_record` was 0.53s of the
0.61s `_build`.

`ProgramLayoutIndex.build_file_index` now populates only the
file-oriented slices (`_records_by_file`, `_collect_file_facts`) and
is memoized as `ProgramContext.file_layout`; `_index_file_records`
and `derive_facts`' `_file_facts` use it, and bare-AST `analyze`
calls use it too. `analyze` dropped to 0.70s (−46%) and
`_index_file_records` to 0.002s; the full build no longer runs
anywhere in the scan path. The index is marked `files_only` so field
resolution on it finds nothing by design. Equivalence: the file
lookups match `build()` on the unit tests' sample program, and the
field-lineage / file-facts suites pass unchanged.

## Item 5: tighter candidate scan in the COPY lexer

`CopyStatementLexer._skip_to_candidate` (1.01s self, 4.2% of a
Tachyon profile of `extract_program` over 120 `examples` programs)
searched the whole candidate pattern — alternation plus
lookbehind/lookahead word boundaries — at every character. It now
searches the cheap `_CANDIDATE_FIRST_CHAR_RE` (quote, `*`, `+`, `-`,
`C`/`c`, `I`/`i`) and only tries the candidate pattern at a hit, so
the boundary checks run at candidate positions instead of everywhere.
The pattern itself is untouched, so what counts as a candidate cannot
change. Timed inside a real `extract_program` drive: `_skip_to_candidate`
0.96s → 0.29s and `tokenize_copy_statements` 1.52s → 0.80s.

The `ntpath.realpath` half of the item was re-profiled and is already
handled: no `realpath` rows appear in the current profile at all
(`PathResolver._real_paths` caches per path, and
`core.preprocessors` memoizes its lookups). No change made.

## Item 6: relations bulk-insert page cache (parallel derivation rejected)

`derive_relations` was the largest serial block in the results fill
(~13s of the ~25s `storing each program's analysis results`), so it
was attributed stage by stage on a copy of the examples database:
snapshot load ~0.9s, `_derive_batch_relations` 5.3-7.5s, dedupe
~0.9s, row conversion ~1.0s, `executemany` 5.31s, deferred indexes
3.07s. The insert+index build was re-tuned in isolation: raising
SQLite's page cache to 256 MiB (`PRAGMA cache_size = -262144`,
restored afterwards; `_bulk_cache` in `relations.py`, PostgreSQL a
no-op) took it from 7.40s to 4.36s, while `temp_store=MEMORY` alone
was worse (8.45s). `no_gc()` around derivation was re-checked and
rejected again: faster in isolation, slower end to end (17.64s vs
14.34s for `write_relations`), the deferred collection landing on
the insert.

Parallel batch derivation was then attempted on the per-job split
(`_derive_one_job` / `_JobResult` / `_BatchMerge`, jobs balanced:
top job 0.1% of relations). Workers loaded the committed snapshot
themselves via read-only warm-up, so only results crossed the
process boundary, but it measured no better than serial: 10.9s with
1 worker, 7.0s with 4, 7.8s with 8, against 7.2s in-process. The
fixed costs eat the gain - ~1.4s warm-up per worker plus ~4.4s CPU
pickling/unpickling the ~1M `DataRelation` results. Derivation stays
in-process; the per-job split remains as the serial loop's shape.
`write_relations` on the examples database: 21.55s -> 15.61s with
byte-identical output (1,001,375 rows, same digest); full-scan
phase timings on this machine vary by +/-40% between runs, so the
controlled DB-copy A/B is the number to trust.

## Item 7: four serial wins for the <60s fresh scan (measured neutral)

Four wins were implemented against the phase attribution of a 99.6s
fresh scan (extraction parent dispatch, flows insert cache, fill
analysis worker split, results row batching). All four landed, but
on this machine they measured neutral: interleaved A/B runs of the
full scan (baseline 116.9s, new 115.5s) and store-phase-only
`scan_bench` medians (j16 extract 38.9s with the changes; 37.8s
with the shared caches disabled) sit inside the +/-40% run-to-run
variance, and summed worker work drifted 347s -> 366s -> 382s over
the session. The database is unchanged: 30 of 34 tables byte-identical
between a baseline and a new scan; the four differences are embedded
scan timestamps/hashes.

The extraction gap (37s wall vs 21.7s ideal at 16 workers) was
attributed with a Tachyon profile of the parent: unpickling replies
was 4.2s of the 37.8s window and `wait()` (blocked on workers) 21.2s,
so the parent was waiting, not working. Reader threads were added to
`lucille.core.isolated` anyway - one per worker, unpickling replies
into a queue so handing out never waits on unpickling - as the
dispatch loop is now decoupled by construction; wall effect measured
nil. Effective parallelism caps at ~9 workers (j8 extract 46.3s,
j16 38.9s, ~7s for doubling) and neither the shared Manager caches
(disabling both: 37.8s) nor dispatch explain the cap: it looks like
a CPU-throughput ceiling under sustained load, not a software
bottleneck. Reaching <60s wall needs the structural overlap of the
fill analyses with the flows/metrics phases (design work, not done).

## Item 8: sidecar overlap of the fill analyses (implemented)

The fill analyses (reach, change-scope, copybook-impact, ~19s on the
examples corpus) only read `files`, `file_facts`, `connections` and
the latest `scans` row, written in the first ~1.4s of the store.
`design/scan/overlap.md` records the choice: a sidecar database.
`_write_sqlite` commits `_fill_base` (schema, scans row, files,
connections, rules, facts, copy_members), copies those tables into a
sibling `.sidecar-*.db` temp file, runs `results.fill_commands`
against it in a thread while the main thread runs `_fill_derived`
(flows, metrics), then merges the sidecar's `file_results` and scope
tables into the main temp DB and finalizes the plain tables there.
SQLite's single writer rules out letting the analyses write the main
temp DB directly (flows' insert holds the write lock for seconds).

Measured on the examples corpus (5,855 files, fresh scan): 110.0s
total, `writing the database` 54.2s including the overlapped fill and
merge (2.5s); the database is unchanged (30 of 34 tables
byte-identical to the pre-overlap baseline; the four differences are
embedded scan timestamps/hashes). The analyses do not fully hide
under flows+metrics, and the machine's +/-40% run-to-run variance
makes a controlled serial A/B inconclusive here: the win is real
structurally (analyses ran concurrently with flows/metrics in the
verbose log) but modest on this hardware. Extraction (~50s wall on
the slower runs) and relations derivation (~15s) remain on the
critical path; <60s still needs those.

## Item 9: Tier 1 parallelism re-check (measured: no parallel tweak reaches <60s)

Re-measured on `examples` (5,855 files) after the sidecar overlap,
using `tools/scan_bench.py --scenarios full-results --jobs 8,16
--repeat 2 --warmup 1` (medians; single-run variance on this machine
is +/-40%, so single scans are not signal):

| Stage | j8 | j16 |
|---|---|---|
| wall | 84.58s | 83.83s |
| extract (`scan_all` 36.87 / 36.45s) | 36.00s | 35.64s |
| write | 39.81s | 39.20s |
| ↳ `write.flows` / `write.metrics` | 11.82 / 5.20s | 12.01 / 5.00s |
| ↳ `results.write_tables` (incl. relations ~13s) | 17.60s | 17.02s |
| prepare / discover / resolve | 4.11 / 3.48 / 0.11s | 4.11 / 3.58 / 0.10s |

Findings:

- **Worker count is not the lever.** j8 and j16 are identical within
  noise, and the earlier single-run 84.3s (j8) vs 100.7s (j16) gap
  was variance, not oversubscription. `default_jobs()` (one per CPU,
  max 16) stays.
- **The flows tree cap is not the lever.** Re-measured on a warm DB
  copy (`write_flows` alone, dropping the flows tables first):
  serial 12.23s, cap 4: 11.09s, cap 8: 10.06s, cap 16: 9.86s. The
  walk parallelizes, but the parent's serial insert loop over
  2,694,080 `flow_nodes` rows dominates. `_MAX_TREE_WORKERS = 4`
  stays.
- **The serial stages are small when warm.** discover 3.6s and
  `_prepare` 4.1s (JCL decode 3.0s of it) only looked like 12.2s /
  22.0s on a cold first run; resolve is 0.1s. None is a <60s lever.
- **Extraction and write are the whole problem.** They total ~75s
  of the 84s and are strictly sequential today: `write_database`
  runs only after `_scan_all` returns. The sidecar overlap already
  hides the fill analyses under flows+metrics; the remaining
  structural step is streaming the base rows (files, connections,
  facts) into the temp DB as extraction workers finish, so flows,
  metrics and the sidecar fill can start on committed batches
  instead of waiting for all 5,855 files. That is design work
  (batching, partial-graph reads, incremental fingerprinting for
  `carry_*`), not a parallelism knob. Second candidate:
  `results.write_tables` relations derivation (~13s, serial in
  `finalize_tables`; parallel derivation was already rejected in
  Item 6 on warm-up + pickle cost).

## Item 9 prototype: base-row streaming works, saves ~2s — not the <60s lever

Prototyped the batch plumbing on a small deterministic corpus
(210 files, session files, not `examples/`) and on the full
`examples` corpus (5,855 files, j8, single runs): `_extract` split
into `_extract_iter` (completion-order `(index, record)` yields) plus
an order-preserving `_extract` wrapper; a prototype consumer
post-processes each record as it finishes (`context_of` fallback,
copybook-member merge, `dump_extract`) and inserts
files/rules/facts per batch (batch 1 and 16) while workers keep
extracting, deferring connections until after the global
`_resolve_all`.

- **Equivalence proven.** All six base tables (`files`,
  `connections`, `business_rules`, `program_metrics`, `file_facts`,
  `copy_members`) match the barrier scan on both corpora
  (examples: 5,855 files, 126,204 connections), with ids
  canonicalized to paths and `file_facts` blobs compared decoded
  (blob byte order is hash-seed dependent even barrier-to-barrier).
- **Timing refutes the premise.** On `examples`, barrier base-only
  (extract + `_fill_base`) took 58.73s with `_fill_base` insert
  itself only **1.49s**; the streaming prototype took 56.23s
  (insert 2.61s across 366 batches, first batch at 16.79s). The
  write phase's ~39s is flows/metrics/relations, not base rows, so
  streaming base rows hides at most ~2s. `_extract_iter` is kept
  as the enabling refactor; no streaming write path was integrated.
- **<60s now requires incremental flows/metrics** (or a cheaper
  whole-graph derivation), which the prototype deliberately did
  not attempt: their fixed points need the complete graph. The
  remaining candidate stays `results.write_tables` relations
  derivation (~13s).

## Item 10: relations derivation recheck (serial stays)

Re-measured `_write_relations` on `examples` (5,855 files, 1,239
jobs, 1,001,375 relations, single runs):

| Phase | Time |
|---|---|
| `_load_snapshot` | 0.72s |
| `_Context` + `_collect_job_steps` | 0.27s |
| `_derive_batch_relations` (1,239 jobs, serial) | 6.16s |
| program + ddl derivation | 0.09s |
| `_finish_derivation` (field evidence + dedupe) | 0.72s |
| `_relation_rows` + insert + deferred indexes | 3.67s |
| `_write_relations` total | 13.86s |

Parallel per-job derivation via `iter_isolated` (workers warm up
from a read-only snapshot, parent merges with `_BatchMerge`) was
re-prototyped: w4 8.94s, w8 9.26s vs serial 6.29s for the batch
phase — slower, though results are digest-identical. Pickling
~1M `DataRelation`s costs 1.39s dumps / 1.72s loads, and task
dispatch + warm-up eat the rest. The Item 6 rejection stands:
batch derivation stays in-process. Insert and indexes are
already `bulk_cache`-wrapped and modest (1.31s / 1.46s), so no
cheap win remains in `write_relations`; <60s still requires
incremental flows/metrics or a cheaper whole-graph derivation.

## Item 11: selective flows carry (prototyped: correct, saves ~1.5s)

Design in [flows-incremental.md](flows-incremental.md) (P1/P2
phase splits: `find_entry_points` 0.10s, flows insert 7.65s
dominates walks 5.49s, metrics `_reach` 0.11s, `_entry_points_reaching`
2.47s serial = jobs 8). P3/P4 prototype on copies of the
committed `examples` DB (5,855 files, 1,757 entries, 2,694,080
`flow_nodes` rows), three arms per scripted change — full
`flows.write_flows`, Python-remap selective carry, SQL-side
selective carry — digest-compared as canonical trees:

| Scenario | Full | Python carry | SQL carry |
|---|---|---|---|
| no change | 10.89s | 11.70s | **9.14s** |
| one file edited | 10.80s | 11.88s | **9.22s** |
| file deleted | 10.84s | 11.98s | **9.41s** |
| new job suppresses entry | 10.89s | 11.85s | **9.28s** |
| resolution steal | 10.66s | 12.51s | **9.41s** |

All 18 arm pairs digest-identical. Python-remap carry is
break-even (fetching and remapping 2.69M rows in Python costs
what the walk saves); SQL-side carry (one `INSERT … SELECT`,
`ROW_NUMBER()` id remap) wins ~1.5s (14%) consistently. The
dirty-set diff itself costs 0.72s. The insert and indexes are
the floor: even a perfect carry cannot go below ~9s. Selective
flows is a real but modest win on changed incremental scans,
not ported yet; metrics selective carry (reaching
restriction, up to 2.47s of 5s) is prototyped as Item 12.

## Item 12: selective metrics carry (prototyped: correct, saves ~0.7s standalone)

Prototype (`metrics_selective_proto.py`, session files) on
copies of the committed `examples` DB, flows rewritten with
real `flows.write_flows` first, then full `write_metrics` vs
selective `_store`: reaching restricted to dirty entries,
`file_metrics` rebuilt only for dirty files, clean rows carried
by one `INSERT … SELECT`, all other tables recomputed as-is.
All 11 metrics tables digest-identical on all six scenarios:

| Scenario | Full | Selective | Dirty files |
|---|---|---|---|
| no change | 5.34s | **4.41s** | 0 |
| one file edited | 5.31s | **4.64s** | 71 |
| copybook edited | 5.31s | **4.41s** | 1 |
| file deleted | 5.32s | **4.83s** | 1315 |
| new job suppresses entry | 5.39s | **4.45s** | 6 |
| resolution steal | 5.41s | **4.79s** | 72 |

Reaching drops 2.47s to 0.00-0.14s, but the dirty-set diff
(1.42-1.72s: signatures plus a second graph load) eats most of
it. Porting flows and metrics selective together, sharing one
dirty set, should lift the metrics win to ~2.2s. Blast
propagation follows `targets` edges, not dependents - found by
the digest check (a deleted program's includes stayed counted
in 70 copybooks until the seed set included dirty targets).
Neither selective stage is ported yet.

## Item 13: selective flows/metrics ported (program 43.78s -> 39.84s)

Both selective stages ported, sharing one dirty set
(`lucille.scan.dirty`: connection-signature diff by path,
reverse-reach over incoming `_runs` edges, `DIRTY_LIMIT` 0.5
on dirty-source fraction). `flows.selective_flows` carries
clean entry points by one SQL-side `INSERT ... SELECT` with
`ROW_NUMBER()` node remap and re-walks only affected entries;
`metrics.selective_metrics` restricts reaching and
`file_metrics` rebuild to dirty files (targets-closure seed)
and carries clean `file_metrics` rows by `INSERT ... SELECT`.
`store._fill_derived` tries selective after the fingerprint
carry misses and falls back to the full writers on any error or
PostgreSQL (no ATTACH there). Fingerprints recorded on selective
success exactly as on full-write success. Digest equivalence
(incremental vs fresh, derived tables by path) proven by five
tests in `tests/scan/test_scan_derived_carry.py`, including
monkeypatch proofs the full writers are not called on a changed
incremental scan.

Re-benchmark, `scan_bench examples --jobs 8` (port: repeat 2,
warmup 1; baseline: repeat 1, warmup 0, port stashed):

| Scenario | Baseline | Ported |
|---|---|---|
| program | 43.78s | **39.84s** (min 39.63) |
| copybook | - | 55.16s (min 54.53) |

Program write phase 33.00s -> 28.90s: flows 11.22s and metrics
4.76s full writes are replaced by selective stages sharing one
0.72-1.7s dirty diff (prototypes Items 11-12). Only a program
baseline was taken (copybook re-extracts 14.6s of `scan_all`,
dominating its wall). Both selective stages fall back to full
recompute when the dirty fraction exceeds 0.5, so unchanged
large edits still pay the full cost.

## Item 14: extract phase split; fresh-scan <60s is not a tuning win

Phase split in one worker process (`phase_split_extract.py`,
every-20th largest-first sample, 293 files, warmup pass first):
8.47s wall, 28.9ms/file, matching the post-stamp-fix Tachyon
profile (8.54s). Per-phase seconds (50 COBOL programs, 116
copybooks):

| Phase | Seconds | Share |
|---|---|---|
| `cobol._parse` (expansion + parse) | 2.18 | 26% |
| `cobol._derive_facts` | 2.10 | 25% |
| `findings.cobol_lint` | 1.56 | 18% |
| `rules.program_rules` | 0.58 | 7% |
| non-COBOL dispatch (JCL/PL-I/ASM/defs) | 0.80 | 9% |
| facts-blob serialization + record | 0.27 | 3% |
| context computation | 0.25 | 3% |
| read + decode + sha256 | 0.10 | 1% |
| everything else | <0.2 each | <2% |

No single phase holds a >=5s wall lever. Parse, facts and lint
already share one `ProgramContext`; halving all three (an
optimistic bound) saves ~40% of extract (~17s of the 43.0s
extract stage in the 88.03s bench run), eliminating lint alone
saves ~8s wall. Write-side floors are equally bounded: flows
12.83s -> ~9.5s (insert work), metrics 5.90s -> ~4.4s,
relations/write_tables ~17.4s -> ~16s. Optimistic floor sum
(discover+prepare 6.33 + extract ~26 + write ~32) is ~64s,
before bench variance (+/-8s between batches). Fresh-scan
<60s therefore needs an extract re-architecture (facts/lint
computed inside the parse pass, or copybook-expansion caching
across programs), not a knob turn. Incremental scans already
beat 60s (Item 13: program 39.84s, copybook 55.16s).

## Item 15: stay on Python; a Rust scanner alone buys nothing

Rewriting the scanner in a faster language was considered and
rejected. Evidence:

1. Extract is already process-parallel: `iter_isolated` worker
   processes, `default_jobs()` = one per CPU capped at 16.
   Jobs 2 -> 194.06s wall (extract 141.94s) vs jobs 8 -> 36.66s
   extract: near-linear to 8, saturating by 16. The bottleneck
   is CPU throughput, not threading.
2. The hot phases are not in the scanner layer: `cobol._parse`
   (26%), `cobol._derive_facts` (25%) and `findings.cobol_lint`
   (18%) of extract all run in Python inside `lucille.cobol` /
   `lucille.scan`, shared with the CLI, MCP server and every
   fill command. A Rust scanner calling Python parsers through
   bindings would keep all of the 69% that dominates extract.
3. The write side floors are mostly SQLite, not language:
   flows insert + deferred indexes ~7.65s and relations
   derivation ~13.86s would need the same rewrite to move.
   Even 3-10x faster parse/facts/lint leaves a ~48s fresh scan
   (extract ~10s + write ~32s + discover/prepare 6.3s).
4. Cost: rewriting the COBOL frontend, AST model, facts
   derivation and findings is the whole product, not the
   scanner. It breaks the zero-core-runtime-dependency rule
   (needs a compiled wheel toolchain), the mypy/ruff/OKF
   ratchet workflow, and the single `uvx` plugin story.

Revisit only if fresh-scan latency becomes the typical-user
bottleneck (incremental scans already beat 60s, Item 13) and
the parse pass is being reworked anyway; then rewrite
parse+facts+lint+relations together, not the scanner shell.

## Item 16: corrected scope - "scanner" = everything under `lu scan`

Item 15 answered for a scanner shell only. With the corrected
scope - discover, prepare, extract, resolve, and the whole
write (`_fill_base`, flows, metrics, relations, deferred
indexes, sidecar merge) - a Rust rewrite *would* address the
full 88s: parse/facts/lint (69% of extract), flows walks and
insert (~7.65s), metrics reaching (2.47s), relations
derivation (~13.86s). Python's optimistic floor is ~64s
(Item 14); a Rust implementation of all of it plausibly lands
15-25s fresh. The verdict flips from "buys nothing" to
"would work" - and the cost flips with it:

1. It is the whole product's core, not a layer: COBOL
   frontend (parser, copybook expansion, AST, error
   recovery), `derive_facts`, lint, rules, flows, metrics,
   relations, and the incremental machinery (dirty set,
   selective flows/metrics, sidecar overlap, ATTACH carry).
2. Facts payloads feed everything else: `facts_blob`,
   lineage/core/heavy/scope payloads are read by fill
   commands, `ask`, floorplan, docs and MCP. A Rust scan must
   emit byte-compatible payloads or migrate every consumer.
3. Distribution breaks: zero core runtime dependencies and
   the single `uvx` wheel plugin story give way to maturin
   wheels per platform/arch, or a separate binary channel
   (binaries.yml already builds a standalone `lu` - the
   least-bad path, but a doubled release surface).
4. Parallelism is already maxed: 16 worker processes,
   near-linear to 8. Rust's edge is per-file CPU, and the
   write side is serial by design (global fixed points),
   which is exactly where the recent selective work lives.

Still no, not now: the gap is 88s -> <60s (32%), and a
parse-pass rework (facts/lint during the parse, shared
traversal) plus write-side insert work is a fraction of a
rewrite and likely closes most of it. Revisit Rust only if
fresh-scan latency is the measured dominant pain *and* the
parse pass is being reworked anyway: then scope Rust to
parse+facts+lint first (69% of extract), keep Python
orchestration and write, prove payload parity with the
existing digest tests, measure, and decide on
flows/metrics/relations from evidence.