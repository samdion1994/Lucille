---
type: Module
title: Copybook Record Data, Encoding, Schemas, and Masking
description: generators/data/ generation side — CopybookDataGenerator and GeneratedDataset (copybook.py, dataset.py), numeric-edited formatting (editing.py), record-image encoding (encoding.py), fixed vs variable-length records (ODO trimming, FD RECORD VARYING, RDW), schema/codec emission (schema.py, _record_emitters.py), and PII masking (masking.py).
tags: [generators, copybook, test-data, csv, record-image, encoding, odo, recfm, schema, masking]
timestamp: 2026-12-19T00:00:00Z
---

# Copybook Record Data, Encoding, Schemas, and Masking

The generation half of `src/lucille/cobol/generators/data/` turns a flattened
layout ([layout.md](layout.md)) into CSV, JSON, fixed/variable binary record
images, hex dumps, target schemas/codecs, and format-preserving PII-masked
datasets. CLI: `gen-data`, `gen-schema` (`generate schema`), and `data-items`
([../cli.md](../cli.md)). The inverse direction (views, decode, convert,
compare) lives in [decode-compare.md](decode-compare.md).

```python
from lucille.cobol.generators import CopybookDataGenerator, DataGeneratorOptions

generator = CopybookDataGenerator(DataGeneratorOptions(rows=100, seed=7))
dataset = generator.generate_from_file("CUSTOMER.cpy")
dataset.write_csv("customers.csv")
```

## Contents

- [Modules and Public API](#modules-and-public-api)
- [Parsing a copybook](#parsing-a-copybook)
- [Numeric editing (`editing.py`)](#numeric-editing-editingpy)
- [Record images (`encoding.py`)](#record-images-encodingpy)
- [Fixed- and variable-length records](#fixed--and-variable-length-records)
- [Schema and codec emission (`schema.py`)](#schema-and-codec-emission-schemapy)
- [PII masking (`masking.py`)](#pii-masking-maskingpy)
- [Tests](#tests)
- [See also](#see-also)

## Modules and Public API

- **`copybook.py`** — `CopybookDataGenerator` (re-exports `parse_copybook_records`,
  `select_record`, `fd_record_length` from `lucille.cobol.layout.copybook`).
- **`dataset.py`** — `GeneratedDataset`: `.rows`, `.fields`, `.seed`, `.header`,
  `.varying`, `.declared_lengths`, `.caveats`, `.lrecl`, `.record_image_gap`;
  CSV (`to_csv`/`write_csv`/`to_dicts`), record images (`to_records`/
  `write_records`/`to_hex_dump`), and lengths (`record_length`/
  `minimum_record_length`/`record_lengths`/`is_variable_length`).
- **`editing.py`** — `edit_numeric()`, `deedit_numeric()`, `deedit_float()`,
  `is_float_picture()`, `float_mantissa_digits()`.
- **`encoding.py`** — `EncodingOptions` (`charset`, `endian`, `record_separator`,
  `record_format`, `map_high_values`), `RecordFormat` (`fixed`, `variable`,
  `variable-bare`, `auto`), `encode_rdw`, `encode_record`, `encode_field`,
  `hex_dump`, `encoding_caveats`, `RecordEncodingError`.
- **`schema.py` / `_record_emitters.py`** — `SchemaFormat`,
  `generate_schema_from_view()`, `generate_schema_from_source()`.
- **`masking.py`** — `classify_fields()`, `classify_view_fields()`,
  `classify_spec()`, `ViewCategories`, `mask_value()`, `mask_rows()`,
  `mask_record_dicts()`, `redact_decode_result()`, `set_mask_key()`,
  `digits_only_fields`, `packed_overlay_fields`.
- **`__init__.py`** — eager exports of the `generators.data` surface (including
  `IncompleteRecordImageWarning`). Most symbols are lazily re-exported from
  `lucille.cobol.generators` (see [../generators.md](../generators.md)).

```python
CopybookDataGenerator(options: DataGeneratorOptions | None)
    .generate_from_file(path, *, record=None, copybook_paths=None,
                        source_encoding=None) -> GeneratedDataset
        # reads via lucille.core.source_io.read_source (cp1252, EBCDIC; #367);
        # lossy decode becomes caveats[0]
    .generate_from_source(src, *, filename=..., record=None,
                          copybook_paths=None)  -> GeneratedDataset
    .generate_from_record(item: CobolDataItem, *, view=None) -> GeneratedDataset

encode_rdw(body_length) -> bytes        # RDW_SIZE == 4, MAX_VARIABLE_RECORD
encode_record(specs, row, opts, *, data_length=None, pad_to=None)
row_record_length(specs, row, opts=None, *, data_length=None, pad_to=None)
occurrence_count(control, cells) -> int
unresolved_odo_counters(specs) -> list[str]
```

### Parsing a copybook

Copybook wrapping, format detection, nested `COPY` warnings, fragment grouping
(`group_fragment_records`), orphan warnings, flattening, `ValueFactory`, and
byte-offset rules live in [layout.md#parsing-a-copybook](layout.md#parsing-a-copybook).
Generation-side behaviours in `generators/data/copybook.py` and `dataset.py`:

- **Numeric-over-text `REDEFINES` overlay:** for record-image generation (CSV
  keeps the base view's columns), when a REDEFINES overlay places numeric fields
  over text-only base fields, `copybook._numeric_overlay` picks the overlay tied
  to a level-88 (`_tied_condition`, matching non-generic name parts, expanding
  selector 88 values via `copybook._conditions` / `expand_condition_values`,
  preserving hex selectors as `LiteralCell`s) or else the first numeric overlay
  and records a caveat (`"generated through REC.X (REDEFINES Y)"`,
  `_record_type_note`), unless `max_occurs`, `expand_occurs=False`, or
  `include_redefines` is set.
- **Lossy record-image warning:** `generate_from_record` records
  `record_image_gap = (covered, full)` when lossy CSV options were used; record-
  image methods emit `IncompleteRecordImageWarning` (CSV never warns).
  `_record_image_gap` returns `None` (logging at debug with traceback) if either
  length cannot be measured.
- **CSV line terminator & determinism:** `to_csv()` and `write_csv()` both
  default to `_DEFAULT_LINE_TERMINATOR = "\n"` (never RFC 4180 `"\r\n"` unless
  requested) so stdout and `-o` write identical bytes. Unseeded runs draw and
  store `GeneratedDataset.seed`.

## Numeric editing (`editing.py`)

CSVs carry the logical numeric value; record images carry the edited bytes a
`MOVE` writes:

- `edit_numeric()` implements IBM editing (`Z`/`*` suppression, floating
  `$`/`+`/`-`, fixed `+`/`-`/`CR`/`DB`/`$`, `B`/`0`/`/`/`,` insertion,
  `currency_signs=` from `SPECIAL-NAMES. CURRENCY SIGN` #491,
  `decimal_point_is_comma=True` swapping `,`/`.`), with `_edit_digits()`
  rendering through `_DigitEditor` and `_fixed_insertion_text()`.
- All-`*` zero fills *every* non-decimal position with `*`, including fixed sign
  and `CR`/`DB` (`***.**CR` -> `***.****`). Floating `+`/`-` may occupy an
  insertion position inside its string (`PIC +++,+++` on `-514` -> `   -514`),
  which `deedit_numeric()` parses too.
- `deedit_numeric()` (delegating layout parsing to `_deedit_layout()` /
  `_deedit_digit_chunk()`) validates strictly by re-editing the parsed value and
  requiring byte equality with the input, rejecting stray chars or spaces in `9`
  positions (#587).
- `float_mantissa_digits(picture, decimal_point_is_comma=...)` returns the
  mantissa digit width of an external floating-point picture (or `None`).
- Verified against GnuCOBOL 3 and IBM LRM worked examples in
  `tests/cobol/unit/generators/data/test_editing.py`.

## Record images (`encoding.py`)

`DataGeneratorOptions.for_record_image()` enables FILLER, drops REDEFINES, and
expands OCCURS without cap (`gen-data --format record|hex` applies it and notes
overrides on stderr). FILLER encodes as spaces/zeros unless given a `VALUE`
(figuratives `SPACES`/`LOW-VALUES`/`HIGH-VALUES`/`NULL` fill via `_filler_fill()`).
`encode_field()` delegates DISPLAY fields to `_encode_display_field()`, and
`encoding_caveats()` splits its checks across `_storage_caveats()`,
`_representation_caveats()`, and `_record_length_caveats()`.

| Storage | Bytes written |
|---------|---------------|
| DISPLAY text / alphanumeric-edited | Left-justified, space-padded (ASCII encoded as **Latin-1** so `É` round-trips), truncated; `JUSTIFIED RIGHT` mirrors on the left. |
| DISPLAY numeric-edited | `editing.edit_numeric()` form; unmodelled pictures write CSV text + `encoding_caveats()` note. |
| DISPLAY numeric (zoned) | One byte/digit; overpunched sign (`C`/`D` in EBCDIC, `0x40` zone in ASCII matching GnuCOBOL; `{ABC`/`}JKL` never written) or `+`/`-` byte under `SIGN IS SEPARATE`. |
| `COMP-3` / `PACKED-DECIMAL` | Two BCD nibbles/byte; sign nibble `C`/`D` signed, `F` unsigned. |
| `COMP` / `COMP-4` / `BINARY` | Two's complement, **always big-endian**. |
| `COMP-5` / `COMP-1` / `COMP-2` / `FLOAT-SHORT` / `FLOAT-LONG` | Native binary (`COMP-5`) or IEEE 754 binary32/64 (#524) using `EncodingOptions.resolved_endian` (`Endian.AUTO` -> `BIG` for EBCDIC, host order for ASCII). `_encode_float` refuses non-numeric/non-finite cells with `RecordEncodingError` (blank still writes 0.0). |
| `INDEX` / `POINTER` | Binary zeros. |
| `FLOAT-EXTENDED`, `BINARY-CHAR\|SHORT\|LONG\|DOUBLE`, unknown `USAGE` | Sized by `FIXED_SIZE_USAGES` (or DISPLAY width if unknown), written as binary zeros + `encoding_caveats()` note (#524). |
| `PIC N` (`NATIONAL`), `PIC U(n)` (UTF-8), `PIC G` / `DISPLAY-1` (DBCS) | Single-byte charset text space-padded to exact storage width (`2*n`, `4*n`, `2*n`; `PIC U BYTE-LENGTH n` is `n` bytes, #554) + separate caveats in `encoding_caveats()` (#321). |

Key encoding invariants:
- **`VALUE` ignores `JUSTIFIED` and `BLANK WHEN ZERO`** (#558): initial values
  carry `layout.InitialValueCell` (or `LiteralCell.initial_value=True`);
  `encode_field` checks `is_initial_value()`. Generated and level-88 cells still
  justify/blank.
- **Hex literals (`LiteralCell`, #319) & `HIGH-VALUES`:** hex literals write
  `.data` verbatim without charset re-encoding; mixed concatenations
  (`VALUE 'AB' & X'0102'`, #479) carry `text_runs` written via
  `encoding.literal_cell_bytes()`. `VALUE ALL X'FF'` repeats the literal bytes
  (`value_clause_hex_bytes`). `EncodingOptions.map_high_values` (default `False`;
  set by `convert` when crossing charsets or reading text) maps `HIGH-VALUES`
  across code pages via `_EBCDIC_HIGH_VALUE` / `_ASCII_HIGH_VALUE` so `X'FF'`
  stays `X'FF'`.
- **Overflow & precision:** zoned/packed truncate high-order digits and excess
  decimals (`ROUND_DOWN`) in exact Decimal context (31-digit safe; `1E5000`
  raises `RecordEncodingError`, #80). Binary raises `RecordEncodingError` if the
  value does not fit its byte width. GnuCOBOL can land 1 ULP off on decimal
  `COMP-2` literals; our encoder writes the true nearest IEEE double.
- **`--format hex` & EBCDIC newline:** hex dump prints offset, length, name,
  PIC, USAGE, value, and bytes (plus `(RDW)` at offset 0 for variable records and
  `(FD LRECL slack)` when padded). `--record-separator newline` writes `X'15'` in
  EBCDIC (`data._newline`).
- **`SYNCHRONIZED` slack:** modelled within a record as FILLER `FieldSpec`s;
  unmodelled SYNC (`sync_unmodelled`) emits an `encoding_caveats()` note.

## Fixed- and variable-length records

Two independent mechanisms vary record length: (1) **`OCCURS ... DEPENDING ON`**
inside the record (`OdoControl` / `present_indexes()`), and (2) **`FD ... RECORD
VARYING FROM min TO max DEPENDING ON item`** (`VaryingLength`).
`EncodingOptions.record_format` (`--record-format`):

| Value | Records | Framing |
|-------|---------|---------|
| `fixed` (default) | Full length (every occurrence written, no cut) | None |
| `variable` | Trimmed to ODO count / cut to declared length | 4-byte big-endian RDW (`LL LL 00 00`, incl. RDW; > `MAX_VARIABLE_RECORD` 0xFFFF raises `RecordEncodingError`) |
| `variable-bare` | Same trimmed/cut body | None |
| `auto` | `variable` if record varies by either mechanism, else `fixed` | Follows resolved format |

Passing `--record-varying` alone implies `auto` (explicit `--record-format fixed`
still wins).

- **ODO trimming:** `FieldSpec.odo_controls` (outermost first) records counter
  name, subscript index, and flattened `max_times`. `_link_odo_counters` stamps
  `spec.odo_counter_bounds` (including tables in sibling 01s or FILLER-only
  tables via `_sibling_odo_bounds`), so `ValueFactory` draws uniformly across the
  table's bounds. `present_indexes(specs, row)` resolves counters by enclosing
  subscripts (complex ODO), falling back to bare name for outer counters;
  `occurrence_count` treats non-numeric/blank/`Infinity` or external counters
  (`unresolved_odo_counters`) as full-length with a caveat.
- **FD `RECORD VARYING` (`VaryingLength`):** `from_fd_clauses()` reads FD
  `record` metadata (`FROM` optional, #402); explicit `record_varying` overrides.
  Only `DEPENDING ON` (or explicit `record_varying`) draws per-row lengths
  (`per_record=True`, drawn after rows into `declared_lengths` for seed
  stability; `encode_record(..., data_length=N)` cuts mid-field, shown in hex
  dump as `(cut N/M bytes)` / `(past record length)`, and updates the `DEPENDING
  ON` item if inside the record). `RECORD CONTAINS min TO max` without `DEPENDING
  ON` uses `VaryingLength.file_range()` (`per_record=False`: `AUTO` resolves
  variable, records stay full length, #320). `VaryingLength.build(..., caveats=)`
  clamps `maximum` to record length and records caveats whenever bounds clamp or
  collapse (#274). If both ODO and FD varying exist, ODO wins (enforced in
  generator, `_effective_data_length()`, and `minimum_record_length()`) with a
  caveat. `RecordDecoder.from_record()` resolves `varying` identically so
  `decode --record-format auto` reads `gen-data --record-format auto`.

## Schema and codec emission (`schema.py`)

`schema.py` + `_record_emitters.py` (`SchemaFormat`, `generate_schema_from_view`,
`generate_schema_from_source`, CLI `generate schema` / `gen-schema`) emit from a
`RecordView`:

- **Formats:** JSON Schema Draft 2020-12 (`x-cobol`, `condition_values`, native
  `COMP-5` bounds, `stored_digits` trailing-`P` bounds, optional `pii_category`
  via `pii.classify_in_group`), Avro `.avsc`, Protobuf `proto3`, SQL `CREATE
  TABLE` DDL, self-contained Python `@dataclass` codecs (private import aliases;
  `_encode_text` raises `ValueError` on overflow instead of truncating; `latin-1`
  for non-EBCDIC), and Java `record` codecs (fully-qualified JDK types, reserving
  `java`; `ISO-8859-1` for non-EBCDIC).
- **Contracts:** fixed-offset Python/Java codecs refuse `offset_ambiguous` ODO
  and `sync_unmodelled` views. Supports surrogate-safe `NATIONAL` UTF-16BE,
  space-only `JUSTIFIED RIGHT`, `BLANK WHEN ZERO`, trailing-`P`, signed zoned,
  endianness propagation, and collision/reserved-safe identifiers. SQL/Avro/
  Protobuf integer types are chosen from each field's true integer bounds so
  unsigned `COMP-5` widens safely (`PIC 9(4)` -> SQL `INTEGER` / Avro `int` /
  Protobuf `int32`; `PIC 9(9)` -> `BIGINT` / `long` / `int64`).

## PII masking (`masking.py`)

Canonical masking engine backing `gen-data --mask`, `decode --redact`, `convert
--mask`, `lu testdata --mask`, and `lu mock app init --mask-pii`:

- **Classification:** uses `analysis/pii.classify_field` and `classify_in_group`
  (`masking.classify_spec`), detecting `CVV`/`CVC` (`CD` -> `CODE`),
  `EFT-ACCOUNT-ID`/`EFT-ACCT-*`, `GOVT-ISSUED-ID`/`GOVERNMENT-ID`,
  `EMBOSSED-NAME`, and expiry tokens (`_EXPIRY_TOKENS`, plus ancestor expiry
  groups via `_is_expiry`). `classify_view_fields` resolves case-insensitive
  aliases, propagates sensitive byte spans across `REDEFINES` views (including
  overlapping `FILLER` padding for redaction), and returns `ViewCategories`
  whose `.parts` marks fields that hold part of a split SSN/card/phone (either
  under a matching PII group or overlaid by a REDEFINES split/wider view).
  `mask_rows(..., categories=)` accepts precomputed cross-view categories.
- **Keying:** `LUCILLE_MASK_KEY` env var wins; else `set_mask_key(key)` (exported
  from `lucille.cobol.api`, seeded by `lu testdata --mask`); else random per run.
- **Format-preserving stand-ins (ASCII digits only, `_DIGITS` / `_all_digits`):**
  - **SSN / phone / card:** read ASCII digits (stripping leading zeros before
    hashing) and apply a keyed one-to-one Feistel permutation (`_permute`) so
    distinct values never collide (`_keyed_stand_in`). Phones preserve
    significant-digit width `max(10, digits)` (dashes only for 10 digits; wider
    fields cycle-walk until first digit is nonzero so widths never collide).
    Cards of >= 12 digits use HMAC/keyed permutation (up to 16 digits after `*`
    in wider text, left-aligned, preserving dashes only when value holds digits/
    blanks/`-./` alone, preserving Luhn validity *and* invalidity via cycle
    walking in `_card_stand_in`). Emails use base-36 local parts on a reserved
    domain.
  - **Split parts & REDEFINES overlays:** one-digit parts use a keyed 0-9
    rotation; multi-digit split parts (`split_part=True`) permute digits one to
    one (including `X(n)` overlays over numeric REDEFINES: `how == "digits+part"`
    in `mask_record_dicts`). `digits_only_fields` uses the keyed SSN/phone/card
    stand-in's digits when they fit (so text and numeric REDEFINES overlays agree;
    constant fallback masks fall back to value-dependent digit hash).
    `packed_overlay_fields` / `_packed_mask` writes valid packed bytes into text
    fields overlaid by `COMP-3` (record output only; CSV/JSON stay text).
  - **Dates & expiry:** DOB keeps shape (`MM/DD/YYYY`, `MMDDYYYY`, `YYMMDD`,
    Julian) -> `1900-01-01`; expiry -> `2099-12-31` (`YYYYMM` for 6 digits,
    `MMYY` for 4 via `_date_shape(expiry=True)`); split DOB/expiry parts get
    their stand-in part (`_date_part_stand_in`).
  - **Redaction (`redact_decode_result`):** zeroes redacted byte slices in both
    `DecodedField.raw` and `DecodedRecord.raw` and sanitizes error diagnostics.

## Tests

- `tests/cobol/unit/cli/test_gen_data_cli.py` — `gen-data` flags, `--format
  record|hex`, `--charset`, `--record-format` RDW chain
- `tests/cobol/unit/generators/data/test_encoding.py` — every storage class
  (module docstring holds the GnuCOBOL ground-truth probe)
- `tests/cobol/unit/generators/data/test_editing.py` — GnuCOBOL 3 + IBM LRM
  editing tables and round-trips
- `tests/cobol/unit/generators/data/test_variable_length.py` — ODO trimming,
  `EMPVL` FD `RECORD VARYING`, RDW framing, full-count fixed/variable equivalence
- `tests/cobol/contracts/test_copybook_data_generator_contract.py` — API surface
  and reproducibility

## See also

- [layout.md](layout.md) — copybook parsing, flattening, `ValueFactory`, offsets
- [decode-compare.md](decode-compare.md) — record views, decoding, conversion,
  compare
- [fixtures.md](fixtures.md) — `ProgramFixtureGenerator` and `FixtureBundle`
- [../generators.md](../generators.md) — generators routing page
- [../cli.md](../cli.md) — `gen-data`, `gen-schema`, `data-items`
- [../history/generators.md](../history/generators.md) — archived dated notes
