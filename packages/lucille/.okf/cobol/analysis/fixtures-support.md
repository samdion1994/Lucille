---
type: Module
title: Fixture-Generation Analyses (Boundaries and Invocation Counts)
description: Phase 2 BoundaryInventoryAnalyzer (boundary_inventory.py) and Phase 7 tier 1 count_invocations (invocation_counts.py), plus routing to constraints.md, domains.md, and const-fold.md.
tags: [analysis, fixtures, gen-fixtures, boundary-inventory, invocation-counts]
timestamp: 2026-12-19T00:00:00Z
---

# Fixture-Generation Analyses

Program analyses that `ProgramFixtureGenerator` ([../generators.md](../generators.md))
combines into a `gen-fixtures` bundle (`design/cobol/fixture-bundle-schema.md`),
all taking a Phase 1 `ProgramLayoutIndex` under the rule **"exact by
construction, or absent"**:

* Phase 2 — boundary inventory (`boundary_inventory.py`) and Phase 7 tier 1 —
  `call_count` expectations (`invocation_counts.py`): **this page**
* Phase 4a — branch/loop/status/carrier constraint extraction
  (`constraints.py`, `field_constraint.py`, `_loop_entry.py`):
  [constraints.md](constraints.md)
* Phase 4b — domain propagation and witness solving (`domains.py`):
  [domains.md](domains.md)
* Phase 7 tier 2 — `field_equals` expectations and keyed READ keys
  (`const_fold.py`): [const-fold.md](const-fold.md)

Calling conventions: [../analysis.md](../analysis.md#calling-conventions).

## Contents

* [BoundaryInventoryAnalyzer](#boundaryinventoryanalyzer)
* [Invocation counts](#invocation-counts)
* [Literal values](#literal-values)
* [Caveats](#caveats)
* [See also](#see-also)

## BoundaryInventoryAnalyzer

Phase 2 of program-scoped test-data generation. Walks the PROCEDURE DIVISION
and emits one `Boundary` per mockable statement using the same `(category,
key)` convention as `lucille.mock`'s `mock_surface` (re-derived independently
since `cobol` never imports `mock`).

```python
from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.generators import ProgramLayoutIndex

index = ProgramLayoutIndex.build(ast)
report = BoundaryInventoryAnalyzer().analyze(
    ast, index,
    callee_indexes={"CALCULATOR": callee_index},   # optional, Phase 2b rung 2
    callee_asts={"CALCULATOR": callee_ast},
)
# report.boundaries: list[Boundary] (ref(category/key/paragraph/line), direction,
#   record_names, status_field, handlers, call_args, response_fields, unresolved)
# report.unresolved: list[str]
```

**Categories**: `CALL`/`DYNCALL`, file ops (`OPEN`, `CLOSE`, `READ`, `WRITE`,
`REWRITE`, `DELETE`, `START`, `UNLOCK`), `SQL`, `CICS`, `DLI`, and console
`ACCEPT`. `DISPLAY` is assert-only (never a boundary).

* **File ops**: `WRITE`/`REWRITE` and `READ ... INTO` resolve whole records
  via `ProgramLayoutIndex.record_named()` (not `.resolve()`, which finds
  elementary fields only). `OPEN`/`CLOSE` emit one `Boundary` per file with
  `status_field` from `index.file_facts(...)`. `DELETE`/`START`/`UNLOCK` are
  `STATUS_ONLY`; `READ` is `IN`; `WRITE`/`REWRITE` are `OUT`. Report Writer
  `GENERATE x` (for a report/group under `FD ... REPORT IS`) emits an `OUT`
  `WRITE` boundary keyed on `x` with no `record_names`; `INITIATE`/`TERMINATE`
  emit none (#499).
* **SORT / MERGE (#498)**: not modelled as boundaries; each `USING`/`GIVING`
  file adds an entry to `report.unresolved` (so `gen-fixtures --strict` fails
  honestly).
* **ACCEPT**: non-interactive sources (`DATE`, `DAY`, `DAY-OF-WEEK`, `TIME`,
  `COMMAND-LINE`, `ENVIRONMENT`, `ENVIRONMENT-VALUE`, `ARGUMENT-NUMBER`,
  `ARGUMENT-VALUE`, matched on first word so `DATE YYYYMMDD` counts as `DATE`)
  are not boundaries. `ACCEPT OMITTED` emits a boundary with no fields and no
  `unresolved` note.
* **CALL/DYNCALL argument-direction ladder (Phase 2b)** (`CallArg.provenance`,
  first rung wins; `RETURNING`/`GIVING` is always `IN` `"giving-parameter"`):
  0. Pre-ladder (#582): `OMITTED` -> `direction="NONE"`, `"omitted"`
     (preserves positional alignment); constants passed BY REFERENCE (literals,
     figuratives, `LENGTH OF x`, `FUNCTION f(...)`) -> `OUT`, `"constant"`.
     `call_argument_data_name()` classifies all forms (`ADDRESS OF x` -> `x`).
  1. `BY CONTENT` / `BY VALUE` -> `OUT`.
  2. Callee source supplied (`callee_indexes`/`callee_asts`, uppercased):
     callee writes its Nth `PROCEDURE DIVISION USING` LINKAGE 01 (falling back
     to declaration order only when USING is absent) -> `IN`, else `OUT`.
     Checks `.targets`, `.givings`, `.into_target`/`.into_targets` (not just
     MOVE).
  3. Enclosing paragraph dataflow (source order, using `FieldSpec.path` prefix
     matching for group/child overlap): write before without read after ->
     `OUT`; read after without write before -> `IN`; both -> `BIDIRECTIONAL`.
     Reads on write-shaped statements use `_write_shaped_read_names` (#268)
     checked before writes, plus `_condition_read_names` /
     `_condition_field_names` for IF/PERFORM UNTIL/EVALUATE conditions and
     expressions; unknown write-shaped types degrade to `BIDIRECTIONAL`.
  4. Fallback: `BIDIRECTIONAL` (`"assumed-bidirectional"`).
* **SQL**: always uses `host_variables` (inline `SELECT ... INTO` populates
  `host_variables`, not `into_variables`); direction comes from `sql_type`
  (`SELECT`/`FETCH` -> `IN`, `INSERT`/`UPDATE`/`DELETE` -> `OUT`, else
  `STATUS_ONLY`); `status_field="SQLCODE"`. `_classify_sql` recovers structure
  qualifiers from scrubbed `sql_text` via
  `host_var_resolver._QUALIFIED_HOST_VAR_RE` (#366).
* **CICS / DLI**: best-effort — identifier options via
  `_cics.cics_identifier_options()` (skipping `literal_options`, #521) and DLI
  args resolve via `resolve()` then `record_named()`, `BIDIRECTIONAL`, with a
  boundary-level `unresolved` note. CICS `RESP`/`RESP2` items populate
  `Boundary.response_fields` (not in `to_dict()`).
* **Unresolved gaps on the boundary (#505)**: unresolvable SQL host vars,
  ACCEPT targets, and READ/WRITE/REWRITE records append to both
  `Boundary.unresolved` and `report.unresolved` so `CoverageSummary` never
  counts unresolvable sites as resolved. `_is_table_item()` explicitly labels
  `OCCURS` array/table items as unsupported.
* **Order-independent keys (two passes)**: static CALL keeps original case;
  dynamic CALL/SQL/CICS/DLI uppercase. `_collect_exec_texts` gathers all
  whitespace-collapsed command texts per category first, then `_unique_prefix`
  picks the shortest word-prefix not colliding on a name boundary
  (`_prefix_ends_on_name`, #48) with `_other_texts`
  (`TestB2ExecKeysAreOrderIndependentPrefixes`).
* **Nested bodies**: walks `iter_clause_bodies()`
  ([../ast-models.md](../ast-models.md#nested-statement-bodies)) with handler
  labels (`_HANDLER_LABELS`) keyed by `ClauseAttr`
  (`TestA5SizeErrorBodiesAreWalked`).
* **Internal structure**: `_classify` / `_classify_file_op` dispatch to
  `_classify_sort_or_merge`, `_classify_open_close`, `_classify_write_rewrite`,
  and `_classify_read`; `_caller_dataflow_direction` delegates per-statement
  checks to `_name_touches_arg` / `_after_call_effect`; and operand extraction
  splits into `_into_target_write_names`, `_arithmetic_read_names`,
  `_compute_read_names`, `_unstring_read_names`, `_evaluate_read_names`, and
  `_selector_read_names`.

## Invocation counts

Backs `gen-fixtures` tier 1 `call_count` expectations (#363).
`count_invocations(ast, report, index)` walks the entry chain using
`const_fold.py`'s paragraph helpers (`_entry_paragraph`,
`_fall_through_chain`, `_ordered_paragraphs`, `_perform_body_statements`,
`_transfer_kind`) on an explicit frame stack:

* Main line and `SIMPLE` PERFORMs (inline, out-of-line, THRU, SECTION) add
  their multiplier each time reached; `PERFORM <literal> TIMES` multiplies.
* IF/EVALUATE/SEARCH arms, handler bodies, `PERFORM UNTIL`/`VARYING`/variable-
  `TIMES`, and SORT/MERGE procedures mark counts unknown.
* Transfers (`GO TO`, `EXIT PARAGRAPH/SECTION/PERFORM`, `NEXT SENTENCE`,
  `STOP RUN`, `GOBACK`, `EXIT PROGRAM`, CICS `RETURN`/`XCTL`/`ABEND` via
  `_cics.cics_exit_kind`) inside conditional regions make subsequent counts
  unknown, except `EXIT PARAGRAPH/SECTION` or forward `GO TO` staying within
  `_Frame.range_names` (#827). On the main line, `GO TO`/`STOP`/unconditional
  CICS exit ends the walk (`RETURN`/`XCTL` with `RESP`/`NOHANDLE` makes the
  rest unknown); inside literal `TIMES` any transfer discards all counts.
* Forward main-line `GO TO` to an unvisited paragraph follows via `push_chain`;
  backward `GO TO`, `GO TO` out of a PERFORM, `GO TO DEPENDING ON`, unknown
  target, or any `ALTER` in `own_statements(ast)` (#87) discards all counts.
* **Status exemption (#590)**: IFs testing only boundary status fields (FILE
  STATUS + 88s, `SQLCODE`, `SQLSTATE`, `EIBRESP` — FILE STATUS only while last
  set on the certain path by a non-EOF-capable boundary via `status_sites`),
  `INVALID KEY` handlers, and CALL `ON EXCEPTION`/`ON OVERFLOW` exempt only
  the arm success provably does *not* take (`push_if` / `success_selects` with
  `_eval_logical` for three-valued AND/OR/NOT; `end_region` restores transfer
  flag). Exempt terminators, abend CALLs (`_abend.abend_call_target`), and
  `has_implicit_error_jumps(ast)` (DECLARATIVES, SQL WHENEVER GO TO, CICS
  HANDLE CONDITION/ABEND with label/program) set
  `InvocationCounts.failure_may_leave` so failure scenarios drop downstream
  counts while happy paths keep them.
* `is_plain_eof_loop(ast, perform, index)` checks that UNTIL tests one field
  (`_tested_fields`) and the body (through PERFORMs/SORTs) contains no transfer
  (`_body_has_early_exit`).
* `InvocationCounts.for_boundary(ref)` matches `(paragraph, line)` against
  boundary statement types only; `count_at(line, type)` queries any statement.

Tests: `tests/cobol/unit/analysis/test_invocation_counts.py`,
`tests/cobol/unit/program_fixtures/test_expectations.py::TestCallCountFollowsControlFlow`.

## Literal values

`_literals.py`'s `quote_literal()` doubles embedded `"`; `unquote_literal()`
strips delimiters and collapses doubled delimiters. `constraints.py`
(`_strip_quotes`, reading typed literals like `X'41'` via
`typed_literal_content()` first, #331), `const_fold.py`, and `layout/fields.py`
all use it (`tests/cobol/regression/test_doubled_quote_literal_values.py`).

## Caveats

`BoundaryReport.to_dict()` emits `caveats` from shared gaps, program-level
`unresolved`, and a summary of boundaries with boundary-level `unresolved`.
`invocation_counts` logs fail-soft status/condition lookup fallbacks at
`DEBUG` with `exc_info=True` (`tools/silent_except_ratchet.py`). Shared shape:
[../analysis.md](../analysis.md#calling-conventions).

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [constraints.md](constraints.md) -- `ConstraintExtractor`, `FieldConstraint`, `_loop_entry.py`
* [domains.md](domains.md) -- `domains.solve` witness solver
* [const-fold.md](const-fold.md) -- `ConstantFolder` (`field_equals`, `read_keys`)
* [flow.md](flow.md) · [../generators.md](../generators.md) · `design/cobol/fixture-bundle-schema.md`
