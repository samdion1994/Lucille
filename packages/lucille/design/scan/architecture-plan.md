# `lu scan` architecture plan: four structural issues

Working rules (unchanged from [performance.md](performance.md)): one
workstream at a time, separate commit each, benchmark against the parent
commit with the same `--work` folder, update `performance.md` and the
relevant `.okf/scan/` page, add equality tests where a serial path is
replaced. Non-goals: fork/shared-memory graph sharing, language changes.

## Phase 0 — Instrumentation first (done, `d1b44b9e`)

Split the two black boxes that hid the targets:

- `results.write_tables`: time `_insert_table_rows` vs the second
  `relations.write_relations` separately (`timed(log, ...)` calls).
  **Measured:** inserting 8.44s, deriving 16.51s — vs 16.19s for the
  first pass. The second pass costs the same as the first.
- `fill`: log a per-command facts summary in `_Fill.wait` parsed from
  the subprocess stderr already collected (`computed facts of %d
  file(s) in %.1fs`; no cache-hit counter exists in `FactsStore`).
  **Measured:** `change-scope` computed facts for 1000 files in
  35.0s of its 46.12s total; `reach` computed none (reads stored
  `file_results`). Facts are computed once, inside `change-scope` —
  so Workstream 2 pre-computes them *concurrently with `reach`*, not
  sequentially before both.
- Tachyon profiles of extraction at `--jobs 16` and `--jobs 1`.
  **Measured:** 16-worker summed work is 1.67–2.06× serial summed
  work (251.8s unprofiled / 309.43s profiled vs 150.27s serial);
  serial hotspots are `ntpath.realpath` (~11.3s), `_read_regular`
  (~9s, copybook member reads) and `_skip_to_candidate` (5.0s).

All three baselines are recorded in [performance.md](performance.md).
The second relations pass is not small, so Workstream 1 stands.

## Workstream 1 — Derive relations once per scan (done, `ec254134`)

**Result:** nothing between the passes read `data_relations` (the fill
subprocess commands use `file_results`/scope tables as a facts cache;
`carry` never carries relations). `write_database(..., store_results=True)`
now writes the database without relations, marked pending
(`relations.mark_relations_pending`), and `results.write_tables(...,
derive_relations=True)` derives them once with the field flows; scans
without stored results still derive in `store._add_relations`.
Full `--jobs 16` storing scan vs parent: writing the database
35.50s → 22.99s (−35%); relations tables byte-identical.

**Problem:** `data_relations` is derived twice on every fresh scan —
once in `write_database` (`store._add_relations`) and again inside
`results.write_tables` after field flows arrive. Path 2 made the second
pass cheaper but did not remove it.

**Design:** First audit what reads `data_relations` between the two
passes (subprocess analyses, metrics, carry). If nothing does, move the
single derivation to `write_tables`, where field flows already exist,
and delete the first-pass call in `_add_relations`. If something does
read it, fall back to an incremental second pass: derive only relations
whose candidate scopes touch files that gained field flows, patch
field-evidence in place (the path-2 mechanism), upsert instead of
delete-and-reinsert all.

**Validation:** equality test — relations table after a full scan must
be identical to today's (same rows, confidences, `field_evidence`
detail) on the examples corpus and the relations-review fixtures;
benchmark `--jobs 16` write phase. Expected: up to ~14s saved on fresh
scans, zero on incremental ones where the first pass is already cheap.

## Workstream 2 — Pre-compute facts concurrently with `reach` (descoped: measured no-op)

**Why descoped:** the premise does not hold on current code. `_Fill.start`
launches the whole first wave at once, so `reach` and `change-scope`
already run concurrently, and `fill` starts `copybook-impact` as soon
as `change-scope` ends — before `reach` (Phase 0: `change-scope`
46.12s, `reach` 49.41s). The facts work (35.0s) is therefore already
overlapped with `reach`. A precompute would do the same 35s of CPU
work that `change-scope` already overlaps; the precompute + non-facts
chain (35.0 + ~11.1s) is identical to `change-scope` alone, so
`copybook-impact` would start at the same instant. Expected saving:
~0s, against a third CPU-bound pool (a `FactsStore` precompute cannot
be in-process either: `scan` may not import `workspace`) and shared
facts-cache SQLite write contention. `FactsStore.warm()` exists for
long-lived servers; it does not apply to `fill`'s subprocesses.

**Early `copybook-impact` start (tried, rejected):** starting all
three commands at once was measured on the examples corpus:
`copybook-impact` snapshotted the store before any parts were kept and
parsed the whole corpus itself — 136.92s vs 7.65s sequenced — while
contending with the other two pools (`reach`/`change-scope` 54.69s vs
46.90s), and the stored results differed slightly. The sequenced
order in `results.fill` stays.

## Workstream 3 — Stop extraction reading files twice and re-probing copybook dirs per worker

**Problem:** `_prepare` reads and hashes every file (keeping only JCL
text, deliberately, to avoid holding the corpus in memory), then each
extract worker reads its file again. Worse, every worker independently
does first-touch copybook/macro directory probes — 16× the same
filesystem work, which is why 16 workers only achieve 7.9×.

**Design, in order of risk:**

1. **Copybook manifest in warmup.** Parent builds a name→paths manifest
   for copybook/macro directories once (it already collects
   `copybook_dirs` in `_prepare`) and passes it through `_init_worker`
   like `_Inputs` — pickled once per worker, not once per file. Workers
   resolve members from the manifest first, falling back to filesystem
   probing only on a miss (preserves behavior for members added
   mid-scan or outside discovered dirs).
2. **Only if Phase 0 shows read cost dominating:** keep file bytes from
   `_prepare` for files below a size threshold (e.g. 64 KiB) and hand
   them to workers; large files still re-read. Bounded memory, measured
   against the threshold.
3. Do **not** hold the whole corpus in memory — `_prepare`'s docstring
   decision stands.

**Validation:** extract output (hashes, parse status, extracts)
identical to serial `_extract_here`; benchmark `--jobs 16` extraction
wall and summed-work efficiency (target: 7.9× → 12×+).

**Done (design 1 only, measured neutral).** The parent lists each
copybook folder once (`_list_copybook_manifest`) into
`_Inputs.copybook_manifest`; `_init_worker` / `_extract_here` seed the
memo with `_fs_memo.seed_names`, and `PathResolver._index_directories`
builds from `_fs_memo.file_names` instead of its own `scandir`, so a
worker never lists a folder the parent listed. Fallback is unchanged:
unlisted folders are listed on first use, memoized as before. On the
examples corpus at `--jobs 16` summed extraction work was 261.69s vs
260.13s for the parent — no gain: the index build was already memoized
per directory tuple and this corpus has few distinct ones, so the
remaining summed-work excess is parse/realpath, not listings. Design 2
(byte handoff) was not pursued for the same reason: the double read is
not what dominates.

## Workstream 4 — Parallelize the CPU-heavy write subphases, keep single-connection inserts

**Problem:** `write_database` is one connection, sequential phases.
Flows was fixed by generalizing the right pattern: workers do the CPU
work, parent only inserts. Metrics (closure, `_blast_datasets`,
`_field_rows`) and relations derivation are the same shape.

**Design:** Generalize the `flows` path-5 pattern into a small helper:
workers load the read-only graph/snapshot in warmup (as `_warm_trees`
does), derive row tuples, parent inserts them in order. Metrics row
builders already take a parsed `_Connection` snapshot (path 3) — that
snapshot is what workers need. Fall back to serial for PostgreSQL and
in-memory DBs, exactly as `_build_trees_parallel` already does when
there is no file path. Cap workers at 8 initially (same stampede
lesson), then re-probe.

**Validation:** parallel-vs-serial equality tests mirroring
`test_parallel_tree_walking_stores_the_same_rows_as_serial`, for both
metrics and relations; benchmark write phase at `--jobs 16`. Expected:
several seconds off metrics+relations; the least certain payoff, which
is why it is last.

**Done (`8ecf2576`), partly.** Metrics: `_entry_points_reaching` shards
`flow_nodes` by entry id across up to 8 read-only workers (3.95s →
2.64s isolated, identical counts; equality test added). `reached_file_ids`
needed no parallelism — a BFS over the loaded `temp._lu_edges` beats its
recursive CTE 3.54s → 0.13s serially. Relations batch parallelization
was implemented, tested equal, then reverted: returning 1,001,375
`DataRelation` dataclasses across the process boundary cost 29.69s vs
8.26s serial (warmup pickle + result transfer dominate a derivation
that is linear in jobs×steps). Derivation must stay in-process; only
row-tuple producers (flows, reaching) parallelize profitably.

## Suggested order and expected total

1 → 2 → 3 → 4, each committed and benchmarked before the next starts.
Workstreams 1 and 2 are the big ones (~14s + up to ~29s of duplicated
compute on fresh scans, with the least structural risk). Workstream 3
attacks the 49.6%-efficient extraction. Workstream 4 is the only one
that changes the write phase's fundamental single-process shape, and it
should only proceed if 1–3 leave the write phase still dominant.
