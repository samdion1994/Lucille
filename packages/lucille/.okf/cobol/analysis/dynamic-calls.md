---
type: Module
title: Dynamic Call Value Tracker
description: DynamicCallAnalyzer (value_tracker.py) -- flow-insensitive value tracking for dynamic CALL and EXEC CICS LINK/XCTL/LOAD targets via VALUE clauses, MOVEs, SETs, REDEFINES byte images, and per-site reaching MOVEs.
tags: [analysis, dynamic-call, value-tracker, cics, redefines]
timestamp: 2026-12-23T00:00:00Z
---

# Dynamic Call Value Tracker

`src/lucille/cobol/analysis/value_tracker.py` resolves possible target program
names for dynamic `CALL identifier` and `EXEC CICS LINK / XCTL / LOAD
PROGRAM(identifier)` statements by annotating the AST in place. Consumers read
candidates through `_names.callee_names()` ([data-use.md](data-use.md)) so
figurative sentinels (`SPACES`, `LOW-VALUES`, `HIGH-VALUES`, `ZERO`) are
filtered uniformly while raw `possible_values` keeps them. Calling
conventions: [../analysis.md](../analysis.md#calling-conventions).

## DynamicCallAnalyzer

```python
from lucille.cobol.analysis import DynamicCallAnalyzer

DynamicCallAnalyzer().analyze(ast)   # returns None; annotates AST CALL / CICS nodes in place
# CallStatement.possible_values (sorted, deduplicated list[str])
# stmt.get_metadata("possible_values_incomplete") -> bool
# stmt.get_metadata("site_values") / "site_values_incomplete"
# analyzer.resolve_variable("WS-PGM") -> (values, incomplete)
```

`ProgramContext.dynamic_calls` runs it once per unit and shares the result
with `ProgramFlowAnalyzer`, `RecursionRiskAnalyzer`, `FieldFlowAnalyzer`
(the unit's own memoized run via `ctx.unit(program)`, whatever the unit
contains) and `lu scan`. Given a context, the run reuses the unit's memoized
`.xref` for untracked-write marking instead of building a fresh one.

**Core tracking rules:**

* **Definite literals only**: gated on `_is_definite_literal` (quoted strings,
  numeric literals, ZERO/SPACE/LOW-VALUE/HIGH-VALUE). Untracked identifier
  sources mark the target `INCOMPLETE`, propagated across MOVEs to
  `possible_values_incomplete` (`TestB3UntrackedIdentifierSourceIsNotAValue`).
* **Unreadable VALUEs (#793, #49)**: VALUE forms `_extract_literal_value`
  cannot read (`X'..'`, `N'..'`, `ALL ..`, `QUOTES`) mark the item INCOMPLETE
  rather than emitting literal text as a program name (no identifier fallback).
  A REDEFINES over VALUE-initialized storage whose byte image cannot be read
  (`_has_value()`) marks the redefining tree incomplete
  (`_mark_tree_incomplete()`).
* **Deterministic order**: `CallStatement.set_possible_values` sorts and
  deduplicates (`TestA2PossibleValuesDeterministic`).
* **Fixpoint MOVE propagation**: `_analyze_unit()` repeats
  `_track_move_statements()` (which delegates each `MoveStatement` to
  `_track_move_statement()`, `_propagate_known_source()`, and
  `_propagate_literal_source()`) until `_tracked_size()` stabilizes, making
  tracking flow-insensitive across paragraph order.
* **Per-site reaching MOVE (`_reaching_move()` / `_set_site_values()`)**:
  while `possible_values` is unit-wide, a dynamic CALL or EXEC CICS LINK/XCTL/
  LOAD whose variable was set by an earlier MOVE in the same statement list
  (with only non-overlapping MOVEs/SETs, DISPLAY, or CONTINUE between — never
  PERFORM/CALL/EXEC/IF) also records `site_values` and `site_values_incomplete`
  (read by MCP `callers_of`). The receiver spelling must match (`_spelling()`,
  reading CALL's `called_program_reference` metadata so `OF G1` vs `OF G2`
  stays distinct). Pinned by
  `tests/cobol/unit/analysis/test_value_tracker_reaching_move.py`.
* **Storage overlap via hierarchy and REDEFINES (#257)**:
  `_overlapping_names()` combines group hierarchy (`_record_hierarchy_overlaps()`)
  and same-level `REDEFINES` union-find clusters (`_add_redefines_overlaps()`,
  `_uf_find()`, `_subtree_names()`, no byte-range precision), so writing an
  overlay or enclosing group marks overlapping CALL variables incomplete.
* **Externally supplied storage (#564)**: `_mark_externally_supplied()`
  (`_collect_external_receivers()` + `_collect_linkage_and_read_items()`) runs
  *before* the MOVE pass and marks incomplete any item overlapping LINKAGE,
  READ/RETURN FD/SD records (`fd_file_name`), EXEC SQL receivers
  (`into_variables`, `SET :hv =`, `GET DIAGNOSTICS`, SQL `CALL` args), or EXEC
  CICS receivers (`INTO`, `SET`, `RESP`, `RESP2`, `ASSIGN` options, skipping
  `literal_options`), so incompleteness propagates through `MOVE LK-PGM TO
  WS-PGM`.
* **`SET cond TO TRUE`, literal group slices, and MOVE sources (#511)**:
  `SET cond TO TRUE` adds the 88's first VALUE (low end of THRU); `TO FALSE`
  adds `WHEN SET TO FALSE` (missing value, group parent, or duplicate 88 marks
  incomplete). `_mark_untracked_writes()` splits checks across
  `_mark_xref_untracked_writes()`, `_mark_overlapping_move_writes()`, and
  `_mark_condition_set_writes()` over all transitive `_value_sources()`, and
  `_propagate_incomplete()` carries incompleteness forward. A literal MOVE to
  a tracked item's enclosing group slices the space-padded literal at
  `compute_record_layout` offset (`_literal_group_slices()` /
  `_collect_target_group_slices()`; OCCURS, ambiguous offset, non-DISPLAY, or
  duplicate name -> incomplete).
* **`SET pointer TO ENTRY` (#593)**: `_track_pointer_set()` reads all
  `_set_groups()` via `_track_pointer_set_group()`: `SET p TO ENTRY 'SUBPGM'`
  adds `SUBPGM`; `SET p TO [ENTRY] id` copies values like a MOVE (joining
  `_identifier_moves()`); `TO NULL` adds nothing; other SET forms (`UP BY`,
  `ADDRESS OF`, non-ENTRY literal) mark incomplete. `_mark_untracked_writes()`
  skips xref `SetStatement` writes to the CALL variable itself while still
  catching overlapping writes.
* **EXEC CICS `PROGRAM(data-name)`**: `_cics_program_operands()` feeds LINK /
  XCTL / LOAD non-literal operands into `_value_sources()` and
  `_populate_dynamic_calls()` sets `possible_values` /
  `possible_values_incomplete` on `ExecCicsStatement`. `resolve_variable()`
  normalizes via `reference_name()` (subscripts/qualifiers resolve to base;
  refmods like `WS-PGM(1:5)` resolve empty + incomplete).
* **REDEFINES byte-image tables and group VALUEs (#185)**:
  * `_collect_redefines_values()` builds `_value_image()` (space-padded
    strings, zero-filled unsigned `9(n)`, repeated figuratives/`ALL`;
    unreadable/JUST/non-DISPLAY/edited = unknown bytes) and extracts every
    redefining elementary item across OCCURS offsets (`_occurrence_offsets()`,
    skipping SYNC/ODO/nested REDEFINES/>4096 occurrences; unknown bytes mark
    incomplete — resolves CardDemo's `COMEN02Y` menu table).
  * `_collect_group_values()` gives a named group with no own VALUE/REDEFINES
    its subordinates' `_value_image()` (unknown bytes mark incomplete).

Tests: `tests/cobol/unit/test_value_tracker.py`,
`tests/cobol/unit/test_dynamic_program_tables.py`.

## Caveats

`DynamicCallAnalyzer` mutates the AST rather than returning a report (listed
exception in `test_analyzer_protocol.py`); callers surface unresolved or
incomplete dynamic CALLs via `call_caveats(ast)`
([../analysis.md](../analysis.md#calling-conventions)).

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [data-use.md](data-use.md) -- `_names.callee_names()` and `base_data_name()`
* [codebase.md](codebase.md), [lineage.md](lineage.md), [metrics.md](metrics.md) -- consumers of `possible_values` and `site_values`
* [../parser/statements-io.md](../parser/statements-io.md) -- `ExecCicsStatement` and CALL parsing
