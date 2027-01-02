# Incremental flows and metrics (dirty-set carry)

Status: design + P1–P4 prototypes done (2027-01-01). Selective
flows (SQL-side carry) is digest-identical on all six P3/P4
scenarios and saves ~1.5s (14%) of write_flows on changed
incremental scans; not yet ported. Supersedes the "incremental
flows/metrics" candidate left open by Item 9 / Item 9 prototype /
Item 10 in [performance.md](performance.md). PostgreSQL unchanged:
full recompute, as today.

## Problem

`store._fill_derived` runs `flows.write_flows` then
`metrics.write_metrics` over the whole scan, every scan. The only
avoidance is the whole-scan fingerprint gate in `derived.py`:
`base_fingerprint` hashes every `files` column (but `id`, `mtime`,
`extract_json`) and every `connections` column (but `id`) in `id`
order. One changed file — one changed connection — invalidates the
flows, metrics, and relations fingerprints at once, and all three
stages re-derive from scratch.

Measured cost (Item 9, `examples`, 5,855 files, j8/j16 medians):
`write.flows` 11.8–12.0s, `write.metrics` 5.0–5.2s, on a fresh scan.
On a noop incremental scan the fingerprint gate already carries
everything (write ~10s of ~58s is mostly `data relations`); on a
*changed* incremental scan — the common dev loop, one file edited —
the gate misses and the full ~17s re-derivation is paid again. A
fresh scan has no previous database, so this design does not move the
fresh-scan wall; it removes the re-derivation penalty from changed
incremental scans. Fresh-scan streaming flows are assessed and
rejected in §4.

## What the derivations actually depend on

Grounded in the current code (`flows.py`, `entry_points.py`,
`call_tree.py`, `metrics.py`):

- `flows._store` = `load_graph` (all `files` + `connections` into
  `ScanGraph.by_source`) → `find_entry_points` (global) → per entry
  `build_tree` (pure function of the graph and the entry; `_Walk`
  state — `visited`, `truncated`, `ancestors` — is per tree) →
  serial insert.
- Entry *detection* is global in two ways: `_program_roots` walks a
  `_Reach` closure from every job/CSD/IMS file to suppress traited
  programs a higher entry already reaches, and mutual-start groups
  (`MENU`/`SUB1` XCTL to each other) collapse to one entry. A new job
  can therefore *remove* an entry point, and a deleted job can
  *restore* one, without touching the program's own file.
- `build_tree`'s output for an entry depends only on the connection
  rows reachable from the entry's root (plus the root file's row).
  `visited`/`truncated` depth behaviour is a function of that
  reachable subgraph alone.
- `metrics._store` snapshots all connections once (`_load_connections`)
  and builds one `Graph` (`dependents`/`targets`/`writes` + `_reach`,
  a bit-set fixed point over all files). Row builders then split:
  per-file and local (`_code_rows` from `measures` alone, `_mock_rows`,
  `_touch_rows`, `_dataset_rows`); global (`_file_rows` blast via
  `graph.reach` + `entry_points_reaching` over stored `flow_nodes`,
  `_field_rows` via `graph.reach` and per-field user bits);
  DB-reading (`risk_rows`, `summary_rows` read whole tables;
  `findings.unused_rows` reads `con` + `field_metrics`).
- Changed-file identity is already defined by the reuse path:
  `(path, sha256, context)` — `runner._reuse` reuses an extraction
  iff those three match (plus language/kind checks). The `files`
  table stores all three.

## Design: dirty sources, not dirty files

### 1. Diff by connection set, keyed by path

Attach the previous database (`derived.attach_previous`, SQLite
only). Compute the **dirty source set**: source paths whose
connection multiset differs between the new and previous databases.
A connection is compared by `(type, source_name, source_kind,
target_name, target_kind, target_file_id resolved to path,
resolution, derived, line, detail_json)` — everything `build_tree`,
`_reach`, and the metrics row builders read. A source present in
only one database is dirty. This subsumes sha256/context changes
(a changed extraction changes its rows) and resolution changes (a
new nearest file steals a target: the *other* file's rows change,
even though its extraction did not). It costs one full comparison
of ~126k rows — a set/hash diff, not a walk — and it is the exact
input boundary of both derivations, so no walk is ever redone for
work that cannot have changed.

Fingerprint gate first, as today: if `base_fingerprint` matches,
carry everything exactly as now (the noop case, zero diff work).
Only on a fingerprint miss, compute the dirty set. If the dirty
fraction exceeds a threshold (default: >50% of sources, or the
previous database lacks `flow_nodes`/metrics tables), fall back to
full recompute — selective carry then costs more than it saves.

### 2. Flows: one reverse walk, carry clean entries

1. `find_entry_points` runs on the new graph (global, unavoidable —
   see prototype measurement P1: if detection is a large share of
   `write_flows`, that becomes its own sub-problem). Diff the
   result against the previous `entry_points` rows by
   `(kind, name, file path, programs_json, detail_json)`. New or
   changed entries are dirty; removed entries drop; identical
   entries are candidates for carry.
2. Reverse-reach from the dirty sources over the new graph's
   incoming edges (files that start a dirty file, transitively).
   A candidate entry is dirty iff its root file is in that set —
   iff any connection row in its tree changed. One `O(V+E)` walk,
   not one closure per entry.
3. Carry clean entries with the existing `_carry_rows` machinery,
   restricted to the carried entry ids (arithmetic ids, one
   `executemany` per table, parent remapping by old id — unchanged).
   Walk dirty entries with the existing `build_tree` / worker path
   and insert their rows as today. Interleave carried and walked
   entries in the new `find_entry_points` order so `entry_points.id`
   and `flow_nodes.id` ordering matches a full recompute.
4. `create_deferred_indexes` and the savepoint/failure contract are
   unchanged: any error drops the whole flows stage as today.

Correctness of carry: a clean entry's reachable subgraph is
row-identical to the previous scan's, so `build_tree` would produce
the identical tree (same `visited`/`truncated` decisions, same
detail JSON); only file/entry ids change, and those are remapped by
path. `detail_json` is in the diff key, so a changed leaf detail
marks its source dirty.

### 3. Metrics: dirty row emission over one full graph

V1 keeps `load_graph` + `_reach` + `_blast_datasets` whole —
they are the fixed points and they are cheap (P1/P2: 0.11s; §5).
It restricts *row emission*:

- `file_metrics`: dirty iff the file's path is new, or its source
  is dirty (fan_in/fan_out local), or it is in the reverse-reach
  set of §2 (blast_*), or it is in a dirty/changed entry's old ∪
  new tree (`blast_entry_points` counts entries reaching it, so a
  re-walked entry can change counts for files in either tree).
  `entry_points_reaching` is restricted to those old ∪ new tree
  files (see P1/P2 results: it is 2.47s and does not parallelize);
  all other files carry their previous `blast_entry_points`.
- `program_code`: dirty iff the file's `(sha256, context)` changed
  or the file is new (`_code_rows` reads only `measures`, and
  reused files keep their measures in the in-memory `files` list).
- `field_metrics`: dirty iff the copybook file changed, or any
  direct/group user of the field is dirty, or any user is in the
  reverse-reach set (the field's blast is its users' reach).
- `dataset_touches`: dirty at job-file granularity — `seq` numbers
  a job's steps in order, so one changed step renumbers later
  steps of the same job. Recompute touches for dirty job files
  only; `dataset_metrics` for datasets named by dirty files or
  whose touches changed.
- `mock_needs`: dirty iff the source file is dirty (rows + traits).
- `risk`, `summaries`, `unused_code`, `test_status`: full
  recompute in V1 — they read whole DB tables or the disk, and
  their cost is SQL/aggregate work, not walks. Measure first
  (P2); restrict only if a builder dominates.

New metric tables are created and populated with carried rows
first (path-remapped via `derived.carry_table`-style logic, but
restricted to the clean file/dataset sets), then dirty rows are
inserted in the same pass — or, simpler and safer, build the
clean rows by `SELECT … FROM previous.<table>` with id remapping
into the new tables, then `executemany` the dirty rows. Id
assignment must be deterministic: sort carried and dirty rows by
their natural key (file id / dataset name) so a selective run is
digest-identical to a full recompute.

### 4. Fresh-scan streaming flows: assessed, rejected for now

The Item 9 completeness criterion does hold for trees: an entry's
tree is final once every file reachable from its root (over
extracted edges) has been extracted — an unextracted file cannot
become reachable without an edge from a reachable file. Entry
*detection* is the blocker: suppression needs the closure of every
job/CSD/IMS file, and extraction is largest-first, so JCL jobs land
late. Flows could start on already-final entries, but the first
finalizable entry set is unlikely to arrive much before extraction
ends (first batch at 16.8s of a 36s extraction, on small files).
Expected saving <5s of a 12s stage for substantial new machinery
(partial-graph completeness tracking, two-phase entry detection).
Revisit only if §2–§3 land and the fresh-scan budget still needs
it. This section is the record of that decision, not a plan.

### 5. Incremental `_reach`: rejected by measurement

`metrics.load_graph` including the `_reach` fixed point measured
0.11s on `examples` (P1/P2 results) — two orders of magnitude
below the insert and reaching phases. Bit numbering is internal
to one call and only counts are stored, so an incremental closure
was technically possible, but there is nothing to save. V1's
full graph is final.

## Prototype results (P1/P2, measured 2027-01-01)

Phase split on the committed `examples` DB (5,855 files, 126,204
connections, 1,757 entries, 2,694,080 `flow_nodes` rows; scratch
script, single runs, ±~1s noise between runs):

| Phase | Time |
|---|---|
| flows `load_graph` | 0.52s |
| flows `find_entry_points` | **0.10s** |
| flows serial walks (`no_gc`) | 6.30s |
| flows parallel walks (cap 4) | 5.49s |
| flows insert + deferred indexes | **7.65s** |
| metrics `_load_connections` | 0.64s |
| metrics `load_graph` incl. `_reach` closure | **0.11s** |
| metrics `_touch_rows` / `_dataset_rows` | 0.37s / 0.15s |
| metrics `_blast_datasets` | 0.03s |
| metrics `_entry_points_reaching` (serial / jobs=8) | 2.47s / 2.53s |
| metrics `_load_traits` | 0.06s |

Consequences:

- **Entry detection is not a problem.** §2's "detect globally,
  walk selectively" stands; no dirty-aware `_program_roots` is
  needed. The flows cost is walks + insert, both of which
  selective carry avoids for clean entries.
- **The insert is the flows bottleneck**, not the walk
  (7.65s vs 5.49s parallel). Carrying clean entries with the
  existing one-`executemany`-per-table `_carry_rows` shape saves
  both; batching entry-point inserts in `_store` (currently one
  `insert_returning_id` per entry) is a small fresh-scan win on
  top, but the flow_nodes bulk insert dominates either way.
- **Metrics closure is trivial (0.11s).** V2 (incremental
  `_reach`) is rejected by measurement: `load_graph` + closure
  is not worth optimizing. V1 (full graph, dirty row emission)
  is the whole metrics design.
- **`_entry_points_reaching` is the metrics bottleneck (2.47s)
  and does not parallelize** (jobs=8: 2.53s — warmup eats the
  win, same lesson as tree workers). For selective metrics,
  restrict it: a file's `blast_entry_points` changes only if a
  dirty/changed entry's tree reaches it, so recompute reaching
  for files in dirty entries' old ∪ new trees and carry the
  counts of all other files from the previous `file_metrics`.
  The old tree file set comes from the previous `flow_nodes`;
  the new one from the §2 walks.
- Measure-dependent builders (`_file_rows`, `_field_rows`,
  `_mock_rows`, `_code_rows`, `risk_rows`, `summary_rows`,
  `findings.*`) were not split: they need the in-memory
  `ScannedFile.measures` list, which is not reconstructable from
  the DB. They are per-file or local by construction (§3), so
  dirty emission applies directly; split them during P4 if a
  builder resists restriction.

## Prototype results (P3/P4, measured 2027-01-01)

Scratch prototype (`p3_p4_proto.py`, session files, not the repo)
on copies of the committed `examples` DB: the "new" DB is a copy
with scripted mutations standing in for a re-extracted scan, and
both arms see the identical mutated input. Digest = canonical
`entry_points`/`flow_nodes` trees (entry keyed by kind/name/file
path/programs/detail, decoded; ids ignored). Single runs, three
arms per scenario:

| Scenario | Full | Python carry | SQL carry | Dirty sources / reverse-reach | Carried / walked |
|---|---|---|---|---|---|
| no change | 10.89s | 11.70s | **9.14s** | 0 / 0 | 1757 / 0 |
| one file edited | 10.80s | 11.88s | **9.22s** | 1 / 21 | 1737 / 20 |
| copybook edited | 10.63s | 11.83s | **9.32s** | 0 / 0 | 1757 / 0 |
| file deleted | 10.84s | 11.98s | **9.41s** | 21 / 20 | 1737 / 20 |
| new job suppresses entry | 10.89s | 11.85s | **9.28s** | 1 / 1 | 1757 / 1 |
| resolution steal | 10.66s | 12.51s | **9.41s** | 1 / 21 | 1737 / 20 |

All 18 arm pairs digest-identical, counts identical. Verdicts:

- **Correctness proven**, including the hard cases: entry
  suppression by a new job (entry set changes) and a deleted
  file's incoming rows going unresolved. The `copybook` scenario
  degenerated to no-change (the mutation changed no connection
  rows, correctly detected as 0 dirty sources) — a copybook edit
  that changes no connection row needs no re-walk.
- **Python remap carry is break-even** (11.7–12.5s vs full
  10.6–10.9s): fetching 2.69M previous rows into Python and
  remapping them costs what the walk saved.
- **SQL-side carry wins ~1.5s (14%) consistently**: one
  `INSERT … SELECT` with a `ROW_NUMBER()` id remap over
  (entry order, old id), parent remap via a temp node map.
  Carried nodes take ids 1..C in entry order, walked entries
  C+1… — only parent-before-child order within an entry is
  load-bearing for readers, and it is preserved.
- **The diff is cheap** (0.72s for both databases). The insert
  and indexes (~9s of the ~10.8s full run) are the floor; even
  a perfect carry cannot go below them.
- Porting decision: selective flows is a real but modest win
  (~1.5s on changed incremental scans). Porting it means
  ~150 lines in `flows.py` + digest-equivalence tests + OKF
  update. Metrics selective carry was prototyped next (below);
  the two should land together so the dirty-set diff is paid
  once.

## Prototype results (metrics selective carry, measured 2027-01-01)

Scratch prototype (`metrics_selective_proto.py`, session files,
not the repo) on copies of the committed `examples` DB. Flows are
rewritten with the real `flows.write_flows` first, then the arms
run on identical inputs: full `metrics.write_metrics` vs a
selective `_store` that restricts `_entry_points_reaching` to
dirty entries (entry roots reverse-reaching a dirty source,
verified by flow-node signature), rebuilds `file_metrics` only
for dirty files, carries clean `file_metrics` rows from the
previous DB by one `INSERT … SELECT` plus a `blast_entry_points`
fix-up for the dirty entries' delta, and recomputes every other
table exactly as `_store` does. Digest = all 11 metrics tables,
`file_id` remapped to path, surrogate ids dropped. Single runs,
`jobs=1` both arms:

| Scenario | Full | Selective | Dirty files / entries | Dirty diff | Reaching |
|---|---|---|---|---|---|
| no change | 5.34s | **4.41s** | 0 / 0 | 1.45s | 0.00s |
| one file edited | 5.31s | **4.64s** | 71 / 0 | 1.72s | 0.00s |
| copybook edited | 5.31s | **4.41s** | 1 / 0 | 1.43s | 0.00s |
| file deleted | 5.32s | **4.83s** | 1315 / 20 | 1.72s | 0.14s |
| new job suppresses entry | 5.39s | **4.45s** | 6 / 1 | 1.42s | 0.00s |
| resolution steal | 5.41s | **4.79s** | 72 / 20 | 1.72s | 0.13s |

All six scenarios digest-identical, counts identical. Verdicts:

- **Correct but modest**: ~0.5–0.9s (9–17%, ~0.7s average) on
  `write_metrics`. The reaching restriction works (2.47s → 0.00–0.14s)
  and clean-row carry costs 0.01s, but the dirty-set diff now
  dominates the selective arm (1.42–1.72s: connection signatures
  plus a second `load_graph` for reverse-reach). Standing alone,
  metrics selective pays the diff twice if flows selective lands
  first. **Port the two together and share the dirty set**: the
  diff then costs ~0.7s once, and the metrics win grows to
  ~2.2s (reaching + file-row rebuild), with flows at ~1.5s.
- **Blast propagation follows `targets`, not dependents** (found
  by the digest check, fixed in the prototype): a changed edge
  adds/removes its source from the `reach` of its target and of
  everything the target depends on. Dirty files = changed files
  ∪ dirty sources ∪ dirty targets ∪ targets-closure of those.
  Seeding from sources alone left a deleted program's includes
  counted in 70 copybooks' blast counts.
- **Other tables are the new floor**: `program_code`,
  `field_metrics`, `dataset_touches`, `dataset_metrics`,
  `mock_needs`, `test_status`, `risk`, `summaries`,
  `lint_findings`, `unused_code` still recompute fully (1.6s)
  plus load+touch (1.1s). Dirty-only emission for these is the
  follow-up if the shared-diff port lands; `test_status` and
  `lint_findings` are per-file local, `field_metrics` needs the
  user-bit aggregation kept global.
- The `delete` scenario dirties 1315 files (22%) through the
  targets closure — the dirty-fraction fallback (>50% → full
  recompute) still leaves headroom, but a port should measure
  the break-even fraction before fixing the threshold.

## Correctness invariants (tests must cover)

- Selective and full derivations produce identical tables for:
  no change, one file edited, copybook edited (re-extracts its
  copiers), file deleted, file added, new job suppressing a
  `cics_program`, job deleted restoring it, resolution steal by a
  nearer new file, XCTL-only reach (entry suppression must not
  treat an XCTL caller as a suppressor — `_runs` already excludes
  `LOAD`; XCTL counts as starting, per `_Reach`).
- Fallback: dirty fraction over threshold, previous DB without
  flows/metrics tables, or any error mid-selective-carry → full
  recompute / savepoint rollback, never a partial stage.
- `DERIVED_VERSION` bump or `SCHEMA_VERSION` change invalidates
  selective carry exactly as it invalidates the fingerprint gate.
- PostgreSQL: unchanged full-recompute path; no `ATTACH` use.
- Performance claim: only after P1–P4, with `scan_bench`
  medians (`--repeat 2 --warmup 1`) on changed-incremental
  scenarios, recorded in `performance.md` under the next item
  number. A prototype that is merely faster but not
  digest-identical is discarded, per Items 9–10 precedent.

## Open questions

- `test_status` suite-digest gating (carry when no `.cut`/
  artifact file changed) — cheap to add, only if measured.
- Whether carried metric rows need a `SELECT`-based copy per
  table or a shared dirty-aware helper generalizing
  `derived.carry_table` (which remaps `*_file_id` columns and
  skips `id`) — decide in P4; `carry_table` drops rows whose
  file is gone, which is correct for deletions but must not drop
  clean rows for a changed file's *new* id (path remap handles
  that).
