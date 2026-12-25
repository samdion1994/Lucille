---
type: Module
title: Constant Folder
description: ConstantFolder (const_fold.py) -- Phase 7 tier 2 forward symbolic walk deriving exact field_equals expectations and keyed READ keys for gen-fixtures.
tags: [analysis, fixtures, const-fold, expectations, keyed-read]
timestamp: 2026-12-19T00:00:00Z
---

# Constant Folder

Phase 7 tier 2 of `gen-fixtures`: `src/lucille/cobol/analysis/const_fold.py`
performs a single forward walk of the entry paragraph chain seeded by a
scenario's single-row mock inputs, tracking elementary fields with exact
knowable values at `DISPLAY`/`WRITE` observation sites and deriving
`field_equals` expectations (`ProgramFixtureGenerator._tier2_expectations`,
`design/cobol/fixture-bundle-schema.md`) plus exact keyed `READ` lookup keys.
Calling conventions: [../analysis.md](../analysis.md#calling-conventions).

## API

```python
from lucille.cobol.analysis.const_fold import ConstantFolder, keyed_read_key

folder = ConstantFolder()
result = folder.fold(ast, index, seed_values={"WS-QTY": "622"}, success_skipped=None)
# ConstantFoldResult:
#   .known: dict[qualified_name, str] -- held at every DISPLAY/WRITE site AND at entry return
#   .read_keys: dict[(FILE, line), dict[str, str] | None] -- keyed READ keys (not in to_dict())
```

## Control flow, observation and caching

* **Observation and entry-return contract (#246)**: `_WalkState.observed`
  records `env` at every `DISPLAY` (elementary operand) and `WRITE` (every
  named elementary field under the record, never `FILLER`, via `_site_fields`).
  A field appears in `known` only when every observation site saw the same
  value **and** `env` still holds that value when the entry paragraph returns
  (or exits via `STOP RUN`/`GOBACK`), matching when `lu mock` evaluates
  `EXPECT`. A main-line `GO TO` sets `_WalkState.jumped` (reports nothing).
* **Fall-through and step budget**: after the entry paragraph, the walk
  continues along `_fall_through_chain` until `STOP RUN`/`GOBACK`/`EXIT
  PROGRAM`/`GO TO` or a hard CICS terminator (`_cics.cics_terminator_kind`;
  `RETURN`/`XCTL` with `RESP`/`NOHANDLE` sets `_WalkState.uncertain`). A
  `_MAX_WALK_STEPS` (50,000) budget sets `_WalkState.exhausted` and reports
  nothing rather than partial results.
* **Every DISPLAY/WRITE site counts**: sites inside undecided IF/EVALUATE
  arms, loops, or handlers record unknown via `_poison_written_names`; at the
  end `fold()` vetoes any field observed at an unvisited site
  (`_observation_sites` vs `_WalkState.visited_sites`, excluding
  `_WalkState.dismissed_sites` inside untaken decided arms).
* **Paragraph table (`_Procedures`)**: `_ordered_paragraphs` interleaves
  sections and top-level paragraphs by `location.line` and keys via
  `ProcedureIndex` (plus `_SECTION_KEY`/`_UNNAMED_KEY`), shared with
  `invocation_counts`. Out-of-line `SIMPLE` PERFORMs (including `THRU` and
  `SECTION`) walk inline once on an explicit frame stack (`_walk_perform` /
  `_poison_written_names`, cycle-guarded via `visiting`, 2000-paragraph
  chains safe); unknown PERFORM targets clear `env`.
* **Uncertain transfers (#591)**: `GO TO`, `EXIT PARAGRAPH/SECTION/PERFORM`,
  `NEXT SENTENCE`, or run enders (`_ends_run`: `STOP RUN`, `GOBACK`, `EXIT
  PROGRAM`, CICS `RETURN`/`XCTL`/`ABEND` with/without RESP; not `STOP
  'literal'`) inside arms/loops/handlers (or paragraphs PERFORMed from them)
  set `_WalkState.uncertain` (poisoning all subsequent writes; `GO TO` also
  clears `env`). Bodies in `success_skipped` (`InvocationCounts.success_skipped`
  from [fixtures-support.md](fixtures-support.md#invocation-counts)) do not
  trigger uncertainty.
* **Program walk cache (#374)**: `_ProgramWalk` caches READ/DISPLAY/WRITE
  sites, nested lists, and unseeded fold results per `success_skipped` in
  `_WALK_CACHE` (weak-keyed on `index` with a weak `program` check, exposed
  via `_CURRENT_WALK` contextvar during `fold()`, copies returned by
  `_copy_result`). Assumes AST immutability between folds.

## Exact-by-construction folding and poisoning rules

Any ambiguity poisons (removes from `env`) rather than guessing:

* **Loops, SEARCH, SORT, CALL**: `PERFORM UNTIL`/`VARYING`/`TIMES` bodies
  (plus `VARYING`/`AFTER` variables via `_write_targets`), `SEARCH WHEN`
  bodies (`varying_variable` too), and `SORT`/`MERGE` procedures poison all
  written targets. `CALL`/`INVOKE` also drop `_LayoutFacts.shared` (every
  `GLOBAL`/`EXTERNAL` leaf). Unmodelled statements (`INITIALIZE`, `SET`,
  `STRING`/`UNSTRING`, `INSPECT`, `CALL`, `EXEC SQL/CICS/DLI`) conservatively
  poison all targets (`_write_targets` includes `InspectStatement` tallying
  counters, `ExecCicsStatement.options`, and `ExecImsStatement.arguments`,
  #317). `_safe_resolve` rejects punctuation-only tokens.
* **Decided branches (`_decided_if_arm`, `_decided_evaluate_arm`, `_decide`)**:
  walks only the selected arm and records skipped sibling sites in
  `dismissed_sites`. Decides numeric relations, alphanumeric `=`/`NOT =`
  (space-padded; `SPACES` blank), `IS [NOT] POSITIVE/NEGATIVE/ZERO`, plain-
  literal/numeric-THRU 88s (`index.condition_raw_values`), 3-valued `AND`/`OR`/
  `NOT`, and single-subject EVALUATE with literal/data/numeric-THRU WHENs (or
  `EVALUATE TRUE` 88s). Leaves alphanumeric orderings (ASCII vs EBCDIC),
  mixed numeric/text, subscripts/refmods, `ALSO`, and uncertain mode undecided
  (poisoning all arms).
* **Handler clauses**: `HANDLER_CLAUSE_ATTRS` bodies poison *after* the
  statement's own fold (`TestA1HandlerBodiesPoisonTheFold`).
* **Exact arithmetic (`Fraction` + IBM intermediate precision)**:
  * `ADD`/`SUBTRACT` addends and `MULTIPLY`/`DIVIDE ... GIVING` operands come
    from `ArithmeticStatement.source_operands` (#495; missing `source_operands`
    poisons). `DIVIDE` reads `division_mode` (`BY` vs `INTO`); `ROUNDED`,
    `CORRESPONDING`, `REMAINDER` targets, non-exact quotients, and overflows
    poison (`_fits_exactly` checks integer digits, decimal digits, and sign
    over `Fraction`, never rounding in `Decimal`).
  * `COMPUTE` `/` and `**` follow IBM intermediate precision (`_dmax_floor`,
    `_truncation_free_divide`, `_fold_power`: integer literal exponents exact,
    negative exponents use division rule, variable exponents carry `dmax`
    places, fractional exponents poison).
  * `MOVE ZERO`/`ZEROS`/`ZEROES` folds; `PIC N(n)` truncates to `n` chars;
    `JUSTIFIED RIGHT` pads source text to `_text_width` first; `WRITE rec FROM
    id` folds as `MOVE id TO rec` before observing.
* **Aliases and shared storage (#245, #497)**: `_LayoutFacts` groups
  `REDEFINES`, sibling 01s under one FD/SD (`_link_file_records`), and `SAME
  RECORD AREA` groups (`_files.same_record_area_groups()`) into equivalence
  classes (`link_alias_group`) with cached `drop_under_targets(qpath)` so
  large BMS-map invalidations stay O(min(|env|, N)). Level-66 `RENAMES`
  aliases poison their leaf span (`_LayoutFacts.renames`, or whole record if
  ambiguous).
* **ACCEPT, READ, and keyed READs (#322)**: `ACCEPT` and `READ` keep their
  single-row seeds (subscripted/refmod targets pass `restore=False` via
  `_target_paths` and poison). At keyed `READ`s of `INDEXED` files
  (`keyed_read_key()`: RANDOM or non-sequential DYNAMIC; `KEY IS` else `RECORD
  KEY`), elementary key leaves are recorded from `env` before record reset into
  `read_keys[(FILE, line)]` (`None` if inconsistent, poisoned, or unreached).
* **Internal structure**: `ConstantFolder._fold` splits seed building, unreached
  site vetoing, and final result collection into `_build_seed_env`,
  `_veto_unreached_sites`, and `_collect_known_values`. `_dispatch_one`
  delegates to `_fold_data_statement`, `_fold_io_statement` (`_fold_write`),
  `_fold_if`, and `_fold_evaluate`; `_write_targets` splits into
  `_known_write_targets`, `_extract_clause_dict_targets`, and
  `_extract_exec_targets`; `_poison_written_names` delegates to
  `_poison_perform_frame`, `_poison_state_effects`, and
  `_enqueue_procedure_ranges`; `_decide` splits into `_decide_logical` /
  `_decide_conditional`; `_apply_move_target` into `_apply_zero_move` /
  `_apply_text_move`; and `_fold_divide` into `_fold_divide_giving` /
  `_fold_divide_into`.

Tests: `tests/cobol/unit/analysis/const_fold/`,
`tests/cobol/regression/test_const_fold_intermediate_precision.py`.

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [fixtures-support.md](fixtures-support.md) -- `BoundaryInventoryAnalyzer`, `count_invocations`, `Literal values`
* [constraints.md](constraints.md) · [domains.md](domains.md) · [flow.md](flow.md) · [../generators.md](../generators.md)
