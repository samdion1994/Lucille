---
type: Module
title: Dead Code and Input-Dependence Analyzers
description: Procedure reachability and unreachable-branch pruning -- DeadCodeAnalyzer (dead_code.py), InputDependenceAnalyzer (input_dependence.py), and the byte-level value pass (_values.py).
tags: [analysis, dead-code, reachability, input-dependence, values, coverage]
timestamp: 2026-12-19T00:00:00Z
---

# Dead Code and Input-Dependence Analyzers

Reachability analyzers answering "can this paragraph or decision outcome ever
run?": `DeadCodeAnalyzer` finds unreachable procedures from entry points, and
`InputDependenceAnalyzer` + `_values.py` identify IF/EVALUATE decisions no
external input can change (used by `lu mock run --branch-coverage`). Shared
procedure-index, terminator, and CFG rules live in [flow.md](flow.md).
Calling conventions: [../analysis.md](../analysis.md#calling-conventions).

## Contents

* [DeadCodeAnalyzer](#deadcodeanalyzer)
* [InputDependenceAnalyzer](#inputdependenceanalyzer)
* [Caveats](#caveats)
* [See also](#see-also)

## DeadCodeAnalyzer

```python
from lucille.cobol.analysis import DeadCodeAnalyzer

report: DeadCodeReport = DeadCodeAnalyzer().analyze(ast)
# report.dead_items: list[DeadCodeItem]   (name/procedure_type/location/qualified_name)
# report.total_procedures / .referenced_procedures
# report.fall_through_edges: set[(from, to)]  -- not in to_dict()
```

`fall_through_edges` records procedure-key pairs along which control can
actually run off one procedure into the next (`_collect_fallthrough_refs`,
`_collect_exit_section_ref`, `_propagate_section_downward`,
`_mark_thru_ranges`). MCP `callers_of` keeps a CFG `FALL_THROUGH` caller only
when its pair is here (or its source is the first entry point, #486).

**What "dead" means: unreachable from a root.** `analyze()` runs a worklist
from the roots — first non-declarative procedure (or leading sentences), every
DECLARATIVES section/paragraph, ENTRY paragraphs, and CICS HANDLE labels —
admitting a procedure's statements only once the procedure is reached (#384):

* **Returning transfers** (`_referenced_names` only): PERFORM / PERFORM THRU,
  SORT/MERGE INPUT/OUTPUT PROCEDUREs, XML PARSE PROCESSING PROCEDURE — never
  license fall-through past their end.
* **Landing transfers** (also `_fallthrough_sources`): GO TO (incl. `DEPENDING
  ON`, read from `GoStatement.target_paragraphs` so a target sharing a name
  with the DEPENDING variable is never lost), ALTER `TO PROCEED TO` targets
  (never the ALTER subject; `from_qualifier`/`to_qualifier` resolved via
  `ProcedureIndex`), ENTRY paragraphs (`section_name`, skipping blank
  literals), CICS HANDLE labels, and SQL `WHENEVER ... GO TO` targets of
  covered executable SQL (`_sql_whenever.py`, credited only once the covered
  statement's procedure is reached).
* **Fall-through**: next procedure in `_ordered_procedures` after a reached
  fall-through source that does not `_terminate` (top-level STOP RUN, GOBACK,
  EXIT PROGRAM, CICS/abend terminators per `_cics.py`/`_abend.py`,
  non-DEPENDING GO TO incl. `GO TO.`, `EXIT SECTION`, or exhaustive
  `branch_terminates`).
* **Unit scope**: reads only the unit's own statements so nested PERFORMs
  never keep an enclosing program's namesake alive.

### Rules and edge cases

Pinned in `tests/cobol/unit/analysis/dead_code/`:

* **Returning transfers never license fall-through.** `_fallthrough_sources`
  is strictly smaller than `_referenced_names`; a PERFORM target returns to
  its caller and does not fall through into an orphan below it
  (`TestFallThroughOnlyEscapesReachableRuns`).
* **Fall-through requires a reached predecessor.** Unreached stubs after a
  `STOP RUN` cannot credit each other (`TestFallThroughReferences`).
* **Linear worklist closure (#384).** THRU range ends and section exits are
  collected up front so each round is monotone. Each round expands plain
  reference closure first (`_fresh_refs`), then runs fall-through, THRU, and
  section passes (`regression/test_dead_code_perform_chain_rounds.py`).
* **THRU ranges are walked, not blanket-marked (#381).** `_mark_thru_ranges`
  walks each recorded `_thru_ranges` span in source order: a member is reached
  when its predecessor was reached without terminating or when control lands
  in it (`_jump_targets`, incl. range ends and section exits). `EXIT SECTION`
  (`_exits_section`) resumes at the next section header in the range. Both
  endpoints stay referenced; skipped obsolete stubs are reported
  (`TestThruRangeSkippedMembers`, `TestThruRangeNestedAndSectionExits`).
* **GO TO onto a range end returns only inside a PERFORM of that range
  (#734).** Plain GO TOs onto range ends (`_range_end_jumps`) become
  fall-through sources when the jumping procedure lies outside every THRU
  range closing on it (`_inside_range_to` / `_range_starts`), jumps out of an
  enclosing performed range (`_jumps_out_of_a_range` / `_performed_ranges` /
  `_performed_spans`), or is itself a fall-through source (computed once using
  position maps, then iterated to fixpoint).
* **GO TO onto a middle range member runs only to the range end (DEAD-C1).**
  Plain GO TOs onto non-exit procedures (`_inner_jumps`) become fall-through
  sources only when no THRU range holds both source and target, the jump
  leaves a performed range (`_stays_in_a_range`), or the source is a
  fall-through source; otherwise `_mark_thru_ranges` walks to the range end,
  which returns (`tests/cobol/regression/test_goto_inside_thru_range_dead_c1.py`).
* **Section exits (#312).** The last paragraph of a performed section
  (`_section_exits`) behaves like a THRU range end unless the section is a
  fall-through source or entered by a cross-section jump
  (`_sections_entered_by_jump`: external GO TO, ALTER, CICS HANDLE, ENTRY;
  `TestSectionExitGoTo`). `_collect_exit_section_ref` credits the procedure
  after a section's last member only when the section keeps running.
* **Section propagation runs downward first.** `_propagate_section_downward`
  walks directly referenced sections down to their first terminator before
  marking parent sections of referenced paragraphs, so `PERFORM child` never
  resurrects siblings (`TestSectionPropagationDoesNotResurrectSiblings`).
* **Self-referencing GO TO** counts as an incoming edge (not dead code;
  `TechnicalDebtAnalyzer` surfaces it via unreachable/cycle reasons).

**Intentional difference from `ProgramFlowAnalyzer`:** consumers answering
"can this paragraph run?" must query `DeadCodeAnalyzer` (as MCP
`_reachability()` does, #486), while `ProgramFlowAnalyzer` preserves
CFG-shape contracts for flowcharts and `ScenarioPlanner`.

## InputDependenceAnalyzer

`src/lucille/cobol/analysis/input_dependence.py` answers, for every IF and
EVALUATE, whether any external input can affect its outcome — so an untaken
branch of an input-independent decision is provably unreachable for coverage
(`lu mock run --branch-coverage`). Clause-outcome bodies come from
`HANDLER_CLAUSE_ATTRS` ([../ast-models.md](../ast-models.md#nested-statement-bodies)).

```python
from lucille.cobol.analysis.input_dependence import InputDependenceAnalyzer

report: InputDependenceReport = InputDependenceAnalyzer().analyze(ast, extra_inputs=())
# report.decisions: list[Decision]   report.entry_names   report.incomplete
# report.unreachable(taken, executed_lines=None) -> UnreachableResult
#   (paragraphs, outcomes, statements with REASON_DEAD / REASON_FIXED / REASON_VALUES)
```

* **Taint per 01/77 storage root** (REDEFINES/RENAMES share their record).
  Seeds: FILE SECTION and LINKAGE records, EXTERNAL items, FILE STATUS /
  RELATIVE KEY items, `RECORD VARYING DEPENDING ON` items, outer-unit
  declared names in a contained program (GLOBALs/files, #857), runtime-set
  special registers, writes by CALL / ACCEPT / READ INTO / RETURN / EXEC SQL /
  CICS / DLI / INVOKE / XML / JSON, and `extra_inputs` (test setup MOVEs).
* **Implicit flow**: over a statement-level CFG, a decision's region runs to
  its immediate post-dominator; writes inside an input-dependent decision's
  region are tainted. Clause handlers, DECLARATIVES, SORT procedures, and
  ALTERed GO TOs are event decisions; conditions reading clock/environment
  intrinsics (`FUNCTION CURRENT-DATE`, `RANDOM`, ...) are input-dependent
  (#857). Iterated to fixpoint.
* **PERFORM-return CFG (`_Builder.expand`)**: one copy of each procedure per
  PERFORM-return context; valid-path reachability ensures live copies only
  drive regions (an unreached fall-through copy never spreads taint).
* **`report.unreachable(taken, executed_lines=None)`**: prunes untaken
  outcomes of input-independent decisions (`taken` maps `(kind, line)` ->
  outcome indexes; two decisions on one line are never pruned) and never-run
  input-independent clause bodies when `executed_lines` is given. Valid only
  for runs starting at `report.entry_names`; `report.incomplete` (graph over
  `max_nodes` or nesting too deep) claims nothing.
* **Value pass (`src/lucille/cobol/analysis/_values.py`, `ValuePass`)**:
  forward pass over the same CFG carrying WORKING-/LOCAL-STORAGE bytes (known,
  unknown, or "digit" for numeric-edited `9`s) across VALUE, MOVE, and
  ADD/SUBTRACT (other writes forget whole 01 records) with a PERFORM return
  stack. Skips FILE/LINKAGE/COMMUNICATION/SCREEN, EXTERNAL/GLOBAL, taint
  seeds, `extra_inputs`, `ADDRESS OF` targets, DECLARATIVES writes, SYNC/ODO
  records, and records no condition reads. `_Layout(ast, records, sections)`
  is shared with `value_reach.py` ([value-reach.md](value-reach.md)). FILLER
  VALUEs are trusted only while unwritten. Comparisons decide only when
  collating sequence cannot matter (abbreviated combined relations and
  longer-than-item literals left undecided). Subsumed states drop (`_covers`);
  capped at 16 states per `(node, return stack)` (nearest-merge weighing
  condition-read bytes 1000x). Bails out (claims nothing) past 400,000
  `MAX_STEPS`, 200M `MAX_COMPARISONS`, recursive PERFORMs, or ENTRY points.
  When `executed_lines` is passed, `unreachable()` also prunes outcomes ruled
  out by `ValuePass` (`REASON_VALUES`).
* **Internal structure**: in `input_dependence.py`, `_Builder._stmt` and
  `_Builder._drain` dispatch to per-construct helpers (`_stmt_if`,
  `_stmt_evaluate`, `_stmt_search`, `_stmt_goto`, `_stmt_exit`,
  `_stmt_sort_merge`, `_stmt_clauses_or_plain`; `_drain_end`, `_drain_edge`),
  `InputDependenceAnalyzer._analyze` splits fact gathering, taint fixpoint, and
  decision construction (`_collect_stmt_facts`, `_run_taint_fixpoint`,
  `_build_decisions`, `_independent_clauses`), `_post_dominators` uses
  `_reverse_postorder` / `_compute_node_idom`, and `unreachable()` delegates to
  `_collect_pruned_outcomes` / `_record_unreachable_units` /
  `_record_unreachable_decisions`. In `_values.py`, `_Layout._lay` splits into
  `_lay_group` / `_lay_elementary` / `_record_initial_value` (`_lay_group`
  records redefining sibling names in `starts` for multi-hop `REDEFINES` chains
  and advances `cursor = max(cursor, end)` after a larger `REDEFINES` sibling;
  level-78 constants are excluded alongside level 77),
  `ConditionDecider._decide` into `_decide_logical` / `_decide_relation`,
  `ValuePass._run_once` into `_initial_env` / `_join_nodes`, and
  `ValuePass._move_bytes` into `_move_numeric_bytes` / `_move_text_bytes`.

Tests: `tests/cobol/unit/analysis/test_input_dependence.py`,
`tests/cobol/unit/analysis/test_input_dependence_values.py`.

## Caveats

`DeadCodeReport` names referenced-but-undefined procedures in `caveats`
(`_referenced_names` minus declared procedures); `InputDependenceReport`
reports `incomplete` analyses in `caveats`. Both include shared input gaps
([../analysis.md](../analysis.md#calling-conventions)).

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [flow.md](flow.md) -- `ProgramFlowAnalyzer`, `_procedures.py`, `_cics.py`, `_abend.py`, `_sql_whenever.py`
* [metrics.md](metrics.md) -- `RedundancyAnalyzer` and `TechnicalDebtAnalyzer` (dead-code consumers)
* [value-reach.md](value-reach.md) -- `ValueReachAnalyzer`, which reuses `_Builder.expand` and `_values._Layout`
* [lint.md](lint.md) -- `dead-code` lint rule
* [../cli.md](../cli.md) -- `dead-code`, `unused --inside`
