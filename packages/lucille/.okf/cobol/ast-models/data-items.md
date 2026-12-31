---
type: Module
title: Data Items, Picture Sizing & Storage
description: models/data_items.py, models/sync_slack.py, and _storage.py — CobolDataItem, PictureClause, OccursClause, ConditionNameItem (88), RenamesItem (66), calculate_size(), SYNCHRONIZED slack, and layout quirks.
tags: [ast, models, data-items, picture, storage, sync-slack]
timestamp: 2026-12-19T00:00:00Z
---

# Data Items, Picture Sizing & Storage

Covers `src/lucille/cobol/models/data_items.py`,
`src/lucille/cobol/models/sync_slack.py`, and `src/lucille/cobol/_storage.py`.
See [../ast-models.md](../ast-models.md) for the full models map.

## Data item classes (`models/data_items.py`)

```python
class CobolDataItem(ASTNode):        # CobolDataItem(name, level, location); node_type "DataItem"
    level: int                       # 01..49, 77 (66 -> RenamesItem, 88 -> ConditionNameItem)
    name: str                        # synthetic ANONYMOUS-<level>-<line> when unnamed
    is_filler: bool; layout_name: str   # "FILLER" for every filler, else name
    picture_clause: PictureClause | None
    occurs_clause: OccursClause | None
    usage: str | None; usage_explicit: bool; group_usage: str | None
    redefines, value_clause, sign_clause, synchronized, justified,
    blank_when_zero, is_external, is_global, is_volatile,
    byte_length, is_dynamic_length, dynamic_length_limit, object_class
    def calculate_size(); is_elementary_item(); is_group_item(); get_elementary_items()
    def set_picture_clause / set_usage / set_occurs_clause / set_redefines /
        set_value_clause / set_byte_length / set_dynamic_length / set_object_reference

class PictureClause(ASTNode):        # PictureClause(pattern, location, currency_symbols=None,
                                     #               decimal_point_is_comma=False,
                                     #               currency_signs=None)
    pattern: str                     # as written, e.g. "9(5)V99"
    size: int | None                 # BYTES, not character positions
    integer_digits / decimal_digits / total_digits: int | None
    is_signed, is_edited, is_numeric_edited, is_alphanumeric_edited,
    is_national, is_national_edited, is_valid: bool
    has_scaling_factor: bool; scaling_factor: int; scaling_leading: bool | None
    currency_symbols: frozenset[str]; decimal_point_is_comma: bool
    currency_signs: dict[str, str]   # symbol -> declared CURRENCY SIGN string

class OccursClause(ASTNode):         # OccursClause(location)
    min_times: int | None; max_times: int | None  # == min_times if fixed; None if UNBOUNDED
    is_unbounded: bool               # OCCURS UNBOUNDED / OCCURS n TO UNBOUNDED
    depending_on: str | None; depending_on_qualifiers: list[str]
    indexed_by: str | None           # first index (backward-compatible)
    index_names: list[str]           # all INDEXED BY names
    key_clauses: list[dict]          # {"direction": "ASCENDING"|"DESCENDING", "keys": [...]}

class ConditionNameItem(ASTNode):    # level 88: name, values, false_value,
                                     # value_kinds ("string"/"numeric"/"figurative"/"all"; not serialized)
class RenamesItem(ASTNode):          # level 66: name, renames_from, renames_through
```

* **Serialization:** every `CobolDataItem.to_dict()` carries `calculated_size`
  and `is_elementary_item`, delegating optional clauses and boolean flags to
  `_serialize_optional_clauses()`. `index_names`, `key_clauses`,
  `depending_on_qualifiers`, `is_unbounded`, `is_volatile`, `byte_length`
  (`set_byte_length` also sizes the PICTURE), `is_dynamic_length` +
  `dynamic_length_limit`, `object_class` (`set_object_reference`; usage
  `"OBJECT REFERENCE"`), and `group_usage` (`GROUP-USAGE NATIONAL|UTF-8`)
  serialize only when set/non-empty. `usage_explicit` is not serialized.
* **Inherited USAGE / SIGN:** `usage_explicit` is `True` only when the entry
  declares its own USAGE. Subordinates without their own clause inherit the
  enclosing group's `usage`/`sign_clause`, so `calculate_size()` sizes
  `COMP-3`/`BINARY` group children accurately. `set_picture_clause` assigns
  implied usage (`NATIONAL` for `N`, `DISPLAY-1` for `G` under IBM default
  `NSYMBOL(NATIONAL)`) with `usage_explicit=False` so an explicit USAGE still
  wins.
* **Implicit FILLER:** Outside REPORT SECTION, an unnamed entry (`05 PIC X(3).`)
  keeps `name = "ANONYMOUS-<level>-<line>"` with `is_filler=True`.
  `layout_name` returns `"FILLER"` for every filler item and `name` otherwise;
  layouts (`layout/fields.py`, `layout/offsets.py`, `program_layout.py`) key
  and path items by `layout_name`. Unnamed report-group entries stay
  non-filler.
* **REPORT SECTION:** Report groups are `CobolDataItem` trees under
  `CobolSection("REPORT")`. Each 01-level group carries
  `metadata["rd_report_name"]` and `metadata["rd_clauses"]`; every entry
  carries `metadata["report_clauses"]` (`TYPE`/`LINE`/`NEXT GROUP`/`COLUMN`/
  `SOURCE`/`SUM`/`GROUP INDICATE`/`PRESENT WHEN`).
* **`ConditionNameItem.false_value`:** literal from `WHEN SET TO FALSE [IS]
  literal` (signed numbers folded like `"-0"`, figurative constants by name
  like `"SPACE"`, `None` when absent; always in `to_dict()`).
* **`OccursClause` parsing:** `index_names` and `key_clauses` populate in
  either written order (`data_clauses._parse_occurs_clause`), handling
  multi-line splits and comma-separated name lists. `_peek_count_token` guards
  against swallowing the next item's `LEVEL_NUMBER` across a line break when an
  `OCCURS` count is missing.

## `PictureClause` sizing

`PictureClause.size` is a **byte** count feeding `calculate_size()`,
`data-items` offsets, and record images. `_parse_pattern` delegates pattern
branches to `_parse_alpha_or_wide_pattern`, `_parse_simple_numeric_pattern`
(`_parse_numeric_v_pattern`), and `_parse_fallback_pattern`; `_validate_pattern`
splits checks into `_validate_repeat_factors` and `_validate_decimal_and_sign`;
`_parse_edited_pattern` delegates digit classification and scaling totals to
`_is_edited_digit` and `_finalize_edited_counts`:

* `PIC N(n)` (national) and `PIC G(n)` (DBCS): **2 bytes/char**.
* `PIC U(n)` (UTF-8 fixed character-length): **4 bytes/char** (`size == 4n`,
  `utf8_characters == n`, read by `FieldSpec.character_positions`).
  `PIC U BYTE-LENGTH n`: `size == n`, `utf8_characters is None`.
* **P-scaled (`9(3)PPP`, `SVPP9(3)`):** `size` counts stored `9`s (3 bytes)
  while `integer_digits`/`decimal_digits` include `P` positions (6/0 and 0/5).
  `scaling_leading` is `True` (leading `PPP9(3)`), `False` (trailing
  `9(3)PPP`), or `None` (not P-scaled) — read by `layout/fields.py`'s
  `FieldSpec.scaling_positions`/`stored_digits`, while
  `analysis/move_type_checker.py`'s `_is_non_integer_picture` checks
  `decimal_digits`.
* **Floating insertion (`$$$,$$9`, `$Z,ZZ9`):** leftmost symbol is
  sign/currency, not a digit.
* **Simple insertion (`B`/`0`) & edited `V`:** `B`/`0` mark a picture edited
  and count 1 byte each (`999B99` = 6, `0009` = 4, `XXBXX` = 5) unless invalid
  characters trigger lenient fallback. Edited pictures with `V` (`Z(3)V99` = 5
  bytes) take the edited path.
* **Repeat factors & performance:** `_parse_plain_pattern` sums every repeat
  factor (`X(2)X(3)` = 5, `NN` = 4 bytes). Plain, national-edited, and P-scaled
  paths scan symbol runs (`_symbol_runs`) rather than expanding per position so
  `X(33554436)` stays O(text length); `_expand_symbols` is reserved for edited
  patterns and external callers.
* **National:** `is_national` (`N` or national-edited) and `is_national_edited`
  (`N` with `B`/`0`/`/`: `N(2)BN` = 8 bytes, not numeric-edited).
* **`currency_symbols` & `currency_signs`:** non-`$` `SPECIAL-NAMES CURRENCY
  SIGN` symbols occurring in the pattern (`PIC £££9.99`) are validated/sized
  via `$` substitution, then `pattern` is restored as written (stored in
  `metadata["currency_symbols"]` / `metadata["currency_signs"]` when non-empty).
  A multi-character currency string of length `n` adds `n - 1` bytes (`'CHF '`
  with `PIC FFFF,FF9.99` = 14). Letter symbols are matched case-sensitively by
  `DataItemClauseParser._picture_clause`.
* **`decimal_point_is_comma`:** from `CobolParser.decimal_point_is_comma`
  (set by lexer), swaps `,`/`.` during sizing/validation and restores `pattern`
  (`9(3),99` = size 6, 3+2 digits; `Z.ZZ9,99` = 4+2; recorded in
  `metadata["decimal_point_is_comma"]`).

### Shapes that surprise consumers

* **`PictureClause.is_signed` checks only explicit `S`:** numeric-edited
  pictures carrying `-`/`+`/`CR`/`DB` (`PIC -ZZ,ZZ9.99`, `PIC 999CR`) can hold
  negatives yet have `is_signed=False`. Consumers must also check
  `is_numeric_edited` + sign symbols in `pattern`.
* **Level-88 `THRU` ranges are marked, not expanded:** `88 ST-OK VALUE 2 THRU
  4.` stores `["2", "THROUGH:4"]` (signed `["-5", "THROUGH:-1"]`, figurative
  `["LOW-VALUE", "THROUGH:HIGH-VALUE"]`; `ALL` is never a range end). Consumers
  needing the full domain must expand with a bound (`1 THRU 999999` is legal).

## `calculate_size()`, `_storage.py` & `sync_slack.py`

`CobolDataItem.calculate_size()` returns total bytes including OCCURS
occurrences (published as `calculated_size` in `to_dict()` and as record `size`
in `gen-data --list-records`). It **always** delegates to
`src/lucille/cobol/_storage.py` (package root, zero internal imports so both
layer-2 `models` and `layout`/`generators` share one authority — never add a
private copy of byte arithmetic).

* **`_storage.py` API:** `storage_size(usage, *, picture_size, total_digits,
  sign_clause=None, is_signed=False, national_picture=False)` (dispatching
  fixed-size usages via `_FIXED_USAGE_BYTES`),
  `binary_byte_length()`, `packed_byte_length()`, `sync_boundary(usage,
  total_digits)`, `KNOWN_USAGES`, `is_known_usage()`, usage sets
  (`PACKED_USAGES`, `BINARY_FIXED_USAGES`, `BINARY_NATIVE_USAGES`,
  `BINARY_USAGES`, `SINGLE_FLOAT_USAGES`, `DOUBLE_FLOAT_USAGES`, `FLOAT_USAGES`,
  `POINTER_USAGES`, `PICTURELESS_USAGES`), and fixed widths: `INDEX_BYTES` (4),
  `POINTER_BYTES` (4 for `POINTER`/`POINTER-32`/`FUNCTION-POINTER`/`OBJECT
  REFERENCE`), `PROCEDURE_POINTER_BYTES` (8), `POINTER_64_BYTES` (8), plus
  COBOL 2002 `FLOAT-SHORT`/`FLOAT-LONG` and `FIXED_SIZE_USAGES`
  (`FLOAT-EXTENDED` 16, `BINARY-CHAR` 1, `BINARY-SHORT` 2, `BINARY-LONG` 4,
  `BINARY-DOUBLE` 8). Unknown USAGE words warn in parser/layout and fall
  through to DISPLAY/PICTURE arithmetic.
* **National & separate signs:** `USAGE NATIONAL` numeric/numeric-edited is 2
  bytes/position (`PIC 9(5) NATIONAL` = 10); signed national decimal always
  adds a 2-byte separate sign (`PIC S9(5) USAGE NATIONAL` = 12). `DISPLAY` with
  `SIGN IS SEPARATE` adds 1 byte.
* **Group layout & slots:** follows `layout.offsets._layout_siblings` (a
  contiguous `[base, redefiner, ...]` slot costs its largest member); OCCURS
  multiplies groups and elementary items alike; level-66, level-77, and
  level-78 children are excluded. Helpers: `_occurrence_size()`,
  `_occurs_multiplier()`, `_direct_data_children()`. Under
  `OCCURS ... DEPENDING ON`, both `calculate_size()` and `layout.offsets`
  reserve the **maximum** (subsequent offsets are `offset_ambiguous`).
* **Group vs. elementary:** `is_elementary_item()` is `True` for a childless
  item with a `PICTURE` *or* a usage in `_storage.PICTURELESS_USAGES`
  (`COMP-1`/`COMP-2`/`INDEX`/`POINTER` family/`OBJECT REFERENCE`). A childless
  item with neither is neither group nor elementary.
* **SYNCHRONIZED slack (`models/sync_slack.py`):** `_occurrence_size()` adds
  `sync_slack_plan().slack_after(child)` after each child (`plan_sync_slack()`
  / `SyncSlackPlan`, IBM "Slack bytes within records"). Computed from the 01/77
  root and cached there as `(id(root), plan)` (cleared on `add_child` /
  `remove_child`). Alignment boundaries from `_storage.sync_boundary`: 2 (binary
  <= 4 digits), 4 (binary 5+ digits, `COMP-1`, `INDEX`, pointers), 8 (`COMP-2`,
  `POINTER-64`), 0 otherwise. Slack is placed right after the preceding
  elementary item. A misaligned item in/after a REDEFINES slot or OCCURS group,
  or an OCCURS group needing inter-occurrence slack, sets `unmodelled` and
  stops planning (flagged by layout paths; see
  [../generators/record-data.md](../generators/record-data.md)).

## See also

* [../ast-models.md](../ast-models.md) — routing page
* [program.md](program.md) — `ASTNode`, `CobolProgram`, traversal
* [statements.md](statements.md) — SQL/EXEC and statement models
* [../lexer.md](../lexer.md) — `DECIMAL-POINT IS COMMA`, currency signs
* [../generators/record-data.md](../generators/record-data.md) — byte layout & encoding consumers
