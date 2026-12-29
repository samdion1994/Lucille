---
type: Module
title: CLI — Parsing, Record Data, Fixtures & Coverage Commands
description: CLI behavior for parse, batch, tokenize, preprocess, expand (commands/source.py), gen-data, gen-schema, decode, convert, compare, gen-fixtures (commands/data.py), and python -m lucille.cobol.cli.coverage.
tags: [cli, parse, batch, expand, gen-data, decode, compare, gen-fixtures, coverage]
timestamp: 2026-12-19T00:00:00Z
---

# Parsing, Record Data, Fixtures & Coverage Commands

Covers `src/lucille/cobol/cli/commands/source.py`,
`src/lucille/cobol/cli/commands/format.py`,
`src/lucille/cobol/cli/commands/data.py`, and
`src/lucille/cobol/cli/coverage.py`. For the full flag table see
[../cli.md#subcommand-reference](../cli.md#subcommand-reference).

## Contents

* [Parsing subcommands](#parsing-subcommands)
* [Record data subcommands](#record-data-subcommands)
* [gen-fixtures](#gen-fixtures)
* [IO coverage tools (`cli/coverage.py`)](#io-coverage-tools-clicoveragepy)
* [See also](#see-also)

## Parsing subcommands

* **`parse`**: prints AST JSON; optional dotted `path` extracts a subtree
  (`_resolve_path`, delegating level-3 paragraph/statement filtering to
  `_resolve_level3()`); `--errors` shows errors only; `--stats` appends
  `ParseStatistics`; `--find-type T` calls `ast.find_all_by_type()`. Exits 2 on
  a recovered-but-errored parse (`--find-type` included; with `--errors` notes
  errors are in JSON instead of printing the re-run hint).
* **Source encoding**: every single-file command using `_read_source` (`parse`,
  `tokenize`, `preprocess`, `expand`, `format`, `gen-data`, `lint`, analyzers)
  accepts `--encoding ENC` (default auto-detected via `read_program_source` /
  `lucille.core.source_io.read_source`: cp1252/latin-1/EBCDIC supported; lossy
  decode warns on stderr; unknown codec exits 1). `lucille.toml` has no
  source-encoding key.
* **`batch`**: parses in parallel (`lucille.core.isolated` workers; positional
  files and/or `--glob`; `--workers`, `--encoding`, `--errors`, `--stats`).
  `_cmd_batch` delegates input expansion, option validation, JSON entry
  formatting, and unexpanded-copybook warnings to `_collect_batch_files()`,
  `_validate_batch_options()`, `_format_batch_entries()`, and
  `_warn_batch_unexpanded()`. Exits 2 if any file has `read_error` or
  `success=false`. With `--copybook-path`, calls
  `parse_files_with_copybooks(skip_missing_copybooks=True)` (in one process
  unless `--timeout` is given so the resolver cache is shared;
  `--strict-copybooks` records `copybook_error` and fails exit 2). Reports
  `unexpanded_copybooks` per entry and a summary stderr warning.
* **`tokenize`**: emits `{"source_file", "tokens": [{"type", "value", "line", "column"}]}`
  via `lexer._tokenize_source` (preserving fixed-format `COMMENT` tokens; lexer
  errors reported in caveats).
* **`preprocess`**: prints normalized, conditionally compiled free-form text on
  stdout (no identification header). `--strip-directives` runs
  `strip_compiler_directives()` first. Under `auto`, normalizes only when
  `detect_fixed_format` returns True. Evaluates `>>IF`/`>>EVALUATE`/`>>DEFINE`
  with or without `--define`, splits via `lucille.core.lines.split_source_lines`,
  uses `source_format.normalize_with_recovery()` (unterminated literal warns
  and exits 0), and prints fixed-format col-72 overflow warnings to stderr.
* **`expand`**: prints `{"source_file", **CopybookExpansion.to_dict()}`. Always
  runs conditional compilation (`process_conditionals=True`, with or without
  `--define`). Lenient on missing members by default
  (`skip_missing_copybooks=True` over `with_system_copybooks(paths)`, listing
  `unexpanded_copybooks` via `_missing_members()` and warning on stderr);
  `--strict-copybooks` restores exit 1 on missing/circular/traversing COPY.
  `--keep-comments` restores comments post-substitution without moving lines;
  `--source-map` emits `source_location_map`.
* **`format`** (`cli/commands/format.py`): AST-based pretty-printer backed by
  `generators/formatter.py` (`format_program`, `FormatOptions`). Supports
  `--style {fixed,free}`, `--indent N`, `--keyword-case {upper,lower}`,
  `--identifier-case {preserve,upper,lower}`, `--line-length N` (capped at 72
  in fixed style), `--check` (exits 1 when changes needed), `--diff` (unified
  diff), `-i/--in-place`, `--allow-lossy`, and `-o/--output` (atomic writes via
  `lucille.core.atomic_write`). Refuses formatting (exit 2) when `result.ast is
  None or result.errors` to prevent partial-AST truncation, and rejects
  conflicting mode flag combinations (`--in-place` with `-o`/`--check`/`--diff`,
  `--diff` with `-o`). For `-o/--output`, `_resolve_output_encoding` resolves
  `--encoding auto` to the detected file codec before calling
  `lucille.core.atomic_write.write_text`, and write/encode failures (`OSError`,
  `LookupError`, `UnicodeEncodeError`, e.g. `-o <dir>`) exit 2 cleanly via
  `_fail()`. Under `--in-place`, inspects raw file bytes to preserve
  the original encoding (UTF-8, UTF-8/UTF-16 BOM, cp1252, latin-1, EBCDIC) and
  line endings (`\r\n`, `\r`, `\n`, EBCDIC NL), always refuses if `lucille.toml`
  source preprocessors transformed the buffer, and refuses (exit 2, naming what
  would be lost and suggesting `--allow-lossy`) when the source contains
  comments, compiler directives, `COPY` statements, `EXEC SQL INCLUDE`, parser
  warnings, `SCREEN SECTION`, or ambiguous `NEXT SENTENCE` multi-statement
  boundaries unless `--allow-lossy` is passed.

## Record data subcommands

Encoding, RDW, ODO, FD `RECORD VARYING`, views, and compare semantics live in
[../generators/record-data.md](../generators/record-data.md) and
[../generators/decode-compare.md](../generators/decode-compare.md).

### `gen-data`, `gen-schema`, and `convert`

* **`gen-data`**: emits CSV on stdout by default (`--output` writes through
  `csv`). `_cmd_gen_data` delegates record listing, option construction, and
  output emission to `_list_copybook_records()`, `_build_gen_data_options()`,
  `_emit_gen_data_output()`, and `_emit_gen_data_record()`. `--seed` pins RNG;
  `--list-records` and `--describe` (includes actual `seed`) are JSON modes;
  `--record NAME` picks a level-01 (`CopybookLayoutError` exits 1). CSV keeps
  the base layout's columns (`numeric_overlay=wants_record_image` so numeric
  REDEFINES overlay applies only when writing record bytes).
* **`--format record|hex`**: encodes once (avoiding
  `GeneratedDataset.write_records()` double-encoding on `--output`), forces
  byte-complete layout (`for_record_image()`: FILLER in, REDEFINES out, all
  OCCURS expanded) with stderr notice, and reports unmodelled features (SYNC,
  float, ODO at max under `fixed`) on stderr (`record`) or header (`hex`).
  `--charset ebcdic` uses cp037 and EBCDIC sign zones; `--endian` (`auto` ->
  big for ebcdic, host otherwise) applies to COMP-5 and COMP-1/2.
  `--record-separator newline` writes `X'15'` (NL) when output charset is
  EBCDIC and `\n` otherwise. `--mask` help names `LUCILLE_MASK_KEY`.
* **Variable records**: `--record-format {fixed,variable,variable-bare,auto}`
  (default `fixed`; `--record-varying MIN:MAX` alone resolves to `auto`,
  explicit `fixed` wins; clamped/ignored ranges warn on stderr / hex caveat).
  Prints declared LRECL alongside actual span on stderr; shorter 01 of a whole
  program is space-padded to FD LRECL so `decode` frames identically.
* **`gen-schema`**: emits JSON Schema, Avro, Protobuf, SQL DDL, Python
  `@dataclass`, or Java `record` from a copybook/program layout.
* **`convert`**: converts between `record`, `csv`, `json`, `jsonl` with
  optional `--mask`, `--out-charset`, and `--report FILE`. Rejects identical
  `-o`/`--report`, writes output atomically before `--report`, sets
  `records_written = 0` on `--strict` rejection, and records missing CSV
  columns, JSON keys, nulls, or blank numbers in `ConversionReport.absent`
  (failing under `--strict`).

### `decode`

* Data file positional (optional only with `--list-views`, which prints
  `framing_length`, `lrecl`, and REDEFINES overlays), copybook via `--copybook`
  (read through `lucille.core.source_io` with `--encoding` support; unreadable
  or invalid codec prints a one-line error). `_cmd_decode` delegates limit
  validation / decoder setup to `_build_record_decoder()` and stderr caveat /
  error reporting to `_warn_decode_result()`.
* `--view` accepts short name or dotted path and outputs the whole record with
  the overlay in place (so `compare --view --key` works outside the overlay).
* `--format csv` matches `gen-data` CSV byte-for-byte; `json` adds offset,
  length, hex, `present`/`truncated`/`error`; `hex` annotates errors inline.
* `--record-format auto` checks both ODO tables and whole-program FD
  `RECORD VARYING` (`RecordDecoder.varying`). `--record-length` defaults to FD
  LRECL on whole-program sources. `--max-records`/`--skip` page records
  (negative values or non-positive `--record-length` exit 1; 2 on `compare`).
* stderr reports caveats, failed fields, and trailing partial bytes; `--strict`
  exits 1 on failed fields or trailing bytes. `--redact` is REDEFINES- and
  `FILLER`-aware.

### `compare`

* Follows `cmp`/`diff` exit codes: **0** equal, **1** different (including
  differing trailing partial records), **2** could not compare (own
  `_compare_fail()` and writer so tool errors never exit 1).
* LOW-VALUES vs spaces padding in text fields counts as a difference without
  `--compare-bytes` (FILLER requires `--compare-bytes`); equal-printing diffs
  show hex in text mode.
* `--key` and `--ignore` are validated against layout columns (typos exit 2
  listing valid columns). Shares `_add_record_file_args()` and `lucille.toml`
  `[cobol.data]` with `decode`. Text uses 1-based record numbers; JSON uses
  0-based `CompareResult.to_dict()`.

## gen-fixtures

Produces program-scoped mock in-data / expectations for every boundary (files,
CALL/DYNCALL, SQL, CICS, DLI, ACCEPT); see [../generators.md](../generators.md)
and `design/cobol/fixture-bundle-schema.md`.

* `--copybook-path` expands COPYs leniently by default
  (`analyze_from_file(strict_copybooks=False)`: missing members become
  `unresolved` entries and warn on stderr); `--strict-copybooks` restores
  `ProgramLayoutError` (exit 1). `--list-boundaries` behaves identically.
* `--callee-path DIR` locates statically CALLed callees (`NAME`/`name` x
  `""`/`.cbl`/`.CBL`/`.cob`/`.COB`) for LINKAGE write resolution; contained
  programs need none.
* `--rows` (default 10, per READ boundary; negative exits 1), `--max-occurs`
  (< 1 exits 1), `--seed` (deterministic per-boundary sub-seeds).
* `--scenarios {happy,branches,all}` routes `branches`/`all` through
  `ScenarioPlanner` / `generate_with_scenarios_from_file`, populating
  `scenario_coverage`.
* `--format csv-dir` requires `-o DIR` (writes `DIR/<scenario>/<KEY>.csv` +
  `DIR/MANIFEST.json` with `sequence: []` and `csv_path`). `--format cut` /
  `--emit-test` emits a `.cut` suite resolving `PROGRAM` relative to `-o`.
* `--strict` exits **2** when `bundle.unresolved` is non-empty (including
  violated scenario arms).

## IO coverage tools (`cli/coverage.py`)

Separate argparse program (`python -m lucille.cobol.cli.coverage <cmd>`),
wrapping `analysis.io_coverage_reporter.IOCoverageReporter`:

| Command | Flags (default) |
|---|---|
| `status` | `--artifact` (`io-coverage.json`), `--verb`, `--qualifier`, `--format {table,json}` (table) |
| `generate` | `--pytest-results FILE` (required), `--output` (`io-coverage.json`), `--catalog CSV`, `--schema JSON` |
| `validate` | `--artifact FILE` (required) |
| `render` | `--input FILE` (required), `--output` (stdout), `--format {markdown,csv,summary}` (markdown) |

Reads artifacts as UTF-8. `status` falls back to `./io-coverage.json` only when
the requested path is missing and differs (printing a `Note:`). In an installed
wheel without a source checkout, `validate` and `render` exit 2 with a clean
message instead of an import traceback. Tests:
`tests/cobol/unit/cli/test_coverage_cli.py`, `test_coverage_cli_extra.py`.

## See also

* [../cli.md](../cli.md) — subcommand reference table
* [core.md](core.md) — exit codes, config, shared flags
* [../generators/record-data.md](../generators/record-data.md) — record layout & encoding rules
* [../generators/fixtures.md](../generators/fixtures.md) — `gen-fixtures` internals
