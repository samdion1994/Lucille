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

## Entry points

| Task | API | CLI |
|------|-----|-----|
| Flowchart | `MermaidFlowchartGenerator` / `DotFlowchartGenerator` | `program-flow --format mermaid\|dot` |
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
| `layout/__init__.py`, `options.py`, `errors.py`, `fields.py`, `offsets.py`, `values.py`, `copybook.py` (byte widths: `src/lucille/cobol/_storage.py`) | [layout.md](generators/layout.md) |
| `generators/data/__init__.py`, `copybook.py`, `dataset.py`, `editing.py`, `encoding.py`, `schema.py`, `_record_emitters.py`, `masking.py` | [record-data.md](generators/record-data.md) |
| `generators/data/views.py`, `decoding.py`, `compare.py`, `convert.py` (+ `layout/copybook.py` `select_record` / `fd_record_length`, `masking.py` redaction) | [decode-compare.md](generators/decode-compare.md) |
| `layout/program.py` | [program-layout.md](generators/program-layout.md) |
| `generators/program_fixtures.py`, `commarea.py`, `generators/data/bundle.py`, `generators/data/cut_emitter.py` | [fixtures.md](generators/fixtures.md) |
| `generators/scenarios.py`, `verification.py` | [scenarios.md](generators/scenarios.md) |
| `generators/__init__.py` (lazy exports) | this page |

## Import architecture

`lucille.cobol.generators.__init__` is **lazy** (a `_LAZY` name -> module map
given to `lucille.core.lazy.lazy_exports`, imported as `_lazy_exports`, not
cached, mirroring `lucille.cobol.analysis.__init__`): importing the package
touches no submodule; each public name resolves on first attribute access.
`__all__` lists **54** names (copybook data, record encoding/decoding/views/
compare, layout index, bundle shapes, flowcharts, `ProgramFixtureGenerator`;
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

* [cli.md](cli.md) — `gen-data`, `gen-schema`, `decode`, `convert`, `compare`,
  `data-items`, `gen-fixtures`, and `program-flow` subcommands
* [analysis.md](analysis.md) — `ProgramFlowReport`, `BoundaryInventoryAnalyzer`,
  `ConstraintExtractor` / `domains.solve()`, `ConstantFolder`, `invocation_counts`
* [ast-models.md](ast-models.md) — `CobolDataItem` / `PictureClause` /
  `OccursClause`, the inputs to flattening
* [parser.md](parser.md) — `fd_file_name` / `fd_clauses` / `fd_record_type`
* [`design/cobol/fixture-bundle-schema.md`](../../design/cobol/fixture-bundle-schema.md) —
  full `FixtureBundle` JSON shape
* [history](history/generators.md) — archived dated notes moved out of this
  topic on 2026-10-15
