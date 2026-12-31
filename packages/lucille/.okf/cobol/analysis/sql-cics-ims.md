---
type: Module
title: SQL, CICS and IMS Analyzers
description: Analyzers for embedded DB2 SQL, CICS and IMS DL/I surfaces -- HostVariableResolver, DclgenChecker, SqlCicsAnalyzer (sql_cics_lint.py), IMSSegmentAnalyzer, ims_psb_check and ims_dbd_check.
tags: [analysis, sql, dclgen, host-variables, cics, ims, dli, psb, dbd]
timestamp: 2026-12-25T00:00:00Z
---

# SQL, CICS and IMS Analyzers

Checks on the non-COBOL EXEC and DL/I surfaces the compiler does not see:
embedded DB2 SQL (host-variable resolution, DCLGEN type agreement, unchecked
SQLCODE, dynamic-SQL injection), CICS commands (missing RESP handling) and
IMS DL/I calls (segment names, PSB sensitivity/PROCOPT checks, and DBD
segment/hierarchy/SSA field validation). Entry points:
`HostVariableResolver().resolve(ast)`, `DclgenChecker().check(ast)`,
`SqlCicsAnalyzer().analyze(ast)`, `IMSSegmentAnalyzer().analyze(ast)` /
`.report(ast)`, `check_against_psb(ast, psb)`, and
`check_against_dbds(ast, dbds)`. Language Environment services and intrinsic
functions live in [language-env.md](language-env.md); EXEC node models live
in [../dialects.md](../dialects.md).

## Contents

* [HostVariableResolver](#hostvariableresolver)
* [DclgenChecker](#dclgenchecker)
* [SqlCicsAnalyzer](#sqlcicsanalyzer)
* [IMSSegmentAnalyzer](#imssegmentanalyzer)
* [DL/I calls against the PSB](#dli-calls-against-the-psb)
* [DL/I calls and qualified SSAs against DBDs](#dli-calls-and-qualified-ssas-against-dbds)
* [Caveats](#caveats)
* [See also](#see-also)

## HostVariableResolver

```python
from lucille.cobol.analysis import HostVariableResolver
report: HostVarResolutionReport = HostVariableResolver().resolve(ast)   # .resolve(), not .analyze()
# report.resolved / .unresolved / .ambiguous / .declare_tables / .column_name_collisions
```

Resolves SQL host variables (`:var-name`) in EXEC SQL blocks against
WORKING-STORAGE definitions.

**Columns are keyed by their DCLGEN host-variable name (#572).** `dclgen_name()`
(`_` -> `-`, upper-cased) keys `_column_index` / `_column_table_map`, and host
variables look up the same way, so `:CUST-ID` gets `db2_column` `CUST_ID`, and
a host variable with no DATA DIVISION item still resolves through its column.
`column_name_collisions` uses that form too (`CUST-ID`, not `CUST_ID`).
`DclgenChecker` imports `dclgen_name()` so the two cannot drift apart.

**One entry per data item, not per name (#863).** `:STRUCT.NAME` resolves to
the `NAME` under `STRUCT`. The first item a name resolves to keys `resolved`
by the bare name; a qualified reference to a *different* item with that name
gets its own entry keyed `STRUCT.NAME` (with `HostVariableInfo.qualifiers`),
so `:DCLEMP.CUST-NAME` and `:DCLCUST.CUST-NAME` keep their own PICTUREs. A
name used *unqualified* while declared more than once goes to `ambiguous`
(name -> declaration count) and is not resolved, as the DB2 precompiler
rejects it. `DclgenChecker` reports those as unchecked, strips the qualifier
before matching a column, and when several tables declare the column binds the
one the variable's statements name (`FROM CUST`). A DCLGEN member's `DECLARE
TABLE` carries a qualified `SCHEMA.TABLE` name extracted by
`DeclareTableStatement`.

**Unit scope.** All three passes (`_build_symbol_table`,
`_collect_declare_tables`, `_resolve_host_vars`) skip contained `CobolProgram`
children so nested programs neither leak host variables into an outer report
nor trigger false `ambiguous` collisions on same-named local items.

## DclgenChecker

```python
from lucille.cobol.analysis import DclgenChecker
report: DclgenReport = DclgenChecker().check(ast)   # .check(), not .analyze()
# report.violations: list[DclgenViolation]  (kind/severity/host_variable/column/table/
#                                            message/expected_picture/expected_usage/
#                                            actual_picture/actual_usage/location)
# report.checked / .unchecked / .tables / .ambiguous_columns / .ddl
# report.has_violations (property) / .worst_severity() / .to_dict()
DclgenChecker(ddl=parse_ddl(text)).check(ast)       # or a list of DdlDefinitions
```

Cross-checks every `:host-var` against the DCLGEN `DECLARE TABLE` column of
its name. Backs `lu cobol check dclgen` and the `dclgen-check` lint rule. Both
halves are already parsed: `HostVariableResolver` pairs each host variable
with its DATA DIVISION item, and `DeclareTableStatement.columns` carries the
DB2 side with `db2_type_to_cobol_pic()` / `db2_type_to_cobol_usage()` already
applied.

**Real DDL (`ddl=`, `dclgen-check --ddl`).** `_ddl_overrides()` (collecting
program SQL tables via `_collect_program_sql_tables` and indexing DDL tables,
views, and aliases in `_DdlIndex`) turns each DDL table the program declares or
names in SQL (`lucille.defs.parse_ddl`) into a `DeclareTableStatement` (column
text through `_parse_columns`, placeholder names so no column is dropped) keyed
by the *program's* name for it, and `HostVariableResolver(table_overrides=)`
puts them in place after pass 2 and re-indexes columns. A program name matches
a DDL table by full name, then a `CREATE ALIAS|SYNONYM`, then its unqualified
name when unique; `LIKE t` takes `t`'s columns (`_DdlIndex.resolve_source`). A
used name resolving to a DDL table already in place under its declared name
(`DECLARE BANK.ACCOUNT`, `FROM ACCOUNT`) adds no second copy (which would make
every column ambiguous). Unresolvable tables (no CREATE TABLE, view, two
unqualified candidates) go to `ddl["not_in_ddl"]` with a reason, and the
program's own DECLARE TABLE still applies. `ddl["drift"]` lists every column
where DECLARE TABLE and DDL disagree (`missing-in-ddl`, `missing-in-declare`,
`type`, `nullable`); `_column_type` folds synonyms and DB2 defaults (`DEC` =
`DECIMAL(5,0)`, `CHARACTER` = `CHAR`). `ddl` is `None` without DDL. Tests:
`tests/cobol/unit/analysis/test_dclgen_check_ddl.py`.

**Name normalization and null indicators.** `_normalize()` (`dclgen_name()`)
maps underscored DB2 columns (`CUST_ID`) to hyphenated host variables
(`CUST-ID`) via `_column_index()`. Null indicators (`:X:IND`, `:X INDICATOR
:IND`) are dropped from the checked set via `null_indicators` (unless a column
of that name exists) so they are not reported `unchecked`.

| kind | severity | what it costs at runtime |
|------|----------|--------------------------|
| `category` | error | CHAR column into numeric item (or reverse); stands alone (`_compare` returns immediately) |
| `scale` | error | `DECIMAL(9,2)` into `PIC S9(7)V9` — cents silently rounded away with no status code |
| `precision` | error | too few integer digits; SQLCODE -304 once a row exceeds it |
| `length` | error / info | `CHAR(30)` into `PIC X(20)` truncates every fetch (error); reverse wastes space (info) |
| `usage` | warning | DISPLAY where DCLGEN generates COMP-3; IBM synonyms folded (`BINARY`/`COMP-4`/`COMP-5` -> `COMP`, #259) |
| `sign` | warning | unsigned host variable; negative values arrive as absolute value |
| `null-indicator` | warning | nullable column with no indicator variable on an **output** host variable (`INTO` of SELECT/FETCH/VALUES/EXECUTE, target of `SET :hv =`; SQLCODE -305 on NULL). Inputs (INSERT VALUES, UPDATE SET, WHERE, OPEN USING) need none (#530). Unknown direction (stored-procedure `CALL`, unmodelled SQL) goes to `unchecked` for this check only (`_host_variable_directions`) |

Pinned by `tests/cobol/unit/analysis/test_dclgen_check.py`.

**Indicator pairing is program-wide, read from `sql_text`.** `_INDICATOR_RE`
re-scans `sql_text` for `:VAR:IND` and `:VAR INDICATOR :IND` (whitespace
matched once before the alternation). A structure-qualified variable
(`:DCLCUST.CUST-VAL:IND`) pairs by its last component.

**Unchecked and ambiguous columns.** `report.unchecked` maps `name: reason`
for uncheckable host variables (no matching column, no DECLARE TABLE,
`VARCHAR`/`CLOB` group bindings, no-PICTURE types like `BLOB`/`XML`).
`ambiguous_columns` names columns declared by multiple tables; the first
declaration wins (matching `HostVariableResolver`). The `dclgen-check` lint
rule folds both into `LintReport.caveats`.

## SqlCicsAnalyzer

```python
from lucille.cobol.analysis.sql_cics_lint import SqlCicsAnalyzer

report = SqlCicsAnalyzer().analyze(ast)      # SqlCicsReport
report.violations                 # source-ordered SqlCicsViolation list
report.worst_severity()           # "error" | "warning" | "info" | None
report.violations_of_kind(KIND_NO_SQLCODE_CHECK)   # KIND_* constants
report.has_violations
report.unchecked                  # what this run could not check, and why
report.sql_statements / report.cics_statements
```

| Kind | Why it is a defect |
|------|---------------------|
| `SQL_NO_SQLCODE_CHECK` | Executable `EXEC SQL` with no subsequent `SQLCODE`/`SQLSTATE`/`SQLCA` check and no active `WHENEVER SQLERROR`. |
| `SQL_DYNAMIC_CONCATENATION` | Host variable handed to `PREPARE` / `EXECUTE IMMEDIATE` assembled by `STRING` or moved from another item (parameter markers `EXECUTE ... USING :HV` are never flagged). Writers count program-wide, except a direct full-item `MOVE` (no refmod, not `CORRESPONDING`) before `PREPARE` in its paragraph cuts off earlier writers; writers between it and `PREPARE` (conditional/PERFORMed included) and later writers inside an inline `PERFORM` loop still count (#395). `STRING` never cuts the trace. |
| `SQL_HARDCODED_CREDENTIALS` | Literal user id or password in `EXEC SQL CONNECT`. |
| `SQL_SELECT_WITHOUT_INTO` | Singleton `SELECT` with no `INTO` and no cursor (`into_variables` + `INTO\s*:` backstop). |
| `CICS_NO_RESP_HANDLING` | `EXEC CICS` with no `RESP`/`RESP2`, `NOHANDLE`, or active `HANDLE CONDITION` / `IGNORE CONDITION` (only `ERROR` covers every condition; narrower sets go to `unchecked`; bare `HANDLE CONDITION X` restores abend, #396; tracked via `_apply_cics_handler` -> `_apply_cics_abend_handler` / `_apply_cics_condition_handler`). `CICS_NO_RESP_EXEMPT` (RETURN, XCTL, ABEND, SEND, ASKTIME, SUSPEND) skipped; `CICS_NO_RESP_LOW_RISK` (ASSIGN, FORMATTIME, ENDBR, SYNCPOINT) graded **info**. |
| `CICS_ABEND_WITHOUT_HANDLER` | `EXEC CICS ABEND` with no `HANDLE ABEND` (**info**). |

`SqlCicsViolation` carries `kind`, `severity` (`SEVERITY_BY_KIND[kind]`),
`message`, `location`, `symbol` (SQL type, CICS verb, or untrusted host var),
and machine-readable `detail`.

**Never guesses.** Lossy EXEC constructs (e.g. a CONNECT operand with neither
colon nor quotes matching a declared item) go to `unchecked` rather than
emitting a finding. EXEC SQL text keeps literal quotes so `USING 'WS-KEY'` is
always a literal. `_iter_statements` walks AST children plus
`iter_clause_bodies()`.

**SQLCODE check search.** Stops at the next executable `EXEC SQL` written
directly in a paragraph (including inside a PERFORMed paragraph) because it
resets SQLCA (`DELETE` / `COMMIT` / `IF SQLCODE` flags `DELETE`). SQL inside
IF/EVALUATE arms does not stop the search; neither do declarations or
`WHENEVER`. Follows PERFORMs transitively and direct unconditional
single-target `GO TO`s (`_go_to_block_indexes`, stopping after the GO TO in
that paragraph, #557); conditional `GO TO` and `GO TO ... DEPENDING ON` are
not followed. `DECLARE GLOBAL TEMPORARY TABLE` is executable; DECLARE
CURSOR/TABLE/STATEMENT/VARIABLE are not (`_NON_EXECUTABLE_SQL_TYPES`). DATA
DIVISION `DECLARE TABLE`/`INCLUDE` are excluded from `sql_statements`.

Lint rule id: `sql-cics-check`. Tests:
`tests/cobol/unit/analysis/test_sql_cics_lint.py`. **Known gaps:** VARCHAR
host structures written via subordinate `49` items are not traced to `PREPARE
... FROM :hv`; SQLCODE checked in a `PERFORM UNTIL` guard or in the calling
paragraph is not seen.

## IMSSegmentAnalyzer

```python
from lucille.cobol.analysis import IMSSegmentAnalyzer
calls: list[IMSDLICall] = IMSSegmentAnalyzer().analyze(ast)
# IMSDLICall: location/interface/function_code/function_code_var/pcb_name/
#             io_area_name/ssa_names/segment_names, .primary_segment (property)
# also .get_all_segment_names(calls), .get_entry_points(ast) -> list[IMSEntryPoint]
```

Analyses IMS DL/I calls (`CALL 'CBLTDLI'/'AIBTDLI'/'CEETDLI'` and `EXEC DLI`),
resolving each call's SSAs to segment names.

**Site wrappers.** `IMSSegmentAnalyzer(wrappers)` accepts wrapper programs
declared in `lucille.toml` (`lucille.core.wrappers`, `{PROGRAM: Wrapper}`):
calls to one become `IMSDLICall`s (`_build_wrapper_calls`) with `interface` =
wrapper name and function code / PCB / I/O area / SSAs read at configured
positions (no parmcount skipped; SSAs start at `ssa_arg` and take later args
minus function/PCB/I/O area when they follow) or fixed `function` / `segments`
(fixed segments also populate `ssa_names`). Dynamic `CALL variable` counts
when any possible value (`possible_values`, else VALUE + MOVEs) is a wrapper.
`report().is_ims_program` is true for wrapper-only callers. `lu cobol analyze
ims-dli` uses the config nearest the program file (falling back to cwd only if
none sits above it).

**Unit scope.** `IMSSegmentAnalyzer` stays strictly within the given program
unit: `_collect_data_items` skips contained `CobolProgram` nodes, while
`_collect_moves`, `_build_dli_calls`, `_build_wrapper_calls`,
`_build_exec_dli_calls`, and `report()` filter through `own_statements(ast)`
so nested programs never attribute DL/I calls or local variables to an outer
unit.

**Function code.** Resolves to every value from VALUE clauses and MOVEs
(propagated through `MOVE var TO var` to a fixpoint so init paragraphs below
the CALL count, #865), including `OF`/`IN`-qualified operands via
`_lookup_data_item` and `_func_code_candidates`, joined with `/`
(`CHNG/GU/ROLB`); blank and figurative values (`VALUE SPACES`) are dropped.
Unquoted literals match `IBMEnterpriseCobol.IMS_COMMANDS` (#595). Candidates
are program-wide unions.

**Optional parmcount.** For `CBLTDLI` / `AIBTDLI` (not `CEETDLI`), a leading
numeric literal, purely numeric data item (bare or `OF`/`IN`-qualified via
`_lookup_data_item`), or pictureless elementary integer `USAGE` item
(`_INTEGER_USAGES`, e.g. `BINARY-LONG`, `COMP-5`, `COMP`) is skipped (function
codes are `PIC X(4)`). Pinned by
`tests/cobol/unit/ims_segment_analyzer/test_real_world.py::TestParmcountOperand`
and `tests/cobol/regression/test_wave4_cobol_fixes.py`.

**Segment name = first 8 bytes of the SSA.** `_group_segment_candidates` walks
a group SSA's leaves in storage order (`_ssa_leaves`: REDEFINES skipped,
sub-groups with own VALUE/MOVE taken whole), each leaf contributing VALUE ∪
MOVEs padded/cut to `calculate_size()` until 8 bytes are known. Candidates
combine (capped at 16, joined by `/`); unknown bytes before byte 8 leave the
name `None`. Only actual MOVEs merge into `_moved_values` (not bare-name
`_variable_values`) so two SSAs sharing child names never cross-contaminate.
Qualified MOVEs match against the SSA and every intermediate group. Elementary
SSAs with a VALUE also merge MOVEs. Pinned by
`tests/cobol/unit/analysis/test_ims_ssa_segment_resolution.py` and
`tests/cobol/unit/analysis/test_ims_psb_check.py::TestA4IMSMovedSegmentName`.

**EXEC DLI and `primary_segment`.** `_build_exec_dli_calls` produces one
`IMSDLICall` per `ExecImsStatement` (interface `"EXEC DLI"`, `pcb_name`
`"PCB(n)"`, `io_area_name` from `INTO`/`FROM`, `segment_names` from
`SEGMENT(...)`; doubled parens `SEGMENT((area))` resolve via
`_resolve_ssa_segment(area)`), merged with `CBLTDLI` calls in source order.
`primary_segment` (#398) returns `segment_names[-1]` (the target segment,
earlier SSAs being path qualifiers), or `None` when unresolved — never a
parent segment. Pinned by `TestPrimarySegmentIsTarget` in
`tests/cobol/unit/ims_segment_analyzer/test_real_world.py`.

## DL/I calls against the PSB

```python
from lucille.cobol.analysis.ims_psb_check import check_against_psb
report = check_against_psb(ast, parse_psb(text).psbs[0])  # calls= to reuse an analysis
# report.pcb_parameters (parameter -> PCB or IO_PCB), .call_pcbs (per call),
# .findings: list[PsbFinding], .caveats: list[str], .io_pcb_passed, .to_dict()
```

Backs `ims-dli --psb FILE` (`psb` key plus `psb_pcb` on each call). Joins
`IMSSegmentAnalyzer` calls to PSB PCBs and flags calls IMS will refuse:

* `segment-not-sensitive`: SSA names a segment the PCB has no SENSEG for.
* `procopt`: ISRT without `I/A/L`, REPL without `R/A`, DLET without `D/A`,
  gets without `G/R/D/A` (`R` and `D` include `G`; target SENSEG PROCOPT wins
  over PCB PROCOPT; absent PROCOPT means `A`). Messages name the SENSEG only
  when its PROCOPT differs from the PCB's. A REPL/DLET with no SSA or an
  unresolved target SSA (`_HELD_CALLS`, `_check_procopt`) checks every SENSEG
  of the PCB: finding if none grants R/D, quiet if all do, caveat naming both
  sets if they disagree (#553).

**PCB alignment is exact or absent.** Parameters come from `ENTRY 'DLITCBL'
USING`, else `PROCEDURE DIVISION USING`. Listed PCBs (`LIST=NO` skipped,
#216) map in order after the I/O PCB only when `PSBGEN CMPAT=YES`
(`ProgramSpecificationBlock.cmpat`) or when there is exactly one parameter
more than listed PCBs; other counts depend on region type and emit a caveat
with nothing mapped. `EXEC DLI PCB(n)` maps only with `CMPAT=YES` (`PCB(1)` =
I/O PCB). AIBTDLI, non-parameter PCB operands, and unresolved function codes /
SSAs produce caveats. `cli/commands/definitions.py`'s `_load_psb` picks the
only PSB in the member, else the one whose `PSBNAME` matches `PROGRAM-ID`.
Tests: `tests/cobol/unit/analysis/test_ims_psb_check.py`.

## DL/I calls and qualified SSAs against DBDs

```python
from lucille.cobol.analysis.ims_dbd_check import (
    DbdCheckReport,
    DbdFinding,
    SsaQualification,
    check_against_dbds,
)
report = check_against_dbds(ast, parse_dbd(text).databases, psb_report=psb_report, calls=calls)
# report.dbds, .qualifications: list[SsaQualification], .findings: list[DbdFinding],
# .caveats: list[str], .to_dict()
```

Backs `ims-dli --dbd FILE` (repeatable; attaches `output["dbd"]` and merges
`report.caveats` into `output["caveats"]`; loaded by
`cli/commands/definition_members.py:_load_dbds` via
`lucille.defs.api.parse_dbd`). Extracts qualified SSA clauses from both COBOL
SSA data items beyond the 8-byte segment name (group leaves skipping
`REDEFINES`, elementary `VALUE`/single `MOVE`, optional `*` command codes,
compound `&`/`*`/`+`/`|` clauses) and `EXEC DLI ... SEGMENT(...) WHERE(...)`
(with optional `FIELDLENGTH(...)`), and reports:

* `unknown-segment`: SSA names a segment not defined in the resolved DBD
  (status `AC`).
* `invalid-hierarchy`: multi-SSA call places a segment after a segment that is
  not its ancestor in `ImsDatabase.path(...)` (status `AC`).
* `unknown-field`: qualified SSA / `WHERE` names a search field that is neither
  an `ImsSegment.find_field(...)` `FIELD` nor an `xdfields` `XDFLD` (status
  `AK`). Each resolved `SsaQualification` records `is_key_field` (`field.sequence`)
  and `is_xdfield`.
* `value-length-mismatch`: statically known byte width (COBOL item
  `calculate_size()`, static literal, or `FIELDLENGTH`) disagrees with
  `ImsField.bytes` (or XDFLD `SRCH` field total bytes).
* `value-type-mismatch`: comparison value representation (`packed` COMP-3,
  `zoned` DISPLAY numeric, `binary` COMP/BINARY, `alphanumeric`, `literal`)
  disagrees with `ImsField.type` (`P`, `Z`, `H`/`F`, `C`/`X`; omitted `TYPE=`
  is not flagged).

**DBD selection and caveats.** When `psb_report` maps a call's PCB to a DB
`DBDNAME`, that exact DBD is used (and a `DBDNAME` missing from `--dbd` emits a
caveat). When `psb_report` is supplied but a call's PCB could not be mapped,
`_resolve_call_dbd` does not blindly fall back to `dbd_list[0]`: it uses the
PSB's sole DB DBD only when `io_pcb_passed` is known and the PSB references a
single DB DBD, otherwise emitting a caveat. Without `--psb`, a single supplied
DBD is used; with multiple DBDs, a call is checked only when its resolved
segments identify one DBD uniquely, emitting a caveat when multiple DBDs match.
SSA parsing preserves multi-chunk leaf values before a chunk containing `)`,
requires word boundaries on 2-letter ops (`EQ`/`NE`/`GT`/`GE`/`LT`/`LE`) in
relaxed clauses, and splits `EXEC DLI WHERE(...)` quote-aware while preserving
unary `+` numeric literals. Dynamic SSA tails, unresolved segment names,
multi-candidate `A/B` segments, duplicate DBD names, and undeclared `EXEC DLI
WHERE` operands are reported in `caveats` rather than guessed. Tests:
`tests/cobol/unit/analysis/test_ims_dbd_check.py`.

## Caveats

`IMSSegmentAnalyzer.report(ast)` returns an `IMSDLIReport` (`is_ims_program`,
`entry_points`, `calls`, `caveats`; `analyze()` still returns `list[IMSDLICall]`).
`DclgenReport` and `HostVarResolutionReport` convert `unchecked` /
`ambiguous_columns` / `unresolved` / `ambiguous` / `column_name_collisions`
into `caveats`; `SqlCicsReport.caveats` appends `unchecked` after shared gaps.
Shared shape: [../analysis.md](../analysis.md#calling-conventions).

**Unit scope (#87).** `IMSSegmentAnalyzer.get_entry_points` and the PSB check's
PCB parameters read `own_statements(ast)`: nested programs' statements belong
to their own unit.

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [language-env.md](language-env.md) -- `LanguageEnvironmentAnalyzer` and `le_signatures.py`
* [../dialects.md](../dialects.md) -- EXEC models, `DeclareTableStatement`, DB2 -> COBOL types
* [lint.md](lint.md) -- `dclgen-check` and `sql-cics-check` lint rules
* [flow.md](flow.md) -- CICS terminators and SQL WHENEVER handlers in the CFG
* [../cli.md](../cli.md) -- `dclgen-check`, `sql-cics-check`, `ims-dli`
* [history](../history/analysis.md) -- dated fix write-ups
