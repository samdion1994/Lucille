# `lu scan` architecture plan: four structural issues

Working rules (unchanged from [performance.md](performance.md)): one
workstream at a time, separate commit each, benchmark against the parent
commit with the same `--work` folder, update `performance.md` and the
relevant `.okf/scan/` page, add equality tests where a serial path is
replaced. Non-goals: fork/shared-memory graph sharing, language changes.

## Phase 0 — Instrumentation first (no behavior change)

Split the two black boxes that hide the targets:

- `results.write_tables`: time `_insert_table_rows` vs the second
  `relations.write_relations` separately (today only the total is visible).
- `fill`: log per-command facts compute/cache-hit counts from the
  subprocess stderr already collected (today they are replayed at DEBUG
  only).
- One Tachyon profile of extraction at `--jobs 16` to split read vs
  copybook-lookup vs parse time per worker.

Record all three in [performance.md](performance.md). If Phase 0 shows
the second relations pass is small, Workstream 1 is descoped before any
code moves.

## Workstream 1 — Derive relations once per scan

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

## Workstream 2 — Compute facts once before the analyses race on a cold cache

**Problem:** `fill` launches `reach` and `change-scope` concurrently,
and both go through `FactsStore` with the same `--cache-dir`. On a cold
cache they compute the same ~958 programs' facts simultaneously, then
`write_tables` reads the result. On warm caches this is already fine
(that is why the carried-DB run looked fast).

**Design:** Add a facts pre-computation step to `fill` before launching
the first wave: one `FactsStore` pass over all COBOL programs with the
same root/config/cache dir the commands will use, using the same worker
pool shape. Then launch `reach`/`change-scope`/`copybook-impact`
unchanged — they should hit a warm cache. Preserve stamp-based
invalidation exactly (facts are keyed by file stamps + config/version; a
precomputed-but-stale fact must still be recomputed by the command).

**Validation:** cold-cache scan shows one facts-compute phase instead of
two overlapping ones; results tables identical to current output;
`change-scope` exit-1 semantics untouched. Expected: up to ~29s of
duplicated compute removed from the critical path on fresh scans; ~0 on
incremental ones.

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

## Suggested order and expected total

1 → 2 → 3 → 4, each committed and benchmarked before the next starts.
Workstreams 1 and 2 are the big ones (~14s + up to ~29s of duplicated
compute on fresh scans, with the least structural risk). Workstream 3
attacks the 49.6%-efficient extraction. Workstream 4 is the only one
that changes the write phase's fundamental single-process shape, and it
should only proceed if 1–3 leave the write phase still dominant.
