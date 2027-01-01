---
type: Module
title: Lint Analyzer
description: LintAnalyzer (analysis/lint.py), PiiAnalyzer (pii.py), bug-pattern rules (bug_patterns.py), compiler-check rules (compiler_checks.py), code-pattern rules (code_patterns.py), line-length and call-check rules, policy/origins, and SARIF output (sarif.py).
tags: [analysis, lint, findings, severity, source-map, origin, sarif, pii]
timestamp: 2026-12-19T00:00:00Z
---

# Lint Analyzer

`src/lucille/cobol/analysis/lint.py` is the aggregate view for CI gates and
editors: one call runs the selected analyzer rules over every program unit of
a parsed file and flattens their reports into one source-ordered list of
`LintFinding`s plus `caveats` and `failed_rules`. Each rule maps an existing
analyzer's report without re-implementing analysis (underlying analyzers live
in [flow.md](flow.md), [dead-code.md](dead-code.md), [metrics.md](metrics.md),
[data-use.md](data-use.md), [move-linkage.md](move-linkage.md),
[io-analysis.md](io-analysis.md), and [sql-cics-ims.md](sql-cics-ims.md)).
The module also owns policy (overrides, suppressions, baseline), `line-length`,
and copybook-expansion origin stamping (`apply_source_map`,
`stamp_report_origins`, `fixed_format_column_offset`). Entry point:
`LintAnalyzer(rules=None).analyze(ast)`; CLI `lu cobol lint`.

## API and rules

```python
report: LintReport = LintAnalyzer().analyze(ast, flow_report=None, copybook_item_names=None)
# LintAnalyzer(rules=None) -- default every rule in RULES; unknown id raises ValueError
# report.findings: list[LintFinding]  (rule/severity/message/location/symbol/kind)
# report.rules_run / .failed_rules / .caveats
# report.error_count / .warning_count / .info_count / .counts_by_rule() / .worst_severity()
```

**Rule ids** match analyzer subcommands: `dead-code`, `unused-variables`,
`move-type-check`, `io-sequence`, `linkage-check`, `recursion-check`,
`complexity`, `dclgen-check`, `sql-cics-check`, `pii-exposure` (the prefix of
`RULES`, followed by [Bug-pattern rules](#bug-pattern-rules),
[Compiler-check rules](#compiler-check-rules), and
[Code-pattern rules](#code-pattern-rules)). Selections are deduplicated and
normalized to `RULES` order. One extra rule id appears in output but not
`RULES`: `parse` (error-severity findings from `add_parse_errors()` over
`ParseResult.errors`, #249). On a unit with no PROCEDURE DIVISION,
`sql-cics-check`'s caveat states that directly rather than counting an EXEC
block.

**Per-finding severity policy** (`_SEVERITY_*`, `_unused_variables`,
`_dead_code`):

* `move-type-check`: keeps `ERROR`/`WARNING`.
* `recursion-check`: `HIGH` (no escape) -> error; `MEDIUM` -> info (except
  `MEDIUM` pure `GOTO` cycles, which lint drops while `recursion-check` still
  lists them); `LOW` (self-CALL into `IS RECURSIVE`) -> info. Every cycle
  finding is anchored on its first procedure's header (`_procedure_nodes`, a
  `ProcedureIndex` map); only a CALL cycle stays locationless.
* `complexity`: `HIGH` -> warning, `MODERATE` -> info, `LOW` -> no finding.
* `io-sequence`: `FILE_LEFT_OPEN` and `REWRITE_WITHOUT_READ` (#736) -> warning;
  all other kinds (`*_BEFORE_OPEN`, `*_WRONG_MODE`, `OPEN_AFTER_LOCK`, #548)
  -> error.
* `linkage-check`: `UNREFERENCED_LINKAGE` -> warning/info; all others -> error.
* `dead-code`: warning, except an `EXIT`-only paragraph (`_is_exit_only`) -> info.
* `unused-variables`: warning when declared in the program; **info** when from
  a copybook (`copybook_item_names`), a FILE record field, under a named group
  (`UnusedVariableItem.used_group`), or a LINKAGE item named in PROCEDURE
  DIVISION / ENTRY `USING` (`_using_parameter_names`, read via the run's
  `ProgramContext` signature). The unused-variable run itself is the
  context's memoized `ctx.unused_variables(copybook_item_names=...)` when a
  context is given, so lint shares one build with measures and redundancy.

**`LintFinding.symbol` & `kind`**: `symbol` is the named entity (paragraph,
data item, file, callee) so editors can re-anchor when lines shift; `kind`
preserves the underlying analyzer's category. Identical findings collapse to
one (`_deduplicate`).

**Honest reports**: `caveats` carries gaps (unresolved MOVE operands,
dclgen-check unchecked counts incl. stored-procedure CALL null-indicator
checks #530, PII unresolved/ambiguous refs), and `failed_rules` records any
rule that raised without dropping other rules' findings.

**CFG sharing**: `recursion-check` and `complexity` share one CFG per
`analyze()` call (or caller-supplied `flow_report`).

## PII exposure (`analysis/pii.py`)

`pii-exposure` wraps `PiiAnalyzer` (`analysis/pii.py`, CLI `lu cobol analyze
pii`), which classifies DATA DIVISION fields into 11 sensitive categories
(`PiiCategory`) via name-token heuristics and PICTURE/size checks:

* Reads `PictureClause.pattern` for `min_size` exclusions (DOB rule uses
  `min_size` 4 so 4-byte `MMYY` card expiries match), drops trailing digits on
  tokens (`EMAIL1`), excludes flag/count/status suffixes (`_NON_PII_SUFFIXES`)
  while allowing `POSTAL-CODE`/`ZIP-CODE`.
* Recognises SSNs (`CUSTSSN`, `EMPSSN`, `SS-NBR`), payment cards (`CC-NUM`,
  `CC-NO`, `CARD-NBR`, `CC-NUMBER`, `*-CARD` 12–19 wide at medium confidence),
  driver's licences (`DL-NUM`, `DL-NO`, `DRV-LIC`), passports (`PASSPORT-NBR`),
  credit scores (`FICO` under SALARY), names (`FNAME`, `LNAME`, `CUSTNAME`,
  `EMPNAME`, `*-NM`, `NAME-ON-CARD`, `PAYEE-NAME`, maiden names), addresses
  (`ZIP`, `*-ADDRESS`), phones (`TEL`, `TELEPHONE`), DOB / card expiry
  (`BIRTH-YYYYMMDD`, `EXPIRAION`).
* `classify_in_group(name, ancestors, picture=, size=)` (used by
  `PiiAnalyzer._collect_pii_items` and data masking) inherits the nearest
  PII-named ancestor group (skipping `FILLER` and `_NON_PII_SUFFIXES`), so
  split groups (`CUST-SSN` holding `SSN-AREA`/`SSN-GRP`/`SSN-SER`) are
  classified and `DISPLAY CUST-SSN` is flagged.
* Resolves `OF`/`IN`-qualified and unqualified operands (recording unresolved
  or ambiguous references in `caveats`), indexes overlapping byte spans across
  storage aliases (`REDEFINES` chains, `FILE SECTION` multiple-`01` implicit
  redefinitions under the same FD, and level-66 `RENAMES` ranges via
  `_index_section_aliases` using `compute_record_layout` / `renames_layout`) so
  aliased outputs report the underlying PII fields without false positives on
  non-overlapping subfields, and flags unmasked `DISPLAY`, `WRITE`/`REWRITE`
  (incl. `FROM`), and `EXEC CICS SEND`/`WRITEQ`/`WRITE`/`REWRITE`.
  `LintAnalyzer._pii_exposure` sets `symbol = qualified_name` (so distinct
  groups' same-named fields do not collapse in `_deduplicate`) and forwards
  `PiiReport.caveats`.

## Bug-pattern rules

`bug_patterns.py` (`BugPatternAnalyzer(rules=None).analyze(ast, flow_report=None)`
-> `BugPatternReport.findings: list[BugFinding]`) holds seven single-program
rules in `RULES` (run by default). `_analyze_unit` builds one
`bug_patterns._Context` per unit sharing `_DataIndex` (`collect_declared_items`),
`XrefAnalyzer` report, and lint's CFG. Each rule skips unresolvable cases
(duplicate names, variable subscripts, refmods, groups, REDEFINES-overlaid
senders) rather than guessing.

| Rule | `kind` | Severity | What and what not |
|---|---|---|---|
| `truncation` | `MOVE_LOSES_DIGITS` | warning | sender has more integer digits than numeric receiver (`field_widening.Capacity.losses`, forwarding `PictureClause.decimal_point_is_comma`); skips REDEFINES-overlaid senders. COMP-5 receivers use native binary capacity (`bug_patterns._receiving_capacity`: 4/9/18 digits, #853); plain COMP/BINARY keep PICTURE (`TRUNC(STD)`) |
| | `MOVE_LOSES_CHARACTERS` | warning (constant) / info (variable) | longer sender than alphanumeric receiver. Constants (literal, or unset VALUE item) checked by value length; alphanumeric->numeric left to `move-type-check` |
| | `ARITHMETIC_LOSES_DIGITS` | warning | ADD/SUBTRACT (TO, FROM, GIVING) or `+`/`-`-only COMPUTE with an item operand having more integer digits than receiver and no `[NOT] ON SIZE ERROR`. Literals skipped; `LENGTH OF`/`ADDRESS OF` registers stripped (`_strip_special_register_tokens`) |
| `subscript-range` | `SUBSCRIPT_OUT_OF_RANGE` | error | all-literal subscript list matching OCCURS dimensions (ancestors first), value `< 1` or `> max_times`, read from the parser-built per-unit `DataReference` index; hand-built ASTs fall back to `_statement_strings` |
| `next-sentence` | `NEXT_SENTENCE_IN_END_IF` | warning | END-IF-closed IF (`IfStatement.ended_by_end_if`) with something following before the period (`period_after_end_if` False and a following statement in its block). Period-terminated IFs and EVALUATE/SEARCH/inline PERFORM containers skipped |
| `perform-range` | `PERFORM_THRU_BACKWARDS` | error | THRU end before start in `ProcedureIndex` order |
| | `GO_TO_OUT_OF_PERFORM` | warning | GOTO/GOTO_DEPENDING edge whose source is in a PERFORM/SORT/MERGE/XML range (`FlowEdge.thru_target`; section = its paragraphs) and target is outside all ranges holding source; skips targets ending the run (STOP RUN, GOBACK, EXIT PROGRAM, CICS RETURN/XCTL/ABEND, abend CALL up to 2 hops) and DECLARATIVES |
| | `FALLS_INTO_PERFORMED` | warning | main-line walk from first paragraph / leading sentences: paragraph with no top-level unconditional transfer (or out-of-line `SIMPLE` / positive-literal `TIMES` PERFORM whose target unconditionally terminates via `_unconditionally_terminates`; exhaustive IF/EVALUATE counts) falls into a PERFORM range start. Skips when last statement PERFORMs that paragraph; stops at first performed paragraph |
| `file-status` | `FILE_STATUS_NOT_CHECKED` | warning | SELECT with FILE STATUS, file has file-operation ref, and no non-`write` xref ref to the status item, its groups, subfields, 88s, or REDEFINES. Skips DECLARATIVES and LINKAGE/EXTERNAL/GLOBAL status items |
| `uninitialized` | `NUMERIC_NEVER_SET` | warning | elementary numeric WORKING-/LOCAL-STORAGE item with no VALUE (on it or ancestor), not EXTERNAL, only read (`read`/`condition`/`subscript`), no other role on it/groups/REDEFINES (incl. `FILLER REDEFINES` via `_DataIndex.redefiners`), no `ADDRESS OF`, not SPECIAL-NAMES (CRT STATUS/CURSOR), not SQLCA. Reported at first read |
| `obsolete-verb` | `ALTER` | warning | every ALTER statement |

`IfStatement.ended_by_end_if` and `period_after_end_if` are set by
`if_parser.py` and not serialized.

## Compiler-check rules

`compiler_checks.py` (`CompilerCheckAnalyzer(rules=None).analyze(ast,
flow_report=None)` -> `CompilerCheckReport` with `findings: list[BugFinding]`
and `caveats`) holds ten rules mirroring IBM Enterprise COBOL compiler
diagnostics (S/E -> error, warning -> warning, informational -> info; messages
describe the issue without release-varying `IGY` codes). In `RULES` after
`obsolete-verb`, run by default via `CompilerChecks(context)` reusing
`bug_patterns._Context`; caveats merge into `LintReport.caveats`.
`value-clause` and `data-layout` also run without a PROCEDURE DIVISION.

| Rule | `kind` | Severity | What and what not |
|---|---|---|---|
| `undefined-name` | `DATA_NAME_UNDEFINED` / `PROCEDURE_NAME_UNDEFINED` / `FILE_NAME_UNDEFINED` | error | xref `undefined` entries referenced at/after PROCEDURE DIVISION. Skipped (caveat) when `CobolProgram.omitted_copy_lines` is non-empty, an `EXEC SQL INCLUDE` other than SQLCA/SQLDA is unexpanded, or SCREEN/REPORT/COMMUNICATION SECTION exists. Skips DEBUG-ITEM subfields, `PERFORM FOREVER`, file-name qualifiers, and inherited `GLOBAL` data/file names (`_enclosing_names` via `inherited_data_records`, plus OO `FACTORY`/`OBJECT` data) |
| `value-clause` | `VALUE_WRONG_CATEGORY` | error | quoted non-number, SPACES, QUOTES, HIGH-/LOW-VALUES on numeric item |
| | `VALUE_QUOTED_NUMBER`, `VALUE_NUMERIC_FOR_ALPHANUMERIC`, `VALUE_TOO_LONG`, `VALUE_TOO_MANY_DIGITS`, `VALUE_DECIMALS_LOST`, `VALUE_SIGN_LOST` | warning | literal vs PICTURE (incl. `X'...'` hex and null-terminated `Z"..."`/`Z'...'` as `len + 1` bytes in `_literal_length`; `ALL`, edited, national, P-scaled, COMP-5 digit counts skipped) |
| | `VALUE_IGNORED` | warning | non-88 VALUE in FILE or LINKAGE SECTION |
| | `CONDITION_NEVER_TRUE` / `CONDITION_VALUE_WRONG_CATEGORY` | warning / error | level-88 values using `ConditionNameItem.value_kinds` (not serialized), delegating `X'...'`/`X"..."` and `Z'...'`/`Z"..."` literals to `_literal_length` |
| `data-layout` | `REDEFINES_LARGER` | warning | below level 01, both lengths known (`compute_record_layout`; skips OCCURS/ODO/national) |
| | `RECORD_CONTAINS_MISMATCH` | warning | fixed `RECORD CONTAINS n` (no TO, not VARYING) vs longest 01 of the FD |
| `comparison` | `COMPARISON_ALWAYS_FALSE` / `_TRUE` | warning | relational `ConditionalExpression`s (walked via `_comparisons` / `_comparison_children`): numeric vs literal with more integer digits, unsigned vs negative or `< 0`, alphanumeric `=`/`NOT =` longer literal with non-space tail. Binary (`COMP`/`COMP-4`/`COMP-5`) skipped (`TRUNC(BIN)`) |
| | `COMPARISON_NONNUMERIC_LITERAL` | warning | numeric `=`/`NOT =` non-numeric quoted literal |
| `search-table` | `SEARCH_NOT_A_TABLE`, `SEARCH_NO_INDEX`, `SEARCH_ALL_NO_KEY` | error | SEARCH table item's OCCURS clause |
| `divide-by-zero` | `DIVIDE_BY_ZERO` | error | DIVIDE BY/INTO literal zero, `/ 0` in COMPUTE (`_BARE_ZERO_DENOM_RE` excludes trailing `-` so `0-DIVISOR` is not flagged) |
| `subscript-usage` | `SUBSCRIPT_COUNT`, `SUBSCRIPT_MISSING`, `SUBSCRIPT_NOT_A_TABLE`, `REFMOD_OUT_OF_RANGE` | error | uses the parser-built per-unit `DataReference` index; preserves skips for counts containing `+`/`-`, qualifiers, `LENGTH OF`, SEARCH/SET/SORT/MERGE/USE/EXEC, and a name subscripted elsewhere in the same statement. Hand-built ASTs fall back to `_statement_strings` |
| `procedure-structure` | `EMPTY_PARAGRAPH` | info | paragraph with no statements, except the last one |
| | `DUPLICATE_PARAGRAPH` | error (if PERFORMed/GO TO'd) / warning | same name twice in one section (or outside sections) |
| `corresponding` | `NO_CORRESPONDING_ITEMS` | warning | MOVE/ADD/SUBTRACT CORRESPONDING groups with no matching relative qualification paths (`_corresponding_paths` / `_has_corresponding_pair`: at least one side elementary for MOVE, both for ADD/SUBTRACT; FILLER, REDEFINES, OCCURS, 66/88 excluded) |
| `arithmetic-operand` | `NONNUMERIC_ARITHMETIC_OPERAND` / `_RECEIVER` | error | alphanumeric/group operand; alphanumeric receiver (incl. `DIVIDE ... REMAINDER`), or numeric-edited non-GIVING/REMAINDER/COMPUTE receiver (`01 X CONSTANT AS n` is not a group) |

## Code-pattern rules

`code_patterns.py` (`CodePatternAnalyzer(rules=None).analyze(ast,
flow_report=None)` -> `CodePatternReport.findings: list[BugFinding]`) holds
eight rules in `RULES`, run via `run_code_pattern(context, rule)` on the same
`bug_patterns._Context`. Messages carry no line numbers (locations are
expanded-source positions re-stamped by `apply_source_map`).

| Rule | `kind` | Severity | What and what not |
|---|---|---|---|
| `constant-condition` | `IDENTICAL_OPERANDS` | warning | relation (`=`, `NOT =`, `<`, `>`, `<=`, `>=`) with identical normalized operand text on both sides in IF or PERFORM UNTIL/AFTER; skips literals and `FUNCTION` operands |
| | `CONTRADICTORY_AND` | warning | two `=` tests of one operand against different same-kind literals in one AND chain (incl. abbreviated `X = 1 AND 2`); literals compare by value (`1` = `01`, `'A'` = `'A '`) |
| `duplicate-branch` | `DUPLICATE_WHEN` | warning | WHEN whose selectors are all plain literals/conditions (ALSO incl.) repeating an **earlier group** (`code_patterns._shape()` strips locations/metadata except `raw_condition`; empty WHENs share the next WHEN's group). Ranges, ANY, figuratives, data names skipped. Unquoted numeric literals compare by value only against numeric subjects, as digit text against alphanumeric/refmod subjects, and are skipped for unknown subjects (#380) |
| | `DUPLICATE_CONDITION` | warning | `IF c ... ELSE IF c` chain repeating a condition (locationless condition tree), judged from chain head |
| `self-assignment` | `SELF_MOVE` | warning | `MOVE X TO ... X` with identical reference text |
| `stop-run-in-subprogram` | `STOP_RUN_IN_CALLED_PROGRAM` | warning | STOP RUN in a unit with PROCEDURE DIVISION USING (`using_parameters`) or a nested program; skips the JCL `PARM=` shape (`_is_jcl_parm_using`: single USING group starting with binary halfword length `S9(4) COMP`/`COMP-4`/`COMP-5`/`BINARY`, #852) |
| `string-pointer` | `POINTER_BELOW_ONE` | error | `MOVE 0`/`ZERO` or plain `INITIALIZE` of pointer followed by STRING/UNSTRING `WITH POINTER` in same block with no intervening mention or out-of-line PERFORM/CALL/INVOKE (nested incl., #379; GO TO does not stop scan) |
| | `POINTER_TOO_SMALL` | warning | pointer PICTURE (COMP-5 uses native binary capacity, #853) has fewer integer digits than `len(field) + 1` (STRING INTO / UNSTRING sending); skips OCCURS groups and refmod fields |
| `loop-variable` | `VARYING_VARIABLE_STEPPED` | warning | inside PERFORM VARYING body (inline, or one-level target/THRU range resolved section-first via `OF`/`IN`, #358): ADD/SUBTRACT/MULTIPLY/DIVIDE into, SET UP/DOWN BY, GIVING sending operands, or COMPUTE expression naming the VARYING/AFTER variable |
| | `VARYING_VARIABLE_ASSIGNED` | info | MOVE, SET TO, INITIALIZE, or other store into it |
| `evaluate-other` | `EVALUATE_WITHOUT_OTHER` | info | EVALUATE with no WHEN OTHER |
| `nesting-depth` | `NESTING_TOO_DEEP` | info | IF/EVALUATE/SEARCH/inline PERFORM nested > `MAX_NESTING` (5) deep (`ELSE IF` does not add a level); one finding per top-level statement |

## Cross-program rule (`call-check`)

`CALL_CHECK_RULE` (`PROGRAM_SET_RULES`; in `ALL_RULES`, not `RULES`, so
`LintAnalyzer` accepts but skips it). `add_call_check_findings(report, path,
ast, resolver)` runs `call_interface.CalleeResolver.check_program` against
contained units and callee files (`find_callee_file`, parsed once per
resolver; missing PROCEDURE DIVISION counts as unparsed). Findings: rule
`call-check`, `kind` uppercased (`LENGTH`, `ARGUMENT_COUNT`, ...), CALL line,
`column_known=False`, `symbol=callee`. Missing or unparsed callees become
caveats. Run before `apply_source_map`. Enabled in CLI only via
`--callee-path` ([../cli.md](../cli.md#lint)).

## Policy: overrides, suppressions, baseline

Applied by the `lint` CLI in this order after `apply_source_map`
([../cli.md](../cli.md#lint)):

* `apply_severity_overrides(report, {selector: level})`: `rule/KIND` (KIND
  case-blind) overrides bare `rule`.
* `apply_suppressions(report, source_file, read_text=None)`: drops findings
  silenced by inline comments in the finding's `origin` file (so copybook
  directives work everywhere; else `source_file`) on that file's line.
  `parse_suppressions(text)` reads `cobol-lint: disable=SEL[,SEL]` (trailing
  on code line = that line; own comment line = block until `enable=SEL` where
  bare rule closes `rule/KIND` via `_enable_closes`, or EOF),
  `disable-next-line` (next non-blank, non-comment line), and `disable-file`
  (whole file + locationless findings); empty selector = all rules. Valid only
  in comments (`_directive_in_comment`: col-7 `*`/`/`, `*>` line, inline `*>`
  outside literals, or col-1 `*` in free-format / after `>>SOURCE FORMAT FREE`
  only — never fixed-format col-1 `*`). Files without `cobol-lint:` are skipped.
  Within a scan/batch `_fs_memo` scope, parsed directives are reused by file
  path and text digest; `read_text` callbacks still supply the text.
* `baseline_document(reports, base)` / `load_baseline(doc)` /
  `apply_baseline(report, source_file, baseline, base)`: JSON `{version: 1,
  tool, findings: [{rule, kind, file, anchor, count}]}`.
  `baseline_fingerprint` keys on rule, kind, posix file relative to `base`,
  and symbol (or digit-blanked message), never line number; `count` is the max
  in any single program.

`report.suppressed` and `report.baselined` appear in `to_dict()["summary"]`.
`LintReport.outside_new_code` (set by `lint --new-code-since` via
`cli/_new_code.py`) appears in `summary` only when non-`None`.

## Line length (`line-length`)

The source rule (`SOURCE_RULES`; `ALL_RULES = RULES + SOURCE_RULES`) reads
files on disk rather than the AST, so `LintAnalyzer` accepts but skips it.
`add_line_length_findings(report, main_file, source_map, preprocess_fixed,
copybooks)` runs **after** `apply_source_map` over the program and expanded
copybooks (`origin` = on-disk file/line/col; `location` = expanded line if
mapped else on-disk). Format matches the parse (`preprocess_fixed` /
`_looks_fixed_format`); free-format files and lines after `>>SOURCE FORMAT
FREE` have no limit. Each file is `Path.resolve()`d once per call. Inside a
scan/batch `_fs_memo` scope, per-file findings are reused by path, main/copy
role, `preprocess_fixed`, and text digest; callers receive copies because the
listing line is adjusted per program.
`line_length_findings(path, text, free_lines)` (implemented via
`_LineLengthScanner`) emits:

* `LINE_PAST_COLUMN_80` (col 81): **error**; **warning** ("comment text only")
  when text past col 80 is all comment (comment line, inline `*>` starting
  before col 81 via `_comment_start`, or IDENTIFICATION comment-entries
  `AUTHOR.`/`INSTALLATION.`/`DATE-WRITTEN.`/`DATE-COMPILED.`/`SECURITY.`/
  `REMARKS.` via `_comment_entry_columns` and lexer's `_comment_entry_starts`
  over cols 8–72).
* `TEXT_PAST_COLUMN_72` (col 73): **warning** when a word spans 72/73 (both
  non-blank), excluding comments, comment-entries, lone `.`, numeric stamps in
  73–80 (`_has_identification_stamp_convention`), and matching stamp shapes
  (`_identification_shapes`, >= `MIN_ID_STAMP_EVIDENCE_LINES`). When col 72 is
  a statement period (not inside an open literal,
  `_literal_open_before_col_72`, #908), graded **info** (stray text).

Multi-file CLI runs report each copybook `line-length` finding once
(`_drop_repeated_layout_findings`).

## Program units and finding origins

**Program units.** `analyze()` iterates `ast.program_units()` (outermost plus
`contained_programs`) via `_analyze_unit` (delegating bug-pattern and
compiler-check rules to `_UnitPatternRunner`) into one `LintReport`
(`rules_run`, `failed_rules`, and `caveats` deduplicated across units;
sorted/deduped once at end). Accepts a
[`ProgramContext`](../analysis.md#calling-conventions); each unit gets
`ProgramContext.unit` so flow, xref, and procedure index are shared across all
rules (`flow_report` seeds outermost unit only).
`LinkageChecker.collect_scope_interfaces` runs once per file. Pinned by
`tests/cobol/regression/test_nested_program_units.py`.

**Finding origins.** `LintFinding.origin_file` / `origin_line` serialize as
`"origin": {"file", "line"}` only when BOTH are known (`origin.column` when
`origin_column` is known; `column_known=False` for line-only parse errors).
`apply_source_map(report, source_map, column_offset)` maps expanded-source
lines back to disk via `ParseResult.expansion_source_map`
([../preprocessing.md](../preprocessing.md)) and adds `column_offset(file,
line)` built by `source_column_offsets(main_file, preprocess_fixed)` (using
`_read_source_for_offsets`, `_same_source_file`, and `_compute_file_layout`)
using `fixed_format_column_offset()` (7 fixed-in-fixed, 0 free-in-fixed, 6
fixed-in-free, 0 after `>>SOURCE FORMAT FREE`; files read via
`read_program_source`). Inside a scan/batch `_fs_memo` scope, each copybook's
layout is reused by path, format, and text digest. Whenever `origin` is emitted, `"location_basis":
"expanded"` (`LOCATION_BASIS_EXPANDED`) is added alongside untouched
`location` (baselines and MCP key on `location`). `stamp_report_origins(dict,
source_map)` does the same for serialized analyzer reports (`location` ->
`origin`, xref `definition` -> `definition_origin`, flow
`exit_statement_location` -> `exit_statement_origin`, `_ORIGIN_KEYS` #367;
preserves existing `origin`). Field-lineage edges use
`field_lineage.apply_source_map`. Pinned by
`tests/regression/test_expansion_source_map_and_comments.py::TestApplySourceMap`.

## SARIF output

`sarif.py` converts findings reports into one SARIF 2.1.0 log (`lint --format
sarif`, `scan --format sarif`, `call-check --format sarif`).
`lint_results(report_dict, source_file)` prefers `origin` over `location`;
`call_check_results` maps each `CallInterfaceFinding` to `call-check/<kind>`.
`sarif_log(results, notifications, base=cwd)` delegates to
`lucille.core.output.sarif.sarif_log` (tool `lu cobol`, `RULE_DESCRIPTIONS`;
re-exports `SarifResult`/`SarifNotification`). Paths are symlink-resolved;
unknown severity raises `ValueError`:

* `level`: error -> `error`, warning -> `warning`, info -> `note`.
* `rules`: first-seen order with `shortDescription` from `RULE_DESCRIPTIONS`.
* Locations: paths under `base` use posix relative URI with `uriBaseId:
  "%SRCROOT%"` (`originalUriBaseIds`); others use `file:` URI. No line -> no
  `locations`; `startColumn` only when known.
* `properties`: `kind`/`symbol` (lint) or `caller`/`callee`/`callee_path`/
  `position` (call-check).
* `caveats`, `failed_rules`, `unchecked`, parse `errors`, and failed scan
  files become `invocations[0].toolExecutionNotifications`.

Exit codes are format-independent (`lucille.core.severity` +
`lucille.core.exit_codes`). In `scan`, `lint` is a file-level analyzer
(`scan.FILE_ANALYZERS`: runs once per file with parse errors and stamped
origins, without the unexpanded-parse `copybook_item_names`). Tests:
`tests/cobol/unit/analysis/test_sarif.py`.

## Caveats

`BugPatternReport`, `CodePatternReport`, and `CompilerCheckReport` carry
`caveats`; `LintReport.caveats` merges them and CLI JSON appends parse
caveats ([../analysis.md](../analysis.md#calling-conventions)).

**Fail-soft lookups.** `bug_patterns` skips unserializable nodes,
`code_patterns._mentions` conservatively assumes unserializable statements
mention the name, and `compiler_checks` treats unsizable items as having no
length; all log at `DEBUG` with `exc_info=True` (enforced by
`tools/silent_except_ratchet.py`).

## Autofix (`analysis/lint_fixer.py`)

Span-based deterministic autofixes (`SourceEdit`, `SkippedFinding`,
`FixSummary`, `apply_edits(source, edits)`,
`fix_lint_report(source, ast, report, *, rules=None, source_file=None, source_map=None, fixed_format=None)`).
No `.analyze()` class is exposed. Fixed-format columns 1-6 and 73-80 are
preserved verbatim, copybook-origin findings are skipped explicitly, and every
unsafe or unsupported finding is recorded in `FixSummary.skipped` with its
reason (`caveats` inherits `input_caveats(ast)`):

* `FIXABLE_RULES`: `line-length` (acts only on `line-length` findings present
  in `report.findings`, respecting suppressions, `--baseline`,
  `--new-code-since`, and `--min-severity`; trims trailing blanks past col 72
  or past col 80 when an id stamp fills 73-80; preserves cols 1-72 before `-`
  continuation lines; skips non-blank overflow), `stop-run-in-subprogram`
  (`STOP RUN` -> `GOBACK`, matching the specific token pair by `origin_column`
  / statement column and skipping `RETURNING`/`GIVING`, multi-line pairs, and
  ambiguous multi-`STOP RUN` lines), `evaluate-other` (inserts `WHEN OTHER
  CONTINUE` before matching `END-EVALUATE` when fixed-format col 72 permits and
  `END-EVALUATE` begins its line), and `self-assignment` (comments out lines
  matching the strict single-MOVE allowlist `MOVE <src> TO <dst> [.]` via
  col-7 `*` or free-format `*> `, rejecting any trailing token such as
  `ELSE`/`END-ADD`/`END-IF`, skipping sentence-closing periods, and tracking
  remaining live statements per enclosing block container across edits in the
  same pass so no block becomes empty).
* `next-sentence` is excluded from `FIXABLE_RULES` and always recorded in
  `FixSummary.skipped` because replacing `NEXT SENTENCE` with `CONTINUE`
  changes runtime control flow whenever statements follow `END-IF` before the
  next period.

Tests: `tests/cobol/unit/analysis/test_lint_fixer.py`.

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [flow.md](flow.md), [dead-code.md](dead-code.md), [metrics.md](metrics.md),
  [data-use.md](data-use.md), [move-linkage.md](move-linkage.md),
  [io-analysis.md](io-analysis.md), [sql-cics-ims.md](sql-cics-ims.md)
* [../cli.md](../cli.md#lint) -- `lint` flags and parse-error findings
* [../preprocessing.md](../preprocessing.md) · [../batch.md](../batch.md) · [history](../history/analysis.md)
