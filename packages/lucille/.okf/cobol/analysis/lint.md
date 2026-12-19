---
type: Module
title: Lint Analyzer
description: LintAnalyzer (analysis/lint.py) -- runs nine analyzers, seven bug-pattern rules (bug_patterns.py), ten compiler-check rules (compiler_checks.py) and eight code-pattern rules (code_patterns.py) over one parse plus the line-length source rule and the call-check cross-program rule and flattens them into one severity-graded LintFinding stream; per-unit linting, caveats and failed rules, and the source-map origin stamping (apply_source_map, stamp_report_origins, fixed_format_column_offset) shared by every analyzer CLI.
tags: [analysis, lint, findings, severity, source-map, origin]
timestamp: 2026-10-15T00:00:00Z
---

# Lint Analyzer

`src/lucille/cobol/analysis/lint.py` is the aggregate view: one call runs the
selected analyzer rules over every program unit of a parsed file and returns a
single, source-ordered list of `LintFinding`s, plus what could not be checked.
It re-implements no analysis -- each rule maps an existing report (the
analyzers themselves are in [flow.md](flow.md), [data-use.md](data-use.md) and
[sql-cics-ims.md](sql-cics-ims.md)). The same module owns the source-map
helpers that stamp each finding (and every analyzer CLI's JSON report) with the
file, line and column it really came from after copybook expansion. Entry
point: `LintAnalyzer(rules=None).analyze(ast)`; CLI `lu cobol lint`.

## API and rules

```python
report: LintReport = LintAnalyzer().analyze(ast, flow_report=None, copybook_item_names=None)
# LintAnalyzer(rules=None) -- default every rule in RULES; an unknown id raises ValueError
# report.findings: list[LintFinding]  (rule/severity/message/location/symbol/kind)
# report.rules_run / .failed_rules / .caveats
# report.error_count / .warning_count / .info_count / .counts_by_rule() / .worst_severity()
```

The aggregate view for the two callers who want "what is wrong with this
program" rather than one analyzer's answer: a CI gate and an editor. Runs the
selected rules over **one** already-parsed AST and flattens their differently
shaped reports into a single stream of `LintFinding`, ordered by source
position. Re-implements no analysis — each rule is a thin mapping from an
existing analyzer's report, so a fix in (say) `move_type_checker.py` reaches
lint output with no change here.

**Rule ids are the analyzer subcommand names** (`dead-code`,
`unused-variables`, `move-type-check`, `io-sequence`, `linkage-check`,
`recursion-check`, `complexity`, `dclgen-check`, `sql-cics-check`,
`pii-exposure`; the `RULES`
tuple, in that order, followed by the seven bug-pattern rules of
[Bug-pattern rules](#bug-pattern-rules), the ten of
[Compiler-check rules](#compiler-check-rules) and the eight of [Code-pattern
rules](#code-pattern-rules), which have no subcommand) rather
than a second private
vocabulary, so
`lint --rule dead-code` and `lu cobol analyze unused --inside` are visibly the same
analyzer. `pii-exposure` wraps `PiiAnalyzer` (`analysis/pii.py`, CLI `lu cobol analyze pii`), which classifies DATA DIVISION fields into 11 PII/sensitive categories (`PiiCategory`) via name-token heuristics plus PICTURE/size shape checks (reading `PictureClause.pattern` so `min_size` exclusions apply to narrow fields, excluding flag/count/status suffixes while allowing `POSTAL-CODE`/`ZIP-CODE`, and using `classify_in_group` so split fields such as `SSN-AREA` under `CUST-SSN` inherit the group's category), resolves `OF`/`IN`-qualified and unqualified operands (recording unresolved or ambiguous references in `caveats` rather than guessing), and flags unmasked `DISPLAY`, `WRITE`/`REWRITE` (including `FROM`), and `EXEC CICS SEND`/`WRITEQ`/`WRITE`/`REWRITE` outputs; `LintAnalyzer._pii_exposure` uses `qualified_name` as the finding symbol (so distinct groups' same-named fields are not collapsed by `_deduplicate`) and forwards `PiiReport.caveats` into `LintReport.caveats`. One more id appears in output but not in `RULES`: `parse`, the
error-severity findings `add_parse_errors()` makes from `ParseResult.errors`
(the `lint` CLI adds them; see cli.md, #249). The `sql-cics-check` caveat on a
unit with no PROCEDURE DIVISION says exactly that, instead of counting the
unit's one reason as an "EXEC block" that could not be checked. A rule selection is deduplicated and normalized to `RULES` order, so
flag ordering cannot change the report.

**Severity is per finding, not per rule.** An analyzer that grades itself
keeps its grading: MOVE's ERROR/WARNING kinds map to error/warning,
recursion's HIGH (a cycle with no escape route, i.e. an infinite loop) to
error and MEDIUM (a loop with a way out: how COBOL without PERFORM UNTIL
writes every loop; 3,600 NIST warnings before 2026-11-06) to info -- except
a MEDIUM pure `GOTO` cycle, which lint drops (sweep O2: the read-loop idiom
is not a recursion risk; `recursion-check` still lists it) --
complexity's rating to warning (HIGH) / info (MODERATE), with LOW producing no
finding at all. The rest carry a fixed severity: dead code, I/O
`FILE_LEFT_OPEN` and `REWRITE_WITHOUT_READ` (#736) warn; every other I/O kind
(including the OPEN-mode kinds `*_WRONG_MODE` and `OPEN_AFTER_LOCK`, #548) and
every LINKAGE kind but `UNREFERENCED_LINKAGE` are errors. A dead paragraph
holding only `EXIT` (`_is_exit_only`: CardDemo's `0000-MAIN-EXIT` after a
CICS RETURN) is info. An unused item is a warning when the program declares
it, and info when it came from a copybook (`copybook_item_names`; a copybook
describes a whole record and no one program uses every field of it), when it
is a FILE record field (likewise a record layout, often read INTO working
storage), or when a group above it is named in the PROCEDURE DIVISION
(`UnusedVariableItem.used_group`: `ACCTFILE-STAT1` under the FILE STATUS
group `ACCTFILE-STATUS` -- its bytes are used, only its name is not; 58% of
CardDemo's unused warnings), or when it is a LINKAGE item named in a
PROCEDURE DIVISION / ENTRY `USING` (`_using_parameter_names`; the message
says "received in the USING list but never used in the code": it holds its
place in the caller's argument list, sweep O4). `_unused_variables` gets the run's `ProgramContext`, so the USING parameter names come from the signature built on the shared xref. The `_SEVERITY_*` tables and `_unused_variables`
/ `_dead_code` in the module are the whole of that policy.

**`LintFinding.symbol`** is the *name* the finding is about (paragraph, data
item, file, called program), not a source excerpt. It is what lets a consumer
whose line numbers have shifted — an editor holding the unexpanded file while
the analyzers ran over copybook-expanded text — re-anchor by searching for the
declaration instead of trusting `location` blindly. `kind` preserves the
underlying analyzer's own category (`READ_BEFORE_OPEN`, `WORKING-STORAGE`,
`HIGH`, ...) so a consumer can filter more finely than by rule without parsing
`message`.

**A quiet report is not automatically a clean program**, and the report says
so structurally rather than in prose: `caveats` carries what an analyzer could
not check (MOVE operands whose data category never resolved, most often an
unresolved COPY; dclgen-check's count of host variables it could not
(fully) check -- since #530 that includes the null-indicator check of a
stored-procedure CALL argument), and `failed_rules` records a rule that raised — it costs
only its own findings, never the other rules'. A consumer gating on `findings`
alone must still surface both lists.

**Every recursion finding has a line**: a cycle is anchored on its first
procedure's header (`_procedure_nodes`, a `ProcedureIndex` by key), so a
GitHub annotation, a SARIF result and an inline suppression can point at it;
only a CALL cycle stays without one.

Two rules (`recursion-check`, `complexity`) need the CFG; `LintAnalyzer`
builds it at most once per `analyze()` call and accepts a precomputed
`flow_report`. Findings identical in every visible field collapse to one
(`_deduplicate`) — identical findings from one analyzer are two facts about
the graph but one thing to fix, and two identical squiggles in an editor.
`IOSequenceAnalyzer` reports a violation once per source location (see #371),
so it does not produce such duplicates itself.
Recursion's `LOW` (a self-CALL into an `IS RECURSIVE` program) maps to `info`
(`_SEVERITY_RECURSION`).

CLI: `lu cobol lint <file.cbl>` (see cli.md), including `--format text`,
`--min-severity`, and `--fail-on` (exit 1).

## Bug-pattern rules

`bug_patterns.py` (`BugPatternAnalyzer(rules=None).analyze(ast, flow_report=None)`
-> `BugPatternReport.findings: list[BugFinding]`) holds seven single-program
rules for classic bugs no per-concern analyzer looks for. They are in
`RULES` (after `sql-cics-check`) and run by default. `_analyze_unit` builds
one `bug_patterns._Context` per unit for all seven, so they share one
`_DataIndex` (name -> declared items, via `collect_declared_items`), one
`XrefAnalyzer` report and lint's cached CFG. Each rule skips what it cannot
resolve (a name declared twice, a variable subscript, a reference
modification, a group, a REDEFINES-overlaid sender) rather than guess.

| Rule | `kind` | Severity | What and what not |
|---|---|---|---|
| `truncation` | `MOVE_LOSES_DIGITS` | warning | sender has more integer digits than the numeric receiver (`field_widening.Capacity.losses`); not for a sender that shares storage through REDEFINES (byte-filled, digit count meaningless). A COMP-5 receiver is judged by its native binary capacity (`bug_patterns._receiving_capacity`: halfword 4 digits, fullword 9, doubleword 18), not its PICTURE (#853); plain COMP / BINARY keep the PICTURE (TRUNC(STD)) |
| | `MOVE_LOSES_CHARACTERS` | warning for a constant, info for a variable | longer sender than alphanumeric receiver. A constant (literal, or a VALUE item nothing sets) is judged by its value (`PIC X(8) VALUE 'COACTUP'` fits 7 bytes); a variable's content may fit, so info. Alphanumeric to numeric is left to `move-type-check` |
| | `ARITHMETIC_LOSES_DIGITS` | warning | ADD / SUBTRACT (TO, FROM, GIVING) or a COMPUTE of only `+`/`-`, an item operand with more integer digits than the receiver, no ON SIZE ERROR / NOT ON SIZE ERROR. Literal operands are left out (`COMPUTE X = Y - 100` fits), and `LENGTH OF` / `ADDRESS OF` special registers (with any `OF`/`IN` qualifiers) are stripped before checking operands (`_strip_special_register_tokens`) |
| `subscript-range` | `SUBSCRIPT_OUT_OF_RANGE` | error | all-literal subscript list, as many subscripts as OCCURS dimensions (ancestors' first), a value < 1 or > `max_times`. Scanned in every operand string a statement carries (`_statement_strings`, quoted literals blanked) |
| `next-sentence` | `NEXT_SENTENCE_IN_END_IF` | warning | the IF chain around NEXT SENTENCE is END-IF-closed (`IfStatement.ended_by_end_if`) and something follows before the period (`period_after_end_if` False and a statement after the IF in its block). A period-terminated IF is the idiom; EVALUATE / SEARCH / inline PERFORM containers are not judged |
| `perform-range` | `PERFORM_THRU_BACKWARDS` | error | THRU end before its start in `ProcedureIndex` order (ranges for the other two kinds come from `ProcedureIndex.thru_range`) |
| | `GO_TO_OUT_OF_PERFORM` | warning | a GOTO / GOTO_DEPENDING CFG edge whose source is in a PERFORM / SORT / MERGE / XML range (`FlowEdge.thru_target`, a section = its paragraphs) and whose target is in none of the ranges holding the source; not when the target ends the run (STOP RUN, GOBACK, EXIT PROGRAM, CICS RETURN/XCTL/ABEND, abend CALL, directly or two PERFORM/GO TO levels down), not from DECLARATIVES |
| | `FALLS_INTO_PERFORMED` | warning | walking the main line from the first paragraph (or the unnamed statements before it): a paragraph with no top-level unconditional transfer (or an out-of-line `SIMPLE` / positive-literal `TIMES` PERFORM whose target unconditionally ends the run on every path via `_unconditionally_terminates`) anywhere in its statements falls into a PERFORM range start. An exhaustive IF / EVALUATE ends the paragraph when every arm ends with such a statement, a PERFORM of a range that unconditionally ends the run included (`IF ok GOBACK ELSE PERFORM 9999-ABEND`). Not when the last statement PERFORMs that very paragraph (NIST's `PERFORM X 9 TIMES` then into X); stops at the first performed paragraph |
| `file-status` | `FILE_STATUS_NOT_CHECKED` | warning | SELECT with FILE STATUS, file has a file-operation reference, and no xref reference other than `write` (or the SELECT itself) to the item, its groups, subfields, level-88s or REDEFINES. Not with DECLARATIVES, not for a LINKAGE / EXTERNAL / GLOBAL status item |
| `uninitialized` | `NUMERIC_NEVER_SET` | warning | elementary numeric WORKING-STORAGE / LOCAL-STORAGE item, no VALUE on it or a group, not EXTERNAL, read (xref `read`/`condition`/`subscript`) and nothing else: no other role on it, its groups or REDEFINES (a `FILLER REDEFINES` included: `_DataIndex.redefiners` keeps FILLER, which `items` leaves out), no ADDRESS OF, not named in SPECIAL-NAMES (CRT STATUS, CURSOR), not an SQLCA field. At the first read |
| `obsolete-verb` | `ALTER` | warning | every ALTER statement |

`IfStatement.ended_by_end_if` / `period_after_end_if` are set by
`if_parser.py` and not serialized.

Measured 2026-11-06 (warnings only; info in brackets): CardDemo `app/cbl` 17
[53] -- the 3 GO TO findings include `COACTUPC` 9700 -> 9600-EXIT and the same
shape in `COCRDUPC`, `CBTRN03C`'s NEXT SENTENCE leaves its inline PERFORM
UNTIL, and 11 balance fields `S9(10)V99` moved into `S9(9)V99` screen
fields; NIST + shamrice (486 files) 786 [169], dominated by the suite's
deliberate truncation and ALTER tests.

## Compiler-check rules

`compiler_checks.py` (`CompilerCheckAnalyzer(rules=None).analyze(ast,
flow_report=None)` -> `CompilerCheckReport` with `findings: list[BugFinding]`
and `caveats`) holds ten rules for what IBM Enterprise COBOL's compiler rejects
or warns about, so the problem shows up in the editor or CI gate before a
mainframe compile. Severity follows the compiler: rejected (S/E) = error,
accepted with a warning = warning, informational = info. Messages name the
problem, not an `IGY` number (numbers vary by release). In `RULES` after
`obsolete-verb`, run by default. Lint's `_analyze_unit` reuses the
bug-pattern `_Context` (one data index, xref and CFG) through
`CompilerChecks(context)`; its `caveats` go to `LintReport.caveats`.
`value-clause` and `data-layout` also run on a unit with no PROCEDURE
DIVISION.

| Rule | `kind` | Severity | What and what not |
|---|---|---|---|
| `undefined-name` | `DATA_NAME_UNDEFINED` / `PROCEDURE_NAME_UNDEFINED` / `FILE_NAME_UNDEFINED` | error | xref `undefined` entries with a reference at or after the PROCEDURE DIVISION line. Skipped (caveat) when `CobolProgram.omitted_copy_lines` is non-empty, an `EXEC SQL INCLUDE` other than SQLCA/SQLDA was left unexpanded, or there is a SCREEN / REPORT / COMMUNICATION SECTION. Not for DEBUG-ITEM subfields, `PERFORM FOREVER`, a file name used as a qualifier, or a name declared in an enclosing program |
| `value-clause` | `VALUE_WRONG_CATEGORY` | error | quoted non-number, SPACES, QUOTES, HIGH-/LOW-VALUES on a numeric item |
| | `VALUE_QUOTED_NUMBER`, `VALUE_NUMERIC_FOR_ALPHANUMERIC`, `VALUE_TOO_LONG`, `VALUE_TOO_MANY_DIGITS`, `VALUE_DECIMALS_LOST`, `VALUE_SIGN_LOST` | warning | the literal against the PICTURE (`ALL` literals, edited, national, P-scaled and COMP-5 digit counts skipped) |
| | `VALUE_IGNORED` | warning | a non-88 VALUE in the FILE or LINKAGE SECTION |
| | `CONDITION_NEVER_TRUE` / `CONDITION_VALUE_WRONG_CATEGORY` | warning / error | level-88 values, using `ConditionNameItem.value_kinds` (set by `data_special_entries.py`, not serialized) |
| `data-layout` | `REDEFINES_LARGER` | warning | below level 01, both lengths known (`compute_record_layout`; not with OCCURS, ODO or national) |
| | `RECORD_CONTAINS_MISMATCH` | warning | fixed `RECORD CONTAINS n` (no TO, not VARYING) against the longest 01 of the FD |
| `comparison` | `COMPARISON_ALWAYS_FALSE` / `_TRUE` | warning | relational `ConditionalExpression`s anywhere in a statement: numeric item vs a literal with more integer digits, unsigned item vs a negative literal or `< 0`, alphanumeric `=` / `NOT =` a longer literal whose extra part is not spaces. Binary (COMP/COMP-4/COMP-5) items are skipped (TRUNC(BIN)) |
| | `COMPARISON_NONNUMERIC_LITERAL` | warning | numeric item `=` / `NOT =` a quoted literal that is not a number |
| `search-table` | `SEARCH_NOT_A_TABLE`, `SEARCH_NO_INDEX`, `SEARCH_ALL_NO_KEY` | error | the SEARCH table item's OCCURS clause |
| `divide-by-zero` | `DIVIDE_BY_ZERO` | error | DIVIDE BY / INTO a literal zero, `/ 0` in a COMPUTE (`_BARE_ZERO_DENOM_RE` excludes a trailing `-` so digit-led hyphenated data names such as `0-DIVISOR` are not flagged as literal zero) |
| `subscript-usage` | `SUBSCRIPT_COUNT`, `SUBSCRIPT_MISSING`, `SUBSCRIPT_NOT_A_TABLE`, `REFMOD_OUT_OF_RANGE` | error | word-by-word over `_statement_strings`; a count with `+`/`-` in it is not judged (the parser's text loses the spacing that tells `(I +1)` from `(I + 1)`); qualifiers, `LENGTH OF`, SEARCH / SET / SORT / MERGE / USE / EXEC skipped; a name subscripted elsewhere in the same statement is not "missing" |
| `procedure-structure` | `EMPTY_PARAGRAPH` | info | a paragraph with no statements, except the last one |
| | `DUPLICATE_PARAGRAPH` | error if PERFORMed / GO TO'd, else warning | same name twice in one section (or outside sections) |
| `corresponding` | `NO_CORRESPONDING_ITEMS` | warning | MOVE / ADD / SUBTRACT CORRESPONDING groups with no common subordinate names (FILLER, REDEFINES, OCCURS, 66/88 excluded) |
| `arithmetic-operand` | `NONNUMERIC_ARITHMETIC_OPERAND` / `_RECEIVER` | error | an alphanumeric or group operand; an alphanumeric receiver (including `DIVIDE ... REMAINDER`), or a numeric-edited one that is not a GIVING / REMAINDER / COMPUTE target. `01 X CONSTANT AS n` is not a group |

Two parser fixes came with these rules: `CobolProgram.omitted_copy_lines`
(set on every unit by `parser.py`) and `TokenType.GO` in
`STATEMENT_TOKEN_TYPES`, so the last `AFTER ... UNTIL` of a PERFORM VARYING
no longer swallows a following `GO TO` (NIST NC231A lost its GO TO
CHECK-ENTRIES).

Measured 2026-11-06 (warnings and errors; info in brackets): CardDemo 8
[0] -- a duplicate `0000-MAIN-EXIT` paragraph in `COACTVWC`, three REDEFINES
larger than their target in `COADM01C` / `COMEN01C` / `CORPT00C` (there
`JOB-LINES OCCURS 1000` redefines 1,360 bytes), three VALUEs in `COBTUPDT`'s
FILE SECTION, a numeric map field compared with `'*'`; NIST + shamrice (486
files) 20 [307 empty paragraphs], among them the NIST templates' unreplaced
`XXXXX` names and IX tests whose `RECORD CONTAINS 240` no longer matches the
record.

## Code-pattern rules

`code_patterns.py` (`CodePatternAnalyzer(rules=None).analyze(ast, flow_report=None)`
-> `CodePatternReport.findings: list[BugFinding]`) holds eight rules whose
ideas come from other COBOL linters (SonarQube's COBOL rules, IBM Developer
for z/OS code review, Code4z, open-source linters such as plumbline); only
the ideas were taken, no code. They are in `RULES` after the bug-pattern
rules and run by default. Lint runs them through `run_code_pattern(context,
rule)` on the **same** `bug_patterns._Context` as the bug-pattern rules (one
data index, xref and CFG per unit). Comparisons against a literal the field
cannot hold, empty and duplicate paragraphs and divide by zero are left to
the compiler-diagnostic rules.

| Rule | `kind` | Severity | What and what not |
|---|---|---|---|
| `constant-condition` | `IDENTICAL_OPERANDS` | warning | a relation (`=`, `NOT =`, `<`, `>`, `<=`, `>=`) with the same operand text on both sides (spacing and case normalized, subscripts and reference modification included) in an IF or PERFORM UNTIL / AFTER condition. Not for literals or `FUNCTION` operands (RANDOM, CURRENT-DATE) |
| | `CONTRADICTORY_AND` | warning | two `=` tests of one operand against different literals of the same kind in one AND chain (abbreviated `X = 1 AND 2` too, the parser expands it). Literals compare by value: `1` = `01`, `'A'` = `'A '` |
| `duplicate-branch` | `DUPLICATE_WHEN` | warning | a WHEN whose selectors are all plain literals or conditions (ALSO included) and repeat a WHEN of an **earlier group**. Conditions compare by `code_patterns._shape()`, which drops locations and metadata, except the `raw_condition` text of a condition the parser left unstructured (two of those used to share one empty shape). WHENs with no statements share the next WHEN's, so `WHEN X WHEN X stmts` (CardDemo `COCRDLIC`) is one group and quiet. Ranges, ANY, figuratives and data names are skipped. An unquoted numeric literal compares by value (`1` = `01`) only when its subject resolves to a numeric item; against an alphanumeric or reference-modified subject its digits are the value (`1` = `'1'`, not `01`), and against an unknown subject (expression, unresolved name, group) it is skipped (#380) |
| | `DUPLICATE_CONDITION` | warning | an `IF c ... ELSE IF c` chain repeating a condition (compared on the condition tree without locations); judged from the chain's head |
| `self-assignment` | `SELF_MOVE` | warning | `MOVE X TO ... X` with the same reference text |
| `stop-run-in-subprogram` | `STOP_RUN_IN_CALLED_PROGRAM` | warning | STOP RUN in a unit whose PROCEDURE DIVISION has USING (`using_parameters` metadata) or that is a nested program. Not for the JCL `PARM=` shape (#852, `_is_jcl_parm_using`): one USING item, a group whose first elementary item is a binary halfword length (`S9(4) COMP` / `COMP-4` / `COMP-5` / `BINARY`) |
| `string-pointer` | `POINTER_BELOW_ONE` | error | MOVE 0 / ZERO or INITIALIZE (no REPLACING) of a pointer, then a STRING / UNSTRING WITH POINTER it later in the same statement block, with no statement between whose serialized form names the pointer, and none that runs other code -- an out-of-line PERFORM, a CALL or an INVOKE, nested ones included -- which may set it without naming it (#379; GO TO does not stop the scan) |
| | `POINTER_TOO_SMALL` | warning | the pointer's PICTURE (a COMP-5 pointer: its native binary capacity, #853) has fewer integer digits than `len(field) + 1` (STRING: the INTO field; UNSTRING: the sending field). Elementary alphanumeric fields, or groups without OCCURS sized by `program_signature._byte_length`; reference-modified fields skipped |
| `loop-variable` | `VARYING_VARIABLE_STEPPED` | warning | inside a PERFORM VARYING body (inline statements, or the PERFORMed paragraph / THRU range, one level: no further PERFORMs; the target and THRU end resolve through their `OF` / `IN` qualifier, else the PERFORM's own section, so a paragraph name two sections share is the right one, #358), ADD / SUBTRACT / MULTIPLY / DIVIDE into, SET UP / DOWN BY, a GIVING whose sending operands (excluding all GIVING / REMAINDER receivers) name it, or a COMPUTE whose expression names the VARYING / AFTER variable |
| | `VARYING_VARIABLE_ASSIGNED` | info | MOVE, SET TO, INITIALIZE or another store into it (often a deliberate early exit) |
| `evaluate-other` | `EVALUATE_WITHOUT_OTHER` | info | an EVALUATE with no WHEN OTHER |
| `nesting-depth` | `NESTING_TOO_DEEP` | info | IF / EVALUATE / SEARCH / inline PERFORM nested more than `MAX_NESTING` (5) deep; `ELSE IF` does not add a level; one finding per top-level statement |

Messages carry no line numbers: locations are expanded-source positions that
`apply_source_map` re-stamps, a line inside a message would not be.

Measured 2026-11-06 with every code-pattern rule (warnings; info in
brackets): CardDemo `app/cbl` 0 [7], the `app-*` extensions 2 -- `CODATE01`
/ `COACCT01` `MOVE WS-CICS-RESP2-CD TO WS-CICS-RESP2-CD` where the `-D` edit
field was meant; NIST + shamrice (487 files) 8 [74]: NIST's deliberate
PERFORM VARYING manipulation tests and STOP RUN in the `OBIC` subprograms.
Until a duplicate WHEN was grouped, CardDemo `COCRDLIC`'s `WHEN X WHEN X`
was the only false warning.

## Cross-program rule (`call-check`)

`CALL_CHECK_RULE` (`PROGRAM_SET_RULES`; in `ALL_RULES`, not `RULES`, so
`LintAnalyzer` accepts but never runs it). `add_call_check_findings(report,
path, ast, resolver)` runs `call_interface.CalleeResolver.check_program`:
the program's CALL sites and its own contained programs' interfaces, plus
each CALL target found as a file in the resolver's callee directories
(`find_callee_file`: `NAME`, `NAME.cbl`, `name.cob`, ...; parsed once per
resolver, reduced to interfaces; one with no PROCEDURE DIVISION counts as
unparsed). Findings: rule `call-check`, `kind` the call-check kind
upper-cased (`LENGTH`, `ARGUMENT_COUNT`, ...), line of the CALL, no column
(`column_known` False), `symbol` the callee. A target with no file and a
callee that did not parse are caveats. Run it before `apply_source_map`.
The `lint` CLI runs it only with `--callee-path` (see [../cli.md](../cli.md#lint)).

## Policy: overrides, suppressions, baseline

Three library functions the `lint` CLI applies, in this order, after the
source map (see [../cli.md](../cli.md) for the flags and config keys):

* `apply_severity_overrides(report, {selector: level})` re-grades: a
  `rule/KIND` selector wins over a bare `rule` (KIND compared case-blind).
* `apply_suppressions(report, source_file, read_text=None)` drops findings
  an inline comment silences, judged in the file the finding is *in* (its
  `origin`, so a directive in a copybook silences that copybook's findings
  in every program; else *source_file*) and on that file's line.
  `parse_suppressions(text)` reads a file's directives: `cobol-lint:
  disable=SEL[,SEL]` after code covers that line; on a comment line of its
  own it opens a block closed by `enable=SEL` (a bare rule closes its
  `rule/KIND` blocks too; `_enable_closes`) or the end of the file;
  `disable-next-line` covers the next line that is not blank or a comment;
  `disable-file` the whole file and locationless findings. No selector =
  every rule. A directive counts only in a comment (column-7 `*`/`/`, a
  `*>` line, or after an inline `*>` outside a literal, or a `*` in column 1
  only in free-format source, including lines switched by
  `>>SOURCE FORMAT FREE`; fixed-format column-one `*` is not a comment --
  `_directive_in_comment`). `parse_suppressions` uses the same effective
  format when deciding whether `disable-next-line` skips a comment line.
  Files without the text `cobol-lint:` are not parsed. `report.suppressed`
  counts the drops.
* `baseline_document(reports, base)` / `load_baseline(doc)` /
  `apply_baseline(report, source_file, baseline, base)`: JSON `{version: 1,
  tool, findings: [{rule, kind, file, anchor, count}]}`. A fingerprint
  (`baseline_fingerprint`) is rule, kind, the finding's file relative to the
  baseline's folder (posix), and its symbol -- or, with no symbol, its
  message with digits blanked; never the line. A count is the most any one
  program reported (a copybook finding repeats per program, and each program
  is matched on its own), and a finding beyond the count is new.
  `report.baselined` counts the drops.

Both counters are in `to_dict()["summary"]` (`suppressed`, `baselined`).

`LintReport.outside_new_code` counts the findings `lint --new-code-since`
dropped as not on new code (`cli/_new_code.py` `apply_new_code`, see
[../cli.md](../cli.md#lint)). It is `None` when no new-code period was given,
and only then is `outside_new_code` absent from the summary.

## Line length (`line-length`)

The one **source rule** (`SOURCE_RULES`; `ALL_RULES = RULES + SOURCE_RULES`):
it reads the files on disk, not the AST, so `LintAnalyzer` accepts the id
(callers pass one selection list everywhere) but never runs it.
`add_line_length_findings(report, main_file, source_map, preprocess_fixed,
copybooks)` does, over the program and every copybook the parse read (the
map's files plus `expansion_copybooks`); the `lint` CLI and `scan`'s lint call
it **after** `apply_source_map`, since its findings are placed on disk
already (`origin` = file, line, column; `location` = the expanded line that
file line became, else the on-disk line). Fixed or free is judged as the
parse judged it (program: `preprocess_fixed`, else the detector; copybook:
`_looks_fixed_format`); a free-format file, or a line after `>>SOURCE FORMAT
FREE`, has no limit. Each file is canonicalized (`Path.resolve`) once per
call, however many source-map entries name it: on Windows a resolve per entry
was most of a scan's lint time. `line_length_findings(path, text, free_lines)` per file:

* `LINE_PAST_COLUMN_80` at column 81, one per line past column 80, every
  such line: **error**; **warning** (message says "comment text only") when
  the text past column 80 is all comment (a comment line, an inline `*>`
  outside a literal that starts before column 81, `_comment_start`; or the
  comment-entry of `AUTHOR.`, `INSTALLATION.`, `DATE-WRITTEN.`,
  `DATE-COMPILED.`, `SECURITY.` or `REMARKS.`, `_comment_entry_columns`):
  the transfer truncates it but nothing the compiler reads is lost. The
  record is 80 columns on the mainframe. (Sweep O3 had dropped the comment
  case entirely; it was restored on 2026-11-16 so every long line is flagged.)
* `TEXT_PAST_COLUMN_72` at column 73, **warning**: a word runs across the
  72/73 edge (both columns non-blank), so the compiler keeps a cut word.
  Judged as `normalize_fixed_format`'s own warning: not on a comment line,
  inside `*>` or inside a comment-entry, not a lone `.`, not a numeric stamp filling 73-80 (or a shorter
  one under `_has_identification_stamp_convention`), and not a tail with the
  shape of the file's own stamps (`_identification_shapes`: digits `9`,
  letters `A`, seen on at least `MIN_ID_STAMP_EVIDENCE_LINES` lines whose
  column 72 is blank; NIST's `IX2094.2`). When column 72 is the
  statement's period, nothing is cut: the finding is **info** and says the
  text after it is stray (root-cause table 2026-11-13, O3). Not when the `.`
is inside a literal still open at column 72 (`_literal_open_before_col_72`,
#908): the literal is cut, so it stays a warning.

Comment-entries are found by the lexer's own `_comment_entry_starts`, run
over each fixed-format line's columns 8-72 (`code_area`) with comment lines blanked, so the
rule and the parse agree on where an entry starts and ends (an Area B line
continues it; the next Area A line, or a COPY/EJECT/SKIP/TITLE, ends it).
Program text before the entry on the same line, and every line after it,
is still checked; `AUTHOR.` outside the IDENTIFICATION DIVISION is code.

On `examples/cobol/cobol/` + `tests/cobol/samples/` (566 programs): 0 errors; the
warnings are comment lines past column 80 (86 when last counted). The CLI's multi-file run reports each
`line-length` finding once per run (`_drop_repeated_layout_findings`): a
copybook COPYed by many programs is one fix.

## Program units

**Every program unit is linted, not just the outermost.** A source file can
hold several `PROGRAM-ID`s (stacked, or nested inside the enclosing program's
PROCEDURE DIVISION); the parse returns the outermost with the rest on
`CobolProgram.contained_programs`. Every rule is program-scoped, so running
them on the outer program alone would leave a contained program *entirely
unexamined* while the report read as clean. `analyze()` iterates
`ast.program_units()` and merges: `_analyze_unit` runs the rule set over one
unit into a shared `LintReport`, `rules_run` and `failed_rules` carry one
entry per rule however many units it ran on (the reader needs to know the
concern went unexamined, not the arithmetic), caveats are deduplicated, and
the sort + dedup happen once at the end. `analyze()` also takes a
[`ProgramContext`](../analysis.md#calling-conventions) in place of the AST; each unit gets its own context
(`ProgramContext.unit`), whose flow graph, xref and procedure index every rule
of that unit shares (the bug-, code-pattern and compiler-check rules through
`bug_patterns._Context`, which delegates those three to it). A
caller-supplied `flow_report` seeds the outermost unit's context only. Passing a
contained unit directly lints just that unit, which is what the CLI's
`--program` does. `LinkageChecker.collect_scope_interfaces` runs once per file
(one walk for both the interface and the passing-mode map) and is handed to every unit's `linkage-check` (see [data-use.md](data-use.md)).
Pinned by `tests/cobol/regression/test_nested_program_units.py`.

## Finding origins

**A finding says where it really is.** `LintFinding.origin_file` /
`origin_line` are serialized as `"origin": {"file", "line"}` and emitted only
when BOTH are known (a half-filled `{"file": null, "line": 12}` would read as
an answer to a consumer checking for the key). `apply_source_map(report,
source_map)` fills them from `ParseResult.expansion_source_map` (see
[../preprocessing.md](../preprocessing.md)): analyzer locations count lines in
the copybook-*expanded* text, so a finding after an expanded `COPY` is nowhere
near that line on disk and one *inside* an inlined member is not in that file
at all. A `None` map (nothing expanded) and a line the map does not cover both
leave the finding untouched rather than claiming a line nobody vouched for.
The `lint` CLI applies it whenever `--copybook-path` was given, and its `text`
format prints the origin's own `file:line:column:` prefix so the output stays
clickable after expansion. Pinned by
`tests/regression/test_expansion_source_map_and_comments.py::TestApplySourceMap`.

**`location_basis` says which listing `location` counts in** (scan report
2026-11-16). Whenever `origin` is emitted (`LintFinding.to_dict`, and each
`"location"` that `stamp_report_origins` maps), the same dict gets
`"location_basis": "expanded"` (`LOCATION_BASIS_EXPANDED`): `location.line`
is a line of the copybook-expanded text and can exceed the program's own
line count; `origin` is the file and line on disk. `location` itself is not
moved, since `scan` baselines and the MCP server key on it.

`stamp_report_origins(report_dict, source_map)` is its twin for a serialized
analyzer report: every `"location": {"line": N}` mapping gains a sibling
`"origin"`; xref's `"definition"` gains `"definition_origin"` and
program-flow's `"exit_statement_location"` gains `"exit_statement_origin"`
(`_ORIGIN_KEYS`, see #367). Used by `scan_one` and every analyzer CLI's
`_emit_report`. Field-lineage edges carry a bare `line`, so it does not reach
them; `field_lineage.apply_source_map` stamps those (see
[lineage.md](lineage.md)).

**And at which column** (see #301). `LintFinding.origin_column`, serialized as
`origin.column` only when known, is the column an editor shows.
`apply_source_map(report, source_map, column_offset)` takes a `(file, line) ->
int | None` and adds its answer to `location.column`;
`fixed_format_column_offset()` holds the per-layout table (7 for a
fixed-format line, whose columns 1-7 never reach the analyzers; 0 for a
free-form member in a fixed listing; 6 for a fixed-format member in a
free-form listing). `source_column_offsets(main_file, preprocess_fixed)`
builds that function for one parse -- judging the program the way
`CobolParser` does and each copybook the way the expander did, and leaving a
line after `>>SOURCE FORMAT FREE` unshifted; each file is read through
`read_program_source`, in the encoding the parse detected (an EBCDIC file
read as UTF-8 has no lines to judge) -- and is what both the `lint`
CLI and the MCP server (`src/lucille/workspace/agent/`) pass. `LintFinding.column_known` (not serialized) is False for a
parse error that gave only a line; such a finding gets no `origin_column`.
`stamp_report_origins` leaves an existing `origin` alone so the CLI's dict
pass does not erase it. Detail in [../cli.md](../cli.md).

## SARIF output

`sarif.py` turns the findings-shaped reports into one SARIF 2.1.0 log (one
run): `lint --format sarif`, `scan --format sarif` and `call-check --format
sarif`. `lint_results(report_dict, source_file)` reads a
`LintReport.to_dict()` (so it serves `scan`'s per-file dicts as well as the
CLI's report): a finding's `origin` wins over its `location`, so a finding
inside an expanded copybook points at the copybook and its on-disk column;
without `origin`, the source file and the bare line. `call_check_results`
maps each `CallInterfaceFinding` to rule `call-check/<kind>` at the CALL's
line. `sarif_log(results, notifications, base=cwd)` calls
`lucille.core.output.sarif.sarif_log` with tool name `lu cobol` and
`RULE_DESCRIPTIONS`; `SarifResult` / `SarifNotification` are core's
classes, re-exported. Paths are resolved (symlinks followed) on both sides,
and a severity outside error / warning / info raises `ValueError`:

* `level`: error -> `error`, warning -> `warning`, info -> `note`.
* `rules`: one entry per rule id that produced a result, in first-seen
  order, `shortDescription` from `RULE_DESCRIPTIONS`; `ruleIndex` points
  into it.
* Locations: a path under *base* is relative (posix) with `uriBaseId`
  `%SRCROOT%` (declared in `originalUriBaseIds`), which is what GitHub code
  scanning resolves against the checkout; anything else is an absolute
  `file:` URI. No line -> no `locations` (never a made-up line 1).
  `startColumn` only when known.
* `properties` carry `kind` / `symbol` (lint) or `caller` / `callee` /
  `callee_path` / `position` (call-check).
* Lint `caveats` and `failed_rules`, call-check `unchecked` and parse
  `errors`, and `scan`'s failed files are `invocations[0].
  toolExecutionNotifications` (failed ones at `error`), so a quiet log is
  not mistaken for a checked program.

Validated against the OASIS `sarif-schema-2.1.0.json` on 2026-10-28 (not
vendored: the suite runs offline); `tests/cobol/unit/analysis/test_sarif.py` pins
the shape. The exit codes of each subcommand are unchanged by the format
(`--fail-on` still exits 1; `scan` exits 2 on a failed file).

Severity order comes from `lucille.core.severity` (`Severity.rank` /
`at_least`); `SEVERITIES` stays the plain-string tuple `("error", "warning",
"info")`. `--fail-on` gates use `lucille.core.exit_codes.exit_for` and
`FAIL_ON_CHOICES`, defaults unchanged.

In `scan`, `lint` is a *file-level* analyzer (`scan.FILE_ANALYZERS`): it
covers every unit of a file already, so it runs once per file into
`FileScan.reports["lint"]`, with parse errors as findings and every finding
placed on disk, rather than once per unit (which would repeat each
contained program's findings). It does not get the CLI's
`copybook_item_names` (the unexpanded second parse), so an unused copybook
item is graded warning there rather than info. `scan --format sarif` runs
`lint` alone, or adds it to the `--analyzer` list given.

## Caveats

`BugPatternReport` and `CodePatternReport` gained `caveats` (the shared input gaps). `LintReport.caveats` is unchanged; `lint --format json` output also gets the parse caveats through the CLI. The shared shape: [analysis.md](../analysis.md#calling-conventions) ("Honest reports").

**Fail-soft lookups.** `bug_patterns` skips a node that will not serialize, `code_patterns._mentions` assumes a statement it cannot serialize mentions the name, and `compiler_checks` treats an item `compute_record_layout` cannot size as having no length. Every such fallback logs at debug with the traceback (`logging.getLogger(module)`), so `logging.basicConfig(level=logging.DEBUG)` shows why an answer was left out (in the process doing the work: an `iter_isolated` worker started by spawn or forkserver has no handlers, so a parallel run drops these records); `tools/silent_except_ratchet.py` keeps new catch-alls from swallowing silently.

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions (module-level imports only), module map
* [flow.md](flow.md), [data-use.md](data-use.md), [sql-cics-ims.md](sql-cics-ims.md)
  -- the analyzers behind each rule
* [../cli.md](../cli.md) -- `lint` flags (`--rule`, `--min-severity`,
  `--fail-on`, `--format text`) and parse-error findings
* [../preprocessing.md](../preprocessing.md) -- the expansion source map
* [../batch.md](../batch.md) -- `scan`, which stamps origins per file
* [history](../history/analysis.md) -- dated notes behind these rules

## PII names the classifier knows

`analysis/pii.py` also matches `CUSTSSN` / `EMPSSN`, `CC-NUM` / `CC-NO`,
driver's licence names (`DL-NUM`, `DL-NO`), credit scores (`FICO`, with the
SALARY rule), `FNAME` / `LNAME` / `CUSTNAME` / `EMPNAME` / maiden names, and
card expiry dates (category DOB, including CardDemo's spelling `EXPIRAION`).

2026-12-12 (bug hunt 1212): `classify_field` reads a name ending in CARD (`CUST-CARD`) 12 to 19 wide as a payment card (medium confidence).

2026-12-13 (bug hunt 1213): the DOB rule reads fields 4 wide and up (`min_size` 6 to 4), so an `X(4)`/`9(4)` card expiry `MMYY` is masked too.

2026-12-14 (bug hunt 1214): `pii.classify_field` knows more PII spellings (SS-NBR, CARD-NBR/CC-NUMBER, BIRTH-YYYYMMDD, TEL/TELEPHONE, DRV-LIC, PASSPORT-NBR, *-NM, NAME-ON-CARD, PAYEE-NAME, ZIP, *-ADDRESS) and drops trailing digits of a token (EMAIL1). `classify_in_group(name, ancestors, picture=, size=)` classifies a subfield by its own name, else by its nearest PII-named group (FILLER and `_NON_PII_SUFFIXES` skipped), so an SSN split into parts is masked.

2026-12-17 (bug hunt 1217): `PiiAnalyzer._collect_pii_items` classifies elementary items with `classify_in_group`, so split PII groups (`CUST-SSN` holding `SSN-AREA`/`SSN-GRP`/`SSN-SER`) are classified and a `DISPLAY CUST-SSN` is flagged as exposed. Inline suppressions recognise a `*` in column 1 of free-format source (Micro Focus comments) as a whole-line comment, so `disable-file` and `disable-next-line` on such a line take effect and `disable-next-line` skips over it to the next code line.
