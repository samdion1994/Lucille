---
type: Module
title: MOVE Type and Same-File Linkage Checkers
description: MoveTypeChecker (move_type_checker.py) and LinkageChecker (linkage_checker.py) -- PICTURE category compatibility for MOVE statements and same-source CALL/ENTRY/LINKAGE validation.
tags: [analysis, move-type, linkage, picture, call]
timestamp: 2026-12-23T00:00:00Z
---

# MOVE Type and Same-File Linkage Checkers

Two checkers validating data-transfer legality within a compilation unit:
`MoveTypeChecker` checks COBOL MOVE category compatibility, and
`LinkageChecker` validates LINKAGE SECTION items and CALL/ENTRY interfaces
within one source file (cross-file CALL shape checking lives in
[interfaces-diff.md](interfaces-diff.md#callinterfacechecker)). Both expose
`.check(ast)` (with `.analyze(ast)` delegating per `ProgramAnalyzer`). Calling
conventions: [../analysis.md](../analysis.md#calling-conventions).

## Contents

* [MoveTypeChecker](#movetypechecker)
* [LinkageChecker](#linkagechecker)
* [Caveats](#caveats)
* [See also](#see-also)

## MoveTypeChecker

```python
from lucille.cobol.analysis import MoveTypeChecker

report: MoveTypeReport = MoveTypeChecker().check(ast)
# report.violations: list[MoveTypeViolation]
#   (kind/source_name/target_name/source_category/target_category/location/message)
# report.unresolved_count: int          -- operands whose DataCategory could not resolve
# report.unresolved_function_count: int -- subset caused by FUNCTION sources (not missing COPY)
# MoveViolationKind: ERROR | WARNING
# DataCategory: NUMERIC, NUMERIC_EDITED, ALPHABETIC, ALPHANUMERIC,
#               ALPHANUMERIC_EDITED, FIGURATIVE, UNKNOWN
```

Checks MOVE statements for category-incompatible sender/receiver pairs.

* **Unit scope and GLOBALs (#504)**: `_build_catalog` and `_check_moves` stop
  at contained `CobolProgram`s (so inner namesakes never shadow or make outer
  items ambiguous) while including enclosing `GLOBAL` records via
  `inherited_data_records`.
* **Picture classification**:
  * `_classify_picture`: repeat counts are stripped first (`pattern_no_reps`,
    #336, so the `9` in `X(9)BX(9)` is not a digit). Edited pictures with `X`
    or `A` are `ALPHANUMERIC_EDITED` even when `9`s are present (#816); only
    those without `X`/`A` (or ending in `CR`/`DB`) are `NUMERIC_EDITED`.
    `_PIC_ALPHA_ONLY_RE` matches concatenated `A`/`A(n)` parts.
  * `_is_non_integer_picture` checks `decimal_digits > 0` (leading-`P` has
    `decimal_digits > 0`, trailing-`P` like `9(3)PPP` is scaled integer with
    `decimal_digits == 0`).
* **Group receivers and `ZERO` -> alphabetic**: any MOVE into a group item is
  a raw byte copy and always legal; `MOVE ZERO TO` `PIC A` is an `ERROR`.
  All-digit string literals (`'05'`, `_is_digit_string_literal`) into NUMERIC
  or NUMERIC_EDITED skip the ALPHANUMERIC -> NUMERIC warning.
* **Literals and special registers**:
  * `_classify_literal` handles `ALL x` (`_strip_all`) and `X'..'`/`Z'..'` as
    ALPHANUMERIC (national `N'..'`/`NX'..'` stay `UNKNOWN`).
  * Special registers (#520, checked after catalog lookup so declared items
    win): `_NUMERIC_SPECIAL_REGISTERS` (RETURN-CODE, TALLY, LINAGE-COUNTER,
    SORT-*, XML-CODE, JSON-CODE) and `LENGTH OF x` are integer `NUMERIC`;
    `_ALPHANUMERIC_SPECIAL_REGISTERS` (WHEN-COMPILED, SORT-CONTROL,
    SORT-MESSAGE) are `ALPHANUMERIC`; CICS `DFHRESP`/`DFHVALUE` are `NUMERIC`
    via `_names.is_translator_function`.
* **Glued subscripts and refmods**: `base_data_name` recovers item names from
  glued `T-E(2)`/`WS-A(1:3)`. Any reference-modified operand (sender or
  receiver) is `ALPHANUMERIC` regardless of its base item.
* **MOVE CORRESPONDING (#383)**: expanded by the IBM rule (same name path
  below the two groups, at least one elementary; excluding FILLER, 66/77/88,
  REDEFINES, OCCURS, INDEX/POINTER and their subtrees) and checked pair by
  pair with qualified violation names (`AMT OF GRP-A -> AMT OF GRP-B`).
  Unresolvable groups increment `unresolved_count`.
* **Intrinsic `FUNCTION` sources (#291)**: parsed by `_function_source` using
  `_paren_groups` / `_scan_paren_group` and `_split_arguments` /
  `_split_argument_words`, then resolved via
  `dialects.le_signatures.intrinsic_signature(name).returns` (`alphanumeric`,
  `integer`, `numeric` with unknown integer-ness `None`). `SUM`/`REM`/`RANGE`/
  `MAX`/`MIN`/`ABS` derive integer-ness from arguments; `TRIM`/`ABS`/`USUBSTR`/
  `MAX`/`MIN` take first argument's category; `UPPER-CASE`/`LOWER-CASE`/
  `REVERSE` are ALPHANUMERIC unless argument is national; refmod results
  (`FUNCTION CURRENT-DATE(1:8)`) are ALPHANUMERIC. Uncheckable function
  results (NATIONAL-OF, uncatalogued name, unknown-integer numeric -> PIC X,
  national arg) increment `unresolved_function_count` (worded separately by
  lint without `--copybook-path` hint).
* **`unresolved_count` is part of the answer (H5)**: every `UNKNOWN`/
  `FIGURATIVE` give-up increments it; a clean all-clear requires `not
  violations and unresolved_count == 0`.

Tests: `tests/cobol/unit/analysis/move_type_checker/` and
`tests/cobol/regression/test_open_findings_high_regressions.py::TestH5MoveTypeCheckerUnresolvedCount`.

## LinkageChecker

```python
from lucille.cobol.analysis import LinkageChecker

report: LinkageReport = LinkageChecker().check(ast)
# report.violations: list[LinkageViolation]
#   (kind/call_target/location/message/item_name)
# report.entry_interfaces / .linkage_items
# LinkageViolationKind: TOO_MANY_ARGS, TOO_FEW_ARGS, UNREFERENCED_LINKAGE,
#                       UNKNOWN_ENTRY, PASSING_MODE_MISMATCH
# LinkageChecker(include_contained_programs=False).check(ast, interface_scope=root)
#   -- single-unit mode (what LintAnalyzer uses per unit); default walks all contained units
```

Validates LINKAGE SECTION items and CALL statements against entry interfaces
in the same compilation unit (`_check_unit` delegates per-node dispatch to
`_process_unit_node`, and `_validate_call` delegates operand marking and
passing-mode checks to `_mark_call_operands_referenced` and
`_check_call_passing_modes`).

* **`PASSING_MODE_MISMATCH`**: compares CALL `BY VALUE`/`BY REFERENCE`
  (default REFERENCE) positionally against the callee's `PROCEDURE DIVISION
  USING` `using_parameter_modes` metadata (same-source static CALLs only;
  `ENTRY` CALLs are not mode-checked here even though
  `EntryStatement.parameter_modes` is recorded #402; `BY CONTENT` never
  triggers a mismatch). An address passed `BY VALUE` (`ADDRESS OF x` or a
  caller `USAGE POINTER` item) to a `BY REFERENCE` parameter is valid
  (`_passes_address`, #294,
  `tests/cobol/regression/test_issue_294_by_value_address.py`).
* **Argument-name normalization**: `_argument_names` strips `ADDRESS OF`/
  `LENGTH OF`, subscripts, and refmods while keeping `OF`/`IN` qualifiers and
  mapping subordinates to their 01-level owner.
* **Implicitly referenced LINKAGE items**: `DFHEIBLK` and `DFHCOMMAREA`
  (`_CICS_TRANSLATOR_ITEMS`), `RETURNING` items, `SET ADDRESS OF x TO p`
  (`SetStatement.targets_are_address_of`), `ALLOCATE x` (`AllocateStatement.data_item`,
  #570), and CICS `SET(ADDRESS OF x)` (`_ADDRESS_OF_RE` via
  `_cics.cics_identifier_options()`).
* **REDEFINES groups (#596)**: level-01 LINKAGE REDEFINES chains
  (`_linkage_redefines` / `_redefines_root`) share storage; referencing any
  member satisfies the whole group. `UNREFERENCED_LINKAGE` carries declaration
  `location` and `item_name` so lint preserves per-unit findings.
* **O(units) interface collection**: `LinkageChecker.collect_scope_interfaces(ast)`
  builds both interface and passing-mode maps in one walk; pass
  `entry_interfaces=` and `entry_parameter_modes=` to `check()` (as
  `LintAnalyzer.analyze()` does) to avoid O(N²) re-walks.

Tests: `tests/cobol/unit/analysis/test_linkage_checker.py`.

## Caveats

`MoveTypeChecker` turns `unresolved_count` and `unresolved_function_count`
into `caveats`; `LinkageChecker` lists every unchecked CALL (dynamic or target
outside the compilation unit) with line numbers. Shared shape:
[../analysis.md](../analysis.md#calling-conventions).

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [data-use.md](data-use.md) -- `_names.py`, `UnusedVariableAnalyzer`
* [interfaces-diff.md](interfaces-diff.md) -- cross-file `CallInterfaceChecker` and `ProgramSignatureExtractor`
* [language-env.md](language-env.md) -- `dialects/le_signatures.py` intrinsic signatures
* [lint.md](lint.md) · [../cli.md](../cli.md)
