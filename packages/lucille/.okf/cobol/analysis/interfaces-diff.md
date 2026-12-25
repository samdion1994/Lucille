---
type: Module
title: Program Signatures, Call Interfaces and AST Diff
description: Callee interfaces, cross-file CALL checking, and semantic AST diff -- ProgramSignatureExtractor (program_signature.py), CallInterfaceChecker (call_interface.py, _copy_holes.py), and ProgramDiffer (ast_diff.py).
tags: [analysis, program-signature, call-check, call-interface, ast-diff]
timestamp: 2026-12-19T00:00:00Z
---

# Program Signatures, Call Interfaces and AST Diff

Cross-program calling contracts and behaviour-level program comparison:
extracting what a callee expects (`ProgramSignatureExtractor`), validating
every CALL site against those interfaces across files (`CallInterfaceChecker`,
`CalleeResolver`), and diffing two `CobolProgram` ASTs semantically
(`ProgramDiffer`). Tree-level CALL/COPY graphs and reference/unused-code
checks live in [codebase.md](codebase.md). Calling conventions:
[../analysis.md](../analysis.md#calling-conventions).

## Contents

* [ProgramSignatureExtractor](#programsignatureextractor)
* [CallInterfaceChecker](#callinterfacechecker)
* [ProgramDiffer](#programdiffer)
* [Caveats](#caveats)
* [See also](#see-also)

## ProgramSignatureExtractor

Extracts a serializable, file-independent description of what a callee expects
from `CALL "SUBPGM" USING ...`: operand count, order, shape, passing mode, and
read/write direction. `analyze()` accepts a unit or its
[`ProgramContext`](../analysis.md#calling-conventions) (reusing `.xref`).
Combines three sources: (1) `PROCEDURE DIVISION USING` (`using_parameters`
metadata), (2) `ENTRY "NAME" USING` statements (unit's own only — contained
programs' ENTRYs excluded), and (3) `LINKAGE SECTION` declarations (PICTURE,
USAGE, byte length, group).

```python
from lucille.cobol.analysis.program_signature import (
    ProgramSignatureExtractor, extract_signatures,
)

sig = ProgramSignatureExtractor().analyze(ast)      # ProgramSignature
sigs = extract_signatures(ast)                      # one per program_units()

sig.primary                     # PROCEDURE DIVISION entry (None if no USING)
sig.entry("ALTENTRY")           # case-insensitive lookup
sig.entry_points[0].call_example()   # 'CALL "SUBPGM" USING WS-A, WS-B RETURNING WS-RC'
sig.entry_points[0].returning        # PROCEDURE DIVISION ... RETURNING operand
sig.undeclared_parameters       # named by USING, absent from LINKAGE
sig.unreferenced_linkage        # LINKAGE 01-items no USING/RETURNING names
sig.unchecked                   # what could not be determined exactly
```

`SignatureParameter` holds `name`, `position`, `declared`, `level`, `picture`,
`usage`, `byte_length`, `is_group`, `occurs`, `direction`, `by_clause`,
`location`, and `declaration()`. `EntryPoint.kind` is `"procedure-division"`
or `"entry-statement"`. On a `FUNCTION-ID` unit, `is_function=True`
(serialized only when true) and `call_example()` renders `FUNCTION
DOUBLER(ARG-IN)`. `by_clause` (`"REFERENCE"`/`"VALUE"`) comes from
`using_parameter_modes` / `EntryStatement.parameter_modes` (#402);
`call_example()` emits `BY VALUE`/`BY REFERENCE` only when the mode changes.
Operand order is preserved verbatim everywhere. `RETURNING` counts as named so
it is never `unreferenced_linkage`.

**Direction grading (never guessed, via xref roles):**

* `write` + any read -> `input-output`; `write` only -> `output`; read only ->
  `input`.
* `call-argument` (BY REFERENCE) or `host-variable` (`_AMBIGUOUS_ROLES`) with
  no other write -> `unknown` + `unchecked` (`BY CONTENT`/`BY VALUE` CALL args
  record as `read`, not ambiguous; `EntryStatement` refs are dropped before
  grading).
* Duplicated group fields in xref -> `unknown`.
* `BY VALUE` entry parameters grade from the caller's view (`_as_passed`,
  #490): `input-output`/`output` -> `input` (`unknown` stays), per entry point.

CLI `program-signature` reports every unit in the file by default (`--program`
narrows); `analyze()` delegates LINKAGE indexing and per-entry parameter
population to `_index_linkage_declarations` and `_populate_entry_parameters`.
Tests: `tests/cobol/unit/analysis/test_program_signature.py`.

## CallInterfaceChecker

```python
from lucille.cobol.analysis.call_interface import CallInterfaceChecker

report = CallInterfaceChecker(copybook_paths=[...]).check_files(paths)
# or .check_results(batch_results) / .check_programs([(path, ast), ...])
# report.findings: list[CallInterfaceFinding] (kind/severity/message/caller/
#   callee/path/line/callee_path/position/argument/parameter)
# report.checked_calls / .external_calls / .unchecked / .errors
```

Checks every CALL across files against `ProgramSignatureExtractor` entries
(PROCEDURE DIVISION USING and ENTRYs; zero-USING callee = 0-arg primary).

**Copybook holes (`_copy_holes.py`).** Groups spanning an unexpanded `COPY`
(`items_with_copy_holes(unit)` from `omitted_copy_lines`) are never
length-checked: caller args go to `unchecked` and `ProgramSignatureExtractor`
leaves callee `byte_length=None` + `unchecked` rather than comparing against a
zero-byte placeholder.

**Finding kinds:**

* `argument-count` (`error`).
* `passing-mode` (`error`): callee BY VALUE requires caller BY VALUE; callee
  BY REFERENCE accepts REFERENCE, CONTENT, or an address BY VALUE (`ADDRESS OF
  x` or USAGE POINTER — length/usage skipped and noted, #294).
* `length`: shorter arg = `error` (except `info` against max-size buffers >=
  `MAX_BUFFER_BYTES` = 32760); longer arg = `info`.
* `usage` (`warning`): storage class via `_USAGE_CLASS` (`COMP`/`COMP-4`/
  `BINARY` agree), then numeric vs alphanumeric DISPLAY.
* `returning` (`warning`): RETURNING coded on one side only.

**Targets and argument shapes.** Resolves static names, nested programs via
`nested_program_called` (graph id `OUTER/INNER`), and dynamic CALL
`possible_values` (incomplete sets noted in `unchecked`; multi-target sets tag
`possible_targets` and cap severity at `warning`). Duplicate target
definitions across files are skipped and noted. `_argument_shape` (delegating
non-data-item tokens to `_literal_or_special_shape`) sizes quoted literals
(doubled quotes = 1 byte), `X'..'` (half digits), literal-length refmods
`(start:len)`, and subscripted elements (one occurrence); numeric literals,
figuratives, `ADDRESS OF`/`LENGTH OF`, `OMITTED`, duplicate names,
unsubscripted OCCURS, and non-literal-length refmods check count/mode only and
land in `unchecked`. Per-pair comparison runs through `_CallPairComparator`
(invoked by `_compare_one`).

Files parse in chunks of `_CHUNK_SIZE` and reduce to `_Interface`/`_CallSite`.
`check_results` maps lines to disk via `expansion_source_map` (`_on_disk`,
setting `origin_file` for copybook CALLs); `check_programs` and
`CalleeResolver` keep parsed lines (`lint --callee-path` maps them).
`CalleeResolver(callee_paths, copybook_paths=...)` looks up callees via
`find_callee_file` (`NAME` + `CALLEE_EXTENSIONS`, parsed once per resolver)
and returns `CalleeCheck(report, not_found)` (unparsed or PROCEDURE-less
callees noted in `unchecked`). Backs `call-check` and the `call-check` lint
rule ([lint.md](lint.md)). Tests:
`tests/cobol/unit/analysis/test_call_interface.py`,
`tests/cobol/unit/analysis/test_bug_patterns.py`.

## ProgramDiffer

Compares two `CobolProgram` ASTs semantically into a sorted `DiffChange` list
(unaffected by reformatting or line shifts).

```python
from lucille.cobol.analysis.ast_diff import ProgramDiffer

report = ProgramDiffer(rename_threshold=0.8).diff(old_ast, new_ast)
# report.changes: sorted list[DiffChange] (kind/category/symbol/detail/old/new/
#   old_location/new_location, .sign property: '+' | '-' | '~')
# report.changes_by_category() / .counts_by_kind() / .to_text() / .caveats
```

**Scope compared:**

* **Program**: `PROGRAM-ID`, present divisions, `PROCEDURE DIVISION USING`.
* **Files**: `SELECT`/`FD` attributes (`ORGANIZATION`, `ACCESS MODE`,
  `RECORD`/`ALTERNATE`/`RELATIVE KEY`, `FILE STATUS`, `ASSIGN`, `OPTIONAL`, FD
  presence/size/recording mode, FD vs SD), split across `_diff_file_select` and
  `_diff_file_fd` via `_file_change`.
* **Data**: keyed by `SECTION:QUALIFIED.PATH` (PICTURE, USAGE, level, VALUE,
  OCCURS, REDEFINES, SIGN/JUSTIFIED/SYNCHRONIZED/BLANK WHEN ZERO/EXTERNAL/
  GLOBAL, level-88s; flag comparison via `_data_flag_equal`). Unnamed entries
  (`ANONYMOUS-<level>-<line>`) key as positional `FILLER`. Subordinate
  reordering within a group emits `data-item-moved` with before/after byte
  offsets from `compute_record_layout` (via `SequenceMatcher`, level-88 order
  ignored, #545).
* **Procedures**: leading unnamed statements compare as `(PROCEDURE DIVISION)`
  (`ast_diff.UNNAMED_PARAGRAPH`, #516). Added, removed, renamed, moved, and
  body-changed procedures (collected via `_add_procedure` /
  `_collect_section_procedures`) plus per-statement diffs (classified via
  `_classify_move_or_perform_change` / `_classify_control_change`).

**Three-stage procedure matching:** (1) case-insensitive name match; (2)
structural fingerprint similarity (statement kinds + primary operands, nested
branches flattened and tagged via `HANDLER_CLAUSE_PHRASES` /
`_SEGMENT_OVERRIDES`, scored by `difflib.SequenceMatcher`, best-score-first
with name tie-break, threshold default 0.8; empty bodies never rename-match;
below-threshold pairs emit remove+add plus a near-miss caveat); (3) remaining
are adds/removes. Relative order (`SequenceMatcher`) detects pure moves
without line-number noise; owning sections compare through matched section
names (`_report_moves`' `section_names`, #311).

**Canonicalized spellings (not changes):** PICTUREs expand repeat counts
(`_picture_positions`: `X(2)` = `XX`); USAGE folds storage synonyms via
`_canonical_usage` (`COMP`/`BINARY`/`COMP-4`/`COMPUTATIONAL` agree; `COMP-5`
stays distinct); VALUEs canonicalize via `_canonical_value` (#543: figurative
singular/plural, `Decimal` numeric literals, case-insensitive hex,
case-sensitive quoted literals; `ALL` kept; padding not folded). Procedure
condition text is not canonicalized (`ZERO` vs `ZEROS` is `condition-changed`).

**Statement signatures:** `_statement_signature` dispatches across
`_flow_statement_signature`, `_branch_and_exec_signature`, and
`_data_and_io_signature` for MOVE, PERFORM, CALL
(`is_dynamic` + quoted static target #316), GO TO, IF, EVALUATE (WHEN
selectors tagged `FIG:`/`ID:`/`Literal:` #313), SEARCH, OPEN, EXEC SQL, EXEC
CICS, COMPUTE (`rounding_of` #517), INSPECT, STRING (`groups` #576), UNSTRING
(`delimiter_all` #316), ACCEPT, DISPLAY. Every other statement compares
operands, rendered text, and stripped `to_dict()` (incl. CANCEL's
`program_names_literal` #479 and arithmetic `rounded_targets`/`rounding_modes`)
so unmodelled edits over-report rather than diffing clean.

**Determinism and caveats:** total `_sort_key` order, sorted/deduped caveats.
Caveats record uncompared areas: contained program units, unrecognised nested
clauses, REPORT SECTION group clauses, level-66 RENAMES, extra
ENVIRONMENT/IDENTIFICATION content, duplicate procedure names, near-miss
renames, and statements outside named paragraphs. Tests:
`tests/cobol/unit/analysis/ast_diff/`.

### Diff Expectation Guardrail (`diff_expect.py`)

`analysis/diff_expect.py` verifies that a `DiffReport` stays within a declared
edit scope:

```python
from lucille.cobol.analysis.diff_expect import (
    DiffExpectation, ExpectViolation, ExpectReport,
    check_diff_expectations, expectation_from_cli, parse_expect_spec,
)

expectation = DiffExpectation(
    allowed_paragraphs=("CALC-TAX",),
    allowed_data_items=("WS-RATE",),
    allowed_files=("CUST-FILE",),
    allow_add=False, allow_remove=False, allow_reorder=False,
    fail_on_caveats=False,
)
result = check_diff_expectations(diff_report, expectation)  # ExpectReport
```

* **Matching:** case-insensitive by category + symbol. Procedure specs match
  paragraph/section names and `OLD -> NEW` renames (by old, new, or pair). Data
  specs accept bare leaf names, group prefixes, qualified paths, and optional
  section prefixes (`WORKING-STORAGE:WS-GROUP.WS-RATE`, rejecting mismatches
  like `WORKING-STORAGE:` vs `LINKAGE:`), stripping `#N` disambiguators.
  `FILE:` specs match SELECT/FD file changes and `FILE SECTION` data items
  (dotted `FILE:REC.FLD` routes to data; non-`FILE` section prefixes never
  match).
* **Structural gates:** structural additions (`paragraph-added`,
  `data-item-added`, `file-added`, etc.) require `allow_add`; structural
  removals require `allow_remove`; moves (`paragraph-moved`, `section-moved`,
  `data-item-moved`) require `allow_reorder`. Whenever any `allowed_*` scope is
  non-empty, structural changes must also be in scope (structural flags never
  bypass `--expect`). Statement edits inside an allowed paragraph remain in
  scope without `allow_add`/`allow_remove`.
  `fail_on_caveats=True` turns genuine `DiffReport.caveats` entries into
  `caveat` violations while ignoring `ProgramDiffer`'s unconditional ID/ENV
  structural scope disclaimers; when passed alone without scope or structural
  flags, diff changes are not rejected as `out-of-scope`.
* **CLI (`diff`):** `--expect SCOPE` (`paragraph:`, `data:`, `file:`, or bare),
  `--expect-paragraph`, `--expect-data`, `--expect-file`, `--allow-add`,
  `--allow-remove`, `--allow-reorder`, `--fail-on-caveats`. Attaches
  `expectation` to JSON (or appends `ExpectReport.to_text()` to text) and exits
  `1` (`FINDINGS`) on any violation. Tests:
  `tests/cobol/unit/analysis/test_diff_expect.py`.

## Caveats

`CallInterfaceReport` builds `caveats` from `unchecked`, unreadable files, and
external CALL targets; `ProgramSignature` appends `unchecked` after shared
gaps (`program-signature` CLI aggregates all units); `ProgramDiffer` prefixes
each side's input caveats with `old: `/`new: ` (`diff` CLI adds parse caveats).
`DiffReport.to_text()` and `CallInterfaceReport.to_text()` end with
`caveats_text` ([../cli.md](../cli.md#output-format)). Shared shape:
[../analysis.md](../analysis.md#calling-conventions).

**Fail-soft lookups.** `ast_diff` (unserializable statement clause key or
unsizable layout) and `program_signature` (unsizable parameter layout) fall
back gracefully and log at `DEBUG` with `exc_info=True` (enforced by
`tools/silent_except_ratchet.py`).

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [codebase.md](codebase.md) -- `CodebaseGraphBuilder`, `ReferenceChecker`, `UnusedCodeAnalyzer`
* [xref.md](xref.md), [move-linkage.md](move-linkage.md) -- xref roles, same-file `LinkageChecker`
* [lint.md](lint.md) -- `call-check` lint rule and SARIF output
* [../cli.md](../cli.md) -- `program-signature`, `call-check`, `diff`
