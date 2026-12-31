---
type: Module
title: DSL AST model, parser, and static helpers
description: lucille.mock.model dataclasses and category sets, dsl/parser.py architecture (_CutParser, parse_cut, parse_cut_all_errors), and shared DSL helpers (cut_names.py, pictures.py, stub_expectations.py).
tags: [dsl, model, parser, cut-names, pictures, stub-expectations]
timestamp: 2026-12-23T00:00:00Z
---

# DSL AST model, parser, and static helpers

Covers `src/lucille/mock/model.py` (the shared vocabulary between parser, analysis,
splicer, and engine), `src/lucille/mock/dsl/parser.py`, and the standalone DSL support
modules (`cut_names.py`, `pictures.py`, `stub_expectations.py`).

## Contents

- [AST model (`src/lucille/mock/model.py`)](#ast-model-srclucillemockmodelpy)
- [Category sets & constants](#category-sets--constants)
- [Parser (`dsl/parser.py`)](#parser-dslparserpy)
- [Data-name validation (`dsl/cut_names.py`)](#data-name-validation-dslcut_namespy)
- [PICTURE & value rendering (`dsl/pictures.py`)](#picture--value-rendering-dslpicturespy)
- [Stub expectation scanner (`dsl/stub_expectations.py`)](#stub-expectation-scanner-dslstub_expectationspy)
- [See also](#see-also)

## AST model (`src/lucille/mock/model.py`)

`model.py` carries almost no behavior beyond `describe()`, `keys()`, `all_mock_keys()`,
`hook_checks()`, `analysis_cases()`, and `VERIFY`/`EXPECT` operator tables. Every node
records 1-based `.cut` line numbers (default `0` for hand-built models) used by lint
diagnostics, editor navigation, and failure attribution.

| Class | Key fields | Notes |
|---|---|---|
| `MockCategory` (Enum) | 24 members: `CALL`, `DYNCALL`, `OPEN`, `CLOSE`, `READ`, `WRITE`, `REWRITE`, `DELETE`, `START`, `UNLOCK`, `SORT`, `MERGE`, `RELEASE`, `RETURN`, `SQL`, `CICS`, `DLI`, `ACCEPT`, `INITIATE`, `GENERATE`, `TERMINATE`, `PARAGRAPH`, `SECTION`, `BRANCH` | `.keyword` maps `DYNCALL` -> `"CALL"`, everything else to its name. `DYNCALL` is distinct from `CALL` so `(category, key)` maps never cross-match static and dynamic calls |
| `MockDirective` | `category`, `key`, `body_lines`, `rows`, `file_status`, `cics_condition`, `terminal_row`, `captures`, `capture_lines`, `row_lines`, `body_line_numbers`, `terminal_line`, `csv_rows`, `real_source`, `real_line`, `real_file`, `real_sql`, `real_cics` | `rows` and `body_lines` are mutually exclusive; `.file_key` strips READ/OPEN qualifiers for FILE STATUS lookup; `.is_real` checks `real_source`; `.program_name` is a v1-compat alias for `.key`; `.describe()` renders `.cut`-style text |
| `CsvRows` | `path`, `line`, `position`, `base`, `positional` | Deferred `FROM CSV` entry resolved by `engine/csv_rows.py` before downstream gates |
| `ExpectDirective` | `data_name`, `expected_value`, `line`, `operator` | `operator` is canonical in `EXPECT_OPERATORS` (default `"="`) |
| `VerifyDirective` | `category`, `key`, `expectation`, `line`, `order`, `other_category`, `other_key` | `.keys()` returns 1 key (count) or 2 keys (BEFORE/AFTER ordering); `.program_name` is a v1-compat alias for `.key` |
| `HookStep` | `kind`, `target`, `value`, `thru`, `line` | One `MOVE` or `PERFORM` step inside a suite hook or multi-call `MockTestCase.steps` |
| `HookCheck` | `hook`, `step`, `case`, `for_case` | Synthetic `MockTestCase` wrapper produced by `MockTestSuite.hook_checks()` for static checks |
| `RealFile` | `file`, `source`, `line`, `anchor` | `USE REAL FILE <file> [FROM "<path>"]` declaration |
| `RealSql` | `ddl`, `seed`, `line`, `anchor` | `USE REAL SQL [FROM "<ddl>"] [SEED "<seed>"]` declaration |
| `FileCheck` | `file`, `path`, `kind`, `line` | `EXPECT FILE ... MATCHES` or `SAVE FILE ... TO` directive |
| `DataProvider` | `name`, `line`, `header`, `rows`, `row_lines` | Parser-internal only; expanded and discarded by `_expand_providers` before `parse_cut()` returns |
| `MockTestCase` | `name`, `mocks`, `real_files`, `real_sql`, `real_cics`, `real_ims`, `file_checks`, `setup_moves`, `setup_move_lines`, `perform_target`, `perform_thru`, `expectations`, `verifications`, `line`, `tags`, `steps`, `template_name` | `template_name` is set on `PROVIDER`-expanded rows for report label lookup |
| `MockTestSuite` | `name`, `test_cases`, `line`, `program_path`, `program_line`, `before_all_steps`, `before_each_steps`, `after_each_steps`, `after_all_steps`, `before_each_mocks`, `before_all_mocks`, `overridden_defaults`, `profiles`, `profile_lines` | `all_mock_keys()` returns distinct `(category, key)` pairs in **first-appearance order** (load-bearing for tally naming, driver layout, and splicing) |

## Category sets & constants

| Constant | Contents / purpose |
|---|---|
| `FILE_OP_CATEGORIES` | 12 categories: `OPEN`, `CLOSE`, `READ`, `WRITE`, `REWRITE`, `DELETE`, `START`, `UNLOCK`, `SORT`, `MERGE`, `RELEASE`, `RETURN` |
| `FILE_STATUS_CATEGORIES` | 8 categories supporting `FILE-STATUS IS` and implicit `MOVE "00"`: `OPEN`, `CLOSE`, `READ`, `WRITE`, `REWRITE`, `DELETE`, `START`, `UNLOCK` |
| `EXEC_CATEGORIES` | `SQL`, `CICS`, `DLI` (quoted prefix keys) |
| `REPORT_WRITER_CATEGORIES` | `INITIATE`, `GENERATE`, `TERMINATE` |
| `FLOW_CATEGORIES` | `PARAGRAPH`, `SECTION` |
| `PROBE_CATEGORIES` | `PARAGRAPH`, `SECTION`, `BRANCH` |
| `ROWS_CATEGORIES` | `SQL`, `READ`, `RETURN`, `CALL`, `DYNCALL`, `DLI`, `CICS`, `ACCEPT` |
| `SEQUENCED_CALL_CATEGORIES` | `CALL`, `DYNCALL`, `DLI`, `CICS`, `ACCEPT` (mandatory `TERMINAL`) |
| `TERMINAL_CATEGORIES` | `READ`, `RETURN` + `SEQUENCED_CALL_CATEGORIES` (excludes `SQL`) |
| `CAPTURE_CATEGORIES` | `CALL`, `DYNCALL` |
| `REAL_ORGANIZATIONS` | `SEQUENTIAL`, `RECORD SEQUENTIAL`, `LINE SEQUENTIAL`, `LINE-SEQUENTIAL` |
| `EXPECT_FAIL_CONDITIONS` / `EXPECT_OPERATORS` | Maps each canonical operator to its negated COBOL `IF` guard |
| `VERIFY_ORDER_WORDS` | `BEFORE`, `AFTER` |
| `READ_ACCESS_WORDS` / `OPEN_MODE_WORDS` | Valid `READ` access forms (`NEXT`, `PREVIOUS`, `KEY`) and `OPEN` modes (`INPUT`, `OUTPUT`, `I-O`, `EXTEND`) |
| `SUITE_PHASE_ID` | `"SUITE"`, the `UT-CURRENT-CASE` value during `BEFORE-ALL`/`AFTER-ALL` |

## Parser (`dsl/parser.py`)

### Entry points

- `parse_cut(text: str) -> MockTestSuite` — fail-fast single-pass parser raising
  `CutParseError` with 1-based line number on the first error.
- `parse_cut_all_errors(text: str) -> tuple[MockTestSuite | None, list[CutParseError]]` —
  multi-error recovery entry point for `lu mock lint` and IDE tooling while preserving
  `parse_cut`'s fail-fast contract.
- `branch_key(raw: str) -> str` — normalizes branch probe keys (`WHEN 2` / `when other` /
  `#n` -> `WHEN_2` / `WHEN_OTHER`).

### Line preparation & `_CutParser` state machine

1. **Line splitting**: splits on `\n` / `\r\n` / `\r` only via
   `lucille.core.lines.split_source_lines` (never `str.splitlines()`, which splits on form
   feeds, VT, NEL, and U+2028 and shifts line numbers). Every `.cut` reader (`parser.py`,
   `engine/checks.py`, `project/discovery.py`, `dsl/stub_expectations.py`,
   `analysis/assertion_labels.py`, `report/record_rewrite.py`) shares this splitter.
2. **Blank & macro preparation (`_prepare`)**: `_plain_blanks` turns non-ASCII whitespace
   (e.g. NBSP) outside quoted literals into plain spaces so spliced mock lines never break
   `cobc`. `analysis.cics_resp.expand_dfhresp_text` expands `DFHRESP(...)` and
   `DFHVALUE(...)` outside string literals and inline `*>` comments.
3. **Inline comments**: outside plain `MOCK` bodies, trailing `*>` comments outside quotes
   are stripped via `lucille.mock._lines.strip_inline_comment`. Plain `MOCK` body lines keep
   their `*>` comments intact for `cobc`.
4. **Dispatch tables**: `_CutParser` holds `suite`, `case`, `in_mock`, open hook block, and
   open `PROVIDER`. Each non-blank line dispatches first-match through two ordered
   `(regex, handler)` tables:
   - `_MOCK_BODY_STATEMENTS` (while `in_mock` is open; entries flagged `ROWS`-only or
     general): `END-MOCK`, `FILE-STATUS IS` (before the `ROWS`-row fallback so it works
     inside `MOCK READ ... ROWS`), `CONDITION IS`, `CAPTURE ARG`, `FROM CSV`, `TERMINAL`,
     then either `ROWS` row parsing (`_split_top_level` with `_is_decimal_comma` preserving
     decimal commas including leading-comma literals `,50`/`-,25`/`+,25`, and
     `_COBOL_DATA_WORD` accepting digit-prefixed COBOL data-names containing a letter) or
     verbatim COBOL `body_lines`. `_recover_after_error` checks `_HEADER_RE` and
     `_PROVIDER_ROW_RE` so a single malformed `ROW` keeps `current_provider` open in
     `parse_cut_all_errors`.
   - `_STATEMENTS` (top-level): `*>` comments, `TESTSUITE`, `PROGRAM`, `USE PROFILE`,
     `BEFORE-*`/`AFTER-*`/`END-*`, `PROVIDER`/`HEADER`/`ROW`, `TESTCASE`, `USE REAL ...`,
     `MOCK` (quoted, then bare, then fail-closed malformed-`MOCK` error), `MOVE`,
     `PERFORM`, `EXPECT`, `EXPECT FILE`, `SAVE FILE`, `VERIFY` (branch, quoted, bare), else
     `CutParseError: unrecognized statement`.
5. **Fail-closed mock-body guards**:
   - `_reject_body_sentence_period` refuses sentence-terminating periods outside quotes and
     comments in `MOCK` bodies and `ROWS`/`TERMINAL` values (a period inside a `WHEN` arm
     breaks the generated `EVALUATE UT-CURRENT-CASE`).
   - `_reject_body_control_flow` refuses out-of-line `PERFORM <para>`, `GO TO`, `GOBACK`,
     `STOP RUN`, and `EXIT PROGRAM` inside `MOCK` bodies (inline `PERFORM VARYING/UNTIL/n
     TIMES ... END-PERFORM` is allowed). Errors are held until `END-MOCK` so an unclosed
     `MOCK` still reports `"unterminated MOCK"`.
   - `_reject_unterminated_literal` catches unclosed quotes in `MOVE`/`EXPECT`/`ROWS`/
     `TERMINAL`/`ROW` values.
6. **Finalization (`finish()`)**: verifies a `TESTSUITE` was opened, no `MOCK` or hook
   block was left open, no hook references a `PROVIDER` placeholder
   (`_reject_hook_placeholders`), merges `BEFORE-*` mocks into every `TESTCASE`, and runs
   `_expand_providers`.
7. **Golden error coverage**: `tests/mock/unit/test_dsl_parse_error_golden.py` pins error
   messages and line numbers across mutated fixture `.cut` files (`LUCILLE_UPDATE_GOLDEN=1`
   to regenerate); `tests/mock/unit/test_dsl_parser.py` covers grammar edge cases.

## Data-name validation (`dsl/cut_names.py`)

`check_cut_data_names` (orchestrated via `_CutNameCheck`: `check_steps`, `check_cases`,
`check_mocks`) resolves every `.cut` data name against the compiled program text so typos
fail at their `.cut` line during `lint`/`run` rather than as opaque `cobc` errors:

- **Checked positions**: setup/hook `MOVE` targets, `EXPECT` data-names, non-`UT-CAP-`
  `CAPTURE ... INTO` targets, `ROWS`/`TERMINAL` fields, single-word bare values in
  `MOVE`/`EXPECT`/`ROWS`/`TERMINAL`, and single-line `MOVE <val> TO <targets>` in `MOCK`
  bodies. Every word in a qualified/subscripted name is checked.
- **Known-name posture**: deliberately loose so valid `cobc` names are never refused — any
  COBOL word present in the normalized program text (comments/literals stripped, including
  copybooks and generated SQLCA), suite-declared harness items (fixed fields, tallies,
  `UT-CAP-` captures, synthesized `DFHEIBLK`/`DLIDIB`), or special registers. Non-name
  expressions (`LENGTH OF`, `FUNCTION ...`) are skipped.
- Also exposes `data_item_levels`, `data_item_paths`, `conditions_without_false`, and
  `undeclared_program_names`.

## PICTURE & value rendering (`dsl/pictures.py`)

Shared by `dsl/generator/`, `engine/build.py`, `engine/csv_rows.py`, `report/record_rewrite.py`,
and `report/json_report.py`:

- `numeric_scale`, `is_alphanumeric_picture`, `is_numeric_edited_picture` (recognizing both
  standard editing symbols and custom `SPECIAL-NAMES. CURRENCY SIGN IS` symbols outside
  `XANGUE` and plain numeric `9SVP`), `has_p_scaling` classify COBOL `PICTURE` strings.
- `display_numeric_value` and `render_expect_value` turn GnuCOBOL `-std=mvs` `DISPLAY`
  output into `.cut` literals: honors `DECIMAL-POINT IS COMMA`, strips `-` from negative
  zero (`-0.00` -> `0.00`/`0,00`), quotes alphanumeric values (even numeric-looking ones
  like `-3` or `007` in `PIC X`), and rejects control characters in quoted literals.
- `field_pictures`, `numeric_edited_fields` (including `BLANK WHEN ZERO` items via
  `_blank_when_zero_fields`), `condition_names`, `table_fields`,
  `address_fields`, and `clock_value_fields` (`ACCEPT ... FROM DATE/TIME/DAY/DAY-OF-WEEK`
  or `MOVE FUNCTION CURRENT-DATE`) extract program-wide field metadata from `CobolProgram`.
- `_SPECIAL_REGISTERS` tracks registers such as `RETURN-CODE` for batch result stubs.

## Stub expectation scanner (`dsl/stub_expectations.py`)

Raw-text scanner over `.cut` files that already passed `parse_cut()` (guaranteeing balanced
`MOCK`/`END-MOCK` pairs and valid `PROVIDER` boundaries):

- `scan_stub_expectations(cut_text, suite)` collects case/provider headers and `PERFORM`
  lines via `_scan_cut_headers`, classifies each non-mock line via `_classify_stub_line`
  (`_resolve_stub_owner` / `_owning_header_for_line`), and returns `StubScanResult` with:
  - `stubs` (`StubExpectation`): valid `*> STUB EXPECT <data-name> [-- <note>]` comments
    attributed to their ordinary (non-`PROVIDER`) `TESTCASE`.
  - `counts` (`CountStub`): `*> VERIFY <mock> WAS CALLED <count not exact ...>` comments
    (`COUNT_NOT_EXACT`) for declared mocks placed after the case's last `PERFORM`.
  - `skipped` (`SkippedStub`): non-data stubs (`_ANY_STUB_RE` match failing `_STUB_RE`,
    such as `*> STUB EXPECT READ F`), stubs in `PROVIDER` templates, above `PERFORM`, or
    on unmocked clock-filled fields (`clock_value_fields`).
- `skip_unsubscripted_table_stubs` filters out stubs naming unsubscripted `OCCURS` tables.

## See also

- [syntax.md](syntax.md) — user-facing `.cut` grammar and directive semantics
- [real-and-screens.md](real-and-screens.md) — `USE REAL ...` directives and `.screens`
- [generator.md](generator.md) — how starter `.cut` files are scaffolded
- [../report.md](../report.md) — `record_rewrite.py` consuming `StubScanResult`
