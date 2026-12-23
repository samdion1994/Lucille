---
type: Module
title: Record Decoding, Conversion, and Compare
description: generators/data/ read side — record views (views.py, REDEFINES overlays, framing length), RecordDecoder (decoding.py, per-storage-class decode, framing, bad-byte reporting, FD LRECL), format conversion (convert.py), record compare (compare.py), and select_record().
tags: [generators, decode, convert, compare, record-image, redefines, views, framing, ebcdic]
timestamp: 2026-12-19T00:00:00Z
---

# Record Decoding, Conversion, and Compare

The read side of `src/lucille/cobol/generators/data/`: **bytes somebody else
wrote, plus a copybook, back into structured rows**, converted between formats,
or compared field by field against a baseline. `views.py` builds the
offset-annotated byte map, `decoding.py` (`RecordDecoder`) decodes records
through it, `convert.py` (`convert_bytes`, `ConvertFormat`, `ConversionReport`)
converts bidirectionally between `record` and `csv`/`json`/`jsonl`, and
`compare.py` (`compare_files`, `compare_records`) pairs and diffs records.
PII redaction (`decode --redact`) and masking (`convert --mask`) use
`masking.py` (canonical rules in [record-data.md#pii-masking-maskingpy](record-data.md#pii-masking-maskingpy)).
CLI: `decode`, `convert`, and `compare` ([../cli.md](../cli.md)).

## Contents

- [Record views (`views.py`)](#record-views-viewspy)
- [Decoding (`decoding.py`)](#decoding-decodingpy)
- [Framing](#framing)
- [Output shapes](#output-shapes)
- [Format conversion (`convert.py`)](#format-conversion-convertpy)
- [Record compare (`compare.py`)](#record-compare-comparepy)
- [`select_record()`](#select_record)
- [Tests](#tests)
- [See also](#see-also)

## Record views (`views.py`)

`build_record_views(record, options) -> RecordViews` normalises `options` via
`for_record_image()` so CSV defaults can never leave byte holes, and computes
every field offset as a running sum of `FieldSpec.storage_size` (identical to
`encode_record()`, verified against real encoded bytes by
`test_base_offsets_match_the_encoded_record`):

| Attribute | Meaning |
|-----------|---------|
| `RecordViews.base` | Record as declared (REDEFINES excluded); `base.length` is the record's own fixed LRECL. |
| `RecordViews.overlays` | One `_LazyOverlayView` (flattened on first read of `fields`, still `dataclasses.replace()`-compatible) per `REDEFINES` anywhere in the tree in source order, also used by `gen-data --view`. Built via `layout.flatten_overlay_view(record, substitutions={id(redefined): overlay})` with enclosing overlays included (#296), shorter overlays `FILLER`-padded so later offsets stay aligned, outside columns aligned via `_align_columns`, and any covered ODO counter tracked as a `HiddenCounter` (read from those bytes during decode and passed to `encoding_caveats` by `RecordDecoder._caveats`; `gen-data --view` refuses overlays with `hidden_counters`). `RecordView.offset` / `.overlay_length` locate the overlay itself; `fields` always start at 0. |
| `RecordViews.get(name)` | Case-insensitive lookup by full path or redefining item's short name. |
| `RecordView.fields` | Contiguous `list[PlacedField]` = `(spec, offset)`. |
| `RecordView.offset_ambiguous` | `True` on base when an ODO table exists, and on an overlay when an ODO sits before or inside it (enclosing fixed `OCCURS` does not set it). |
| `RecordViews.framing_length` | Fixed-length stride: `max(base.length, end of every widening overlay view)` (matches `data-items` when a compiler accepts a wider child REDEFINES). `RecordDecoder` frames on this; `to_dict()` reports both lengths. |
| `RecordViews.caveats` | Opens with `layout.occurs_expansion_caveats()` when expansion caps cut a table short (#376). |

`flatten_record(..., ignore_root_redefines=True)` (internal
`_flatten_into(..., ignore_own_redefines=True, redefines_label=...)`, not
inherited by recursive calls) makes an overlay flattenable while excluding nested
REDEFINES. `_scan_overlays` mirrors `layout/offsets.py`'s slot bookkeeping while
recursing into redefining children so redefinitions of redefinitions get views.

## Decoding (`decoding.py`)

Copybook parsing/wrapping/grouping (`wrap_copybook_fragment`,
`group_fragment_records`, `procedure_code_start`, `COPY` warnings) is shared with
generation — see [layout.md#parsing-a-copybook](layout.md#parsing-a-copybook).

`RecordDecoder(views, opts=None, *, record_length=None, varying=None,
layout_warnings=None)` (or `.from_copybook_source()` / `.from_copybook_file()`
with `copybook_paths=` and `source_encoding=` via `read_source` #367, or
`.from_record()`). `layout_warnings` (unexpanded COPYs, lossy copybook decode)
sit first in `DecodeResult.caveats`. `decode_file()` always opens in binary mode
(COMP data routinely contains `0x0A`).

**FD LRECL framing (#362):** every 01 under one FD shares the record area.
`copybook.fd_record_length(records, chosen, options)` returns the largest sibling
01's `framing_length` or fixed `RECORD CONTAINS n` (when larger than `chosen`,
else `None`). `from_copybook_source()` uses it as the default `record_length`
(`--record-length` overrides); `RecordDecoder.framing_length` and `layout_dict()`
(`decode --list-views`, MCP `decode_record`) report it (with `lrecl` when longer
than the layout). `CopybookDataGenerator` pads `FIXED` records to `lrecl` with
spaces (`encode_record(..., pad_to=)`) so `gen-data` and `decode` agree.

Per storage class (`decode_field`'s USAGE ladder `_decode_by_usage`, exact
inverse of `encoding.py`):

| Storage | Decoded as |
|---------|------------|
| DISPLAY text | Charset characters (ASCII via **latin-1**), trailing spaces/NULs stripped. |
| Zoned DISPLAY | One digit/byte; accepts EBCDIC sign nibbles (`A`/`C`/`E`/`F` positive, `B`/`D` negative), GnuCOBOL ASCII `0x70` zone, and transcoded `{ABC`/`}JKL` overpunches — only in the sign position. Under `SIGN IS SEPARATE`, only the sign byte carries `+`/`-` (sign zone on a digit or blank sign byte is an `error`, #360). |
| DISPLAY numeric-edited | `editing.deedit_numeric()` with `currency_signs` (#491) and `decimal_point_is_comma`; re-edits to verify exact match. All spaces under `BLANK WHEN ZERO` or all-`*` zero -> `0`. Unmodelled pictures read as plain text. |
| `COMP-3` | Two BCD nibbles/byte + final low sign nibble; non-zero high pad nibble on even digits is an `error` and omitted; `B`/`D` sign on unsigned packed is an `error` (no negation). |
| `COMP`/`COMP-4`/`BINARY`/`COMP-5` | Two's complement (big-endian except `COMP-5` uses `opts.endian`). Value exceeding PICTURE digits on `COMP`/`COMP-4`/`BINARY` is a **caveat** (`TRUNC(BIN)` vs `TRUNC(STD)`); `COMP-5` exempt. |
| `COMP-1` / `COMP-2` | IEEE 754 rendered to 7 / 15 sig figs (foreign-file COMP-1 precision noted in `caveats`). |
| `INDEX` / `POINTER` | Hex (`0x00000007`). |

- **Round-trip equality:** `_render_number()` matches
  `ValueFactory._format_number` and `values._render_float()` matches
  `_decode_float`, so `decode(encode(row)) == row` (FILLER exempt by design).
- **Bad bytes & invalid readable data (#248):** reported in `DecodedField.error`
  / `DecodedRecord.errors` / `DecodeResult.error_count` (never silently zeroed;
  failed non-text fields return `""` with the error). Also flagged: ODO counter
  outside `min..max` (table still read at clamped `_counter_value`), RDW body
  longer than the base view (`DecodedRecord.record_errors`), RDW body shorter
  than an ODO counter (`decode_record(..., missing=)`), unsigned zoned trailing
  sign zone (`"carries a sign zone, but the field is unsigned (no S)"`), and VBS
  spanned RDW segment flags (`rdw[2] & 0x03` refused in `_variable_frame`).

## Framing

- **Always frames on `base`**, whichever overlay view is decoded.
- **`trim_tables=fmt.is_variable`** is decided once from the base view's resolved
  format: under `FIXED`, ODO tables reserve all occurrences regardless of counter
  value.

| Format | Record boundary rule |
|--------|----------------------|
| `FIXED` | `record_length` override or `views.framing_length`. With `record_separator`, the separator is *verified* (#359): missing separator (not at EOF) or a separator inside non-binary bytes (`_separators_only_in_binary` on base view) adds a `record_errors` entry. |
| `VARIABLE` | 4-byte RDW (`LL LL 00 00`); RDW shorter than 4 bytes (`_rdw_error`), VBS segment flags, or RDW past EOF raises `RecordDecodingError`. |
| `VARIABLE_BARE` | ODO counters determine each record's consumed length (a short tail becomes `trailing`, `_ran_short`). With `record_separator`, layout length wins if followed by separator/EOF and internal separators fall only in binary/packed/float bytes; else falls back to `find(separator)`. |

Fields past a short record have `present=False`. A mid-field cut sets
`truncated=True` **with an `error`** (#358; text keeps read chars, non-text
becomes `""`), **except** when a file-stated end (RDW or `variable-bare`
separator) falls inside a `VaryingLength.per_record` range (`decode_record(cut_ok=True)`
via `_cut_by_design`: `truncated=True`, no error). Leftover bytes land in
`DecodeResult.trailing` (reported in caveats; `b""` when stopped by `max_records`).

## Output shapes

- **`DecodeResult.to_csv()`:** exact inverse of `GeneratedDataset.to_csv()` (same
  columns, rendering, `"\n"` terminator; `gen-data | decode` reproduces CSV byte
  for byte).
- **`DecodeResult.to_dict()`:** per-field `offset`, `length`, `hex`, `present`,
  `truncated`, `error`.
- **`decoded_hex_dump(result, opts)`:** mirrors `encoding.hex_dump()` with
  `! field: error` lines under bad fields.

## Format conversion (`convert.py`)

`convert_bytes()` (`ConvertFormat`, `ConversionReport`) converts bidirectionally
between `record` and `csv`/`json`/`jsonl` (pure stdlib; `--charset`,
`--out-charset`, `--mask`, `--report`, `--strict`):

- **Input reading:** CSV/JSON/JSONL decoded as UTF-8 (BOM ok) / UTF-16 BOM, then
  cp1252 with a caveat, else refused (`_input_text`). CSV uses `newline=""`
  (`_csv_rows`, supporting CR/LF/CRLF) and accepts `generate data`'s `--header-style
  path` (`_path_column`); JSON accepts `generate data`'s `{"rows": [...]}` and
  reads numbers with `parse_float=str` as `Decimal` (refusing booleans/lists/
  objects); JSONL splits via `split_source_lines`.
- **Column & alias resolution:** duplicate CSV headers and ambiguous column names
  are refused; precedence is exact spelling -> case-insensitive name -> unique
  alias (`_lookup_cell`). Unknown columns emit a conversion error (record still
  written without them; `--strict` refuses). Extra CSV cells on a row refuse that
  row (even without `--strict`); fewer cells emit an error and write defaults.
- **Refusals (never silent MOVE truncation):** records are refused with
  `FieldConversionError` on: text overflow (measured without padding on the
  padding side; `JUSTIFIED RIGHT` strips left) or unencodable code-page chars;
  line breaks in text for line-framed outputs (separator or ASCII; unseparated
  EBCDIC keeps them); `PIC A` non-letters; `NATIONAL` char overflow; numbers with
  non-ASCII digits, underscores (`_cell_number`), exponents (`4.11E+15`, except
  external float pictures), negative in unsigned field, excess integer/decimal
  digits (`_numeric_misfit` incl. `_binary_misfit` for binary storage bounds in
  CSV->CSV too, `_edited_misfit`, `_scaled_misfit` for P-scaled precision,
  `_float_misfit` for non-numeric/non-finite `COMP-1`/`COMP-2`, and external float
  mantissa digits via `editing.float_mantissa_digits` / `_significant_digits`);
  NaN/out-of-range ODO counters or values supplied past an ODO counter in
  variable output. Blank numeric/float cells default to zero.
- **Absent values & exit status:** missing columns/keys, `null`, or blank
  numbers/floats (skipping past-ODO occurrences via `present_indexes`) are
  tracked in `ConversionReport.absent` (`_absent_values`), written as defaults;
  `--strict` exits 1 on absent values, and `convert` always exits 1 if fewer
  records were written than read.
- **Record-to-record fidelity & output:** preserves RDW lengths (`len(rec.raw)`
  under `AUTO`), splices undecodable numeric bytes back into output via
  `_splice_kept` (`_Kept.output_offset`: as-read offset for `VARIABLE`/
  `VARIABLE_BARE`, static offset for `FIXED`), sets `EncodingOptions.map_high_values`
  only when reading text or crossing charsets (keeping EBCDIC `X'DF'` intact on
  same-charset copies), writes CSV/JSON numbers in fixed point (`format(n, "f")`,
  normalised via `_normalised_row`) with `\n` CSV lines, propagates
  `DecodedRecord.record_errors`, and notes non-space FILLER, trailing `LOW-VALUES`
  (any NUL in stripped trailing padding), or EBCDIC-looking bytes read as ASCII
  (`"try --charset ebcdic"`).

## Record compare (`compare.py`)

`compare_records()` / `compare_files()` -> `CompareResult` (`RecordDifference`,
`FieldDifference`, `CompareError`), built purely on `RecordDecoder`:

- **Pairing:** `compare_records()` dispatches to `_compare_by_key()` (when
  `key=[...]` is given, pairing on key tuple with `extra`/`missing` instead of
  shifting later records; duplicate keys pair in file order and name the first
  10 in `caveats`) or `_compare_by_position()` (positional pairing), sharing
  `_compare_pair()` and `_record_difference()`.
- **Value vs byte compare:** compares decoded values by default (`C` and `F`
  packed signs equal). `compare_bytes=True` compares raw bytes and reports
  `(unmapped bytes)` for slack past the layout (blanking ignored fields first so
  `--compare-bytes --ignore UPD-TS` stays clean). Any field with a decode error
  on either side always compares by bytes.
- **`LOW-VALUES` & truncated/absent fields:** `_same()` requires matching NUL
  byte positions in text/numeric-edited fields (FILLER exempt unless
  `compare_bytes`; text report appends `(bytes x'..' vs x'..')`, #287) and
  compares `length` before value so truncated fields of different lengths differ
  (#357). Absent fields report `None` (`(absent)`).
- **Name resolution:** validates `key` and `ignore` tokens against `RecordView`
  (catches typos on empty files; key must hit one elementary column; ignore may
  name a column, field, qualified path, or ancestor group; unknown name or
  ignored key raises `CompareError`).
- **Counts, trailing bytes, caveats:** `max_differences` caps `differences` but
  never `changed_count`/`missing_count`/`extra_count`. `trailing_differs`
  (`_trailing_differs()`, #250) marks files unequal when both have differing
  partial tails (or one-sided tail under `compare_bytes`; value compare keeps a
  one-sided tail as a caveat). `CompareResult.to_text()` ends with the shared
  `caveats_text` block ([../cli.md](../cli.md#output-format)). Currently decodes
  both files in memory.

## `select_record()`

`select_record(records, record, filename)` (`src/lucille/cobol/layout/copybook.py`,
re-exported by `generators/data/copybook.py`) picks the 01 for `--record` so
generation and decoding always agree on the same 01 (and both use
`first_generatable_record` when `--record` is omitted, see [layout.md](layout.md)).
Named 01-level REDEFINES records flatten via `ignore_root_redefines=True` on
both sides (#254).

## Tests

- `tests/cobol/unit/generators/data/test_views.py` / `test_decoding.py` /
  `test_compare.py` — views, per-storage decode, framing, compare
- `tests/cobol/unit/cli/test_decode_cli.py` / `test_compare_cli.py` — CLI flags
- `tests/cobol/unit/generators/data/test_variable_length.py` — RDW /
  `variable-bare` framing round-trips

## See also

- [../index.md](../index.md) — layer order; imports at module level
  (`tests/cobol/contracts/test_local_imports.py`)
- [layout.md](layout.md) — copybook parsing, flattening, `ValueFactory`, offsets
- [record-data.md](record-data.md) — encoder, `editing.py`, variable-length
  records, PII masking (`masking.py`)
- [../generators.md](../generators.md) — generators routing page
- [../parser/orchestration.md](../parser/orchestration.md#configuration-classes) —
  `ErrorRecoveryMode`
- [../cli.md](../cli.md) — `decode`, `convert`, `compare`, `--list-views`
- [../history/generators.md](../history/generators.md) — archived dated notes
- `lucille.core.lines.split_source_lines` — canonical source line splitter
