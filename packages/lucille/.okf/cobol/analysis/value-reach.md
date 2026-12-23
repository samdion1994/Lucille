---
type: Module
title: Value Reach in Statement Order
description: Flow-sensitive byte-level taint analysis across statements and JCL jobs -- ValueReachAnalyzer (value_reach.py) and reach_across_jobs (value_reach_jobs.py).
tags: [analysis, value-reach, taint, lineage, jcl, jobs]
timestamp: 2026-12-23T00:00:00Z
---

# Value Reach in Statement Order

Flow-sensitive byte-level taint analysis answering "if `START` held another
value, which bytes of which written record or dataset could differ?". Where
`FieldFlowAnalyzer` and `LineageGraph` ([lineage.md](lineage.md)) are
flow-insensitive (an overwritten MOVE or unperformed paragraph still counts),
`value_reach.py` and `value_reach_jobs.py` walk control flow in statement
order. Backs `lu cobol analyze reach` and MCP `value_reach`. Calling
conventions: [../analysis.md](../analysis.md#calling-conventions).

## ValueReachAnalyzer (`value_reach.py`)

```python
from lucille.cobol.analysis.value_reach import ValueReachAnalyzer

report = ValueReachAnalyzer().analyze(ast, start)
# or .analyze(ast, file="IN-DD", ranges=[(lo, hi)], origin=...)
# ValueReachReport: writes (list[ReachedWrite]), decisions (list[DependentDecision]),
#   at_exit (LINKAGE items dependent at program end), explanation, caveats
```

Walks `input_dependence`'s PERFORM-aware statement graph (`_Builder.expand`,
worklist over `(node, return stack)` up to `MAX_DEPTH`, matching `ValuePass`
in [dead-code.md](dead-code.md#inputdependenceanalyzer)) carrying one integer
bitmask of dependent bytes per storage root, unioned at joins. Records come
from `_values._Layout(ast, records, sections)` over WORKING-STORAGE,
LOCAL-STORAGE, FILE, and LINKAGE; `_Storage._index_files` splits section
records, `SAME RECORD AREA` merging, and `SELECT` DD mapping across
`_index_section_records`, `_merge_same_record_areas`, and `_index_select_dds`,
folding 01s of one FD (and of one `SAME RECORD AREA`) onto root `FD:<file>`.

**Statement transfer rules (`_Pass._transfer` dispatches through `_TRANSFER_HANDLERS`):**

* **MOVE / arithmetic / STRING / INITIALIZE.** Alphanumeric/group to
  alphanumeric/group MOVE (not `JUSTIFIED`) copies bit-for-bit; other MOVEs,
  COMPUTE, and GIVING replace the whole target (dependent iff any operand byte
  is); ADD/SUBTRACT/MULTIPLY/DIVIDE without GIVING keep the target's own
  dependence; `ON SIZE ERROR` keeps old bits. Literals, `SET cond TO TRUE`,
  and `ACCEPT` clear. `INITIALIZE` (`_clear_initialized`) walks only
  elementary items in the target's own declaration subtree
  (`_Storage.initialize_leaves`, excluding subordinate `REDEFINES` so an
  overlay cannot clear `FILLER` without `WITH FILLER`), filtering cleared
  leaves by COBOL category and `VALUE` clause when `REPLACING` or `... TO
  VALUE` is coded without `TO DEFAULT` (`_initialize_filter` /
  `_leaf_initialized` / `_initialize_category`; `ALL TO VALUE` clears any leaf
  with a `VALUE`, category `TO VALUE` matching leaves with one, unclassifiable
  leaves stay uncleared and are noted coarse). `STRING ... DELIMITED BY SIZE
  INTO` an exact text item without POINTER fills byte-by-byte (`_string` via
  `_string_source_piece` and `_write_string_pieces`); other STRING / UNSTRING
  / INSPECT add and never clear.
* **READ INTO seeding.** A working-storage start that a file `READ ... INTO`
  fills (`_Pass._seed_read_into`) also seeds the file's corresponding bytes at
  each such READ so the READ does not simply overwrite the start.
* **EXEC SQL SELECT INTO** (`_select_into`): INTO host variables depend on the
  other host variables of the statement, old bits kept (no row leaves them
  unchanged), noted coarse when dependent.
* **Level-88 condition names** (`_Storage._conditional_variable`, from
  `_Layout.conditions`) place on their conditional variable so tests and SETs
  touch only those bytes.
* **Subscripts and reference modifiers.** Read via `operand_refs` / `_scan_refs`
  (using `_skip_spaces`, `_consume_qualifiers`, and `_consume_paren_groups`;
  names inside subscripts/refmods are read too). `_Storage.spans(name,
  value_of)` places a subscripted item (`_place` via `_apply_subscripts` and
  `_occurs_chain` strides) or refmod (`_apply_refmod`) exactly when each index
  is a literal, `name +/- n`, or a tracked constant; otherwise it widens to
  all occurrences (or whole item) and writes add rather than clear.
  `_Storage.leaves` and `initialize_leaves` keep elementary items inside
  OCCURS tables with `leaf_mask` repeating across occurrences (`_repeat_mask`).
* **Constant propagation and pruning (`_init_consts`).** Elementary
  WORKING-/LOCAL-STORAGE items up to `_CONST_MAX` bytes with known VALUE are
  tracked as `"=NAME"` keys (set by literal MOVE / `SET cond TO TRUE`,
  killed on overlapping write via `_kill` or differing `_join`). Infeasible
  IF / EVALUATE branches are pruned (`_feasible` via
  `_values.ConditionDecider`). For `EVALUATE subject`, WHEN literals, `ANY`,
  and numeric `THRU` ranges match via `_when_matches` (alphanumeric literals
  re-quoted via `_selector_text`; longer non-space-padded literals left open
  via `_values._longer_literal`; alphanumeric ranges never prune due to
  collating sequence). Inline `PERFORM VARYING` loops driven by tracked
  constants over plain data statements unroll up to `_MAX_UNROLL` passes
  (`_unroll` / `_unroll_iteration`).
* **Coarse fallbacks.** Unplaceable names (ambiguous, untracked record) read
  their whole root and add without clearing. CALL with a dependent USING
  argument and unlisted statements (`_default` via `_Records.roots_written`)
  add to everything they write and record `not followed exactly (...)` in
  `caveats`.
* **`at_exit`**: LINKAGE items dependent at program exit.

**Evidence and explanations.** `_Pass._report` coordinates
`_collect_reached_writes`, `_attach_write_evidence`,
`_collect_dependent_decisions`, and `_populate_report_tail`. After fixpoint,
`_Pass._hops` replays each statement (`_hop` via `_build_hop_probe` and
`_hop_sources`) on a probe state (written roots cleared except read bytes) to
find stored dependent bytes and which read names caused them;
control-dependent stores become hops sourcing the controlling decision's reads
(`_controlled_hop`). `_chain` walks backwards along CFG predecessors
(including PERFORM returns, `_preds`) using `_reaching` definitions back to
the seeded bytes, forming `ReachedWrite.evidence` (`EvidenceStep`, start
first). `DependentDecision.origin` and `ReachedWrite.origin` hold `(file,
line)` on disk when `origin=` / `origins=` is supplied. A write-free report
gets `explanation` (`_explain`: statements reading start, overwriting
dependent bytes, and whether any WRITE runs).

## Across jobs (`value_reach_jobs.py`)

```python
from lucille.cobol.analysis.value_reach_jobs import reach_across_jobs

report = reach_across_jobs(asts, start, program=None, bindings=..., passthroughs=...)
# JobReachReport: datasets (list[ReachedDataset]), runs (list[ProgramRun]),
#   final_datasets(), caveats, to_text(), to_dict()
```

Chains single-program runs across JCL bindings (`_index_job_stream`,
`_seed_from_dataset`, `_seed_from_programs`, `_follow_passthroughs`,
`_follow_dataset_readers`): each WRITE's byte ranges flow to the step's bound
dataset (`normalize_dataset` keeps `&&` temporaries job-scoped), copy
pass-throughs carry ranges forward (reformat stops with a caveat), and every
reading step re-runs `ValueReachAnalyzer.analyze(file=DD, ranges=...)` keyed
by `(program, job, step, DD)` until no mask grows. Run order within a job is
not assumed (union-only).

* Without `program=`, starts in every program declaring `start` (caveat if
  multiple). `dataset=` instead starts in every step bound to that dataset
  whose program READs the DD (`reads_dd`).
* `final_datasets()` returns reached datasets that nothing reads or copies
  further. `to_text()` prints `"Datasets reached"` (final first) before
  `"How, program by program"` evidence, then problems/caveats so truncated
  output preserves the answer.
* **Lazy loading.** A `programs` mapping with `loads_on_demand=True` is read
  on demand without copying (`_by_program_id`; `LazyPrograms(names, load)`).
  Without `--program`/`--dataset`, `value_reach.start_names(ast)` extracts
  candidate data/condition/file names and `may_start(names, start)` filters
  programs passed as `declaring=` so unaffected programs are never parsed
  (backed by `cli/commands/_reach_files.py` and `FactsCache` namespace
  `reach`).

Verified against GnuCOBOL runs (`tests/cobol/samples/value_reach`).

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [lineage.md](lineage.md) -- flow-insensitive `FieldFlowAnalyzer`, `LineageGraph`, `lineage_jcl.py`
* [field-widening.md](field-widening.md) -- PICTURE widening checks built on `LineageGraph`
* [dead-code.md](dead-code.md#inputdependenceanalyzer) -- shared `_Builder.expand` CFG and `_values._Layout`
* [../cli.md](../cli.md#output-format) -- `reach` subcommand and caveats block
