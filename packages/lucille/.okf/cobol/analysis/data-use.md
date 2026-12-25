---
type: Module
title: Data Names and Unused-Variable Analysis
description: Shared data-name normalization (_names.py) and UnusedVariableAnalyzer (unused_variables.py), plus routing to sibling data/IO/call pages (xref.md, move-linkage.md, io-analysis.md, dynamic-calls.md).
tags: [analysis, unused-variables, names, data-use]
timestamp: 2026-12-23T00:00:00Z
---

# Data Names and Unused-Variable Analysis

Shared data-name normalization (`_names.py`) and `UnusedVariableAnalyzer`
(`unused_variables.py`), whose reference-collection machinery feeds xref and
several downstream analyzers. `cli/commands/analyze.py` also registers `pii`
(`PiiAnalyzer` in `analysis/pii.py`; see [lint.md](lint.md)) alongside these
single-program analyzers. Related pages split out by concern:

* Cross-reference (`xref.py`): [xref.md](xref.md)
* MOVE types and same-file CALL/LINKAGE (`move_type_checker.py`,
  `linkage_checker.py`): [move-linkage.md](move-linkage.md)
* File I/O facts, logging, sequencing, CRUD matrix, coverage (`_files.py`,
  `io_facts.py`, `io_logger.py`, `io_sequence.py`, `crud_matrix.py`,
  `io_coverage_reporter.py`): [io-analysis.md](io-analysis.md)
* Dynamic CALL / CICS target resolution (`value_tracker.py`):
  [dynamic-calls.md](dynamic-calls.md)

Calling conventions: [../analysis.md](../analysis.md#calling-conventions).

## Contents

* [Data names and `_names.py`](#data-names-and-_namespy)
* [UnusedVariableAnalyzer](#unusedvariableanalyzer)
* [DynamicCallAnalyzer](#dynamiccallanalyzer)
* [Caveats](#caveats)
* [See also](#see-also)

## Data names and `_names.py`

**Same-named data items (#258).** Records routinely reuse field names
(`CUST-ID OF IN-REC` / `CUST-ID OF OUT-REC`); analyzers must not key items by
bare name (procedure half in [flow.md](flow.md)). `_extract_identifiers`
(`unused_variables.py`) returns qualified references normalized to `"AMT OF
IN-REC"` (`IN` -> `OF`) plus each qualifier via `_names.qualified_references`.
`_NameMatcher` matches ascending enclosing qualifiers (intermediate levels
skippable); unqualified references or unmatched qualifiers (e.g. a file name)
credit every candidate. REDEFINES prefers the same-named sibling.
`UnusedVariableItem.qualified_name` is set for shared names.

**Folded-reference normalization (`_names.py`).** Statement parsers fold
`OF`/`IN` chains and `( subscript )` groups into single operand strings
(`T-E(2)`). No analyzer splits references itself — every consumer calls one of:

| Function | Returns | Main callers |
|----------|---------|--------------|
| `base_data_name` | item's own name (case kept; splits glued `WS-TAB(3)`; literals / `ALL 'X'` pass through) | `MoveTypeChecker`, `DynamicCallAnalyzer`, `IMSSegmentAnalyzer` |
| `strip_subscripts` | everything before first `(`, qualification kept | `const_fold._base_name` |
| `strip_qualification` | everything before first `OF`/`IN` | building block |
| `bare_item_name` | subscripts + qualification stripped, uppercased | `sql_cics_lint`, `linkage_checker`, `constraints` |

Pinned by `tests/cobol/regression/test_folded_reference_analyzers.py` and
`tests/regression/test_statement_walker_consolidation.py::TestNameNormalizers`.

**CICS translator functions (`_names.strip_translator_arguments`, #594).**
Drops condition/CVDA arguments from `DFHRESP(cond)` / `DFHVALUE(cvda)` while
keeping the function word so unused-variables, xref, and business-rules never
credit a same-named flag (`NOTFND`) or flag it undefined.
`is_translator_function` lets `MoveTypeChecker` classify it as NUMERIC.

**Identifier tokens (`_names.IDENTIFIER_TOKEN_RE`, #487).** Accepts digit-led
user words containing a letter (`1ST-NAME`), rejects starting mid-word, after
`.` (`1.5E+3`), or right after `-` so `1000-INIT` stays one whole token and
never credits a data item `INIT`. `UnusedVariableAnalyzer` also skips
procedure-name operands (`_procedure_operands`: PERFORM, GO TO, ALTER,
SORT/MERGE procedures). Shared with `redundancy.py`; sibling
`RELAXED_IDENTIFIER_TOKEN_RE` is used by `boundary_inventory.py`.

**CALL candidates (`_names.callee_names`).** Strips figurative sentinels
(SPACES / LOW-VALUES / HIGH-VALUES / ZERO) and quotes, dropping empty or
all-digit values so `field_lineage`, `codebase`, `recursion_risk`, and
`boundary_inventory` share one filter over `DynamicCallAnalyzer.possible_values`.

## UnusedVariableAnalyzer

```python
from lucille.cobol.analysis import UnusedVariableAnalyzer

report: UnusedVariableReport = UnusedVariableAnalyzer().analyze(
    ast, copybook_item_names=None, include_copybook_variables=True
)
# report.unused_items: list[UnusedVariableItem]
#   (name/level/section/location/from_copybook/qualified_name/used_group/in_using)
# report.skipped_copybook_count
```

Detects DATA DIVISION items (`FILE`, `WORKING-STORAGE`, `LOCAL-STORAGE`,
`LINKAGE`; `FILLER` and `ANONYMOUS-<level>-<line>` excluded) never referenced
in the PROCEDURE DIVISION (`_analyze` coordinates `_index_declared_items`,
`_mark_item_usage`, `_mark_structural_usage`, and `_build_unused_report`).
Single-unit scoped: contained programs' references
count only for enclosing `GLOBAL` items (`_nested_referenced_names`), or all
items of an OO `FACTORY`/`OBJECT` owner (`_OO_DATA_OWNERS`, #379 — keeping
FACTORY and OBJECT scopes separate; `_whole_group_references` and
`_corresponding_pairs` read `_all_contained_units` methods too).

**Reference collection mechanics:**

* **`.operands`-first plus MRO-aware extras**: reads `CobolStatement.operands`
  plus `_STR_ATTR_EXTRAS` / `_STR_LIST_EXTRAS` / `_DICT_LIST_EXTRAS` (walked
  via `type(stmt).__mro__`, `TestExtrasLookupIsMroAware`) and per-type helpers
  (`_statement_type_names`, `_perform_names`, `_evaluate_names`) covering
  fields omitted from `.operands`: `ExecSQLStatement.host_variables`/
  `null_indicators`, `UnstringStatement` / `StringStatement` /
  `InspectStatement` / `SearchStatement` / `SortStatement` / `MergeStatement`
  fields, `PerformStatement.varying_clause`/`after_clauses`/`times_count`,
  `IOWriteStatement.advancing_clause`, `InitializeStatement.replacing_clauses`,
  `ContinueStatement.delay_expression`.
* **Tokenized operands**: `_extract_identifiers` strips quoted literals,
  extracts `_names.IDENTIFIER_TOKEN_RE`, and filters `_NON_IDENTIFIER_WORDS`
  (deliberately over-inclusive so used items are never flagged unused).
* **Condition/expression trees**: `_walk_expression_operands` (delegating to
  `_walk_binary_operands` and `_walk_fallback_operands`) walks
  `IfStatement.condition`, `PerformStatement.until_condition` (`condition_tree`
  preferred so SPECIAL-NAMES class-names are not treated as data items #539,
  falling back to `raw_condition`), `ComputeStatement.expression_tree`, and
  `EvaluateStatement.subjects` / WHEN selectors (`_names_from_value`,
  `_selector_identifiers`).
* **Whole-group and CORRESPONDING rules**: `_whole_group_references` marks
  subtrees for `CALL USING`, `XML GENERATE`/`JSON PARSE`, and EXEC SQL host
  variables/indicators (incl. DATA DIVISION `DECLARE CURSOR` #378/#531) via
  `_mark_whole_group_subtrees`, recording descendants reached only through that
  propagation on `UnusedVariableReport.via_group_lines` so `lucille.scan`
  classifies them under `via_group` rather than direct references.
  `MOVE`/`ADD`/`SUBTRACT CORRESPONDING` runs first and marks only pairs with
  matching relative qualification paths (`_corresponding_pairs` /
  `_corresponding_paths` / `_mark_corresponding_used`, skipping `FILLER`,
  `REDEFINES`, `OCCURS`, and 66/88): at least one side elementary for `MOVE`,
  both sides elementary for `ADD`/`SUBTRACT`, so unmatched siblings under
  same-named subgroups stay unused. `INITIALIZE` leaves target fields
  assessed.
* **Structural dependencies**: groups are used if any descendant is used
  (post-order `is_used()`); level-88 references mark their parent; `X
  REDEFINES Y` marks `Y` to fixpoint; level-66 `RENAMES A [THRU C]` propagates
  usage to all spanned items (including intermediate items and enclosing
  groups) only when the level-66 item itself is referenced (`_propagate_renames`;
  `_renames_is_referenced` accepts record-name and `fd_file_name` qualifiers);
  `OCCURS DEPENDING ON` targets are unconditionally used
  (`_collect_data_division_references`). `inherited_data_records` walks
  `enclosing_program` (handling multi-level nesting without leaking across
  stacked decks) and shares `_is_global_record` with `_index_declared_items` to
  recognize `GLOBAL` 01/77 records and `FD ... IS GLOBAL` file records (plus
  all `FACTORY`/`OBJECT` records for OO methods).
* **SCREEN, REPORT, and EXEC sections**:
  * SCREEN / REPORT / COMMUNICATION declarations are excluded from
    `collect_declared_items` (`_DATA_SECTION_NAMES`), so their items are never
    flagged unused.
  * SCREEN `USING`/`FROM`/`TO` (`screen_section_references`, #501) and REPORT
    `SOURCE`/`SUM`/`CONTROL(S)` (`report_entry_operands`, #571; `CONTROLS ARE
    FINAL x` skips `FINAL`) count as references.
  * `ExecCicsStatement.options` (filtered through
    `_cics.cics_identifier_options()` to drop `literal_options`, #588) and
    `ExecImsStatement.arguments` are swept explicitly.
  * CICS translator items: `DFHEIBLK` subtree and `DFHCOMMAREA` 01 are always
    marked used (fields under `DFHCOMMAREA` remain assessed).
* **`used_group` and `in_using`**: `used_group` (resolved via
  `_named_ancestor_group`) records the nearest enclosing
  group named in code (downgraded to info by `lint`). `in_using` (serialized
  only when true) flags unit-own PROCEDURE DIVISION / ENTRY `USING` LINKAGE
  items so `lu scan` excludes positional parameters from unused-code lists.
* **Copybook provenance**: `copybook_item_names(ast, source_map, main_file)`
  computes copybook-declared names from `ParseResult.expansion_source_map`
  (used by `lint` and `scan`; `unused-variables`/`redundancy` CLIs diff an
  unexpanded parse in `cli/commands/analyze.py`, which also hosts
  `dclgen-check --ddl`, `ims-dli --psb`/`--dbd` + `_declared_wrappers`, and
  `business-rules`/`le-info` caveats, [../cli.md](../cli.md#output-format)).
  `include_copybook_variables=False` filters them into `skipped_copybook_count`
  (no-op when `copybook_item_names` is None).
* **Known limitations** are tagged `TODO(known limitation)` inline
  (`_DATA_SECTION_NAMES`, regex fallback on unstructured SEARCH/EVALUATE TRUE,
  name-based REDEFINES resolution).

Tests: `tests/cobol/unit/analysis/unused_variables/`.

### DynamicCallAnalyzer

Moved to [dynamic-calls.md](dynamic-calls.md) (`value_tracker.py` — dynamic
`CALL` and `EXEC CICS LINK/XCTL/LOAD` target value tracking).

## Caveats

`UnusedVariableAnalyzer` emits a caveat when `include_copybook_variables=False`
without `copybook_item_names`. `data-items` adds caveats for synthesized
`<STEM>-RECORD` copybook wrappers (#555,
[../generators/record-data.md](../generators/record-data.md#parsing-a-copybook))
and `unresolved` notes. Shared shape:
[../analysis.md](../analysis.md#calling-conventions).

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [xref.md](xref.md) -- `XrefAnalyzer` (`xref.py`)
* [move-linkage.md](move-linkage.md) -- `MoveTypeChecker`, `LinkageChecker`
* [io-analysis.md](io-analysis.md) -- `_files.py`, `io_facts.py`, `IOLogger`, `IOSequenceAnalyzer`, `CRUDMatrixGenerator`, `IOCoverageReporter`
* [dynamic-calls.md](dynamic-calls.md) -- `DynamicCallAnalyzer` (`value_tracker.py`)
* [flow.md](flow.md) · [lint.md](lint.md) · [../parser.md](../parser.md) · [../cli.md](../cli.md)
