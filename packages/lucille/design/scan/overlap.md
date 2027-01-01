# Overlapping the fill analyses with the store phase

Status: implemented (SQLite only); PostgreSQL unchanged.
Goal: fresh-scan wall time under 60s. Baseline at design time ~99–116s
on the examples corpus (5,855 files); the four serial wins landed
before this (extraction dispatch decoupling, `bulk_cache` for flows,
fill worker split, batched row inserts) measured neutral on wall time.

## Why this is the next lever

Phase times on a fresh `lu scan -v` (current machine):

| phase | wall |
|---|---|
| finding files | ~3.4s |
| reading files | ~4.2s |
| extracting (up to 16 workers, ~350–380s summed work) | ~37–42s |
| resolving names | ~0.3s |
| writing the database: files/connections/facts | ~1.4s |
| writing the database: entry points and flows | ~12.7s |
| writing the database: metrics | ~6.1s |
| change-scope + reach (half the workers each) | ~14s |
| copybook-impact | ~5s |
| inserting table rows | ~5.2s |
| deriving relations | ~12.7s |

The fill analyses (reach, change-scope, copybook-impact, ~19s) only
need `files`, `file_facts`, `connections`, and the latest `scans` row —
all written in the first ~1.4s of the store. They run *after* the whole
store today, so their compute is on the critical path even though the
store's flows/metrics phases (~19s) do not depend on them.

## Why a sidecar database

All three fill commands both read and write the scan database:

- reach reads `scans`/`file_facts`/`files`/`connections` read-only and
  writes `file_results`;
- change-scope reads `file_facts` and the `scope_*` tables and writes
  `scope_files`, `statements`, `scope_names`, and friends into the
  scan database itself (`workspace/agent/scope_store.py`);
- copybook-impact reads graph/facts and writes `file_results`.

SQLite allows a single writer. The main store builds in one temp file
inside one transaction until the end of `_write_sqlite`, so a second
connection cannot see or write the files/facts phase while flows run.
Committing early and letting the analyses write the main temp DB
(Option B) was rejected: flows' insert is one giant transaction that
holds the write lock for seconds, so the analyses' `batched_writes`
would serialize against it on `busy_timeout` and could fail outright.
The win is compute overlap, not write overlap, so the analyses should
write somewhere else entirely.

### Chosen: sidecar

1. `_fill` is split into `_fill_base` (schema, `scans` row,
   files/connections/rules/facts/`copy_members`) and `_fill_derived`
   (flows, metrics). `_fill` composes both for PostgreSQL, unchanged.
2. `_write_sqlite` commits after `_fill_base`. A second temp file (the
   sidecar) gets the same schema and copies `scans`, `files`,
   `connections`, `copy_members`, `file_facts` from the main temp DB
   via `ATTACH` + `INSERT ... SELECT *`. No carry into the sidecar:
   the analyses recompute from facts, and stamp checks make that
   correct (this is what a scan with no previous database does).
3. A thread runs `results.fill_commands` against the sidecar while the
   main thread runs `_fill_derived` on the main temp DB. `fill` is
   split into `fill_commands` (run the three commands, return the
   error string) and `finalize_tables` (write the plain tables and
   mark the scan complete/incomplete); `fill` composes them, so the
   serial and PostgreSQL paths keep their exact behavior.
4. After the join, the main DB gets `results.carry`, deferred indexes,
   then `results.merge_sidecar` (ATTACH the sidecar: `file_results`
   by `INSERT OR IGNORE` on `digest`; scope tables by deleting the
   main rows of every file the sidecar has scope rows for and copying
   the sidecar's). `write_tables` then runs on the main temp file via
   `finalize_tables`, and the file is synced and renamed as before.
   On interrupt or any exception the sidecar is unlinked with the
   main temp file.
5. `write_database` returns `"filled": True` when the overlap ran;
   the runner skips its own `results.fill` call then. PostgreSQL
   never overlaps: staging-schema swap and the analyses stay serial.

Expected saving: the reach/change-scope pair (~14s) and
copybook-impact (~5s) hide under flows+metrics (~19s); residual is
sidecar build + merge (~1–3s). Realistic wall saving ~14–16s, i.e.
~99s → ~84s. That alone does not reach 60s: extraction (~39s) and
relations derivation (~13s) remain on the critical path and are the
next levers after this slice.

## Failure and incremental semantics

- Analysis errors are not fatal to the scan: `fill_commands` returns
  them and `finalize_tables` marks the scan incomplete, exactly as
  `fill` does today. A thread exception is captured and re-raised in
  the main thread after the join, leaving the old database in place.
- Incremental scans: unchanged files' `file_results`/`data_items`/
  `field_flows`/`scope_*` are carried into the main DB as today;
  merge prefers the sidecar's fresh rows only where the carried ones
  would be skipped anyway (digest dedup; scope rows replaced per
  file). `write_tables` still inserts only for files with no rows.
- `--no-results`: no sidecar, no thread; `_fill` behaves as before.
- `--workers`: unchanged; `fill_commands` receives the resolved
  worker count, as `fill` did.
