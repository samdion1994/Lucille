---
type: Module
title: Symbol Cross-Reference Analyzer
description: XrefAnalyzer (xref.py) -- compiler-style cross-reference mapping every declared symbol (data items, condition names, files, paragraphs, sections, screen items, SPECIAL-NAMES) to its definition, reference locations, statements, enclosing paragraph, and semantic role.
tags: [analysis, xref, symbols, roles, cross-reference]
timestamp: 2026-12-23T00:00:00Z
---

# Symbol Cross-Reference Analyzer

`src/lucille/cobol/analysis/xref.py` builds the compiler-style cross-reference
for a single COBOL program unit: every declared symbol's definition and every
reference with its location, statement type, enclosing paragraph, and semantic
role. Reuses `unused_variables.py`'s reference machinery (`_extract_identifiers`,
`_walk_expression_operands`, `_names_from_value`, `collect_declared_items`,
`_STR_ATTR_EXTRAS` / `_STR_LIST_EXTRAS` / `_DICT_LIST_EXTRAS`). When handed a
[`ProgramContext`](../analysis.md#calling-conventions), `analyze()` returns the
shared memoized `.xref` (callers must not mutate it).

## API

```python
from lucille.cobol.analysis.xref import XrefAnalyzer

report = XrefAnalyzer().analyze(ast)          # XrefReport
report.entries                # list[XrefEntry], data items first (_KIND_ORDER)
report.entry_for("WS-COUNT")  # XrefEntry | None, case-insensitive
report.entries_named("AMT IN OUT-REC")  # every entry the name can mean
report.entries_of_kind("paragraph")
report.total_references
report.undefined              # referenced, never declared
report.caveats                # what could only be recovered approximately
report.duplicate_declarations # declared more than once in one namespace
```

* **`XrefEntry`**: `name`, `kind`, `definition` (`SourceLocation | None`),
  `references` (`list[XrefReference]` with `location`/`role`/`statement`/
  `context`), `level`, `section`, `qualified_name` (set only for a name
  declared in multiple records, #258; duplicate chains across sections still
  appear in `duplicate_declarations`), `ancestors` (enclosing names innermost
  first, not serialized), `reference_count`, `is_referenced`.
* **Qualified lookup (#541)**: `entries_named()` / `entry_for()` resolve as
  the compiler does — bare name first, then enclosing qualifiers in order
  (intermediate levels skippable, `IN` = `OF`, unique names also match
  qualified) — never by comparing `qualified_name` text.
* **Kinds (`KIND_*`)**: `data-item`, `condition-name`, `paragraph`, `section`,
  `file`, `screen-item` (#501), and SPECIAL-NAMES kinds `mnemonic-name`,
  `class-name`, `alphabet-name`, `symbolic-character` (#519).
* **Roles (`ROLE_*`)**: `write`, `read`, `condition`, `subscript`, `perform`,
  `goto`, `call-argument`, `host-variable`, `file-operation`, and `reference`
  (fallback when role is approximate; accompanied by a caveat).

## Roles by statement

`_role_assignments` dispatches through ordered `(class, method)` tables
(`_DATA_ROLE_HANDLERS`, `_CONTROL_ROLE_HANDLERS`, `_IO_ROLE_HANDLERS`) where
the first `isinstance` match wins (subclasses precede bases). Roles drive
`ProgramSignatureExtractor` LINKAGE directions and `BusinessRuleExtractor`
inputs/outputs:

* **Arithmetic**: with `GIVING`, only GIVING/REMAINDER items are `write` and
  TO/FROM is `read` (`SUBTRACT A FROM B GIVING C` does not write `B`). Without
  GIVING, TO/FROM/BY/INTO receivers are both `read` and `write`. Senders come
  from `ArithmeticStatement.source_operands` (ADD/SUBTRACT) or first two
  operands (MULTIPLY/DIVIDE with GIVING); MULTIPLY/DIVIDE without GIVING read
  operand 0 plus *every* receiver (#534,
  `tests/cobol/regression/test_multiply_divide_receivers.py`).
* **Counters, pointers, in-place targets (#269)**: INSPECT TALLYING counters,
  STRING/UNSTRING `WITH POINTER`, UNSTRING `TALLYING IN`, and INSPECT
  REPLACING/CONVERTING target items are both `read` and `write` (plain
  INSPECT TALLYING target stays `read`; UNSTRING `COUNT IN`/`DELIMITER IN`
  stay `write`).
* **RELEASE / RETURN**: `RELEASE rec FROM x` (`rec` and `x` read); `RETURN
  sd-file INTO x` (`file-operation` on SD, `x` write).
* **ALLOCATE / FREE (#570)**: `ALLOCATE item [INITIALIZED] RETURNING p`
  records `item` as `reference`, `p` as `write`, `n CHARACTERS` size as
  `read`; `FREE p` records `p` as `write`.
* **CONTINUE AFTER n SECONDS (#578)**: delay operands are `read` (from
  `delay_expression_tree`, else text).
* **Reference modifiers**: `_split_operand` separates offset/length names and
  records them `read` even on a `write` target (`MOVE A TO WS-B (WS-P:2)`
  does not write `WS-P`). `_partition_operand` folds them into base names for
  other callers.
* **`WRITE ... ADVANCING WS-N LINES`**: `WS-N` is `read`.
* **CALL arguments**: `BY CONTENT`/`BY VALUE` record `read`; `BY REFERENCE`
  records `call-argument`.

## Resolution, scope and edge cases

* **Nested statements (#52)**: walks `walk_statements()` (`iter_clause_bodies()`),
  not `node.children`, so all IF/WHEN/handler/inline-PERFORM bodies are seen.
* **Quoted literals**: `_split_operand` blanks `_literals.QUOTED_LITERAL_RE`
  before extracting subscripts/refmods so `MOVE "TEST(S) FAILED" TO X` never
  marks `S` undefined.
* **Unit scope and GLOBALs (#504)**: skips contained programs
  (`_contained_node_ids`). A contained unit inherits enclosing `GLOBAL` 01/77
  records (and all FACTORY/OBJECT data for METHODs) via
  `unused_variables.inherited_data_records(ast)` (innermost wins). The outer
  unit folds direct contained units' references back onto its own entries by
  item identity (`_collect_contained_references`).
* **FILLER 88s and level-66 RENAMES (#485)**: `_collect_data_definitions`
  walks `FILLER` items for `ConditionNameItem` and `INDEXED BY` declarations
  and declares section `RenamesItem` entries as `data-item` level 66 in source
  order.
* **SELECT, SCREEN, REPORT, SPECIAL-NAMES**:
  * `_visit_select_clauses` (#549/#556) records FILE STATUS, RECORD/ALTERNATE/
    RELATIVE KEY (`SOURCE IS`), PASSWORD, ASSIGN USING, and non-literal
    PADDING CHARACTER as `reference`.
  * SCREEN SECTION (#501) declares named screens as `screen-item` and records
    `FROM` (`read`), `TO` (`write`), `USING` (both), subscripts, and
    LINE/COLUMN/colour (`reference`) via `_visit_screen_section_references`
    (called from `_visit_data_division_references`).
  * REPORT SECTION (#571) records `report_entry_operands` with statement
    `"REPORT SECTION"`.
  * `_collect_special_names` (#519, unpacking metadata via
    `_special_names_entries`) declares CONFIGURATION SECTION mnemonics,
    classes, alphabets, symbolic characters, and UPSI switch condition-names
    in the data namespace (DATA DIVISION wins on collision); `_class_test_names`
    credits declared class names in `IS [NOT] class-name` (#539).
* **Digit-led paragraphs**: `_COBOL_WORD_RE` keeps `1000-INIT` as one symbol.
* **Special registers**: `_SPECIAL_REGISTERS` (RETURN-CODE, SQLCODE, SQLCA,
  `EIB*`, `DIB*` kept separately in `_DLI_INTERFACE_BLOCK` #311, `DFH*`,
  `XML-*`/`JSON-*`, TALLY, JNIENVPTR, PAGE-COUNTER/LINE-COUNTER, ...) are
  never `undefined` and are noted in `caveats`; `is_special_register(name)` is
  public.
* **STRING operands**: quotes are stripped by the parser, so references are
  inexact and noted in `caveats`.
* **`duplicate_declarations`**: every reference attaches to the *first*
  declaration; downstream consumers must not guess which declaration ran.
* **Declared names only**: `XrefAnalyzer().declared_names(unit)` returns
  uppercased `data-item` and `condition-name` names via `_collect_definitions`
  without walking the PROCEDURE DIVISION (used by `lucille.workspace` facts).
* **`data-items --record NAME`**: `lu cobol analyze data-items FILE --record
  NAME` filters `_items_under` by qualified name (exit 2 if undeclared;
  offsets remain whole-program; `tests/cobol/unit/cli/test_data_items_record.py`).

Backs `lu cobol analyze xref` (which appends unexpanded-COPY warnings to
`caveats`). Tests: `tests/cobol/unit/analysis/xref/`.

## Symbol Rename (`analysis/rename.py`)

`plan_rename(source, ast, old_name, new_name, *, kind="auto", source_map=None, source_file=None, fixed_format=None) -> RenamePlan`
and `apply_rename(source, plan) -> str` rename a declared symbol across one
COBOL program unit using `XrefAnalyzer` for namespace/declaration resolution
and `CobolLexer` for exact 1-based token spans (`RenameEdit`, `RenamePlan` with
`ok`, `edits`, `errors`, `caveats: list[str]`, `to_dict()`).

* **Namespaces (`RENAME_KINDS`)**: `auto`, `data-item` (covers `data-item` and
  level-88 `condition-name`; excludes both `KIND_PARAGRAPH` and `KIND_SECTION`
  procedure references such as `PERFORM P1 OF <section>` while still renaming
  data items in `USE FOR DEBUGGING ON`), `paragraph`, `section` (covers
  comma-separated and `OF`/`IN` section-qualified `GO TO ... DEPENDING ON`
  target lists as well as `USE FOR DEBUGGING ON <procedure>` in
  `DECLARATIVES`), and `file` (`SELECT`, `FD`/`SD`, `I-O-CONTROL` clauses such
  as `SAME AREA`/`APPLY WRITE-ONLY`/`RERUN`/`MULTIPLE FILE`, `UNLOCK`,
  multi-file `SORT`/`MERGE` `USING`/`GIVING` lists, `OPEN` option clauses such
  as `WITH NO REWIND`/`REVERSED`, and comma-separated `OPEN`/`CLOSE` lists).
  `THRU`/`THROUGH` procedure targets are scoped to procedure ranges (`PERFORM`
  and `SORT`/`MERGE`/`XML` `PROCEDURE`), not `EVALUATE ... WHEN ... THRU ...`,
  and `SORT`/`MERGE` `USING`/`GIVING` scans stop at any intervening statement
  verb.
* **Exclusions & EXEC blocks**: comments, string literals, `IDENTIFICATION
  DIVISION` (`PROGRAM-ID`), `END PROGRAM`/`END CLASS`/`END METHOD`/`END
  FUNCTION` names, entire `COPY ... .` / `REPLACE ... .` statements (including
  `OF` library and `REPLACING ==...==` pseudo-text), and `ASSIGN TO` external
  names are never edited. Inside `EXEC SQL` only `:host` / `:struct.field`
  variables are renamed; inside `EXEC CICS`/`DLI`/`IMS` data-item renames are
  restricted to value-bearing options (never DBD `SEGMENT(...)` or CICS
  `MAP`/`MAPSET`/`PROGRAM`/`TRANSID`/`FILE`/`DATASET`/`QUEUE` names, nor
  `DFHRESP`/`DFHVALUE` arguments), while `EXEC CICS HANDLE CONDITION`/`HANDLE
  AID`/`HANDLE ABEND LABEL(...)` targets are renamed during paragraph rename.
* **Multi-unit & refusal guards**: restricts edits strictly to the selected
  unit's own line span (`_unit_line_span`, excluding nested children and
  sibling stacked units) and refuses `IS GLOBAL` symbols (records,
  subordinates, level-88s, `FD ... IS GLOBAL`), OO `FACTORY`/`OBJECT` data
  shared with methods, or symbols declared/referenced outside the selected
  unit. Also rejects invalid COBOL identifiers (>30 chars, missing letter, bad
  hyphens), reserved words / figuratives / intrinsics / special registers /
  `FILLER`, identical names, undeclared symbols, duplicate or cross-namespace
  ambiguous declarations, collisions with existing declared or undefined
  symbols, copybook-origin declarations or references (via `source_map`), and
  fixed-format column-72 overflows (honoring `>>SOURCE FORMAT FIXED` switches
  after free-format lines via `free_format_flags(..., initial_free=not is_fixed)`,
  preserving cols 1-6 and aligning cols 73-80).
* **CLI**: `src/lucille/cobol/cli/commands/rename.py` (`_build_rename_parser`,
  `_cmd_rename`): `lu cobol rename FILE OLD NEW [--kind ...] [--dry-run]
  [--in-place|-i] [--format diff|source|json]`, reading raw bytes to preserve
  encoding/BOM/CRLF/EBCDIC separators, refusing `--in-place` when
  `lucille.toml` preprocessors transformed the source buffer, and writing
  atomically via `lucille.core.atomic_write.write_bytes`.

Tests: `tests/cobol/unit/analysis/test_rename.py`.

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [data-use.md](data-use.md) -- `_names.py`, `UnusedVariableAnalyzer`
* [interfaces-diff.md](interfaces-diff.md) -- `ProgramSignatureExtractor` (LINKAGE directions from xref)
* [lineage.md](lineage.md) · [business-rules.md](business-rules.md) · [lint.md](lint.md) · [../cli.md](../cli.md)
