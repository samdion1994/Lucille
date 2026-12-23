---
type: Module
title: Branch Constraint Extraction
description: ConstraintExtractor (constraints.py), FieldConstraint (field_constraint.py), and pre-test loop entry analysis (_loop_entry.py) -- Phase 4a of gen-fixtures.
tags: [analysis, fixtures, constraints, loop-entry, carriers, cics-resp, sqlcode]
timestamp: 2026-12-23T00:00:00Z
---

# Branch Constraint Extraction

Phase 4a of `gen-fixtures`: walks IF, EVALUATE, SEARCH, and PERFORM UNTIL
conditions and turns every test on a boundary-fed field into a
`FieldConstraint` (`field_constraint.py`, re-exported from `constraints.py`
so extractor and solver share it without an import cycle). Witness solving
lives in [domains.md](domains.md); boundary inventory and invocation counts
live in [fixtures-support.md](fixtures-support.md). Calling conventions:
[../analysis.md](../analysis.md#calling-conventions).

## API

```python
from lucille.cobol.analysis.constraints import ConstraintExtractor

report = ConstraintExtractor().extract(
    ast, index, boundary_report, extra_fed_names=None
)
# ConstraintReport (generator input, no caveats key):
#   .branches: list[BranchConstraints] (branch_id, line, column, parent_proc,
#     arms, enclosing, unmodeled_arms, ending_arms, correlations, loops,
#     disjunct_lengths, unsupported)
#   .sequence_constraints: list[SequenceConstraint]
#   .transfer_sites: list[TransferSite]
#   .loop_entries: list[BranchConstraints]
#   .status_tests: dict[str, set[str]]
#   .statement_sites: dict[int, StatementSite]
#   .unsupported: list[str]
```

`extract()` accepts an AST or [`ProgramContext`](../analysis.md#calling-conventions)
(sharing one xref for named constants and carriers). `extra_fed_names` adds
boundary-fed items such as `ProgramFixtureGenerator(entry_parameters=True)`'s
USING parameters. `_build_relational_constraint` (via
`_build_register_relational`, `_resolve_relational_operands` /
`_fold_constant_pair`, and `_build_field_value_constraint`) and EVALUATE WHEN
selectors (`_extract_evaluate_selector` -> `_extract_evaluate_true_selector`,
`_resolve_evaluate_subject`, `_extract_evaluate_literal_selector`) fold
`DFHRESP(<cond>)` to EIBRESP numbers (`_fold_cics_value`) and read-only
WORKING-STORAGE VALUE items (`_named_constants`, stored on
`ProgramLayoutIndex.named_constants`) to their literals.

## Path conditions, guards, transfers and loop entries

* **`branch_id` and joining**: self-encoded `f"{parent_proc}@{line}:{column}"`
  (original case); `ScenarioPlanner` joins with `ProgramFlowAnalyzer`
  `BranchNode`s on `(line, column)` alone, never `parent_proc`.
* **`enclosing` chain**: `_walk_list` threads `(branch_id, arm_id)` through
  `_nested_statement_lists` (`THEN`/`ELSE`, `WHEN_n`/`WHEN_OTHER`). Non-branch
  handlers add no entry, except SEARCH `AT END` (`_ARM_BEARING_ATTRS`,
  `arms["AT_END"]`).
* **Early-exit guards (`guards=True`)**: after an IF/EVALUATE where every arm
  leaves except one or more staying arms (`_guard_arm`; `_leaves_list` counts
  plain `GO TO`, `GOBACK`, `STOP RUN`, `EXIT PARAGRAPH/SECTION`, CICS
  `RETURN`/`XCTL`/`ABEND` #109, or nested branches all of whose arms leave),
  later statements inherit `(guard_id, staying_arm)` (multiple staying arms
  joined by `GUARD_ALTERNATIVES` `"|"`, decoded by `_path_options`).
  * **Transparent status guards (O6)**: `_StatusGuards(...).passes_on_success`
    omits IF guards testing only FILE STATUS (`00`), `SQLCODE` (`0`), or
    `SQLSTATE` (`00000`) when success picks the staying arm (`_evaluate` via
    `_evaluate_logical` and `_evaluate_comparison`).
  * **Derived flags (`_DerivedFlags`, O6)**: an IF guard testing an unfed
    non-REDEFINES flag with a VALUE whose sole writer is one `MOVE literal` /
    `SET 88 TO TRUE` inside a single enclosing IF arm substitutes that setting
    IF's condition (appropriately negated); otherwise the gap names the unfed
    flag.
* **`transfer_sites` (#310)**: `TransferSite(paragraph, target, kind,
  enclosing, line, loops)` records each out-of-line PERFORM and GO TO target
  (`_record_transfer_site`) so `ScenarioPlanner` propagates path conditions
  across paragraphs.
* **`loop_entries` (`_loop_entry.py`, #534)**: judges pre-test loops (`PERFORM
  UNTIL`/`VARYING`/`TIMES` without `WITH TEST AFTER`) using `_LoopEntries`.
  Reads fixed fields (VALUE + unconditional `_fixed_write` before loop +
  outside-body fixed writes, excluding `_implicitly_written` FILE/LINKAGE/
  EXTERNAL/GLOBAL/`ADDRESS OF`/REDEFINES storage and priming-READ AT END).
  `first_test` tests up to 64 combinations (all run -> no entry; none run ->
  empty arms + note); `residual_test` folds fixed parts and negates the
  remainder into `LOOP_ENTRY_ARM` (`"ENTER"`, `#N` for ORs), keeping the entry
  only when every conjunct reads a CICS response answered before the PERFORM
  (`answered_by`). Entry ids attach to `BranchConstraints.loops`,
  `TransferSite.loops`, and `StatementSite.loops`.

## Status tests, statement sites and sequence constraints

* **`status_tests`**: `_status_tests` (via `_StatusTestCollector`) maps
  uppercased data names to two-character FILE STATUS codes tested in
  IF/EVALUATE/88s (drives file-status error families, not branch constraints).
* **`statement_sites`**: maps boundary lines to `StatementSite(paragraph,
  enclosing, handlers, duplicate_key, organization, open_modes, loops,
  always_one_row)`:
  * `duplicate_key`: tracks `_KeyOfReference` (last START/keyed READ in
    paragraph, else unique program-wide key, else prime key) to know whether
    status `"02"` is possible.
  * `always_one_row` (`_always_one_row`): marks `EXEC SQL SELECT INTO` whose
    select list is purely aggregates (`COUNT`/`SUM`/`AVG`/`MIN`/`MAX`) with no
    `GROUP BY`, no `HAVING`, and no window aggregate (`OVER (...)`), scanning
    with SQL string literals blanked so `' HAVING '` in a literal is ignored.
* **EOF-loop `SequenceConstraint`**: `_collect_eof_flags` (reading
  `own_statements(ast)`, #87) pairs `IOReadStatement.at_end_clause` MOVEs with
  `PERFORM UNTIL` conditions (`until_condition.condition_tree`, never raw
  `CobolExpression` wrapper), linking the existing `BoundaryRef` (`length=None`
  for Phase 5). Non-matching boundary-fed loop guards emit `unsupported`;
  internal counter loops stay quiet.

## Operators, negation, EVALUATE and SEARCH

* **`FieldConstraint.op`**: `eq`, `ne`, `lt`, `le`, `gt`, `ge`, `in_set`,
  `not_in_set`, `class_numeric`, `class_alphabetic`, `figurative`. Sign/zero
  tests (`IS POSITIVE`/`NEGATIVE`/`ZERO`) fold into `gt`/`lt`/`eq 0`.
  `negated` applies only to `class_*` and `figurative`.
* **Level-88 conditions**: resolve to the parent field using
  `ProgramLayoutIndex.condition_values()` (that 88's own values, never
  `FieldSpec.condition_values` union). Exhaustiveness is checked via
  `layout.condition_values_exhaustive()` over `condition_raw_values()` and
  `condition_raw_kinds` (text THRU ranges are never exhaustive); non-exhaustive
  positive `in_set` sets `exhaustive=False` and `NOT <88>` / `WHEN OTHER`
  after it go to `unsupported`. `VALUE ALL 'X'` expands to field width;
  single-figurative 88s emit `figurative`.
* **Quoted literals on numeric fields (#441, #488)**: `_literal_constraint`
  sets `FieldConstraint.quoted` for quoted literals on unsigned integer
  DISPLAY items (`field_constraint.character_digits()`); signed, non-DISPLAY,
  scaled, non-integer, or different-width ordering comparisons go to
  `unsupported`.
* **Figurative and expression selectors (#313, #333, #539)**: `_build_selector`
  tags `"figurative"` vs `"quoted"`; `"expression"` selectors, SPECIAL-NAMES
  class tests, and `IS [NOT] OMITTED` go to `unsupported`.
* **AND / OR / NOT & disjunct isolation (#834)**: De Morgan flip
  `(operator == "AND") != negate` handles unary `LogicalExpression("NOT")`.
  Conjunctions drop the whole variant if any side fails; disjunctions emit
  `#1`/`#2` arm variants. `_isolate_disjuncts` conjoins negations of sibling
  disjuncts onto each variant (`BranchConstraints.disjunct_lengths` records
  own conjunct count for naming).
* **EVALUATE ordering (`_extract_evaluate_group`, `_extract_evaluate_default`,
  `_negate_earlier_whens`, `_negate_prior_arms`, #509)**:
  each later `WHEN` conjoins negations of earlier single-constraint arms (or
  one admitting conjunct via `_admits` from multi-conjunct earlier arms).
  `WHEN OTHER` produces one `not_in_set` when all earlier arms are single
  `eq`/`in_set` on the same field, else falls back to one-conjunct-per-arm;
  unmodelable arms (and SEARCH `AT_END`) go to `unmodeled_arms` with `[]` in
  `arms` (skipped by `ScenarioPlanner`, omitted if any earlier WHEN was
  unsupported).
* **`ending_arms` (#109)**: `_mark_ending_arms` flags arms containing `STOP
  RUN`, `GOBACK`, CICS `RETURN`/`XCTL`/`ABEND`, or a write to a `PERFORM
  UNTIL` variable (`_until_keys`) so `ScenarioPlanner._merge_candidates` never
  merges across them.
* **SEARCH WHEN and EVALUATE TRUE (#348, #387)**: `search_parser.py` stores
  `when_clauses[i]["condition_tree"]` and `evaluate_parser.py` stores compound
  `WhenClause.condition_trees` (`_evaluate_compound_variants`); simple
  `EVALUATE TRUE` selectors go through `_parse_relational_text` with
  `_symbolize_relational_words` and `_CLASS_TEXT_RE` (compound text without a
  tree goes to `unsupported`). Compound symbols `>=`/`<=`/`<>` are recombined
  by `_conditions.py` (`_COMPOUND_SYMBOL_OPS`).

## Carriers, CALL RETURN-CODE, SQLCODE and CICS RESP

* **Previous-record carriers (`CorrelationConstraint`, #758, #762)**:
  two-field IF comparisons (`_extract_if` only) are supported when comparing a
  boundary-fed field against a `_Carriers` carrier (`BranchConstraints.
  correlations[arm_id]`, `offset=-1`): unfed item, single unconditional
  non-CORR MOVE from one boundary-fed field later in the same paragraph, no
  other write/REDEFINES/88-SET in xref, `_holds_losslessly` satisfied, and no
  READ/RETURN/GO TO between comparison and MOVE (`_refills_between`).
* **CALL `RETURN-CODE` (#831, #839)**: IF or EVALUATE testing `RETURN-CODE`
  (or a field last written by `MOVE RETURN-CODE TO field`, resolved via shared
  `_Carriers._preceding_statements` / `_always_runs` / `_register_move_line`)
  after a same-paragraph CALL on every path constrains synthetic
  `CALL@<line>.RETURN-CODE` (`ProgramLayoutIndex.call_return_code`, `S9(4)`
  binary).
* **SQL `SQLCODE` (#840)**: same rule against the nearest prior EXEC SQL in
  the same paragraph (`_Carriers.sql_code`, sharing `_register_move_line`,
  broken by intervening CALL or SQLCODE write) -> synthetic
  `SQL@<line>.SQLCODE` / `FETCH@<line>.SQLCODE`
  (`ProgramLayoutIndex.sql_code`, `S9(9)` binary; `SQLSTATE` unmodeled).
* **CICS `RESP` / `RESP2` (#525, #527, #529)**: `_tag_cics_responses` sets
  `FieldConstraint.response_sites` and `answered_by` (`_Carriers.cics_response`:
  last prior CICS command in paragraph, inline PERFORM body, or top level of a
  plain PERFORMed paragraph/THRU range without `_may_skip_rest` / unmodeled
  `_body_chains` / other writes / `_loop_reads` / `_response_carriers` /
  non-fixed `_set_outside` writes; neither attribute serialized). When multiple
  commands share a RESP field, tagged conjuncts target synthetic
  `CICS@<line>.<field>` (`ProgramLayoutIndex.cics_response`) so nested checks
  solve independently.

**Fail-soft lookups:** solve errors, missing xref, and unresolvable names fall
back safely and log at `DEBUG` with `exc_info=True`
(`tools/silent_except_ratchet.py`).

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [fixtures-support.md](fixtures-support.md) -- `BoundaryInventoryAnalyzer`, `count_invocations`, literal unquoting
* [domains.md](domains.md) -- `domains.solve` witness solver
* [const-fold.md](const-fold.md) -- `ConstantFolder`
* [../generators.md](../generators.md) · [../parser.md](../parser.md)
