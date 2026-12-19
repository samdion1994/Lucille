---
type: Module
title: .cut DSL syntax and directives
description: Complete .cut grammar, case/order rules, EXPECT/VERIFY forms, suite hooks, USE PROFILE, MOCK categories and body directives (FILE-STATUS, CONDITION, CAPTURE, DFHRESP), ROWS/TERMINAL/CSV sugar, PROVIDER tables, and STUB EXPECT conventions.
tags: [dsl, syntax, grammar, cut-file, directives]
timestamp: 2026-12-19T00:00:00Z
---

# `.cut` DSL syntax and directives

Full language specification for `.cut` test files parsed by `src/lucille/mock/dsl/parser.py`.
For real-execution directives (`USE REAL CALL`, `USE REAL FILE`, `USE REAL SQL`) and
`.screens` sessions, see [real-and-screens.md](real-and-screens.md). For the AST model and
parser internals, see [model-and-parser.md](model-and-parser.md).

## Contents

- [Top-level grammar & case rules](#top-level-grammar--case-rules)
- [EXPECT assertions](#expect-assertions)
- [VERIFY directives & probes](#verify-directives--probes)
- [Suite hooks & USE PROFILE](#suite-hooks--use-profile)
- [MOCK categories & key forms](#mock-categories--key-forms)
- [Mock-body directives](#mock-body-directives)
- [ROWS, TERMINAL, and FROM CSV](#rows-terminal-and-from-csv)
- [PROVIDER parameterized cases](#provider-parameterized-cases)
- [STUB EXPECT & call-count comments](#stub-expect--call-count-comments)
- [Gotchas](#gotchas)

## Top-level grammar & case rules

```
TESTSUITE "<name>"
[ PROGRAM "<path relative to this .cut>" ]
[ USE PROFILE "<name>" ]*
[ BEFORE-ALL ... END-BEFORE ]
[ BEFORE-EACH ... END-BEFORE ]
[ AFTER-EACH ... END-AFTER ]
[ AFTER-ALL ... END-AFTER ]

[ PROVIDER <name>
      HEADER <col>, ... [, <col>]*
      ROW <value>, ... [, <value>]* [ ROW ... ]* ]*

TESTCASE "<name>" [ TAGS "<tag>" ... ] [ USING PROVIDER <name> ]
    [ MOCK <category> <key> [ROWS]
          <body lines, directives, or ROWS entries>
      END-MOCK ]*
    [ [ MOVE <value> TO <target> ]*
      PERFORM <paragraph> [ THRU|THROUGH <paragraph> ] ]*   (earlier calls)
    [ MOVE <value> TO <target> ]*
    PERFORM <paragraph> [ THRU|THROUGH <paragraph> ]
    [ EXPECT <data-name> [NOT] TO BE [GREATER|LESS THAN [OR EQUAL TO]] <value> ]*
    [ VERIFY [<category>] <key> WAS CALLED|PERFORMED <expectation> ]*
    [ VERIFY [<category>] <key> WAS CALLED|PERFORMED BEFORE|AFTER [<category>] <key> ]*
```

- **Suite header**: exactly one `TESTSUITE` per file (a second raises `CutParseError`).
  `PROGRAM "<path>"` is optional, at most once, directly after `TESTSUITE` (before any
  `TESTCASE`, hook, or `PROVIDER`); `src/lucille/mock/project/discovery.py`'s
  `read_program_line` reads it from raw text so pairing survives later syntax errors.
- **Comments & blanks**: blank lines are skipped. Outside a `MOCK` body, `*>` lines are
  comments and trailing `*>` comments outside quotes are stripped via
  `lucille.mock._lines.strip_inline_comment`. Inside a plain `MOCK` body, `*>` lines pass
  through verbatim to COBOL; inside structured mock lines (`ROWS`, `TERMINAL`, `CAPTURE`,
  `FILE-STATUS`, `END-MOCK`), trailing `*>` comments are stripped.
- **Case sensitivity**: all DSL keywords are uppercase (`testsuite` is rejected). One
  deliberate exception: **`END-MOCK` is case-insensitive and allows an optional trailing
  period** (`END-MOCK.`, `end-mock`) so a typo does not swallow the rest of the file. Bare
  keys are upper-cased; quoted keys are preserved verbatim. `PERFORM` targets and `THRU`
  ends are case-insensitive COBOL names.
- **Section-qualified paragraphs**: a paragraph shared by two `SECTION`s is qualified as
  `X OF S` or `X IN S` (normalized to uppercase `X OF S` via `_PROCEDURE_QUALIFIER`,
  `_bare_key`, `_upper_cobol_name`) in `PERFORM` (either end of `THRU`), `MOCK PARAGRAPH`,
  `VERIFY PARAGRAPH`, and `BEFORE|AFTER PARAGRAPH`. Only `PARAGRAPH` takes a qualifier;
  branch keys still use the bare paragraph name (`X@<line>/ELSE`).
- **Tags**: `TAGS "<tag>" ...` may appear before or after `USING PROVIDER` (at most once
  per `TESTCASE`; empty/blank tags raise `CutParseError`). Tags drive `--tag` filtering and
  reporting with no runtime semantics.
- **Multi-call cases & statement order**: every `MOVE` and `PERFORM` before the final
  `PERFORM` becomes a `HookStep` on `MockTestCase.steps` (`_close_call`), run in order
  after `BEFORE-EACH` and before the final `setup_moves`, with `UT-EARLY-EXIT` reset after
  each step and `VERIFY` counting all calls. `hook_checks()` gates each step under hook
  `"TESTCASE"`, and `UNMATCHED_MOCK` fires only if no call reaches a mock. Order is
  fail-closed: `EXPECT`/`VERIFY` before the first `PERFORM`, `MOVE`/`PERFORM` after an
  assertion, and `MOVE` after the last `PERFORM` all raise `CutParseError`. `MOCK` blocks
  may sit anywhere in a `TESTCASE`. Dotted data names (`IN-REC.CUST-ID`) are refused with a
  suggestion to use `OF`.

## `EXPECT` assertions

- **Operators**: `EXPECT <name> [NOT] TO BE [GREATER THAN|LESS THAN [OR EQUAL TO]] <value>`
  normalizes to canonical `ExpectDirective.operator` in `model.EXPECT_OPERATORS` (`=`,
  `NOT =`, `>`, `NOT >`, `<`, `NOT <`, `>=`, `NOT >=`, `<=`, `NOT <=`, default `=`).
  `splicer/driver.py` indexes `model.EXPECT_FAIL_CONDITIONS` to emit the negated `IF`
  failure guard (`>=`/`<=` negate to `<`/`>`).
- **Abbreviated combined conditions**: unquoted `AND`/`OR` in `<value>` (`TO BE GREATER
  THAN 0 AND < 10`, `TO BE 7 OR 8`) is negated whole as `IF NOT (<name> <op> <value>)`; for
  a negated operator (`NOT TO BE 7 OR 8`), the guard is `IF (<name> = 7 OR 8)` so `NOT`
  does not distribute across the tail.
- **Fail-closed value checks**: dangling comparison words (`TO BE GREATER 5`, `OR EQUAL 5`)
  and values starting with a relational symbol (`TO BE > 0`) raise `CutParseError`
  (`_reject_dangling_phrase`), including after `PROVIDER` substitution. Sentence-ending
  periods outside quotes (`EXPECT WS-X TO BE 5.`, or on setup/hook `MOVE` values) raise
  `CutParseError` (`_reject_sentence_period`). Unterminated string literals raise
  `CutParseError` (`_reject_unterminated_literal`).
- **Numeric-edited fields**: `EXPECT <numeric-edited> [NOT] TO BE [<cmp>] <unquoted number>`
  (including all-numeric abbreviated combined conditions) de-edits into `UT-DEEDIT-VALUE`
  (`PIC S9(18)V9(13)`) before comparing (`driver._compares_by_value`,
  `driver._combined_by_value`, `dsl.pictures.numeric_edited_fields`), supporting `.` or `,`
  under `DECIMAL-POINT IS COMMA`. Quoted values and data-names compare directly; FAIL
  output still displays the edited text.
- **Level-88 condition-names**: `EXPECT <88-name> [NOT] TO BE TRUE|FALSE` emits
  `IF NOT <name>` / `IF <name>` (`driver._condition_name_truth`) and prints `got TRUE/FALSE`
  on failure. Ordering phrases with `TRUE`/`FALSE` raise `CutParseError`.
- **Subscripts, ref-mod, and qualification**: `EXPECT` data-names, `MOVE` targets,
  `CAPTURE ... INTO`, and `*> STUB EXPECT` share `_SUBSCRIPTED_NAME`: `OF`/`IN` qualifiers
  plus one non-nested `(...)` group (`CUST-TAB IN OUT-REC (2)`, `WS-TABLE(1, 1)`,
  `FIELD(1:5)`). Nested parens fail closed.

## `VERIFY` directives & probes

- **Counts**: `VERIFY [<category>] <key> WAS CALLED|PERFORMED <expectation>`. `CALLED` and
  `PERFORMED` are interchangeable; omitting `<category>` with a quoted key defaults to
  static `CALL` (v1 compat). `model.parse_verify_expectation` validates `<expectation>` at
  parse time: `ONCE`, `NEVER`, `AT LEAST ONCE`, or `<n> TIMES` (case-insensitive).
- **Ordering**: `VERIFY <a> WAS CALLED BEFORE|AFTER <b>` (`model.VERIFY_ORDER_WORDS`)
  populates `VerifyDirective.order`, `other_category`, and `other_key` (normalized
  `expectation` = `BEFORE|AFTER <keyword> <key>`). `BEFORE` compares first calls; `AFTER`
  compares last calls; either side uncalled fails. Self-ordering or malformed tails raise
  `CutParseError`. `VerifyDirective.keys()` returns both sides for `VERIFY_WITHOUT_MOCK`,
  driver guards, and real-program filtering.
- **Flow probes**: a `VERIFY` on a `PARAGRAPH`/`SECTION` not `MOCK`ed by the case counts
  real entries (`analysis.flow_probes`). `VERIFY_WITHOUT_MOCK` skips `FLOW_CATEGORIES`;
  `find_flow_probe_plans` refuses `UNRESOLVED_PROBE_TARGET`, `PROBE_HEADER_LAYOUT`,
  `PROBE_ON_MOCKED_TARGET`, and `PROBE_ON_ALTERED_PARAGRAPH`.
- **Branch probes**: `VERIFY BRANCH "<PARA>@<line>[:<col>]/<arm>" WAS TAKEN ...`
  (`MockCategory.BRANCH`, never mockable; `model.PROBE_CATEGORIES`; also valid after
  `BEFORE|AFTER`). `branch_key` normalizes `WHEN 2` / `when other` / `#n` to `WHEN_2` /
  `WHEN_OTHER`. `flow_probes.find_arm` walks statements including clause bodies and falls
  back to a paragraph's sole `IF`/`EVALUATE` if edits shifted line numbers (`_moved_branch`).
  Branches inside a mocked statement's lifted clause body are refused
  (`PROBE_IN_MOCKED_CLAUSE`). Unresolvable/layout-blocked branches do not abort a replayed
  suite; `missing_branch_probes` fails only their `VERIFY` with
  `got no such branch: <reason>`. Generated reach checks carry `*> reach check`
  (`branch_reach.REACH_CHECK_MARK`) so `run --record-expectations` can demote false
  positives to `*> NOTE:` via `record_rewrite.demote_reach_checks`.

## Suite hooks & `USE PROFILE`

- **Hooks**: at most one each of `BEFORE-ALL`, `BEFORE-EACH`, `AFTER-EACH`, `AFTER-ALL` per
  `TESTSUITE`, after `TESTSUITE`/`PROGRAM`/`USE PROFILE` and before the first `TESTCASE`.
  `BEFORE-*` closes with `END-BEFORE`; `AFTER-*` closes with `END-AFTER`.
- **Steps**: `MOVE` and `PERFORM` lines become `HookStep`s on `before_all_steps`,
  `before_each_steps`, `after_each_steps`, and `after_all_steps`. Runtime order:
  `BEFORE-ALL` once -> `UT-SAVE-STATE`; per case: `UT-RESET-WORKING-STORAGE` +
  `UT-RESTORE-STATE` (if `BEFORE-ALL` has steps) -> `BEFORE-EACH` -> case `steps` &
  `setup_moves` -> `PERFORM` -> `EXPECT`/`VERIFY` -> `AFTER-EACH`; `AFTER-ALL` once at end.
  `BEFORE-ALL`/`AFTER-ALL` run under `UT-CURRENT-CASE = SUITE_PHASE_ID` (`"SUITE"`) with
  `before_all_mocks`. `UT-EARLY-EXIT` resets to `"N"` after `BEFORE-EACH` and before
  `AFTER-EACH` whenever that block has a `PERFORM`; `VERIFY` baselines reset after
  `BEFORE-EACH` `PERFORM`s. `EXPECT`/`VERIFY` are `TESTCASE`-only.
- **Static checks**: `MockTestSuite.hook_checks()` builds synthetic `HookCheck` cases
  included in `analysis_cases()`, so hook `PERFORM`s count for reachability, terminators,
  and flow mocks.
- **Shared mocks**: `BEFORE-*` blocks (not `AFTER-*`) may declare `MOCK` directives. They
  desugar into every `TESTCASE`'s `mocks` list with precedence `TESTCASE` > `BEFORE-EACH` >
  `BEFORE-ALL`. Shared mocks are refused `UNMATCHED_MOCK` only if **no** case or hook step
  in the whole suite (including cases excluded by `--case`/`--tag`) reaches them.
- **`USE PROFILE "<name>"`**: suite-level (before first `TESTCASE`, stored in
  `MockTestSuite.profiles`/`profile_lines`) or inside a `TESTCASE` before any `PERFORM`
  (`_has_performed`). Opts into `[mock.profiles.<name>]` in `lucille.toml`;
  `engine/profiles.py` expands active profiles as `BEFORE-EACH` defaults while preserving
  case-level overrides.

## `MOCK` categories & key forms

Two key syntaxes: **quoted** (`"[^"]*"`, case preserved) and **bare COBOL word**
(`[A-Za-z0-9][A-Za-z0-9-]*`, upper-cased). `MockCategory` has 24 members (`BRANCH` is
`VERIFY`-only):

| Category enum | `.cut` keyword & key shape | Notes |
|---|---|---|
| `CALL` | `CALL "<name>"` or `MQ "<name>"` | Static CALL; `MQ` is pure sugar for `CALL` |
| `DYNCALL` | `CALL <identifier>` (bare) | Dynamic CALL; never spelled `DYNCALL` in `.cut` |
| `SQL`, `CICS`, `DLI` | `SQL`/`CICS`/`DLI` `"<prefix>"` | Prefix-matches normalized `EXEC` text |
| `OPEN`, `CLOSE`, `READ`, `WRITE`, `REWRITE`, `DELETE`, `START`, `UNLOCK` | `<VERB> <file-or-record>` (bare) | `FILE_STATUS_CATEGORIES` (8); WRITE/REWRITE key on record name |
| `SORT`, `MERGE`, `RELEASE`, `RETURN` | `<VERB> <sd-or-record>` (bare) | Plain/mixed SORT/MERGE key on SD; `RELEASE` on record; `RETURN` on SD (supports `ROWS ... TERMINAL`) |
| `ACCEPT` | `ACCEPT <data-name>` (bare) | Supports `ROWS ... TERMINAL` |
| `INITIATE`, `GENERATE`, `TERMINATE` | `<VERB> <report-or-group>` (bare) | `REPORT_WRITER_CATEGORIES`; free-form body only, no `ROWS`/`FILE-STATUS` |
| `PARAGRAPH`, `SECTION` | `<VERB> <name>` (bare; `X OF S` for `PARAGRAPH`) | `FLOW_CATEGORIES`; flow-target mocks, not boundaries |
| `BRANCH` | `VERIFY BRANCH "<PARA>@<line>[:<col>]/<arm>"` | `VERIFY`-only (`PROBE_CATEGORIES`) |

- **Qualified `READ` forms**: `MOCK READ <file> NEXT | PREVIOUS | KEY [<alt-key>]` (and
  matching `VERIFY READ <file> <form>`). Valid only on `READ`. Stored in `key`
  (`"CUST-KSDS NEXT"`), while `MockDirective.file_key` returns the bare file name.
  `refusal.matching_directives` picks the most specific matching directive (`_match_specificity`),
  so bare `MOCK READ <file>` remains the fallback.
- **Qualified `OPEN` modes**: `MOCK OPEN <file> INPUT | OUTPUT | I-O | EXTEND` (and
  matching `VERIFY OPEN <file> <mode>`). Valid only on `OPEN`. Most-specific match is
  chosen per file on multi-file `OPEN` statements.

## Mock-body directives

- **`FILE-STATUS IS <mnemonic-or-code>`**: allowed once inside `FILE_STATUS_CATEGORIES`
  (`OPEN`, `CLOSE`, `READ`, `WRITE`, `REWRITE`, `DELETE`, `START`, `UNLOCK`), including
  inside `MOCK READ ... ROWS`. Mnemonics: `SUCCESS`, `END-OF-FILE`, `DUPLICATE-KEY`,
  `RECORD-NOT-FOUND`, `FILE-NOT-FOUND`, `ALREADY-OPEN`, `NOT-OPEN`, `NO-CURRENT-RECORD`,
  or a quoted 2-char code (`"92"`). Every eligible file-op mock also gets an implicit
  `MOVE "00"` before its body whenever the file declares `FILE STATUS`. Malformed
  `FILE-STATUS` lines fail closed with `CutParseError`.
- **`CONDITION IS <condition>`**: allowed once inside a non-`ROWS` `MOCK CICS "..."` body
  (`MockDirective.cics_condition`). Dispatches `GO TO <label>` for the active
  `HANDLE CONDITION` (`IGNORE` is a no-op; unhandled falls to `ERROR`). Lint refuses
  `UNSUPPORTED_CICS_CONDITION` if uncovered, `RESP`/`NOHANDLE` is present, or `PUSH`/`POP
  HANDLE` is used.
- **`CAPTURE ARG <n> INTO <target>`**: allowed inside `CALL`/`MQ`/`DYNCALL` bodies
  (including `ROWS` blocks). `<n>` is a 1-based positive integer (duplicates or `<= 0`
  raise `CutParseError`). Emits `MOVE <real-arg-n> TO <target>` per physical call site
  before the mock body; **last call wins** on repeated calls. Refused with
  `CAPTURE_ARG_OUT_OF_RANGE` if `<n>` exceeds any matching site's `USING` count anywhere
  in the program. Targets starting with `UT-CAP-` (`splicer.captures.CAPTURE_TARGET_PREFIX`)
  are synthesized in `WORKING-STORAGE` with matching PICTURE/USAGE and per-case reset;
  mismatched layouts across sites, unmirrorable types (tables, `COMP-1`/`POINTER`,
  non-`DISPLAY` groups), or colliding names fail closed with `UNRESOLVED_CAPTURE_TARGET`.
- **`DFHRESP(...)` & `DFHVALUE(...)`**: expanded during parser `_prepare` via
  `analysis.cics_resp.expand_dfhresp_text` on every non-comment line outside string
  literals and inline `*>` comments (mock bodies, `ROWS`/`TERMINAL`, `MOVE`, `EXPECT`).
  Unknown names raise `CutParseError`.

## `ROWS`, `TERMINAL`, and `FROM CSV`

- **Supported categories (`model.ROWS_CATEGORIES`)**: `SQL`, `READ`, `RETURN`, `CALL`,
  `DYNCALL`, `MQ` (sugar for `CALL`), `DLI`, `CICS`, `ACCEPT`. `ROWS` and free-form
  `body_lines` are mutually exclusive. Each `( FIELD = value, ... )` row splits on
  top-level commas (`_split_top_level`: quote-aware, preserves decimal commas between
  digits under `DECIMAL-POINT IS COMMA`) and accepts `OF`/`IN`-qualified and subscripted
  field references. An empty `ROWS` block with no inline rows and no `FROM CSV` raises
  `CutParseError`.
- **`TERMINAL ( FIELD = value, ... )` (`model.TERMINAL_CATEGORIES`)**:
  - **SQL**: forbidden (`CutParseError`); exhaustion always sets `SQLCODE = 100` (and
    `SQLSTATE = "02000"` when the program names `SQLSTATE`). Each row prefixes `MOVE 0 TO
    SQLCODE` (and `"00000"` to `SQLSTATE`) before the row's own `MOVE`s so an explicit
    `SQLCODE = -305` wins.
  - **READ**: optional if the file has `FILE STATUS` or all sites have a liftable `AT END`
    (or `INVALID KEY` for keyed `READ`). Exhaustion is additive: `MOVE "10"` (sequential)
    or `"23"` (keyed) into the status field, followed by `TERMINAL` `MOVE`s (so `TERMINAL`
    can override status and also set application EOF flags).
  - **RETURN**: has no `FILE STATUS`; requires `TERMINAL` unless every site has a liftable
    `AT END` (`UNRESOLVED_FILE_STATUS_TARGET` otherwise).
  - **Sequenced calls (`SEQUENCED_CALL_CATEGORIES`: `CALL`, `DYNCALL`, `DLI`, `CICS`,
    `ACCEPT`)**: `TERMINAL` is **mandatory** at parse time (`CutParseError` at `END-MOCK`
    if missing). Row `N` fires when the key's tally reaches `N`; `CAPTURE ARG` `MOVE`s emit
    before the rows block.
- **Re-OPEN rewind & hook cursor**: `READ` and `SQL FETCH` `ROWS` index by `tally - rewind`
  (`TallyRegistry.row_cursor`), where every `OPEN` of the file or cursor stores the current
  tally into `-REW` so rows replay from 1 while `VERIFY` still counts every call. Across
  hooks, tallies persist from `BEFORE-ALL` (`-START`) and `BEFORE-EACH` so priming reads
  are not replayed, while `VERIFY` subtracts a per-key baseline (`-BASE`) reset after
  `BEFORE-EACH` `PERFORM`s.
- **`FROM CSV "<path>" [BY POSITION]`**: valid inside any `ROWS` block (`model.CsvRows`;
  `BY POSITION` is `MOCK READ`-only, else `CutParseError`). Resolved relative to the `.cut`
  in `engine/csv_rows.py` (`resolve_csv_rows`, step 4a) before downstream gates. Header mode
  maps column names to PICTUREs (plus `_SPECIAL_PICTURES` for `RETURN-CODE`, `SQLCODE`,
  `SQLSTATE`, `EIBRESP(2)`, `DIBSTAT`); `BY POSITION` flattens the file's single FD record
  (refuses multiple records, `OCCURS`/`REDEFINES`, or ambiguous names). Cells are typed
  strictly (UTF-8 byte length for alphanumeric, char length for `PIC N`/`G`, digit/sign
  capacity for numeric & numeric-edited, plain decimal up to 31 digits for `COMP-1`/`COMP-2`,
  `TRUE`/`FALSE` for level-88, figuratives allowed, `NULL`/`NULLS` and control chars
  refused). Errors report as `CSV_ROWS_INVALID`.

## `PROVIDER` parameterized cases

`PROVIDER <name>` declares a `HEADER` (comma-separated column names) and one or more `ROW`
lines before any `TESTCASE "..." USING PROVIDER <name>` that binds it. Only `HEADER`/`ROW`
lines (plus blanks/`*>`) are allowed inside a `PROVIDER`; any other statement raises
`CutParseError`.

`_expand_providers` runs at the end of `parse_cut()`, expanding each template into one
ordinary `MockTestCase` per row named `"<name> [row <n>: <col1>]"` with `.line` pointing to
that `ROW` line and `.template_name` set to the template's name. `{ColumnName}` is
substituted **only** in `MOVE` and `EXPECT` values:
- Outside quotes (`MOVE {State}`): raw row text.
- Inside quotes (`MOVE "{State}"`): unquoted content of the row cell with template quotes
  escaped (`_literal_content`, `_quoted_spans`).
- Fail-closed: `{Column}` in `MOCK` bodies (outside `*>`), in name positions (`MOVE`
  target, `EXPECT` name, `PERFORM` target/`THRU`), in hook steps/mocks
  (`_reject_hook_placeholders`), or referencing an unknown column/provider raises
  `CutParseError`. Cases without `USING PROVIDER` are never scanned for `{...}`.

## STUB EXPECT & call-count comments

- `*> STUB EXPECT <data-name> [-- <note>]` is a comment convention (not grammar), scanned
  as raw text by `src/lucille/mock/dsl/stub_expectations.py` and promoted in place to
  `EXPECT <data-name> TO BE <value>` by `lu mock run --record-expectations`
  (`report/record_rewrite.py`). `<data-name>` uses `_SUBSCRIPTED_NAME`. Non-data stubs
  (such as `*> STUB EXPECT READ F`) are reported as skipped (`_ANY_STUB_RE`), and items
  filled from the system clock (`dsl.pictures.clock_value_fields`) are skipped unless the
  case mocks `ACCEPT` for that field.
- `*> VERIFY <mock> WAS CALLED <count not exact ...>` (`COUNT_NOT_EXACT`) is scanned by
  the same pass (`StubScanResult.counts`) and rewritten to `VERIFY <mock> WAS CALLED n TIMES`
  for declared mocks positioned after the case's final `PERFORM` (not in `PROVIDER`
  templates or unselected cases).

## Gotchas

- **No `MockCategory.MQ`, no `DYNCALL` keyword**: `MOCK MQ "X"` -> `MockCategory.CALL`;
  bare `MOCK CALL WS-PGM` -> `MockCategory.DYNCALL`. Adding a new bare-key category
  requires updating `_BARE_CATS`, `_resolve_category`, the relevant category frozenset, and
  `MockDirective.describe()`.
- **Missing `END-MOCK` surfaces at EOF**: lines after an unclosed `MOCK` are absorbed into
  `body_lines` until EOF, where `finish()` reports the opening `MOCK` line. Body control-flow
  errors are deferred until `END-MOCK` for the same reason.
- **Bare vs quoted key casing**: bare keys are upper-cased; quoted keys are case-sensitive.
- **v1 compat aliases**: `MockDirective.program_name` and `VerifyDirective.program_name`
  alias `.key` for `CALL` backwards compatibility only.

## See also

- [real-and-screens.md](real-and-screens.md) — `USE REAL CALL/FILE/SQL` and `.screens`
- [model-and-parser.md](model-and-parser.md) — dataclasses, `_CutParser`, validation helpers
- [../splicer.md](../splicer.md) — how parsed directives compile into instrumented COBOL
- [../analysis.md](../analysis.md) — static refusal gates and probe planning
