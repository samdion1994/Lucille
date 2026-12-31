---
type: Topic
title: Scan entry points, metrics, findings, dataflow relations, and shared testdata
description: lucille.scan downstream analytics -- entry points and call trees, precomputed metrics and reachability, stored lint/unused findings, derived data_relations lineage, cohesive testdata, and test index.
tags: [scan, entry-points, call-tree, metrics, findings, relations, lineage, testdata, tests]
timestamp: 2026-12-19T00:00:00Z
---

# Entry points, metrics, findings, dataflow relations, and testdata

## Entry points and call trees (`entry_points.py`, `call_tree.py`, `flows.py`, `map_cli.py`)

`flows.write_flows(con)` computes and stores `entry_points`, `flow_nodes`, and view `entry_point_members` inside a savepoint during `lu scan`. `flows._tree_rows` serializes each distinct node `detail` once per tree (most nodes share one of a handful of dicts, and empty details are written as `{}` without calling `json.dumps`), and `call_tree.category` uses a module-level plural map. Every tree walk goes through `flows._walk_entry`, which runs `build_tree` + `_tree_rows` inside `gc.no_gc` (the cyclic collector off): the walk allocates millions of short-lived acyclic `Node`s and row tuples, so the collector finds nothing to free and costs about a third of the walk. Trees are walked in up to `_MAX_TREE_WORKERS` (4) isolated workers when `jobs > 1` and there are at least `_MIN_ENTRY_POINTS_FOR_WORKERS` (16) entry points; with the collector off, 8 workers lose to 4 and to walking serially. `lu entry-points` and `lu call-tree` (`map_cli.py`) auto-scan a missing default DB (`store_results=True`, removing it if fill fails) or refresh a stale default DB (`_up_to_date` checks lucille version, `extract_version`, file mtimes, `mock_results.auxiliary_stamps` including `lucille.toml`, `.cut` suites, mock artifacts, JCL control-card members, and configured external `proc_path`/`copybook_path` libraries, `results_failed`, `relations_failed`, and copied-checkout root); a named `--db` is read as-is inside `read_snapshot` (existing directories refused with exit 2). `entry_points._json` coerces corrupt non-dict `traits_json`/`detail_json` to `{}`.

| Kind (`entry_points.KINDS`) | Source | Rule |
|---|---|---|
| `batch_job` | JCL `job` (per job name) | Executes programs/execs (or utilities only); ignores in-stream CSD transaction rows |
| `cics_transaction` | CSD `TRANSACTION(t) PROGRAM(p)` | One per distinct definition/group (`detail.group`) |
| `cics_program` / `ims_transaction` / `mq_listener` | COBOL `traits_json` | Unless already reached by a job, CSD transaction, or another entry point (excluding `EXEC CICS LOAD`); mutual XCTL groups count once (`_program_roots`); `cics.startup` stays an entry point unless a CSD transaction runs it |
| `ims_transaction` (defined) | IMS sysgen `TRANSACT CODE=t` (`imsgen`) | Always, one per code/member/program (`detail.defined_region`) |
| `program_entry` | Opening `ENTRY 'name'` | Always, except `ENTRY 'DLITCBL'` on a program already run by a job, transaction, or message-region app (BMP with no job/transaction keeps it) |

* **IMS region classification (`entry_points.ims_regions`)**: ranks evidence `jcl` (`DFSRRC00`/`02` PARM region) > `sysgen` (`APPLCTN` `PGMTYPE`/`FPATH`) > `code` (`DLITCBL`/`DLITPLI` -> `DLI`, I/O-PCB trait -> `MPP`); `MPP`/`IFP` are online, `BMP`/`DLI`/`DBB` are batch.
* **Call tree (`call_tree.build_tree`)**: walks `resolved` `executes`, `calls`, and `includes` to `--depth` (default 50), deduplicating visited files (`seen=1`), skipping PROC/INCLUDE traversal (jobs hold expanded steps), filtering `COBOL_DATASET_*` to the active job (`ScanGraph.out_for_job`), and dropping `subroutine`/cursor/manifest/screen/internal-call rows.

## Metrics, reachability, and findings (`measures.py`, `metrics.py`, `summaries.py`, `reachability.py`, `findings.py`, `metrics_cli.py`)

`metrics.write_metrics(con, files, repo_root)` runs inside a savepoint after flows:

* `file_metrics`: bytes, lines, code/comment lines, token estimate (`measures.text_measures`), `fan_in`, `fan_out`, and bit-set closure blast radius (`blast_files`, `blast_programs`, `blast_jobs`, `blast_entry_points` via XCTL-free `metrics.entry_points_reaching`, `blast_datasets` including a job's own writes).
* `program_code`: statements, max nesting, gotos, alters, extended complexity, dead paragraphs, unused own/copybook fields (`measures.program_measures`).
* `field_metrics`: copybook fields (levels 01-49/77, no FILLER, past `EJECT`/`SKIP1`, respecting `>>SOURCE FORMAT FREE` and fixed-format cols 8-72) with direct/group/blast program & job counts (subordinates reached only through `CALL USING` / whole-group propagation via `UnusedVariableReport.via_group_lines` count under `via_group`).
* `dataset_metrics` & `dataset_touches`: keyed by GDG base (`lucille.jcl.api.dataset_key`), storing `generation`, `gdg`/`gdg_limit`, real step `seq` (by `(file_id, job, step)`, excluding `JOBLIB`/`INTRDR`/scratch/bypassed steps), and `mode` (`read`, `write`, `update`, `delete`, `define` for `DEFINE GDG`).
* `mock_needs` (boundaries to mock per program), `test_status` (`mock_results.py` reading `.cut` suites + `.lucille/<suite>.{run,mutation,inputs}.json` without importing `lucille.mock`), `risk` (0..100: complexity 40 + blast 35 + test gaps 25; `high >= 60`, `medium >= 35`), `summaries` (excluding library DDs from job Reads and honouring `uses_view` `detail.table_type == "writes_table"` as writes), and view `program_overview`.
* `reachability.py`: `reached_file_ids` (SQLite `temp._lu_edges` / PostgreSQL materialized recursive CTE, walking same-name program copies; `ENTRY` alone is not a root) backs both `lu metrics --unreachable` and `unused_code`. Its seed query reads the root entry ids into an `IN (SELECT id FROM entry_points WHERE ...)` subquery rather than joining `flow_nodes` (2.7M rows) to `entry_points`: the join made SQLite probe per row (2.4s vs 0.7s on the examples corpus).
* `lint_findings` & `unused_code` (`findings.py`): default-config COBOL lint (with copybooks & inline `cobol-lint:` directives) and JCL lint (with `jcl-lint: disable`, job validation `JCL-VALID-000`, PROC recovery `JCL-PARSE-000`), plus unused `program`, `exec`, `copybook`, `paragraph`, `field`, and `copybook_field` (excluding `LINKAGE USING`, `THRU` endpoints, and COPY REPLACING mismatches).
* `metrics_cli.py`: `lu metrics` overview (including stale files, risk breakdown, unused counts, lint counts, unreachable list, `--by`/`--top`/`--min`), `--unreachable`, and item lookup (program/nested program, job, copybook, dataset + CSD CICS files, DB2 table/view, CICS file, `COPYBOOK.FIELD`). Malformed JSON columns fall back safely via `_json_list`/`_json_dict`.

## Derived dataflow relations (`relations.py`)

Schema 12 stores directed store-to-store edges in `data_relations(source_name, source_kind, target_name, target_kind, program, program_file_id, job, job_file_id, step, via, confidence, detail_json)` across `dataset`, `vsam`, `db2_table`, `ims_segment`/`ims_db`, and `cics_file`:

* Covers JCL utility steps (`SORT`, `ICETOOL` using `written_from` from `lucille.jcl.api.utility_output_sources`, `IDCAMS REPRO`/`DEFINE AIX`/`ALTER OLD NEWNAME(NEW)` paired via `paired_only` `repro_keys` -> `written_from` without contaminating co-step outputs, `IEBGENER`, `IEBCOPY`, DB2 utilities), batch program steps (with transitive non-XCTL callees, COBOL `SORT USING/GIVING`, `ASSIGN USING` via `_RUNTIME_DD`, and intra-job `&&TEMP`/scratch forwarding respecting `IF`/`COND` branches — filtering mutually exclusive `THEN`/`ELSE` origins in `_expand_temp_ins` via `_branches_exclusive` — and `OPEN EXTEND`/`DISP=MOD`), online CICS/IMS/standalone programs (honouring `uses_view` `detail.table_type == "writes_table"` as write outputs), DB2 DDL views/aliases, and `field_flows` evidence.
* Disambiguates shared IMS segment names via explicit DBD, program PSBs (`_build_program_segment_dbds`), or `SEGMENT@<program path>` (`_Context.owner_of`, always with `/` for root files); `segment_stores` exposes the same naming.
* `query_lineage` / `lineage_from_relations` perform case-insensitive multi-hop upstream/downstream BFS (exact case wins) and flag cycles strictly on strongly connected components (`_components`), not reconverging DAGs.
* Derived once per scan: during `store.write_database` (after carried flows) when no results are stored, or atomically inside `results.write_tables` once new `field_flows` are written when results are stored (rolling back flows if relation derivation fails).
* `relations._relation_rows` serializes each distinct `detail` dict once per write: a million relations share a couple of thousand detail dicts (empty for most, a few keys for the rest), so `json.dumps` runs a couple of thousand times instead of a million. The cyclic collector stays on for the write: turning it off around `derive_relations` measured faster in isolation but slower end to end (the million `DataRelation`s and row tuples pile up and the collector then runs during the insert).
* `_emit_step_relations` gathers a step's COBOL `SORT` pairs once (`_sort_pairs_for`) and checks field evidence through `_FieldEvidence`, which resolves the step's program set and field pairs once instead of rebuilding them for every input/output pair.
* `emitted_batch` (the edges a batch step already emitted, which `_emit_program_relations` skips) is a `dict[edge, set[program_id]]`, not a set of `(edge, program_id)` 5-tuples: the examples corpus emitted 1,535,661 keys over 162,151 edges, and one set per edge builds in half the time (0.23s vs 0.50s) and allocates 162k objects instead of 1.5M.
* `_emit_step_relations` indexes a step's outputs by the input DD a utility pairs them with (`_step_outputs_by_dd` / `_fed_outputs`): a paired output (`written_from`, ICETOOL `FROM`) is only fed by an input naming that DD, so the pair loop looks those up instead of testing every output. The unpaired case (7,993 of 7,994 steps on the examples corpus) returns `outs` unchanged.

## Cohesive key-linked testdata (`src/lucille/scan/testdata/`)

Promoted from `lucille.workspace.testdata` (`plan.py`, `build.py`, `match.py`) so `lu testdata` (EBCDIC/ASCII) and `lu mock app init` (ASCII) share key-linked data generation without coupling `workspace` and `mock`:

* Plans record layouts from `COBOL_DATASET_READS`, `data_items`, `file_io_manifest` (`RECORD KEY` and FD `RECORD CONTAINS`), and `field_flows`; links keys via batch `MOVE`/`MOVE CORRESPONDING`, `CALL USING` (propagating callee modifications via `_reached_changes`), `SORT`/`MERGE`/`RELEASE`/`RETURN`, CICS `RIDFLD` (including REDEFINES and AIX-to-base), and `Plan.paths` (`AlternatePath` for `DEFINE PATH` + `DEFINE AIX`).
* Enforces digit-only fields (`use_digits`, surviving `--mask` unless a link supplies non-digits), optionally applies validated non-key `row_overrides` (`_apply_row_overrides`) onto initial rows before key-linking, masking, and encoding (`build(..., row_overrides=)` keeps default deterministic output unchanged when `None`), settles unique primary and alternate keys in rounds (`_settle_alternates`, `_encoded_repair`, `_repoint_links`) without breaking applied links or varying record keys, and decodes sources via `discover.decode` (supporting cp037) with `split_source_lines`.

## Tests

* Core & incremental: `tests/scan/test_scan.py`, `test_scan_data.py`, `test_scan_incremental.py`, `test_scan_shadowed_members.py`, `test_scan_copy_members.py`, `test_scan_context_memo.py`, `test_scan_parallel.py`, `test_scan_progress.py`, `test_scan_locality.py`, `test_scan_interrupted.py`.
* Languages & edge cases: `test_scan_rexx.py`, `test_scan_oss.py`, `test_scan_conditional.py`, `test_scan_review.py`, `test_scan_agrees_with_other_readers.py`, `test_scan_failure_modes.py`, `test_issue_197.py`, `test_issue_203.py`, `test_bug_hunt_1208.py`, `test_bug_hunt_1209_install.py`, `test_bug_hunt_1209b_install.py`, `test_bug_hunt_1210_scan.py`, `test_bug_hunt_1214_scan.py`, `test_bug_hunt_1217_scan.py`, `test_bug_hunt_1223_scan.py`.
* Analytics, relations, testdata & Postgres: `test_scan_entry_points.py`, `test_scan_results.py`, `test_results_step_hangs.py`, `test_scan_metrics.py`, `test_scan_findings.py`, `test_scan_reachability.py`, `test_scan_metrics_reachability.py`, `test_scan_testdata_cics.py`, `test_scan_relations_review5.py`, `test_postgres.py`, `test_postgres_relations.py`, `test_postgres_review182.py`, `test_postgres_merge181.py`, plus `tests/cli/test_e2e_commands.py`.
