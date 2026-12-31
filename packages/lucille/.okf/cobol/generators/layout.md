---
type: Module
title: Copybook Layout, Values, and Offsets
description: src/lucille/cobol/layout/ and _storage.py — copybook parsing and fragment wrapping (copybook.py), FieldSpec flattening and OCCURS/level-88 expansion (fields.py), synthetic value generation (values.py), options/errors (options.py, errors.py), and byte widths/offsets (offsets.py, _storage.py, data-items).
tags: [generators, layout, copybook, fields, values, offsets, storage, data-items, level-88]
timestamp: 2026-12-19T00:00:00Z
---

# Copybook Layout, Values, and Offsets

`src/lucille/cobol/layout/` (plus `src/lucille/cobol/_storage.py`) sits below
`analysis` so analyzers and generators share one layout engine without circular
imports: copybook wrapping/parsing (`copybook.py`), flattening into `FieldSpec`
columns (`fields.py`), synthetic value generation (`values.py`), byte-offset
computation (`offsets.py`, behind `data-items`), and shared options/errors
(`options.py`, `errors.py`). Program-wide indexing (`layout/program.py`) lives
in [program-layout.md](program-layout.md); record-image encoding, editing,
schema emission, and masking live in [record-data.md](record-data.md); decoding,
conversion, and compare live in [decode-compare.md](decode-compare.md).

## Contents

- [Modules and Public API](#modules-and-public-api)
- [Parsing a copybook](#parsing-a-copybook)
- [Flattening rules](#flattening-rules)
- [Value generation](#value-generation)
- [Level-88 ranges and `VALUE ALL`](#level-88-ranges-and-value-all)
- [Byte widths and offsets](#byte-widths-and-offsets)
- [Tests](#tests)
- [See also](#see-also)

## Modules and Public API

- **`options.py`** — `DataGeneratorOptions`: `rows`, `seed`, `include_filler`,
  `include_condition_filler`, `include_redefines`, `expand_occurs`,
  `max_occurs`, `respect_values`, `use_condition_values`, `semantic_hints`,
  `header_style`, `unique_fields`, `blank_rate`, `record_varying`;
  `for_record_image()` returns the byte-complete variant.
- **`errors.py`** — `CopybookLayoutError` and `ProgramLayoutError` (`ValueError`
  subclasses; `encoding.RecordEncodingError` subclasses `CopybookLayoutError`).
- **`fields.py`** — `FieldCategory` (`StrEnum`: `alphanumeric`, `alphabetic`,
  `national`, `numeric`, `numeric-edited`, `alphanumeric-edited`, `float`),
  `FieldSpec` (`qualified_name` caches `".".join(self.path)` keyed by `self.path`
  identity; `scaling_positions` / `stored_digits` read straight from
  `PictureClause`'s `total_digits` / `scaling_leading` — never re-derive P-scaling
  with a second regex, see [../ast-models.md](../ast-models.md)),
  `flatten_record()`, `assign_columns`, `OdoControl`, `present_indexes()`,
  `VaryingLength`, `expand_condition_values()`, `condition_ranges()`,
  `condition_values_exhaustive()`, `occurs_expansion_caveats()`, `LiteralCell`,
  `InitialValueCell`, `concatenated_literal_cell()`.
- **`offsets.py`** — `LayoutItem`, `compute_record_layout()`,
  `flag_record_layout()`, `renames_layout()`, `compute_program_data_items()`.
- **`values.py`** — `ValueFactory` (works against any `CobolDataItem`, reused by
  `ProgramFixtureGenerator`).
- **`copybook.py`** — `parse_copybook_records()`, `wrap_copybook_fragment()`,
  `group_fragment_records()`, `select_record()`, `first_generatable_record()`,
  `fd_record_length()`, `procedure_code_start`, `orphan_items_warning`.
- **`src/lucille/cobol/_storage.py`** — single authority for byte widths
  (`storage_size()`, `binary_byte_length()`, `packed_byte_length()`,
  `sync_boundary`, `KNOWN_USAGES`, `FIXED_SIZE_USAGES`, `PICTURELESS_USAGES`).

```python
parse_copybook_records(source, *, filename=..., copybook_paths=None,
                       warnings=None)           -> list[CobolDataItem]
flatten_record(record, options=None)            -> list[FieldSpec]
compute_program_data_items(ast)                 -> dict  # {"items", "unresolved"}
```

## Parsing a copybook

A copybook is a DATA DIVISION fragment, so `parse_copybook_records` wraps it in
a minimal `IDENTIFICATION`/`DATA`/`PROCEDURE` skeleton before calling
`parse_cobol(..., ErrorRecoveryMode.COLLECT_ALL)`:

- **Whole program vs fragment:** if any division or `PROGRAM-ID` is present,
  parsed as-is. `wrap_copybook_fragment(source)` is the shared wrapper used by
  `data-items` and MCP (`record_layout`), returning `None` for whole programs;
  fragment line `n` maps to `n + WRAPPER_HEAD_LINES` (#536).
- **Format detection:** decided by `detect_member_fixed_format`
  ([../preprocessing/normalization.md](../preprocessing/normalization.md)). Fixed-format
  fragments blank columns 1-6 (`blank_sequence_area`) so change tags never flip
  the wrapped program to free-form; free-form fragments indent into Area B.
- **Nested `COPY`** (#592): with `copybook_paths`, wrapped text runs through
  `parse_cobol_with_expansion(..., skip_missing_copybooks=True)`; circular COPY
  (`PreprocessingError`) raises `CopybookLayoutError`. Unexpanded COPYs emit
  `"COPY X was not expanded"` warnings appended to `warnings`, propagated into
  `GeneratedDataset.caveats` and `RecordDecoder.layout_warnings` — never dropped,
  since a hole makes record lengths and framing wrong.
- **Record roots and fragment grouping:** top-level 01/77 items
  (`_top_level_items`) are record roots. A copybook with only subordinate items
  (levels 02-49, e.g. NIST `K101A.CPY`) gets a synthesised `<STEM>-RECORD` 01
  via `group_fragment_records(ast, filename)` (exported from `lucille.cobol.api`,
  shared by `parse_copybook_records`, `data-items`, and MCP so offsets agree,
  #555; `data-items` and MCP add a caveat that offsets/SYNC slack count from the
  fragment start). A source *with* an 01/77 leaves preceding subordinate items
  outside every record: `parse_copybook_records` appends `orphan_items_warning`
  and `flag_record_layout` adds one `unresolved` line per orphan item.
- **Refusing procedure fragments:** `procedure_code_start` rejects files opening
  with a paragraph/section header, statement verb, `END-` word, or statement
  continuation (`_STATEMENT_CONTINUATIONS`: `USING`/`GIVING`/`INTO`/`VARYING`)
  with `CopybookLayoutError` (`wrap_copybook_fragment` returns `None`).
- **Default record:** without `--record`, `first_generatable_record(records,
  options)` picks the first 01 flattening to >= 1 field under default options
  (no FILLER) so CSV, `--format record`, and decode land on the same 01; falls
  back to *options* only when no 01 has a named field. A named `01 R2 REDEFINES
  R1` flattens its own fields via `ignore_root_redefines=True` (#254).

## Flattening rules

| Construct | Default behaviour |
|-----------|-------------------|
| Group item | Not a column; descended through |
| `OCCURS n` | One column per occurrence, `NAME(1)`, `NAME(2)`, ... |
| `OCCURS ... DEPENDING ON` | Expanded to **maximum** bound |
| `REDEFINES` | **Excluded** (aliases covered bytes); root-level REDEFINES allowed when explicitly selected (`ignore_root_redefines=True`, #254) or via `gen-data --view` (`build_record_views` overlay, refusing `max_occurs`, `expand_occurs=False`, `include_redefines`, or overlays hiding an ODO counter) |
| `FILLER` | **Excluded** (kept under `include_filler` or `include_condition_filler` for level-88-owning FILLERs, see [fixtures.md](fixtures.md)) |
| Level 66 / 88 | Not storage; 88 VALUEs feed the parent's domain |
| `COMP-1` / `COMP-2` | No picture -> `FieldCategory.FLOAT` |
| Group `USAGE` / `SIGN` | Propagated in the parser (`propagate_group_usage_and_sign`, [../parser/data-division.md](../parser/data-division.md)); numeric-only group usage skips non-numeric PICs; SIGN lands only on signed numerics |
| `BLANK WHEN ZERO` | Carried on `FieldSpec.blank_when_zero` (zero encodes as spaces; all spaces decodes as 0; ignored on VALUE-clause cells) |

- **OCCURS ceilings (#376):** `_MAX_OCCURS_HARD_CAP = 10_000` (applied on top of
  caller `max_occurs`) and `_MAX_EXPANDED_OCCURRENCES = 100_000` across nested
  tables (`_flatten_into` threads `occurs_product` and `_occurrence_cap(product,
  weight)` using `_occurrence_weight` inside outer tables; outermost tables check
  only the per-table cap). `occurs_expansion_caveats(record, opts)` walks
  declarations and reports ceiling cuts (not caller-requested `max_occurs`) into
  `GeneratedDataset.caveats`, `ProgramLayoutIndex.unresolved`, and
  `RecordViews.caveats`.
- **PICTURE-less elementary items:** unsized items (`05 JUNK.`) are 0 bytes
  `ALPHANUMERIC` (the 9-digit fallback in `_digit_counts` applies only to
  `PICTURELESS_USAGES` via `_sized_by_usage`); flagged by
  `pictureless_field_caveats()` and `flag_record_layout` (`_flag_pictureless_elementary`).
- **Column naming:** short name by default; falls back to dotted qualified path
  only when the same name appears at multiple paths (subscripts within one
  `OCCURS` do not collide); residual duplicates get `_2`, guaranteeing unique
  headers.

## Value generation

Precedence (highest first):
1. **Level-88 condition values** — field's declared domain.
2. **`VALUE` clause** — constant for that column; figurative constants (`SPACES`,
   `LOW-VALUES`, ...) fall through to generation (`ZERO`/`ZEROS` -> `0`).
3. **Field-name heuristics (`semantic_hints`)** — whole-word matches on
   hyphen/underscore tokens (`NAME`, `CITY`, `STATE`, `ZIP`, `STREET`, `EMAIL`,
   `PHONE`, `DATE`, `TIME`, `AMT`/`BAL`/`SALARY`, `CNT`/`QTY`, `ID`/`KEY`,
   `FLAG`/`IND`, `CODE`, `DESC`); `ValueFactory._semantic_text()` delegates
   person/address heuristics to `_person_or_address_text()`.
   - Date/time text (`values._date_time_text`): width-aware shapes (Db2
     timestamp 26/19, ISO date 10, `YYYYMMDD` 8, `YYMMDD` 6, `HH:MM:SS` 8,
     `HHMMSS` 6, `HHMM` 4); `PIC A` gets no date/time hint.
   - Split date/time parts (`_date_part`, `_PART_RANGES`: `YEAR`, `MM`, `DD`,
     `HH`, ...) read their own name first, then nearest DATE/TIME ancestor group
     (`_part_context`), and honour named orders (`MMDDYY`, `DDMMYYYY`, Julian
     `YYDDD`, `MMYY` expiry via `_date_format`) for digits and text.
4. **PICTURE-driven random** — fallback (alphanumeric random capped at
   `_MAX_RANDOM_TEXT = 32` chars).

Key contracts:
- **PICTURE is the contract:** every path funnels through `_fit_text` (strips
  trailing truncation spaces, never pads) / `_format_number`.
- **Exact Decimal arithmetic:** `_format_number`, `_fit_domain_value`, and
  P-scaled draws run under `_EXACT` (100-digit Decimal context, handling 29-31
  digit fields without float64 rounding; #285). Freely drawn numbers draw exact
  `randint` whole parts and one `random()` fraction (`_FLOAT_FRACTION_DIGITS`).
  Pinned by `tests/cobol/unit/analysis/test_domains.py::TestWideNumericPrecision`.
- **Per-field RNG streams:** `ValueFactory.value_for` keeps one `random.Random`
  per `(qualified_name, subscripts)` seeded from factory state, so omitting
  FILLER/REDEFINES or capping `--max-occurs` never shifts another field's values
  between CSV and record image. `USAGE INDEX`/`POINTER` return `"0"` without
  drawing; FILLER without VALUE (or with figurative fill) returns `""` without
  drawing (`values._filler_without_content`).
- **`COMP-1`/`COMP-2`:** `_float_value` draws uniform over +/-10,000 and passes
  to `_render_float(value, single=...)` (quantises binary32 and renders to 7 / 15
  sig figs matching `decoding._decode_float`); declared float values go through
  `_fit_domain_value(..., quantize=False)` so `2.5E-07` or `-2.5E-02` are never
  rounded through integer placeholders (#551).
- **Declared values never randomly negated:** `_format_number(...,
  allow_random_sign=False)` for levels 1-2 (`test_declared_domain_values_are_never_randomly_negated`).
  `_is_signed()` also treats numeric-edited `+`/`-`/`CR`/`DB` as signed.
- **Literal text & group VALUE:** `_strip_literal_quotes` uses
  `_literals.unquote_literal()` (collapsing doubled quotes,
  `tests/cobol/regression/test_doubled_quote_literal_values.py`) and
  `_literals.typed_literal_content()`. Group `VALUE` (`_apply_group_value`,
  #552) slices literals across 1-byte DISPLAY children by byte offset (padding
  spaces / repeating `ALL`; keeping hex slices `X'..'`; interpreting digits at
  numeric DISPLAY scale; passing figuratives to all children; preserving child's
  own `VALUE`).
- **`unique_fields`:** retries up to 32 times, then uses right-built sequential
  counter (`ValueFactory._sequential`, #526). On fields with level-88 values,
  picks unused 88 values first (`values._condition_cells`), then repeats them
  with a `condition_repeats` caveat (keeping the counter fallback only when all
  88 values are unwritable like `LOW-VALUES`). Exhausted columns land in
  `ValueFactory.duplicate_columns` -> dataset caveats.

## Level-88 ranges and `VALUE ALL`

- **`VALUE ALL 'X'`:** stored by parser as `'ALL "X"'` (`ALL SPACES` for
  figuratives). `all_literal_operand()` + `fill_all_literal(value, width)` fill
  to width (`ALL "AB"` at width 5 -> `ABABA`); `expand_condition_values(raw,
  width)` expands with `spec.size` (kept as written without width in
  `data-items`).
- **`THRU` range expansion (`expand_condition_values(..., kinds=, scale=)`):**
  - `kinds=` receives `ConditionNameItem.value_kinds` (passed by `fields`,
    `offsets`, and `layout.program`): `"string"` marks quoted text ranges so
    they expand by the text rule (endpoints differing only in the last letter or
    digit expand between; different prefixes like `'01.0' THRU '02.0'` yield
    endpoints only — never read as decimals).
  - Hex ranges (`X'4141' THRU X'4144'`) return their endpoints as `LiteralCell`s
    (preserving verbatim bytes in EBCDIC).
  - Numeric/decimal ranges (`_range_values`, `_inner_range_values`) accept signs
    on either side (descending `4 THRU 2` iterates low-to-high; note parser
    limitation: signed end `-5 THRU -1` arrives without `THROUGH:` and yields
    endpoints only), step by the field's decimal `scale` in a wide `localcontext`
    (31-digit safe), round low end up and high end down to field scale (listing
    both rounded ends, never including out-of-bounds values or skipping 0), and
    past `_MAX_RANGE_EXPANSION = 64` sample evenly spaced values up to the upper
    end.
- **`condition_values_exhaustive(..., kinds=)`:** `False` for any quoted THRU
  range (collating-sequence dependent, so `IF NOT` stays unmodelled), `False`
  for `ALL <figurative>`, `True` for `ALL "X"`, and checked against parent
  decimal digits for numeric ranges.

## Byte widths and offsets

**`_storage.py`** (`storage_size()`, `binary_byte_length()`,
`packed_byte_length()`, `sync_boundary`) is the single authority shared by
`layout/fields.py`, `layout/offsets.py`, `generators/data/encoding.py`, and
`models/data_items.py::CobolDataItem.calculate_size` (resolving fixed-width
usages via `_FIXED_USAGE_BYTES`, including `USAGE INDEX` having no PIC, and
handling `SIGN IS SEPARATE` adding 1 byte).

**`compute_record_layout()` (`layout/offsets.py`)** returns `LayoutItem`s for
one record:
- **Slots (`_layout_siblings`):** contiguous `[base, redefine 1, ...]` share one
  start offset; `slot_footprint` is the max footprint across members;
  `_walk_redefines_chain()` resolves multi-hop chains cycle-guarded. Childless
  01/77 roots report their own elementary length.
- **OCCURS footprint vs `byte_length`:** `LayoutItem.byte_length` is always one
  occurrence (`one_occurrence_length`); `_layout_siblings` multiplies by
  `max_times or min_times or 1` for `member_footprint` and offset advancement.
  ODO tables reserve their maximum (#247) and flip `is_ambiguous = True` for
  later siblings, propagating `(footprint, trailing_ambiguous)` upward through
  enclosing groups.
- **Level-88s & level-77/78 guard:** record roots emit their own level-88s via
  `_condition_item()`. `_direct_data_children()` excludes level-77 and level-78
  items everywhere so a misnested 77 or a compile-time 78 constant never turns
  a preceding 05/77 elementary item into a group; `_flag_pictureless_elementary`
  also skips level 78.
- **Item order (load-bearing):** record root (and its 88s) first, then below it
  each group *after* its members (with the group's 88s right after):
  `FieldFlowAnalyzer._index_items` relies on this to separate same-named FILLER
  groups.

**`compute_program_data_items(ast)`** walks all four DATA DIVISION sections:
- Skips level-78 compile-time constants (non-storage) and resolves top-level
  01-level REDEFINES chains in-place per section.
- Recovers misnested level-77s via `_find_misnested_level_77_items()`.
- Places **level-66 RENAMES** (`renames_layout`, #563) in the immediately
  preceding record by AST declaration order (falling back to `(line, column)`
  source order via `_preceding_record`, so same-line `01 ... 66 RENAMES`
  attaches to its own record and a leading `66` stays unresolved; single operand
  inherits PIC/USAGE; THRU range is a DISPLAY group; unplaceable entries go to
  `unresolved`).
- Models **`SYNCHRONIZED` slack bytes** (`models/sync_slack.py`, ORACLE-C2):
  IBM alignment (`_storage.sync_boundary`: 2 for 1-4 digit binary, 4 for 5+ digit
  binary / `COMP-1` / `INDEX` / pointers, 8 for `COMP-2` / `POINTER-64`), slack
  placed after the preceding elementary item via cached
  `CobolDataItem.sync_slack_plan()`. Unmodelled SYNC (in/after REDEFINES or
  OCCURS, or inter-occurrence OCCURS slack) and unsupported USAGE (ORACLE-C3)
  mark affected items `offset_ambiguous: True`, enclosing groups
  `length_ambiguous: True`, and emit `unresolved` notes via
  `flag_record_layout(record, layout)` (callers using `compute_record_layout`
  directly must also run `flag_record_layout`, #488).
- **`OCCURS UNBOUNDED`** (#311) sizes at minimum (`min: 1, max: 1`) with an
  `unresolved` lower-bound note (`LayoutItem.occurs_unbounded`).
- **Partial level-88 ranges (`condition_ranges`, #361):** every 88 carries raw
  `condition_ranges: [{"from", "to"}]`, plus an `unresolved` line when
  `condition_values_exhaustive()` is False (`LayoutItem.condition_values_complete`).
- **Fixed-format test-fixture gotcha:** keep `OCCURS ... DEPENDING ON` within
  columns 8-72 (wrap `DEPENDING ON` onto a continuation line) or col 73+ drops
  it silently.

## Tests

- `tests/cobol/unit/test_copybook_data_generator.py` — flattening, categories,
  value constraints, options
- `tests/cobol/unit/generators/data/test_storage.py` — byte widths, `USAGE INDEX`,
  `SIGN IS SEPARATE`
- `tests/unit/generators/data/test_layout_offsets.py::TestComputeProgramDataItems`
  and `tests/cobol/unit/generators/data/layout/` / `values/` — layout offsets,
  level-66, flattening, `ValueFactory`
- `tests/cobol/integration/test_copybook_csv_generation.py` &
  `tests/cobol/integration/test_data_item_layout_corpus.py` — NIST/sample/shamrice
  corpora & top-level REDEFINES fan-out (`tests/cobol/samples/redefines_test.cbl`)

## See also

- [record-data.md](record-data.md) — `CopybookDataGenerator`, record-image
  encoding, `editing.py`, variable-length framing, schema emission, PII masking
- [decode-compare.md](decode-compare.md) — record views, decoding, conversion,
  compare, `select_record()`
- [program-layout.md](program-layout.md) — `ProgramLayoutIndex` (`layout/program.py`)
- [../generators.md](../generators.md) — generators routing page
- [../parser/orchestration.md](../parser/orchestration.md#configuration-classes) —
  `ErrorRecoveryMode` passed by copybook parsing
- [../ast-models.md](../ast-models.md) — `CobolDataItem` / `PictureClause` /
  `OccursClause` / `ConditionNameItem`
- `lucille.core.lines.split_source_lines` — canonical source line splitter
