---
type: Module
title: Field Widening Analyzer
description: FieldWideningAnalyzer (field_widening.py) -- predicts truncation, record layout shifts, shared-layout duplicates, DB2 columns, and reference-modifier breakage when changing a COBOL field's PICTURE or USAGE.
tags: [analysis, field-widening, lineage, picture, layout, truncation]
timestamp: 2026-12-23T00:00:00Z
---

# Field Widening Analyzer

Built on Layer 2 [`LineageGraph`](lineage.md) to answer "what breaks or shifts
if I widen/narrow this field's PICTURE or USAGE?". Backs `lu cobol check widen`
(`widen-check`) and `change-scope --to`. Calling conventions:
[../analysis.md](../analysis.md#calling-conventions).

## API

```python
from lucille.cobol.analysis.field_widening import FieldWideningAnalyzer

widen = FieldWideningAnalyzer(graph).analyze(
    "CUST-ID", "9(9)", program="PROG1", new_usage=None, depth=None
)
# WideningReport (WIDENING_VERSION "1"):
#   starts, findings (list[WideningFinding]), unchecked, caveats, start_found,
#   impact (impact_summary), worst_severity(), to_dict(), to_text()
```

**Input validation.** `picture_problem(new_picture)` rejects invalid PICTURE
strings (`GARBAGE`, `9()`, strings with no `A`/`X`/`N`/`U`/`G`/`9`/`Z`/`*`
position — UTF-8 `U` and DBCS `G` are accepted); `check widen` exits 2 on a
problem. One start is created per matched field
(`LineageGraph._start_groups`); a group, unsizable PICTURE, or missing
`picture` emits a caveat and no start.

**`impact` (`impact_summary`).** Computed before CLI `--min-severity`
filtering so the summary is unaffected by display filters:

* `change`: programs with a finding above `info`.
* `recompile`: `change` plus every program declaring a start whose PICTURE or
  USAGE actually changes (`_changes` skips unchanged starts, so `--to` a
  field's own PICTURE recompiles nothing).
* `records`: `record`, `old_bytes`, `new_bytes`, `programs`.
* `files`: `program`, `ddname`, `datasets` (one per `file:` finding).
* `jobs`: jobs running a program to recompile (`None` when graph has no JCL
  bindings).

**Text rendering.** `widening_text(data)` (also exported on
`lucille.cobol.api.widening_text`) prints grouped starts, a `Summary:` block
(plus `tests` if supplied), then findings deduplicated across programs, ending
with `caveats_text` ([../cli.md](../cli.md#output-format)). `change-scope
--to` passes `--fail-on warning` to `check widen` (exit 1 on warning/error).

## Finding kinds

Findings deduplicate on `(program, field, kind)` (`refmod` also on `line`) and
sort by `SEVERITIES` from `lucille.core.severity` (`error`, `warning`, `info`):

* **`truncation`**: `_truncations` traces forward `impact()` item hits via
  `_walk_truncation_path` and `_truncation_finding`, carrying `Capacity`
  (`Capacity.through` at each item hop: integer/decimal digits + sign for
  numeric / numeric-edited, character count for rest, byte length with
  `group=True` for groups; `losses()` delegates MOVE alignment checks to
  `_numeric_to_numeric_losses` and `_numeric_to_char_losses`).
  * Signed numeric -> elementary alphanumeric loses sign (#765/#822);
    non-integer numeric -> elementary alphanumeric is `INVALID_MOVE` (`error`
    when exact). Group receivers and `overlap` hops (group MOVE / READ INTO /
    WRITE FROM) copy raw bytes.
  * Severity: `info` when old value lost the same (`pre_existing`); `warning`
    when only decimals are new, path is derived, or not `exact`; else `error`.
    Pre-existing losses on derived paths or through `overlap` hops (where
    `layout` already reports the record shift) are dropped (`_not_the_changes`).
  * `redefines` hops are aliasing (skipped); `occurrence` hops (`T.A` ->
    `T.A(2)`) propagate checks (#759), without treating the subscripted start
    as its own hit. Numeric-edited items are signed only with `+`/`-`/`CR`/
    `DB` (`ZZ,ZZ9` drops sign, #757).
  * `capacity_of()` and `_byte_size()` accept `decimal_point_is_comma=`
    (read from `FieldFlowReport` / item dicts via `_decimal_point_is_comma`) so
    programs declaring `SPECIAL-NAMES. DECIMAL-POINT IS COMMA` count `.` and
    `,` accurately in both `truncation` lint and widening/narrowing checks.
  * When narrowing (`old.losses(new)`), a backward trace flags the nearest
    feeders holding more than the new capacity.
* **`layout`**: `_layout` emits findings only when byte length changes
  (`storage_size` of old vs new PICTURE × enclosing OCCURS), split into
  `_layout_shifted`, `_layout_redefines`, `_layout_overlays`, and `_interfaces`:
  * Later fields in the record shift (`info`).
  * A REDEFINES over/by the record or inside it covering the changed bytes
    (a REDEFINES after the field only shifts with its target, #760) and each
    touching `overlays` entry (`warning`; phrased as written via
    `_overlay_words`, e.g. `READ ... INTO ACCOUNT-RECORD (from the record
    FD-ACCTFILE-REC)`).
  * File ports -> LRECL (`warning`) plus every *other* program bound to the
    same dataset (`error`).
  * CALL ports -> callee LINKAGE record (`warning`); LINKAGE ports -> caller
    argument record (`error`). Checked only when an item meeting the port
    holds the changed bytes (`_holds`), naming the argument via
    `_common_group` and matching `NAME#n` exactly (so ENTRY calls match the
    ENTRY's USING, not PROGRAM-ID, #761).
* **`same-layout`** (`info`): another program's item with the same qualified
  name (minus `#n`) and PICTURE (shared copybook or duplicate).
* **`column`** (`warning`): reached DB2 column (DB2 type is outside COBOL
  source, flagged for review).
* **`refmod`**: reference modifiers on the start field (`source_window` /
  `target_window`, #223). Literal window past new end -> `error`; when length
  changes, formerly full window that becomes partial, any partial window on a
  numeric field (right-aligned digits shift), or alphanumeric `(n:)` ->
  `warning`. Non-literal start -> `unchecked`. Truncation checks judge
  windowed uses by window bytes (`_window_capacities`) and skip windows
  already flagged by `refmod`.

Tests: `tests/cobol/unit/analysis/test_field_widening.py`,
`tests/cobol/unit/cli/test_widen_check_cli.py`; samples in
`tests/cobol/samples/widening/`.

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [lineage.md](lineage.md) -- `FieldFlowAnalyzer` and `LineageGraph`
* [value-reach.md](value-reach.md) -- flow-sensitive byte-level taint analysis
* [../cli.md](../cli.md#output-format) -- `widen-check` and caveats output
