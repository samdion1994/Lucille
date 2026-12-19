---
type: Module
title: Record Decoding and Compare
description: generators/data/ read side — record views (views.py, REDEFINES overlays, framing length), RecordDecoder (decoding.py, per-storage-class decode, framing, bad-byte reporting, FD LRECL), record compare (compare.py, key pairing, field-by-field diff) and select_record().
tags: [generators, decode, compare, record-image, redefines, views, framing, ebcdic]
timestamp: 2026-11-24T00:00:00Z
---

# Record Decoding and Compare

The other direction from [record-data.md](record-data.md): **bytes somebody
else wrote, plus a copybook, back into a table** ("open this VSAM extract /
EBCDIC flat file with this copybook and show me the records"), then two such
files compared field by field. `views.py` builds the offset-annotated byte map,
`decoding.py` (`RecordDecoder`) reads records through it, `compare.py`
(`compare_files`) pairs and diffs them, `convert.py` (`convert_bytes`, `ConvertFormat`, `ConversionReport`) provides bidirectional `record` <-> `csv`/`json`/`jsonl` conversion (pure stdlib, with `--charset`/`--out-charset`, `--mask`, `--report`, `--strict`, canonicalizing input field aliases before masking/serialization, splitting JSONL via `split_source_lines`, preserving RDW body lengths via `len(rec.raw)` under `AUTO`, propagating `DecodedRecord.record_errors`, propagating PII spans across `REDEFINES` views, and sanitizing diagnostics for masked PII fields; a zoned, packed, binary, or numeric-edited cell that is not an ASCII number, is negative in an unsigned field, loses precision in P-scaled positions (`_scaled_misfit`), has more digits before the point than the PICTURE (binary: only what its bytes cannot hold) or more decimal places is a `FieldConversionError` and its record is not written, `_numeric_misfit` / `_edited_misfit`, where `encode_record` alone would follow a MOVE and store another number; a blank cell is zero; the digits are read off the cell, so `1E101` and a 30-digit fraction are caught), and `masking.py` (`redact_decode_result`, `mask_record_dicts`, `classify_view_fields`) backs `decode --redact` (zeroing redacted byte slices in both `DecodedField.raw` and `DecodedRecord.raw`, including overlapping `REDEFINES` `FILLER` padding) and `convert --mask`; `mask_rows` takes an optional `categories` mapping so a caller can mask the fields `classify_view_fields` found across views. CLI: `decode`, `convert`, and `compare` ([cli.md](../cli.md)). Start with [Record views](#record-views).

## Contents

- [Record views](#record-views)
- [Decoding](#decoding)
- [Framing](#framing)
- [Output shapes](#output-shapes)
- [Record compare](#record-compare)
- [`select_record()`](#select_record)
- [Tests](#tests)
- [See also](#see-also)

## Record views

Everywhere else a layout is a flat `list[FieldSpec]` whose widths,
concatenated, are the record. That is all an encoder needs, because it is
writing the bytes and therefore knows where it is. A decoder needs two more
things:

* **Where each field starts.** A running sum of `FieldSpec.storage_size` —
  the same arithmetic `encode_record()` performs implicitly when it
  concatenates. Computing offsets from the same widths is *the* invariant
  here: a decoded offset and an encoded byte position cannot drift, because
  neither has its own copy of the arithmetic. `test_views.py`'s
  `test_base_offsets_match_the_encoded_record` checks that against real
  encoded bytes rather than a second hand-written offset table.
* **Which layout the bytes are being read through.** `REDEFINES` means one
  run of bytes has several meanings and only the program knows which applies
  to the record in front of you. A generator can duck that (it picks one and
  writes it — `include_redefines=False`); a decoder cannot.

So `build_record_views(record, options) -> RecordViews`:

| | |
|---|---|
| `RecordViews.base` | the record as declared, redefinitions excluded. Its `length` is the record's own length — the LRECL of a fixed-length file |
| `RecordViews.overlays` | (also what `gen-data --view` / `generate_from_record(view=)` generates through, refusing an overlay that has `hidden_counters`) one `RecordView` per `REDEFINES` item anywhere in the tree, in source order. Each is the **whole record with that overlay swapped in** for the item it redefines (`layout.flatten_overlay_view(record, substitutions={id(redefined): overlay})`), plus every enclosing overlay for a nested one (see #296). So an overlay inside `OCCURS` is read at every occurrence (`T-ALT(1)`, `T-ALT(2)`), and `compare --view X --key K` works for a key outside the redefined area. A shorter overlay is padded with a `FILLER` so later fields keep their offsets. Fields outside the overlay keep the base view's column names (`_align_columns`). An overlay that covers a table's `DEPENDING ON` counter records it as a `HiddenCounter` (also returned by `flatten_overlay_view`), and `decode_record` reads the counter from those bytes when it reaches the overlay. Overlay views are `_LazyOverlayView`s, flattened on first read of `fields`, so a decode through one view does not pay for all of them. A lazy view still takes `RecordView`'s own fields as constructor arguments, so `dataclasses.replace()` works on it. `RecordDecoder._caveats` passes the hidden counters to `encoding_caveats` too, so a covered counter is not reported as missing from the record. `RecordView.offset` is where the overlay itself starts (first occurrence) and `overlay_length` its own span; the fields always start at 0 |
| `RecordViews.get(name)` | by full name (`CUST-REC.ADDR-OVERSEAS`) or the redefining item's own short name (`ADDR-OVERSEAS`), case-insensitively — a user reading the copybook has the short one in front of them |
| `RecordView.fields` | `list[PlacedField]` = `(spec, offset)`, contiguous: `placed[n].offset + placed[n].length == placed[n+1].offset` |
| `RecordView.offset_ambiguous` | base view: the record has an `OCCURS ... DEPENDING ON` table, so its offsets are a maximum-length guess (the fields `data-items` reports as `byte_offset: null`); overlay: one sits before or inside the overlay, so its static offset holds only for a full-length record (the decoder resolves offsets per record). An enclosing fixed `OCCURS` does not set it |
| `RecordViews.framing_length` | the stride a fixed-length file is actually cut at: `max(base.length, end of every widening overlay view)` — for `A X(4)` / `A-R REDEFINES A X(8)` / `B X(2)` that is 10, matching `data-items` (B at 8). Equal to `base.length` for every conforming layout, and larger only for a `REDEFINES` wider than what it redefines — which COBOL forbids below level 01 but compilers accept, growing the record. `RecordDecoder` frames on this; framing on `base.length` shreds every record after the first. `to_dict()` reports **both** numbers, so a consumer never frames on a number the decoder does not use |

`options` are normalised through `for_record_image()` inside
`build_record_views`, so passing CSV-shaped generation options cannot
silently produce a byte map with holes in it.

**`flatten_record(..., ignore_root_redefines=True)`** is what makes an overlay
flattenable: ordinarily a record that itself carries `REDEFINES` flattens to
*nothing*, which is right for generation and useless for decoding. Only the
root's own clause is exempted — a `REDEFINES` nested inside the subtree still
excludes its fields, so a view stays a contiguous run of bytes. Internally:
`_flatten_into(..., ignore_own_redefines=True, redefines_label=...)`, neither
of which is inherited by the recursive calls; `redefines_label` still reaches
every spec's `FieldSpec.redefines` so a field says which redefinition it
belongs to.

The overlay scan (`_scan_overlays`) mirrors `layout_offsets._layout_siblings`'
slot bookkeeping (a run of mutually-redefining siblings shares one slot; the
slot's footprint is its widest member) but emits placed `FieldSpec`s and
recurses *into* redefining children, so a redefinition of a redefinition gets
its own view. Each member's footprint is the sum of `storage_size` over the child's
flattened `FieldSpec`s, i.e. the same widths again rather than a parallel
size model.

## Decoding

(A bare copybook is wrapped in a program skeleton before parsing, see
[record-data.md](record-data.md#parsing-a-copybook); `data-items` and the
MCP server wrap the same way through `wrap_copybook_fragment`, #536, and
group a fragment with no 01 under the same `<STEM>-RECORD` through
`group_fragment_records`, #555; the
fragment's format comes from the same detector copybook expansion uses, and its
columns are read with the shared column helpers
([preprocessing.md](../preprocessing.md#column-helpers)). A
member of PROCEDURE DIVISION code -- including one that opens with the tail
of a statement, `USING WS-A WS-B.` -- is refused rather than wrapped, see
`procedure_code_start` there.)

`RecordDecoder(views, opts=None, *, record_length=None, varying=None,
layout_warnings=None)`, or `.from_copybook_source()` / `.from_copybook_file()`
(both take `copybook_paths=` to expand a `COPY` in the layout; see
[record-data.md](record-data.md#parsing-a-copybook)) / `.from_record()`.
`layout_warnings` names each `COPY` left unexpanded, and is the first entry
of every `DecodeResult.caveats` (and so of compare's); the CLI prints them
once as `warning:` and skips them in decode's `note:` loop.
`.from_copybook_file()` reads the member with `lucille.core.source_io.read_source`
(cp1252, binary EBCDIC records detected, as the parser reads it; #367), or
as `source_encoding=` (decode's and compare's `--encoding`) names; a
lossy decode is put first in `layout_warnings`. `CompareResult.to_text()` ends with the shared caveats block (`caveats_text`, [cli.md](../cli.md#output-format)) instead of `note:` lines after the summary.
`RecordViews.caveats` (also in every `DecodeResult.caveats`) opens with
`layout.occurs_expansion_caveats()`: a table the expansion caps cut short
leaves the view shorter than the real record, so every offset after it is
wrong for a real file (#376).
`decode_bytes(data, view=..., max_records=..., skip=...) -> DecodeResult`;
`decode_file(path, ...)` is the same in binary mode (a COMP field routinely
contains 0x0A, which a text-mode read would translate).

**Fixed framing of a whole program is the FD's LRECL, not the chosen 01's
length** (see #362). Every 01 under one FD shares the record area, so a
RECFM=F file of that FD holds LRECL-byte records whichever 01 `--record`
picks. `copybook.fd_record_length(records, chosen, options)` returns that
LRECL — the largest sibling 01's `framing_length`, or the FD's fixed `RECORD
CONTAINS n` when that is larger (a smaller one does not shrink the area, so
every 01 of one FD gets the same LRECL) — or `None` when it is not longer
than `chosen` (no FD/SD, a bare copybook, or `chosen` is the longest).
`from_copybook_source()` uses it as the default `record_length`
(`--record-length` still overrides; `from_record()` alone has no siblings to
look at). `RecordDecoder.framing_length` is the stride actually used
(`record_length or views.framing_length`), and `layout_dict()` -- what
`decode --list-views` prints -- reports it as `framing_length` plus an `lrecl`
key when it is longer than the layout; MCP `decode_record` reports the same
number (2026-11-12: both said the 01's own 2 bytes while the file was cut at
28). `CopybookDataGenerator.generate_from_source()` stores the same
number as `GeneratedDataset.lrecl`, and under `RecordFormat.FIXED`
`to_records()` / `record_lengths()` / `to_hex_dump()` pad each record out to
it with the charset's space (`encode_record(..., pad_to=)`), the dump showing
an `(FD LRECL slack)` row — so `gen-data --record HDR-REC --format record`
writes the file `decode --record HDR-REC` reads. Variable formats are not
padded. Framing a 16-byte-LRECL file at a 9-byte header's length shreds every
record after the first — silently, with an all-text layout and a file length
divisible by both sizes.

Per storage class, each the exact inverse of `encoding.py`'s encoder and
dispatched on the same `USAGE`-then-category ladder (a numeric-edited field
is de-edited with the field's own `currency_signs`, as the encoder edits it,
#491):

| Storage | Read back as |
|---|---|
| DISPLAY text | the charset's characters (ASCII decoded as **latin-1**, so a byte the encoder could not have written is still shown), trailing spaces/NULs stripped |
| zoned DISPLAY | one digit per byte, sign overpunched or `SIGN IS SEPARATE`. Under `SEPARATE` only the sign byte carries the sign and it must be `+` or `-`: every digit is unsigned, so a sign zone on one is an `error` (never a negation), and a blank sign byte is an `error` too (see #360: x'F1F2D34E' must not read `-123` clean, nor x'F1F2F340' `123`) |
| DISPLAY numeric-edited | `editing.py`'s `deedit_numeric()`: digits and sign read off the edited form (`$1,234.56` → `1234.56`, `38848DB` → `-38848`), a suppressed position (space, `*`, floating symbol) as zero, then the value is re-edited and must equal the bytes exactly or the field is an `error` shown as read. All spaces under `BLANK WHEN ZERO` reads as zero; an all-`*` zero (`***.****` for `***.**CR`) reads as zero. A picture `edit_numeric` does not model reads as plain text |
| `COMP-3` | two BCD nibbles per byte, sign in the final low nibble. With an even digit count the first byte's high nibble is pad, not a digit: a non-zero pad is an `error` and is left out of the value (read as a digit, `S9(2)V99` x'12345C' would decode as `123.45`, more digits than the PICTURE holds) |
| `COMP`/`COMP-4`/`COMP-5` | two's-complement, big-endian except COMP-5 which follows `EncodingOptions.endian` |
| `COMP-1`/`COMP-2` | IEEE 754, rendered to 7 / 15 significant digits |
| `INDEX`/`POINTER` | **hex** (`0x00000007`) — a compiler-managed occurrence number and an address mean nothing in a file another run wrote |

**Numbers render exactly as `ValueFactory._format_number` renders them** (no
leading zeros, the field's own `decimal_digits` places, a leading `-` only on
a non-zero negative) — `_render_number()` exists solely to keep that
equality, which is what makes `decode(encode(row)) == row` a property the
suite can assert rather than a hope. **Floats are held to the same equality**
by `values._render_float()`, which quantises a drawn value through the
field's own storage and renders it to the digit count the decoder uses: a
COMP-1 value drawn to four decimals over ±10,000 needs nine significant
digits and binary32 holds about seven (`-9419.8954` would read back
`-9419.896`), and the decoder's `%g` drops a trailing zero `%.4f` would add
to a COMP-2 (`-7960.5120` vs `-7960.512`). One column is exempt **by
construction**: `FILLER` comes back empty because `encode_field()`
deliberately writes spaces there rather than the generated cell.

The decoder's COMP-1 caveat (`result.caveats`) is about a *foreign* file: an
arbitrary binary32 written by some other program carries more than the seven
digits shown. It says nothing about a value this generator wrote, which is a
fixed point of the round trip.

**Sign conventions are read more widely than they are written.** The encoder
writes one convention per charset; real files carry several, so `_zoned_digit`
accepts every EBCDIC sign nibble (`A`/`C`/`E`/`F` positive, `B`/`D`
negative), GnuCOBOL's ASCII zone (0x70), *and* the `{ABC…`/`}JKL…`
overpunches an EBCDIC file picks up when a transfer transcodes it. That last
one is deliberately never *written* by `encoding.py` (no compiler here to
verify it against) but a decoder that choked on it would be useless on half
the files in the wild. A sign is only honoured **in the position the encoder
would have put one** — a `D` zone mid-field is a corrupt digit, not a
negative number, and calling it a sign would flip a value that is merely
unreadable.

**Bad bytes are reported, not zeroed.** `DecodedField.error` names the
problem and the value is best-effort; `DecodedRecord.errors` and
`DecodeResult.error_count` roll them up. A copybook applied to the wrong file
shows up as a wall of these, which is the single most useful thing the
module can say (`test_the_wrong_copybook_shows_up_as_a_wall_of_errors`).

Invalid data that is still *readable* counts too (see #248):

* an `OCCURS ... DEPENDING ON` counter outside its table's `min..max` is an
  error on the counter (`DEPENDING ON value 7 outside 2..5`); the table is
  still read at the clamped count (`_counter_value`), the best guess at where
  the following fields are;
* an RDW-framed record whose body holds bytes past the last field the base
  view reads gets a record-level error in `DecodedRecord.record_errors`
  (rolled into `errors`, `to_dict()["errors"]`, `error_count`, and a `!` line
  in the hex pane), so those bytes never vanish with `trailing == b""`;
* a `B`/`D` sign nibble on an **unsigned** packed field is an error and does
  not negate, mirroring the zoned decoder's sign-zone rule;
* a `COMP`/`COMP-4`/`BINARY` value with more digits than its PICTURE (65535
  in `PIC 9(4) COMP`) is a **caveat**, not an error: legal under
  `TRUNC(BIN)`, invalid under `TRUNC(STD)`, and the decoder has no TRUNC
  option. `COMP-5` is exempt (native binary, its whole width is legal).

## Framing

* **Framing always uses the `base` view**, whichever view the caller reads
  through: where a record ends is a property of the *file*, not of the
  overlay somebody chose. A 200-byte record read through a 20-byte
  redefinition is still 200 bytes; framing on the overlay would walk the
  file at the wrong stride.
* **`trim_tables` is decided by the record format, not by the counter.**
  Under `RecordFormat.FIXED` an ODO table reserves all of its occurrences
  whatever the counter says, so trimming would skip bytes that *are* in the
  record and mis-align every field after the table (silent garbage from the
  table onward). `decode_bytes` resolves the format once from the base view
  and passes `trim_tables=fmt.is_variable` to `decode_record`.

| Format | How the next record is found |
|---|---|
| `FIXED` | `record_length` override, else `base.length`. With a `record_separator` set, the separator is *checked*, not just skipped (see #359): a record not followed by it (and not at end of data), or one with a separator inside non-binary bytes (`_separators_only_in_binary`, judged on the base view), gets a `record_errors` entry, so lines that are not LRECL bytes long never decode silently misframed |
| `VARIABLE` | the 4-byte RDW; an RDW longer than the file raises `RecordDecodingError` rather than being guessed at |
| `VARIABLE_BARE` | the layout's own ODO counters — decoding consumes exactly what this record holds, so the next starts where this stopped. A tail shorter than the record its own counters describe is `trailing`, not one more truncated row (`_ran_short`, as RECFM=F does). With a `record_separator` set, the layout still frames first (a `0x0A` inside COMP/COMP-3 data must not split the record); the layout's length is taken when a separator or end-of-data follows it and every separator inside it falls in binary/packed/float bytes, else it falls back to `find(separator)` (text lines shorter than the layout) |

`EncodingOptions.record_separator` is consumed after each record when it is
actually there. Fields past the end of a short record come back
`present=False` (the column stays, so a table has the same shape for every
row); a record cut mid-field comes back `truncated=True` **with an `error`**
(`"3 of 4 bytes: record ends inside the field"`, see #358), so it counts in
`error_count` and fails `decode --strict`: text keeps the characters that
were there, every other value is `""` (three of `PIC 9(4)`'s digits, `001`,
are not the value `1`). The one exemption is a record whose end the file
states — an RDW, or a `variable-bare` record separator — read through a
per-record range (`VaryingLength.per_record`: `RECORD VARYING ... DEPENDING
ON`, or an explicit `record_varying`) with its body length inside `n..m`: it
ends mid-field by design (`decode_record(cut_ok=True)`, via
`RecordDecoder._cut_by_design`), still flagged `truncated`, no error. A range
without `DEPENDING ON` bounds the file, not each record, so a cut there is
still an error. Bytes left after the last whole record are
`DecodeResult.trailing` — never dropped silently, because a tail that is not
a whole record almost always means the record length is wrong.
`max_records`/`skip` page a large file, and a run stopped by `max_records`
reports `trailing == b""` rather than calling the rest of the file a broken
tail.

## Output shapes

* `DecodeResult.to_csv()` — the exact inverse of `GeneratedDataset.to_csv()`:
  same column names, same value rendering, same `"\n"` terminator. The CLI
  test asserts `gen-data | decode` reproduces the generated CSV byte for byte.
  The same seed also gives the same values whether the CSV or the record
  image is generated: every field draws from its own stream (see
  [record-data.md](record-data.md)), so FILLER, REDEFINES and a
  `--max-occurs` cap change no other field's values.
* `DecodeResult.to_dict()` — every field's `offset`, `length`, `hex`,
  `present`, `truncated`, `error`. This is what a UI hex pane binds to.
* `decoded_hex_dump(result, opts)` — the same shape `encoding.hex_dump()`
  produces for a generated record, built from bytes somebody else wrote:
  every line ties an offset and a length to the field that owns those bytes
  and to the value read out of them, with `! field: error` lines under the
  bad ones.

## Record compare

`data/compare.py`, Phase 1 of the test-data-environments initiative (design:
`backend/docs/superpowers/specs/2026-09-27-test-data-environments-design.md`):
the check that closes an integration test — the dataset a batch run wrote
against the baseline it should match. Built entirely on the decoder above; it
adds pairing and field comparison, and decodes nothing itself.
`compare_records()` / `compare_files()` → `CompareResult` (`RecordDifference`,
`FieldDifference`, `CompareError`).

* **Pairing.** With `key=[...]`, records pair on the tuple of key-field
  values: an inserted or deleted record is reported once, as `extra` /
  `missing`, instead of shifting every later record into `changed` (the
  failure of a byte compare / IEBCOMPR). Duplicate keys pair in file order and
  are named in `caveats` (the first ten; the rest counted). Without a key,
  records pair by position.
* **Field comparison is by decoded value** — a `C` and an `F` sign nibble on
  the same packed number are equal, as they are to the program.
  `compare_bytes=True` compares raw bytes, and additionally reports a
  `(unmapped bytes)` pseudo-field when two records agree field by field but
  not byte by byte (slack past the layout under `record_length`). Bytes of an
  *ignored* field are blanked on both sides before that image check, so
  `--compare-bytes --ignore UPD-TS` does not resurface the ignored bytes as
  `(unmapped bytes)`.
* **LOW-VALUES padding is a difference** (see #287). The decoder strips
  trailing spaces *and* NULs from DISPLAY text (display output keeps doing
  so), so `'ALICE'` + 5 x `x'00'` and `'ALICE     '` decode alike, yet the
  program tells them apart (`IF A-NAME = SPACES`) and an uninitialised output
  field is what the check exists to catch. `_same()` therefore also requires a
  text field's (alphanumeric / alphabetic / alphanumeric-edited / national)
  NUL byte positions to match once the values agree; numeric-edited fields
  too (an unmodelled picture reads as plain text). **FILLER is exempt**:
  uninitialised FILLER in an FD record is common and harmless; only
  `compare_bytes` reports it. The text report appends `(bytes x'..' vs
  x'..')` to a difference whose two values print the same, so the reader can
  see what differs. A field that did not decode cleanly on *either* side is
  always compared by bytes: its best-effort value is not evidence.
* **Absent fields** (a shorter VB record, an `OCCURS DEPENDING ON` occurrence
  its counter excludes) compare as absent: `FieldDifference.expected` /
  `.actual` is `None`, rendered `(absent)` in the text report.
* **Truncated fields** (see #357): a field the record ended part-way through
  (`DecodedField.truncated`) differs from one of another length, even when
  what is left decodes to the same value (`'ABC '` cut to `'ABC'`, `'0000'`
  cut to `'0'`). `_same()` compares `length` before values, so a shorter
  actual record never compares equal. Two fields cut at the same place stay
  equal.
* **Name resolution is against the `RecordView`, not the records**, so a
  typo is caught even when both files are empty. A key token resolves, in
  order, as a column (`QTY(2)`), a qualified name, or a field's own name, and
  must hit exactly one elementary column (a group, a table name, or a name
  two groups share is an error). An ignore token matches a column, a field
  name (every occurrence), a qualified name, or any group on the path
  (everything under it); `CompareResult.ignored` lists what was *actually*
  skipped. A name that is not in the layout, or a key that is also ignored,
  raises `CompareError` — never a silent no-op that hides a real difference.
* **Counts are exact, the list is capped.** `max_differences` bounds
  `differences`; `changed_count` / `missing_count` / `extra_count` never are,
  and `truncated` says when the list stopped short.
* **Everything the decode was unsure of carries over**: decode caveats from
  both sides (de-duplicated), per-side decode-error counts, per-side trailing
  bytes.
* **Trailing partial records can make files unequal** (see #250).
  `CompareResult.trailing_differs` (in `to_dict()`, and a `trailing bytes
  differ` line in `to_text()`) is set, and `equal` is False, when both files
  end in a partial record and the two tails differ — or, under
  `compare_bytes`, when only one file has a tail (the image is longer).
  Comparing values, a one-sided tail stays a caveat only.
  `_trailing_differs()` is the whole policy.
* **Memory.** Both files are decoded fully and an in-memory key index is
  built. A streaming, key-sorted merge for files that do not fit is a
  planned follow-up (design doc, Risks).

## `select_record()`

`select_record(records, record, filename)` (module-level in
`src/lucille/cobol/layout/copybook.py`, re-exported by `generators/data/copybook.py`;
`CopybookDataGenerator._select_record` delegates to it)
picks the 01 a `--record` name means. Both halves of the package use it and
must *agree*: generating from `--record CUST-REC` and decoding through
`--record CUST-REC` must land on the same 01, or a round trip through the
record image silently changes layout. With no `--record`, both use
`first_generatable_record` (see [record-data.md](record-data.md)) for the
same reason. A named record that itself REDEFINES another 01 is flattened
whole on both sides (`ignore_root_redefines=True`), so `gen-data --record R2
--format record` writes the image `decode --record R2` reads (#254); the
"pick one with --record" hint offers such a record too.
`generators/data/copybook.py` is otherwise generation-only (value drawing, `unique_fields`
caveats, #526, the `record_image_gap` that makes short record images warn)
and never reaches the decoder.


### What `convert` refuses and notes

`convert` refuses a record (and says why) when a cell does not fit: text
longer than its field ("is N characters long and the field holds M") or
holding a character the code page cannot encode; a number with non-ASCII
digits, an ODO counter outside its `OCCURS m TO n`, a value a P-scaled field
cannot store exactly (trailing P drops low-order digits, leading P keeps the
first places zero, checked on the digits so a long value cannot overflow the
decimal context), a non-numeric or non-finite COMP-1/COMP-2 cell, or a binary
value its bytes cannot hold (checked for CSV/JSON outputs too); text is
measured without its padding on the side the field pads (`JUSTIFIED RIGHT`:
the left), and a character the code page has no byte for is named from that
text. A CSV or JSON column that names no field
of the record is a conversion error ("its values were not written"): reported
on stderr, the record still written without it, and `--strict` refuses the
file. It exits 1 when it wrote fewer records than it read, with or without
`--strict`. A decoded record whose FILLER holds more than spaces, or whose
text holds LOW-VALUES, gets a caveat (printed as `note:`): the round trip
through text would lose those bytes. A sign zone in the last byte of an
unsigned zoned field reads "carries a sign zone, but the field is unsigned
(no S)".

## Tests

* `tests/cobol/unit/generators/data/test_views.py` / `test_decoding.py` /
  `test_compare.py` — record views (offsets match the encoded bytes),
  decoding per storage class and framing, field-by-field compare
* `tests/cobol/unit/cli/test_decode_cli.py` / `test_compare_cli.py` — the CLI side
* `tests/cobol/unit/generators/data/test_variable_length.py` — RDW/variable-bare
  framing round trips (see [record-data.md](record-data.md))

**Record image gap.** `CopybookDataGenerator._record_image_gap` gives no gap when either length cannot be measured. Every such fallback logs at debug with the traceback (`logging.getLogger(module)`), so `logging.basicConfig(level=logging.DEBUG)` shows why an answer was left out (in the process doing the work: an `iter_isolated` worker started by spawn or forkserver has no handlers, so a parallel run drops these records); `tools/silent_except_ratchet.py` keeps new catch-alls from swallowing silently.

## See also

* [../index.md](../index.md) -- the layer order; imports go at module level
  (`tests/cobol/contracts/test_local_imports.py`)
* `lucille.core.lines.split_source_lines` -- the one source line splitter (`\n` / `\r\n` / `\r` only); cobol code imports it from core.
* [parser/orchestration.md](../parser/orchestration.md#configuration-classes) — `ErrorRecoveryMode` (`lucille.cobol.plugins.options`), which the copybook layout parse passes
* [generators.md](../generators.md) — the generators routing page
* [record-data.md](record-data.md) — the encoder, layouts, value rendering
  and variable-length records this reads back
* [cli.md](../cli.md) — `decode`, `compare` (exit codes) and `--list-views`
* [history](../history/generators.md) — archived dated notes (decoder and
  compare fix write-ups)

## Conversion refusals

`convert.py` refuses rather than guesses: a duplicate CSV header, a column
that more than one field could take (an exact field name wins; an alias
counts only when one field has it), a value too wide for a numeric-edited
field or one that loses its sign, a value with more decimal places than a
leading-P (`VPP9`) field holds (decimal places are counted off the digits,
never rounded through `normalize`), and NATIONAL text past the field's
character positions. An external floating-point picture (`-9.9(5)E-99`)
skips the fixed-point checks; the encoder checks its exponent. A column's
own spelling wins over the same name in another case, then over an alias,
whatever order the input gives them in. A NaN OCCURS DEPENDING ON counter
is a field error. JSON and JSONL numbers are read as `Decimal` (never float), and a
boolean, list or object value is refused. Trailing bytes too short to be a
record are reported in the caveats; an RDW shorter than its own 4 bytes gets
its own message (`decoding._rdw_error`). Masking (`masking.py`) strips
leading zeros from an all-digit value before hashing, so `0042` and `42`
mask alike, and `set_mask_key` replaces the key unless `LUCILLE_MASK_KEY`
is set.

Convert checks an external floating-point field (`editing.float_mantissa_digits`, decimal comma honoured) for more significant digits than its mantissa holds; the encoder checks the exponent.

An external floating point value counts its significant digits off the Decimal digit tuple (`_significant_digits`), not `normalize()`, which rounds past 28 digits.

2026-12-09 (bug hunt 1209): `convert` reads CSV/JSON/JSONL as UTF-8 (BOM allowed), then cp1252 with a caveat, else refuses (`_input_text`); a number with an underscore is refused (`_cell_number`). A non-text field whose bytes fail to decode comes back with an empty value and the error (no made-up digits); an RDW body shorter than an ODO counter says so (`decode_record(..., missing=)`). `--mask` writes digits, not letters, into bytes a REDEFINES declares numeric (`masking.digits_only_fields`). `decode_field`'s USAGE ladder is `_decode_by_usage`.

2026-12-09 (bug hunt 1209b): `convert` refuses a number written with an exponent (`4.11111E+15`, `1E2`), a spreadsheet's display of an already-rounded value, `--strict` or not. CSV is read with `newline=""` (`_csv_rows`: CR-only, LF and CRLF line ends; a UTF-16 BOM is decoded). A record-to-record conversion puts an undecodable number's own bytes back (`_splice_kept`) instead of writing zero. `--mask` writes packed bytes into a text field another view reads as COMP-3 (`masking.packed_overlay_fields`, `_packed_mask`).

CodeRabbit on PR 142 (2026-12-09): JSON input keeps each number's own token (`parse_float=str`), so `0.0000001` is not refused as `1E-7`. Undecodable bytes kept in a record-to-record conversion go to the field's output place (`_Kept.output_offset`: as read for VARIABLE output, the static offset for FIXED). `--mask` writes packed bytes only into record output; CSV/JSON keeps text. A line break in a text value is refused when the output is framed by lines (a record separator, or ASCII); an EBCDIC record with no separator keeps it.

CodeRabbit round 3 on PR 142 (2026-12-10): Kept undecodable bytes go to the as-read offset for any variable output (VARIABLE and VARIABLE_BARE), the static offset only for FIXED. A hex level-88 selector value stays a `LiteralCell` (its bytes).

2026-12-12 (bug hunt 1212): convert: a CSV row with more cells than the header is an error and is not written (an unquoted comma), one with fewer is an error with the missing fields written as defaults; a value past an OCCURS DEPENDING ON counter in variable output is an error; PIC A refuses a non-letter; an input read as ASCII whose text bytes are EBCDIC gets a "try --charset ebcdic" note; the LOW-VALUES caveat counts only values ending in X'00'.

2026-12-13 (PR 152 review): the convert caveat for LOW-VALUES counts a NUL anywhere in the trailing padding the decoder strips (`A`, NUL, space), not only a last NUL byte. A refused CSV row fails the convert without --strict too, and defaults past an ODO counter are not reported.

2026-12-13 (PR 152 review, fourth round): Phone stand-ins keep the source's digit count (at least 10, capped by the field); dashes only for 10 digits, so a country code is not cut.

2026-12-13 (bug hunt 1213): `convert` reports absent values (no CSV column, no JSON key, null, blank number) in `ConversionReport.absent` (`to_dict()['absent']`), written as defaults; only `--strict` fails on them. The decoder refuses a variable record whose RDW segment flags are set (`rdw[2] & 0x03`, a VBS spanned segment; `_variable_frame`) instead of reading it as a whole record.

CodeRabbit on PR 154 (2026-12-13): `convert._absent_values` skips only the ODO occurrences past the counter (`present_indexes`), reads a cell the way the record is filled (`_lookup_cell`, canonical name first), and counts a blank FLOAT as absent like a blank fixed-point number. Masking: a 6-digit card expiry is YYYYMM and a 4-digit one MMYY (`_date_shape(expiry=True)`); a card number that already fails Luhn is masked to one that fails it too (cycle walking), so a test of the invalid branch keeps working.

CodeRabbit round 2 on PR 154 (2026-12-13): a digit date shape needs ASCII digits (`_all_digits`; `str.isdigit` takes other scripts' digits).

2026-12-13 (PR 155, CodeRabbit's last review of PR 152): A phone's leading zeros are padding: the stand-in width counts significant digits, so one number in an X and a 9 field gets one stand-in.

- 2026-12-13 (PR 155 review): phone stand-ins keep the significant-digit width; a field wider than 10 digits cycle-walks the permutation until the first digit is nonzero, so stand-ins of two widths never meet in one field.

2026-12-14 (bug hunt 1214): `convert` reads `generate data`'s own JSON (`{"rows": [...]}`) and its `--header-style path` CSV (`_path_column`: qualified name plus occurrence); its CSV ends lines with `\n` like generate data; csv to csv normalises numbers to the field's scale (`_normalised_row`: `+` and spaces dropped). Masking classifies a field through its group (`masking.classify_spec` uses `pii.classify_in_group`), a split DOB or expiry part gets its stand-in part (`_date_part_stand_in`), and a masked text card number stays where the number stood (left-aligned).

CodeRabbit on PR 192 (2026-12-15): `convert` writes CSV/JSON numbers in fixed point (`format(n, "f")`, never `1E-8`), and maps HIGH-VALUES only when the text crosses a charset or comes from text (`EncodingOptions.map_high_values`), so a byte like EBCDIC X'DF' keeps its value in a same-charset record copy. Masking treats a field under a group of the same PII category (a split SSN or card) as a part and permutes its digits, so distinct values stay distinct.

CodeRabbit on PR 192, follow-up (2026-12-15): a one-digit part is masked by a keyed rotation of 0-9 (one to one), and a narrow field masked with a category its own name does not name (a REDEFINES view of an SSN or card's bytes) counts as a part, so its digits are permuted instead of zeroed.

2026-12-15: `classify_view_fields` also reports in `ViewCategories.parts` the fields that hold one part of a number another REDEFINES view splits; the mask functions mask them one to one (`mask_value(..., split_part=True)`).

2026-12-15 (PR 192 review, round 3): a split part another view reads as a number (`digits_only`) is masked by the one-to-one permutation when its value is all digits, the digit hash only otherwise (`how == "digits+part"` in `mask_record_dicts`).

2026-12-17 (bug hunt 1217): `convert` refuses a non-numeric or non-finite COMP-1/COMP-2 cell as a per-field `FieldConversionError` for both record and CSV→CSV output (via `_float_misfit`; the encoder also raises `RecordEncodingError` instead of writing 0.0). Binary storage bounds (`_binary_misfit`) are checked by `_numeric_misfit`, so CSV→CSV refuses a value too wide for its COMP/COMP-4/COMP-5 bytes as CSV→record does instead of only the encoder catching it. A `digits_only` text field uses the digits of an actual keyed SSN/phone/card stand-in when they fit its width, so masking through a text view and a numeric `REDEFINES` overlay agrees; a constant category fallback mask is not accepted as a keyed stand-in and falls back to the value-dependent digit hash.
