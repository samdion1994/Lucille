# Tier 2.1 — Incremental relations / flows / metrics via input fingerprints

Status: design, implementation in progress.

## Problem

Incremental scans reuse stored extractions (noop scan: `extract` 0.006s,
5855 files reused) but re-derive every downstream stage over the whole
scan. Measured `scan_bench.py examples --jobs 16 --repeat 1 --warmup 0
--scenarios noop` against a warm `examples` database:

| stage | wall |
|---|---|
| wall | 58.51s |
| write | 41.09s |
| write.flows | 15.70s |
| write.metrics | 7.89s |
| write.connections | 1.13s |
| write.files | 0.52s |
| write.carry | 0.07s |
| prepare | 10.50s |
| discover | 3.77s |
| scan_all | 2.72s |
| extract | 0.006s |

The remaining ~16s of `write` is `data relations` (uninstrumented) plus
deferred indexes and sync. Re-derivation is therefore ~40s of a 58s scan
with nothing changed.

## Design

A derived stage is a pure function of (a) the newly inserted `files` and
`connections` rows, (b) `field_flows` (relations only, after
`results.carry`), (c) test-artifact files on disk (metrics only), and
(d) a `DERIVED_VERSION` constant. So each stage gets an input
fingerprint, computed from the new database, and the *previous* scan's
fingerprint is read from its `scans.detail_json`
(`"derived_fingerprints"`). On equality, the previous derived rows are
carried instead of recomputed.

### Fingerprints

All fingerprints are SHA-256 hex digests over a canonical stream:
`DERIVED_VERSION` first, then rows ordered deterministically.

- **base** (shared): every `files` row in `id` order — all non-`id`
  columns except `mtime` (mtime changes on touch without content
  change; `sha256` already captures content). Then every `connections`
  row in `id` order — all columns except `id`. Value encoding: `None`
  → a sentinel, `bytes` → raw, else `str(value)`; each value framed by
  a length prefix so concatenation is unambiguous.
- **flows**: `base`.
- **metrics**: `base` + `reached` flag + `repo_root` + an artifact
  digest: for each file, for each of `ARTIFACT_DIRS`
  (`.lucille`, `.mockymock`) and each of `run`, `mutation`, hash the
  contents of `<parent>/<dir>/<stem>.<kind>.json` if it exists (missing
  → explicit marker). This mirrors `mock_results.suite_status`'s reads
  exactly.
- **relations**: `base` + a digest over all `field_flows` rows in `id`
  order (all columns except `id`). Computed after `results.carry`,
  since `field_flows` is itself carried.

`DERIVED_VERSION` lives in `store.py` next to `SCHEMA_VERSION`; bump it
whenever a derivation stage's output for the same inputs changes
(schema shape, rules, traversal order). Fingerprints are only compared
when the previous database has `PRAGMA user_version == SCHEMA_VERSION`
and a parseable `derived_fingerprints` entry.

### Carrying

SQLite only (the `results.carry` ATTACH pattern; PostgreSQL keeps
recomputing — its staging swap has no equivalent cheap path).

- **flows**: attach the previous DB, `SELECT` `entry_points` in `id`
  order, insert new rows with fresh ids, build old→new `entry_point_id`
  map; then `flow_nodes` in `id` order (DFS preorder, parents before
  children — insertion order guarantees this), remapping
  `entry_point_id` and `parent_id` through the maps, `file_id` through
  the path lookup (`files` rows carry `path`; previous rows joined on
  `path`). Then `flows.create_deferred_indexes`.
- **metrics**: one generic carry per table: `file_metrics`,
  `program_code`, `test_status`, `risk`, `summaries`, `field_metrics`,
  `dataset_touches`, `mock_needs`, `lint_findings`, `unused_code`,
  `dataset_metrics`. Every `*_file_id` column is remapped via the path
  lookup; `dataset_metrics` has no file column and is copied verbatim;
  `id` columns are dropped and regenerated. Tables are created with
  `findings.SCHEMA + metrics.SCHEMA` (indexes included, matching
  `write_metrics`).
- **relations**: attach, `SELECT` `data_relations` in `id` order, remap
  `program_file_id` / `job_file_id` via the path lookup, insert. Only
  when `store_results=False` (when `store_results` is on, relations are
  deferred via `mark_relations_pending` as today).

Remapped rows for paths absent from the new scan are skipped. Any carry
exception rolls back that stage's carry and falls back to recompute
with a `logger.debug(..., exc_info=True)` — never fail the scan over
carry.

### Recording

After each stage, its fingerprint is merged into the new scan's
`detail_json` under `"derived_fingerprints"` via a savepoint-wrapped
read-modify-write `UPDATE` of the latest `scans` row — the same pattern
as `relations._record_outcome`. Recording happens for recomputed stages
too, so a second incremental scan can carry from the first.

### Plumb-through

`write_database` already receives `previous`; `_write_sqlite` gains a
`previous: Path | None` parameter. `_fill` computes the base
fingerprint after inserting `files` + `connections` and calls
`flows.write_flows` / `metrics.write_metrics` only when the fingerprint
misses (carry paths live in `flows.carry_flows` / `metrics.carry_metrics`,
mirroring `results.carry`).

## Validation

- Equality: a noop incremental scan produces derived tables identical
  (same natural-key content, modulo ids) to a fresh full scan.
- Invalidation: touching one program's content changes `base`, so all
  three stages recompute; editing only a test artifact changes only the
  metrics fingerprint.
- `tests/scan` green except proven pre-existing failures; gates clean;
  `noop` + `full-results` benchmarked at `--jobs 16` vs the parent
  commit with the same `--work` folder.
