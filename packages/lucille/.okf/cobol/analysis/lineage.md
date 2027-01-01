---
type: Module
title: Field Lineage
description: Flow-insensitive field-level data lineage -- FieldFlowAnalyzer (field_lineage.py), LineageGraph (lineage_graph.py), lineage_jcl.py (DD bindings from lu jcl jobs) and _sql_flow.py (embedded SQL host variable <-> column flows).
tags: [analysis, field-lineage, lineage-graph, impact, jcl, sql-flow, ports]
timestamp: 2026-12-23T00:00:00Z
---

# Field Lineage

Answers "if I change this field, what else changes?" at field granularity
across programs in two flow-insensitive layers: `FieldFlowAnalyzer().analyze(ast)`
builds one program's may-flow value graph between data items and *ports*
(files, CALL arguments, linkage, SQL columns, console), and
`LineageGraph(reports, bindings, passthroughs)` joins reports across programs
using JCL DD bindings from `lineage_jcl.py` (job/PROC files read with
`lucille.core.source_io.read_source`). Backs `lineage`, `field-impact`, and
`scan --analyzer lineage`.

Related pages split out by concern:

* Flow-sensitive statement-order byte reach (`value_reach.py`,
  `value_reach_jobs.py`): [value-reach.md](value-reach.md)
* PICTURE/USAGE widening impact (`field_widening.py`):
  [field-widening.md](field-widening.md)

## API

```python
from lucille.cobol.analysis.field_lineage import FieldFlowAnalyzer
from lucille.cobol.analysis.lineage_graph import LineageGraph
from lucille.cobol.analysis.lineage_jcl import bindings_from_jobs, load_jobs

flow = FieldFlowAnalyzer().analyze(ast)   # FieldFlowReport: program_id/items/ports/
                                          # edges/summary/key_uses/in_place/caveats
jobs, errors = load_jobs(["JOB1.jcl"], proc_path="procs/")
bindings, passthroughs = bindings_from_jobs(jobs)
graph = LineageGraph([flow, ...], bindings, passthroughs)
hits = graph.impact("CUST-ID", program="PROG1", direction="forward", depth=None)
graph.impact_table("CUSTOMER.CUST_ID") / graph.impact_dataset("PROD.CUST.MASTER")
graph.key_relationships() / graph.join_edges() / graph.join_state()
```

`analyze()` accepts a `ProgramContext` (`ctx.unit(program)`), reusing its
xref, dynamic calls, and file-only layout index (`ctx.file_layout`;
[../analysis.md](../analysis.md#calling-conventions)).
The dynamic calls are the unit's own memoized `ctx.unit(program).dynamic_calls`
run, so they are reused for every unit, not only standalone ones.

## Layer 1: one program (`field_lineage.py`, `_sql_flow.py`)

A may-flow, flow-insensitive value graph (`LINEAGE_VERSION = "2"`). Nodes are
data items (qualified name plus record-relative byte offset/length from
`layout_offsets`; optional `picture`, `usage`, `redefines` for
`field_widening`) and *ports*:

| Port kind | Key | Source |
|-----------|-----|--------|
| `file` | DD name (`normalize_ddname`: `UT-S-`/`S-` stripped) | READ/WRITE/REWRITE/RELEASE/RETURN/SORT-MERGE USING-GIVING per record field; Report Writer GENERATE/TERMINATE `SOURCE`/`SUM` operands (DETAIL + non-DETAIL groups, offset-less/inexact via `_visit_report_writer`, #499) |
| `call` | `CALLEE#n`, `CALLEE#RETURNING` | CALL USING (BY REFERENCE two-way, except `FUNCTION ...` args are in-only #579); dynamic CALL fans out over `DynamicCallAnalyzer` candidates filtered by `_names.callee_names` (dropping figurative sentinels), else `?IDENT#n` + caveat |
| `linkage` | `PROGRAM#n`/`ENTRY#n`, `PROGRAM#RETURNING` (out only) | PROCEDURE DIVISION USING/RETURNING via `ProgramSignatureExtractor`; line is the USING/ENTRY line |
| `sql` | `[SCHEMA.]TABLE.COLUMN` | `_sql_flow.analyze_sql` (dispatches to `_analyze_declare`, `_analyze_insert`, `_analyze_update`, `_analyze_delete`, `_analyze_select_into`, `_analyze_fetch`). MERGE, CTEs, FROM sub-selects, `FINAL`/`NEW`/`OLD TABLE (...)`, `TABLE(...)` (only when followed by `(`, so `TABLE_CUST` traces, #340), `LATERAL`/`XMLTABLE`/`JSON_TABLE`/`UNNEST` (#787), non-simple delimited identifiers (`"MY TAB"`, #790; simple `"CUST"` unquoted), and columns qualified by unknown/unmodelled aliases (#782) emit caveats rather than phantom tables |
| `console` | `SYSIN`/`SYSOUT` (or ACCEPT `FROM`) | ACCEPT/DISPLAY; clock sources (`DATE`/`DAY`/`DAY-OF-WEEK`/`TIME`) make no port |

**Unit scope and GLOBALs (#504).** Contained units include enclosing GLOBAL
records (`unused_variables.inherited_data_records`), keyed in the inner report
like its own (no cross-program join to the container node yet).

**Edges and metadata.** Kinds: `move` (group MOVE = byte overlay;
CORRESPONDING pairs by name; literal refmod narrows range; non-literal refmod
is `_Ref.loose_window` reaching all subfields inexactly via `_pieces` + caveat
#527), `arith`, `string`, `init`, `set`, `aggregate`/`sql-expr`, `read`,
`write`, `redefines` (two-way, incl. sibling 01s under one FD and `I-O-CONTROL
SAME RECORD AREA` #497; `_redefines_edges` splits `_redefines_buffers`,
`_buffer_pieces`, and `_emit_buffer_redefines`), `occurrence` (two-way inexact),
`call`, `linkage`, `sql`, `accept`, `display`, `xml`. Statement traversal
(`_visit`) dispatches through `_visit_data_stmt`, `_visit_file_stmt`, and
`_visit_external_stmt`. `WRITE flat-REC FROM group`
(`_writes_through`) maps group fields directly onto the file port at exact
offsets when the FD record is elementary and `len(group) <= len(record)`.
`VALUE_CHANGING_KINDS` (`arith`, `string`, `aggregate`, `sql-expr`) mark flows
*derived*. Edges carry `line`, `paragraph`, `guarded`, `exact`;
`apply_source_map` stamps `origin` on `edges`, `overwrites`, `overlays`, and
`in_place`.

* `summary`: input-port -> output-port flows (`_summarize` via `_bfs_port_flows`
  and `_build_port_flow`), capped by `summary_limit`
  (`DEFAULT_SUMMARY_LIMIT = 10_000`; `None` unlimited, `0` none; sets
  `summary_truncated` + caveat past limit; `LineageGraph` does not read it).
* `key_uses`: items used as READ/START/RECORD KEY or SQL `WHERE col = :hv`
  (`_index_files` splits `_index_select_statements`, `_index_file_records`, and
  `_index_record_key_uses`).
* `overwrites`: exact unguarded whole-item replacements in named paragraphs
  (`OVERWRITING_STATEMENTS`: MOVE, READ/RETURN INTO, EXEC SQL, ACCEPT).
* `overlays` (`Overlay`): byte-for-byte transfers between different records
  with at least one group operand (`_overlay` delegates to `_window_bounds`,
  `_overlay_unknown_offsets`, `_overlay_loose`, and `_overlay_aligned`), plus
  optional `source_window`/`target_window` refmod ranges (`_ref_window`:
  0-based tuple in `LineageEdge`, 1-based `{"start", "length"}` in JSON, #223).
* **Operands (`_refs`)**: reuse xref's `_split_operand` (via `_extract_ref_names`
  and `_extract_ref_window`) keeping base names minus `_qualifier_names` so
  subscripts, refmod offsets, qualifiers, and `LENGTH OF`/`ADDRESS OF` never
  become value sources; literal subscripts stay via `_constant_subscripts`.
* **Level-66 RENAMES (#485, `_index_renames`)**: synthetic level-66 item whose
  children span `R-A`..`R-B` (skipped by `_redefines_edges`); unplaceable
  RENAMES emit a caveat.
* **OCCURS tables**: table node `T.E` represents any occurrence (`_placements`
  up to `_PLACEMENT_CAP = 1024`); all edges through it are inexact (incl.
  `_visit_sql` #507). Fully literal-subscripted elementary refs get own node
  `R.AMT(3)` joined via `occurrence` edges and exact port edges
  (`_link_occurrences`). Unknown offsets (post-ODO) sort first
  (`LineageNode.sort_key()`).
* **Item keys & CORRESPONDING**: duplicate qualified names get `NAME#n`
  (`_index_items` splits `_collect_record_blocks`, `_find_parent_key`, and
  `_index_record_block` so sibling `01 FILLER`s stay separate).
  `MOVE CORRESPONDING` pairs same-path subordinates (at least one elementary;
  skips FILLER/REDEFINES/OCCURS/subtrees). `ADD`/`SUBTRACT CORRESPONDING`
  (`_visit_arith_corresponding`, #337) keep only numeric sender -> numeric or
  numeric-edited receiver pairs. In `_reads_to_writes`, self-accumulating
  receivers (`_self_feeding`, #534/#535: ADD/SUBTRACT/MULTIPLY/DIVIDE without
  GIVING, INSPECT counters, STRING/UNSTRING POINTER/TALLYING) do not feed
  sibling receivers.
* **In-place derivation (`in_place`, #748) & `INITIALIZE` (`_visit_initialize`)**:
  self-edges (`source == target`) record non-GIVING arithmetic receivers,
  value-changing read+writes (`COMPUTE WS = WS * 2`, INSPECT/STRING-pointer),
  and plain/default/value `INITIALIZE` receivers (`_record_in_place` with kind
  `move`). `_visit_initialize` / `_apply_initialize_piece` filter
  `INITIALIZE ... REPLACING <category> DATA BY` edges by each leaf's IBM
  category (`_initialize_category`, classifying `PIC 9(n) USAGE NATIONAL` as
  `NUMERIC`, `PIC ZZZ9 USAGE NATIONAL` as `NUMERIC-EDITED`, and `PIC U` /
  `USAGE UTF-8` as `UTF-8`), skip non-initializable usages (`POINTER`, `INDEX`,
  etc.), skip `FILLER` leaves (`_is_filler`) unless `WITH FILLER`, skip
  subordinate `REDEFINES` (`_has_subordinate_redefines`), and reset unmatched
  categories only for plain `INITIALIZE`, `TO DEFAULT`, or matching `TO VALUE`
  (`_initialize_resets_unmatched`). `FieldFlowReport` and `report.items` also
  record `decimal_point_is_comma` when `SPECIAL-NAMES. DECIMAL-POINT IS COMMA`
  is active for downstream `field_widening`. `_summarize` and
  `LineageGraph._with_in_place` insert hops so paths reflect derivation
  (`exact` if line lies between entry/exit hops, else `candidate`).
* **No chained aliases (`overlay_class`)**: summary BFS and
  `LineageGraph._trace` never traverse two consecutive `redefines`,
  `occurrence`, or `table-alias` edges.

## Layer 2: across programs (`lineage_graph.py`)

Takes `FieldFlowReport`s (or `to_dict()`), `DatasetBinding`s, and
`Passthrough`s (`_build` delegates to `_ingest_program`, `_load_stored_joins`,
and `_collect_report_caveats`, iterating ports in sorted order for determinism):

* **Joins**: datasets (`_join_files` -> `_collect_file_ports`/`_bind_file_port`,
  `_propagate_passthroughs`/`_apply_passthrough`, `_connect_file_readers`) join
  writer/reader ports on overlapping byte ranges (GDG generations fold to base;
  `&&TEMP` is job-scoped; `NULLFILE`/`DUMMY` ignored; reader-only datasets
  seeded from readers). Utility pass-throughs propagate ranges to fixpoint
  (`SUM FIELDS` -> `aggregate`; `reformat` stops with caveat). CALL arg `n` /
  `#RETURNING` meets callee linkage (`_join_calls` -> `_collect_linkage_params`,
  `_connect_call_direction`, `_connect_opaque_callees`); missing callees become
  opaque hub nodes `("O", program, callee)` (`confidence="opaque"`, O(in + out)
  edges, skipped as hops/depth) unless matched by `_INTERFACE_RE` (named MQI
  verbs, `*TDLI`, `CEE*`, `DSN*`, ...). DB2 `SCHEMA.TABLE.COLUMN` joins
  unqualified `TABLE.COLUMN` via `table-alias` (`confidence="candidate"`);
  distinct schemas never join. Duplicate PROGRAM-IDs keep first + caveat shown
  only when queried.
* **Queries & overwrite marking**: `impact()`, `impact_table()`, and
  `impact_dataset()` run 0-1 BFS (`_reach` -> `_bfs_reach` and
  `_reconstruct_hit`; depth = program entries). `_overwritten()`
  marks `ImpactHit.overwritten` (`Overwrite`) when an in-paragraph overwrite
  lies strictly between incoming and outgoing edges (`_EdgeInfo.seq_line`/
  `paragraph`; never cuts the path, never checks start field).
  `key_relationships()` reports candidate dataset/table key joins.
* **Stored joins**: `join_edges()` and `join_state()` (`{"edges", "caveats",
  "unjoined"}`) serialize cross-program joins so `LineageGraph(reports,
  join_edges=..., join_caveats=..., unjoined=...)` rebuilds identically
  without re-running JCL (`TestStoredJoinEdges`, `TestStoredJoinState`).
* **Start matching & output**: `ImpactResult.start_found` is True for declared
  items with no edges (`notes` explains no flow, #546), and `impact()` still
  finalizes through `_finish(..., extra_programs=set(matched))` so program-level
  caveats (e.g. untraced `EXEC CICS` / `EXEC DLI`) survive zero-hit queries.
  Ambiguous bare names trace per qualified match (`_start_groups`, copybook
  fields grouped across programs) with `ImpactResult.ambiguous` + caveat (#540). `written_names`
  (`add_written_names` from `ParseResult.expansion_replaced_names`) lets
  queries use `COPY ... REPLACING` spellings like `:P:-AMT`. `IN` and `OF`
  both work (`_names.split_qualified_name`, #541). `ImpactResult.to_text()`
  (formatting each hit via `_format_hit_line`) prints items, ports (`port `),
  tables, and datasets (#528). Ports appear as hits when no onward *join*
  leaves them (same-program return edges stay reported, #510).
  `Hop.origin_file`, `Hop.source_window`, and `Hop.target_window` are kept in
  memory (not `Hop.to_dict()`, #489/#223).

## Bindings from JCL (`lineage_jcl.py`)

`bindings_from_jobs(jobs, caveats=None)` (delegating per-step handling to
`_copy_passthroughs`, `_idcams_passthroughs`, `_step_programs`, and
`_step_bindings`) converts `lucille.jcl` `Job`s into
bindings and pass-throughs (sharing `lucille.jcl.api.launched_programs` for
IKJEFT01/1A/1B and DFSRRC00/02 #493, separate from `lucille.cobol.jcl`):

* **Utilities**: DFSORT/ICEMAN/SYNCSORT (`SORTIN*` -> `SORTOUT` + `OUTFIL
  FNAMES` + `FILES=nn` as `SORTOFnn`; `JOINKEYS` reads `SORTJNF1`/`SORTJNF2`
  or `F1=`/`F2=` as `reformat`, #585); ICETOOL (`TOOLIN` `COPY`/`SORT`/
  `MERGE`/`SELECT`/`SUBSET`/`DATASORT` via `USING(xxxx)` `xxxxCNTL`;
  `SPLICE`/`RESIZE` = `reformat`, #566); IEBGENER/ICEGENER; IDCAMS `REPRO`
  (continuation `-` joined, `/* */` stripped, commands only at statement start
  outside parens so `PROD.DELETE.MASTER` never splits REPRO, #338); IKJEFT01
  `RUN PROGRAM(x)` (all in SYSTSIN bound to step DDs, #584); `DFSRRC00`
  (`DLI`/`DBB`/`BMP` PARM binds DDs to the application program).
* **DD resolution**: blank-named DD concatenates (`_named`); `DUMMY`/
  `NULLFILE` bind nothing (`_dataset`); `DSN=*.STEP.DD` resolves via
  `lucille.jcl.api.resolve_dataset_reference` (PROC prefix first, then full
  path; unresolved emits caveat, #489/#565); job-local scratch datasets
  (`lucille.jcl.api.scratch_dds`, #442) bind as `JOB/DSN` like `&&TEMP`.
  Quoted literals in SORT/IEBGENER control statements are blanked before
  keyword matching; external `SYSIN`/`DFSPARM` control datasets become
  `reformat` + caveat (#339; in-stream `DFSPARM` is read with `SYSIN`).
* **Loaders**: `load_jobs(paths, proc_path)` searches flat PROC folders
  (`NAME.prc`) plus JCLLIB base (first folder wins); `jobs_from_sources(jcl,
  procs)` works on in-memory text.
* **JCL caveats**: unrecognised sort DDs, non-instream `TOOLIN`/`xxxxCNTL`/
  `SYSTSIN` (with PARM programs still bound if present, #566), and unresolved
  referbacks append `<PROGRAM> step <STEP> in job <JOB>: ...` (invariant: must
  never start with `PROGRAM:`, or `impact()` would scope them to one program).

Tests: `tests/cobol/unit/analysis/test_field_lineage.py`,
`test_lineage_graph.py`, `test_lineage_jcl.py`, `test_sql_flow.py`,
`tests/cobol/unit/cli/test_lineage_cli.py`; fixtures in
`tests/cobol/samples/lineage/`.

## Caveats

`FieldFlowReport.caveats` starts with `input_caveats`. `field-impact` /
`widen-check` append each file's `parse_caveats`; `lineage` appends its own.
`FieldFlowReport` and `ImpactResult.to_text()` end with `caveats_text`
([../cli.md](../cli.md#output-format)). Shared shape:
[../analysis.md](../analysis.md#calling-conventions).

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [value-reach.md](value-reach.md) -- flow-sensitive byte-level reach (`reach`)
* [field-widening.md](field-widening.md) -- `FieldWideningAnalyzer` (`widen-check`)
* [xref.md](xref.md), [data-use.md](data-use.md) -- `_split_operand`, `_names.callee_names`
* [interfaces-diff.md](interfaces-diff.md) -- `ProgramSignatureExtractor` (linkage ports)
* [../jcl.md](../jcl.md) · [../cli.md](../cli.md) · [../batch.md](../batch.md) · [history](../history/analysis.md)
