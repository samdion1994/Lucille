---
type: Module
title: Program Layout Index
description: Phase 1 of the gen-fixtures stack — src/lucille/cobol/layout/program.py (ProgramLayoutIndex, FileFacts, ResolvedField): FD/SD to record resolution, bare/qualified/level-88 name resolution, whole-record lookup, multi-program units, and from_file error handling.
tags: [generators, program-layout, layout, gen-fixtures, fd, level-88, name-resolution]
timestamp: 2026-12-19T00:00:00Z
---

# Program Layout Index

`src/lucille/cobol/layout/program.py` (Phase 1 of the `gen-fixtures` stack)
resolves a whole COBOL program's FD/SD files, records, fields, and level-88
conditions into layout facts consumed by `BoundaryInventoryAnalyzer`,
`ConstraintExtractor`, and `ProgramFixtureGenerator`. It reuses `FieldSpec` and
`flatten_record` directly ([layout.md](layout.md)) — no parallel layout engine.

```python
from lucille.cobol.generators import ProgramLayoutIndex

index = ProgramLayoutIndex.build(ast)              # from an already-parsed CobolProgram
index = ProgramLayoutIndex.from_file("PROG.cbl")   # reads source as `parse` does (#367);
                                                   # lossy decode is unresolved[0];
                                                   # one-line member is never a path

index.record_for_file("INV-FILE")      -> CobolDataItem | None
index.records_for_file("INV-FILE")     -> list[CobolDataItem]   # multi-01 FDs
index.file_names()                     -> list[str]             # FD/SD files owning records
index.file_facts("INV-FILE")           -> FileFacts | None
index.resolve("INV-QTY")               -> ResolvedField | None
index.resolve("INV-QTY OF INV-REC")    -> ResolvedField | None  # qualified
index.resolve("INV-REC.INV-QTY")       -> ResolvedField | None  # dotted, same meaning
index.record_named("INV-REC")          -> CobolDataItem | None  # whole record/group
index.section_of("WS-EOF")             -> "working_storage"
index.condition_values("WS-EOF")       -> tuple[str, ...] | None  # own 88 values, expanded
index.condition_raw_values("WS-EOF")   -> tuple[str, ...] | None  # unexpanded ("THROUGH:<end>")
index.condition_raw_kinds("WS-EOF")    -> tuple[str, ...] | None  # matching value_kinds
index.records()                        -> list[CobolDataItem]
index.linkage_records()                -> list[CobolDataItem]
index.working_storage_records()        -> list[CobolDataItem]
index.ambiguities                      # name -> qualified paths it maps to
index.unresolved                       # human-readable reasons, never silently dropped
```

## Contents

- [FD -> record resolution](#fd---record-resolution)
- [Name resolution](#name-resolution)
- [File-only index](#file-only-index)
- [Multi-program units and `from_file`](#multi-program-units-and-from_file)
- [Tests](#tests)
- [See also](#see-also)

## FD -> record resolution

- The DATA DIVISION parser tags every level-01 FILE SECTION item with
  `fd_file_name` ([../parser/data-division.md#fd--sd-entries](../parser/data-division.md#fd--sd-entries)).
  `ProgramLayoutIndex` uses that tag as the **only** source of truth (no
  positional fallback: untagged FILE SECTION records land in `unresolved`).
  Multi-01 FDs tag all variant 01s, so `records_for_file()` returns every one.
- Tables cut short by OCCURS expansion caps (`layout.occurs_expansion_caveats`,
  #376) are recorded in `unresolved` so partial records never appear complete.
- **FD vs SD:** `fd_record_type` (`"FD"` or `"SD"`) surfaces on
  `FileFacts.record_type` so SORT/MERGE work files are treated as non-mockable
  (`unconstrained`).
- **`FileFacts`** merges ENVIRONMENT DIVISION `SelectStatement` (organization,
  access mode, keys, `FILE STATUS` field, `OPTIONAL`) with FILE SECTION
  `fd_clauses` (`RECORD CONTAINS`, `RECORDING MODE`) by uppercased file name.
  A `SELECT` without an FD/SD (or vice versa) lands in `unresolved` rather than
  producing a half-true `FileFacts`. `record_contains` is an `int` for fixed
  records; variable-length records (`RECORD IS VARYING` or `min TO max`) set
  `record_contains_min`/`_max` and leave `record_contains` `None`.

## Name resolution

- Every section's top-level records flatten once with
  `DataGeneratorOptions(include_filler=True, include_redefines=True)` so the
  index sees all storage (generation eligibility is decided later).
- A bare name unique across the program resolves directly; duplicates return
  `None` and record all paths in `ambiguities`. Two qualified forms disambiguate
  in **opposite** segment order (`test_dotted_qualifier_form_also_disambiguates`):
  - `"A OF B"` / `"A IN B"` — field first, qualifiers follow.
  - `"B.A"` — mirrors `FieldSpec.qualified_name` (root first, field last).
- **Level-88 names:** a separate recursive walk builds `_condition_index`
  mapping each 88 to its parent field's `ResolvedField`. A bare 88 shared by
  multiple parents returns `None` and records all parents in `ambiguities`
  (`TestB4DuplicateConditionNamesAreAmbiguous`). Qualified 88 names (`IS-OK OF
  REC-A`, `IN`, or `REC-A.IS-OK`, #272) filter declarations by ancestor
  qualifiers via `split_qualified_name` before the single-parent check.
  `condition_values()` expands using `condition_raw_kinds()` (`kinds=`), owner
  width (`spec.size`), and owner decimal places (`scale=spec.decimal_digits`, so
  `0 THRU 1` on `V999` steps by `0.001`).
- **`record_named(name)` — whole records:** `resolve()` only finds elementary
  fields (`flatten_record` emits no `FieldSpec` for groups), whereas WRITE /
  REWRITE / READ INTO / SQL / ACCEPT / CICS / DLI operands often name whole
  records. `record_named()` indexes every top-level 01/77 record across all four
  sections with the same ambiguity policy.
- **Synthetic CICS EIB:** `add_cics_interface()` adds a synthetic LINKAGE `01
  DFHEIBLK` (`index.synthetic_eib`) when a CICS program declares none
  ([fixtures.md](fixtures.md)).

## File-only index

- `ProgramLayoutIndex.build_file_index(ast)` populates `file_names()`,
  `records_for_file()` and `file_facts()` exactly as `build()` does, but
  skips the `flatten_record` pass over every DATA-section record that the
  field-resolution indexes need — most of `build()`'s cost, and nothing a
  file lookup reads. `ProgramContext.file_layout` memoizes it per unit.
- It is marked `files_only`: `resolve()`, `condition_values()` and the
  other field lookups find nothing on it. Readers that only ask file
  questions (`derive_facts`' `_file_facts` and `FieldFlowAnalyzer`'s
  `_index_file_records`) build this instead of the full index.

## Multi-program units and `from_file`

- `build()` indexes exactly one `CobolProgram` node; for stacked/nested files
  (`CobolProgram.contained_programs`), callers build one index per unit.
- `from_file()` raises `ProgramLayoutError` for every failure mode it owns:
  nonexistent path, directory (`"is a directory"`), non-regular file/FIFO,
  unparseable source, non-COBOL file with no divisions (`_require_program()`,
  `"not a COBOL program"`, #248), or — in default `strict_copybooks=True` — a
  missing COPY member.
- With `strict_copybooks=False`, missing COPY members are skipped
  (`skip_missing_copybooks`, searching DFHAID/DFHBMSCA stand-ins last); only a
  circular COPY falls back to parsing without expansion. In every mode, each
  unexpanded `COPY` / `EXEC SQL INCLUDE` warning becomes an `unresolved` entry
  (`"COPY X was not expanded; fields it declares are missing from the layout"`),
  which `BoundaryInventoryAnalyzer` copies into the bundle. Other
  `PreprocessingError`s (binary `CopybookSyntaxError`, circular COPY in strict
  mode) propagate and are caught cleanly by the `gen-fixtures` CLI (exit 1).
- `build()` / `from_file()` stamp `index.ast` so callers do not re-parse.

## Tests

- `tests/cobol/unit/test_program_layout_index.py` — FD/record resolution,
  FD-vs-SD tagging, `FileFacts`, bare/qualified/88 lookup, `record_named()`,
  multi-program units, `from_file` errors, `build_file_index` equivalence
  with `build()` on the file lookups
- `tests/cobol/unit/generators/data/test_program_layout_conditions.py` —
  `condition_values`, qualified 88 lookups
- `tests/cobol/unit/generators/data/layout/test_tool_agreement.py::TestB4DuplicateConditionNamesAreAmbiguous`
- `tests/cobol/integration/test_program_layout_corpus.py` — `examples/cobol/shamrice/*.cbl`

## See also

- [fixtures.md](fixtures.md) — `ProgramFixtureGenerator`, `FixtureBundle`,
  `cut_emitter.py`, COMMAREA/CICS
- [scenarios.md](scenarios.md) — `ScenarioPlanner`, path conditions, verification
- [layout.md](layout.md) — `flatten_record`, `FieldSpec`, `expand_condition_values`
- [../generators.md](../generators.md) — generators routing page
- [../parser/data-division.md](../parser/data-division.md) — `fd_file_name`,
  `fd_clauses`, `fd_record_type`
