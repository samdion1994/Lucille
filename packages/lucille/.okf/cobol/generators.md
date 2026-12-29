---
type: Module
title: Generators
description: Routing page for src/lucille/cobol/generators/ and src/lucille/cobol/layout/ — flowcharts, copybook layout/offsets/values, record-image encoding/schemas/masking, record decode/convert/compare, ProgramLayoutIndex, program fixtures, and scenario planning/verification; says which generators/*.md file to load and maps each module to it.
tags: [generators, flowchart, copybook, test-data, csv, mermaid, dot, program-layout, fixtures, scenarios, layout-offsets]
timestamp: 2026-12-19T00:00:00Z
---

# Generators

`src/lucille/cobol/generators/` (over `src/lucille/cobol/layout/`) turns parsed
COBOL into output artefacts: diagrams, synthetic test data, binary record images
(and their decoder/converter/comparer), target schemas/codecs, PII-masked files,
and program-scoped fixture bundles for `gen-fixtures`. Everything is stdlib-only
and deterministic per `seed`. This page only routes: pick the file for your task
below. CLI flags live in [cli.md](cli.md).

## Which file?

| Task | Load |
|------|------|
| Mermaid / DOT flowcharts (`program-flow --format mermaid\|dot`) | [generators/flowchart.md](generators/flowchart.md) |
| Copybook parsing/wrapping, `FieldSpec` flattening, `ValueFactory`, level-88 ranges, byte widths and offsets (`_storage.py`, `data-items`) | [generators/layout.md](generators/layout.md) |
| Copybook -> CSV / record image (`CopybookDataGenerator`, `GeneratedDataset`), numeric editing, encodings, RECFM=F/V, ODO, `RECORD VARYING`, schema/codec emission (`gen-schema`), PII masking (`gen-data`) | [generators/record-data.md](generators/record-data.md) |
| Reading record images back, `REDEFINES` views, framing, bidirectional format conversion (`convert`), expected-vs-actual compare (`decode`, `compare`) | [generators/decode-compare.md](generators/decode-compare.md) |
| `ProgramLayoutIndex`, `FileFacts`, FD/SD & bare/qualified/level-88 name resolution | [generators/program-layout.md](generators/program-layout.md) |
| `ProgramFixtureGenerator`, `FixtureBundle`, entry parameters/COMMAREA/CICS, Tier 1-2 expectations, `.cut` suite emission (`gen-fixtures`) | [generators/fixtures.md](generators/fixtures.md) |
| `ScenarioPlanner`, path conditions, cross-record correlation, fixed families, self-verification (`scenarios.py`, `verification.py`) | [generators/scenarios.md](generators/scenarios.md) |
| AST pretty-printer / COBOL source formatter (`FormatOptions`, `CobolFormatter`, `format_program`) | this page (below) |

## Entry points

| Task | API | CLI |
|------|-----|-----|
| Flowchart | `MermaidFlowchartGenerator` / `DotFlowchartGenerator` | `program-flow --format mermaid\|dot` |
| AST pretty-print / format | `format_program(ast, FormatOptions(...))` / `CobolFormatter` | `format` |
| Byte offsets of every data item | `layout.offsets.compute_program_data_items(ast)` | `data-items` |
| Copybook -> CSV / record image | `CopybookDataGenerator(DataGeneratorOptions(...)).generate_from_file()` -> `GeneratedDataset` | `gen-data` |
| Copybook -> target schema / codec | `generate_schema_from_source(...)` | `gen-schema` |
| Record image -> table | `RecordDecoder.from_copybook_file(...).decode_file()` -> `DecodeResult` | `decode` |
| Record <-> CSV / JSON / JSONL | `convert_bytes(...)` -> `ConversionReport` | `convert` |
| Expected vs actual file | `compare_files(decoder, expected, actual, key=[...])` -> `CompareResult` | `compare` |
| Whole-program fixtures | `ProgramFixtureGenerator().generate_with_scenarios_from_file(path, mode=...)` -> `FixtureBundle` | `gen-fixtures` |

## Module map

| Source | Topic file |
|--------|------------|
| `generators/flowchart.py` | [flowchart.md](generators/flowchart.md) |
| `generators/formatter.py`, `generators/_format_data.py`, `generators/_format_stmts.py` | this page |
| `layout/__init__.py`, `options.py`, `errors.py`, `fields.py`, `offsets.py`, `values.py`, `copybook.py` (byte widths: `src/lucille/cobol/_storage.py`) | [layout.md](generators/layout.md) |
| `generators/data/__init__.py`, `copybook.py`, `dataset.py`, `editing.py`, `encoding.py`, `schema.py`, `_record_emitters.py`, `masking.py` | [record-data.md](generators/record-data.md) |
| `generators/data/views.py`, `decoding.py`, `compare.py`, `convert.py` (+ `layout/copybook.py` `select_record` / `fd_record_length`, `masking.py` redaction) | [decode-compare.md](generators/decode-compare.md) |
| `layout/program.py` | [program-layout.md](generators/program-layout.md) |
| `generators/program_fixtures.py`, `commarea.py`, `generators/data/bundle.py`, `generators/data/cut_emitter.py` | [fixtures.md](generators/fixtures.md) |
| `generators/scenarios.py`, `verification.py` | [scenarios.md](generators/scenarios.md) |
| `generators/__init__.py` (lazy exports) | this page |

## AST Formatter

`generators/formatter.py` (`FormatOptions`, `CobolFormatter`, `format_program`,
`FormatWriter`) pretty-prints a parsed `CobolProgram` AST into canonical
fixed-format (Area A col 8, Area B col 12, col-72 wrapping with `-` continuation
always split at col 72 so `line_length < 72` never injects phantom spaces) or
free-format COBOL source. It splits plain, typed (`X'...'`, `Z'...'`, `N'...'`,
`NX'...'`), and parenthesized (`('...')`) overlong literals cleanly across
col-72 continuations (`_parse_splittable_literal`), caps `level_col()` at
`line_length - 32` (and outdents overlong single tokens toward `area_b_col`) so
30-character identifiers never overflow col 72 under deep nesting, applies
`identifier_case` to digit-prefixed COBOL identifiers (`01-AMOUNT`) in
expressions, builds a recursive `enclosing_program` unit tree for multi-level
nested programs and OO COBOL (`CLASS-ID`, `FACTORY.`/`END FACTORY.`,
`OBJECT.`/`END OBJECT.`, `METHOD-ID.`/`END METHOD '<name>'.`), and keeps
scientific-notation numeric literals (`1.5E+2`) intact in expressions.
Division helpers live in:

- `generators/_format_data.py` — `IDENTIFICATION DIVISION` (`PROGRAM-ID` /
  `CLASS-ID` / `FACTORY` / `OBJECT` / `METHOD-ID` / `FUNCTION-ID`, comment
  entries), `ENVIRONMENT DIVISION` (`CONFIGURATION SECTION` / `SPECIAL-NAMES`
  using `special_names_operand_kinds` to keep `ALPHABET`/`CLASS` integer
  ordinals unquoted while preserving quoted digit strings / `REPOSITORY`,
  `INPUT-OUTPUT SECTION` / `FILE-CONTROL` `SELECT` / `I-O-CONTROL` supporting
  both parser `list[dict]` and `dict` forms), and `DATA DIVISION` (`FILE` FD/SD,
  `WORKING-STORAGE`, `LOCAL-STORAGE`, `LINKAGE`, `REPORT` with `RD` /
  `report_clauses` and anonymous entries without `ANONYMOUS-*` names, `SCREEN`
  from data items or `screen_items`/`screen_references`, levels 01/05/66/77/88
  with `DECIMAL-POINT IS COMMA` formatting via `FormatWriter._format_number` and
  parent/metadata kind preservation for `WHEN SET TO FALSE`,
  `PIC`/`USAGE`/`VALUE`/`OCCURS`/`REDEFINES`/`SIGN`/`BLANK WHEN ZERO`/
  `JUSTIFIED`/`SYNCHRONIZED`, `COPY`, `EXEC SQL`).
- `generators/_format_stmts.py` — `PROCEDURE DIVISION` (`USING`/`RETURNING`,
  `DECLARATIVES`, sections, named and implicit paragraphs, `NEXT SENTENCE`
  multi-statement sentence grouping, `PERFORM FOREVER` inline and out-of-line,
  quoted literal operands in `STOP` via `_format_stop_operand`, dynamic `CALL`
  with `called_program_reference` subscripts, quoted `XML`/`JSON` `clause_text`
  literals, per-item `DISPLAY` `AT`/`LINE`/`COLUMN` positions, `ACCEPT` `AT` /
  `SECURE`, explicit scope terminators, and `EXEC SQL`/`CICS`/`DLI` preserving
  quoted literals via `quoted_cics_text`/`quoted_ims_text` metadata).

`FormatOptions` accepts `style` (`"fixed"` | `"free"`), `indent` (default `4`),
`keyword_case` (`"upper"` | `"lower"`), `identifier_case` (`"preserve"` |
`"upper"` | `"lower"`), and `line_length` (default `72`; capped at `72` in
`"fixed"` style). Output is deterministic, idempotent
(`format(parse(format(ast))) == format(ast)`), and semantically equivalent under
`ProgramDiffer`. The CLI entry point lives in
`src/lucille/cobol/cli/commands/format.py` (`_build_format_parser`,
`_cmd_format`) with `--check`, `--diff`, `--in-place`/`-i`, `--allow-lossy`, and
`-o` via `lucille.core.atomic_write`.

## Import architecture

`lucille.cobol.generators.__init__` is **lazy** (a `_LAZY` name -> module map
given to `lucille.core.lazy.lazy_exports`, imported as `_lazy_exports`, not
cached, mirroring `lucille.cobol.analysis.__init__`): importing the package
touches no submodule; each public name resolves on first attribute access.
`__all__` lists **57** names (copybook data, record encoding/decoding/views/
compare, layout index, bundle shapes, flowcharts, `CobolFormatter`,
`FormatOptions`, `format_program`, `ProgramFixtureGenerator`;
`BUNDLE_VERSION` 2, `SUPPORTED_BUNDLE_VERSIONS`, and `expand_shared_fixtures`
are exported lazily too). Several helpers live only in
`lucille.cobol.generators.data` (its own `__all__`, 61 names): `encode_record`,
`encode_field`, `hex_dump`, `decode_field`, `decode_record`, `occurrence_count`,
`unresolved_odo_counters`, `select_record`, `ValueFactory`,
`binary_byte_length`, `packed_byte_length`.

Keep it lazy: `program_fixtures.py` depends at runtime on
`lucille.cobol.analysis.constraints` / `.domains` / `.program_flow`, which are
reachable from `lucille.cobol.analysis` modules that need `generators.data.*`
(`FieldSpec`, `ValueFactory`, `ProgramLayoutIndex`). Eager package-init imports
make the first touch of either package fail with "partially initialized module"
depending on unrelated import order. (`generators.data.__init__` itself is eager.)

## See also

* [cli.md](cli.md) — `format`, `gen-data`, `gen-schema`, `decode`, `convert`,
  `compare`, `data-items`, `gen-fixtures`, and `program-flow` subcommands
* [analysis.md](analysis.md) — `ProgramFlowReport`, `BoundaryInventoryAnalyzer`,
  `ConstraintExtractor` / `domains.solve()`, `ConstantFolder`, `invocation_counts`
* [ast-models.md](ast-models.md) — `CobolDataItem` / `PictureClause` /
  `OccursClause`, the inputs to flattening
* [parser.md](parser.md) — `fd_file_name` / `fd_clauses` / `fd_record_type`
* [`design/cobol/fixture-bundle-schema.md`](../../design/cobol/fixture-bundle-schema.md) —
  full `FixtureBundle` JSON shape
* [history](history/generators.md) — archived dated notes moved out of this
  topic on 2026-10-15
