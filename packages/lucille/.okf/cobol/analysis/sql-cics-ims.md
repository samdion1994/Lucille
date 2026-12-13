---
type: Module
title: SQL, CICS, IMS and LE Analyzers
description: Analyzers for the non-COBOL surfaces of a mainframe program -- HostVariableResolver, DclgenChecker, SqlCicsAnalyzer (sql_cics_lint.py), IMSSegmentAnalyzer, LanguageEnvironmentAnalyzer, and the LE service / intrinsic call-signature catalogue in dialects/le_signatures.py.
tags: [analysis, sql, dclgen, host-variables, cics, ims, dli, language-environment, le-signatures, intrinsic-functions]
timestamp: 2026-10-15T00:00:00Z
---

# SQL, CICS, IMS and LE Analyzers

Checks on the parts of a program the COBOL compiler does not see: embedded DB2
SQL (host-variable resolution, DCLGEN type agreement, unchecked SQLCODE,
dynamic-SQL injection), CICS commands (missing RESP handling), IMS DL/I calls
(segment names) and IBM Language Environment services and intrinsic functions
(usage plus exact call signatures). Entry points: `HostVariableResolver().resolve(ast)`,
`DclgenChecker().check(ast)`, `SqlCicsAnalyzer().analyze(ast)`,
`IMSSegmentAnalyzer().analyze(ast)`, `LanguageEnvironmentAnalyzer().analyze(ast)`,
and `le_service_signature()` / `intrinsic_signature()`. The EXEC node models
themselves are in [../dialects.md](../dialects.md).

## Contents

* [HostVariableResolver](#hostvariableresolver)
* [DclgenChecker](#dclgenchecker)
* [SqlCicsAnalyzer](#sqlcicsanalyzer)
* [IMSSegmentAnalyzer](#imssegmentanalyzer)
* [LanguageEnvironmentAnalyzer](#languageenvironmentanalyzer)
* [See also](#see-also)

## HostVariableResolver

```python
from lucille.cobol.analysis import HostVariableResolver
report: HostVarResolutionReport = HostVariableResolver().resolve(ast)   # .resolve(), not .analyze()
# report.resolved / .unresolved / .ambiguous / .declare_tables / .column_name_collisions
```

Resolves SQL host variables (`:var-name`) in EXEC SQL blocks against WORKING-STORAGE
definitions.

**Columns are keyed by their DCLGEN host-variable name.** `dclgen_name()`
(`_` -> `-`, upper-cased) keys `_column_index` / `_column_table_map`, and a
host variable is looked up the same way, so `:CUST-ID` gets `db2_column`
`CUST_ID`, and a host variable with no DATA DIVISION item still resolves
through its column. `column_name_collisions` uses
that form too (`CUST-ID`, not `CUST_ID`). Matching them verbatim paired only
the columns with no underscore in their name (#572). `DclgenChecker` imports
the same function, so the two cannot drift apart.

**One entry per data item, not per name (#863).** `:STRUCT.NAME` resolves to
the NAME under STRUCT. The first item a name resolves to keys `resolved` by the
bare name; a qualified reference to a *different* item with that name gets its
own entry keyed `STRUCT.NAME` (with `HostVariableInfo.qualifiers`), so
`:DCLEMP.CUST-NAME` and `:DCLCUST.CUST-NAME` keep their own PICTUREs. A name
used *unqualified* while declared more than once goes to `ambiguous`
(name -> declaration count) and is not resolved, as the DB2 precompiler
rejects it. `DclgenChecker` reports those as unchecked, strips the qualifier
before matching a column, and when several tables declare the column binds
the one the variable's statements name (`FROM CUST`).

A DCLGEN member's `DECLARE TABLE` in WORKING-STORAGE carries a qualified
`SCHEMA.TABLE` name, which `DeclareTableStatement` extracts, so both this
resolver and `DclgenChecker` see it.

## DclgenChecker

```python
from lucille.cobol.analysis import DclgenChecker
report: DclgenReport = DclgenChecker().check(ast)   # note: .check(), not .analyze()
# report.violations: list[DclgenViolation]  (kind/severity/host_variable/column/table/
#                                            message/expected_picture/expected_usage/
#                                            actual_picture/actual_usage/location)
# report.checked / .unchecked / .tables / .ambiguous_columns / .ddl
# report.has_violations (property) / .worst_severity() / .to_dict()
DclgenChecker(ddl=parse_ddl(text)).check(ast)       # or a list of DdlDefinitions
```

Cross-checks every `:host-var` against the DCLGEN `DECLARE TABLE` column of
its name. Backs `lu cobol check dclgen` and the `dclgen-check` lint rule.

**Real DDL (`ddl=`, `dclgen-check --ddl`).** The DCLGEN copy in the program
may be stale; DDL read by `lucille.defs.parse_ddl` is the table as
it is. `_ddl_overrides()` turns each DDL table the program declares or names
in SQL into a `DeclareTableStatement` (column text through the same
`_parse_columns` as a DCLGEN block, placeholder names so no column is
dropped) keyed by the *program's* name for it, and `HostVariableResolver`
(`table_overrides=`) puts them in place after pass 2 and re-indexes the
columns. A program name matches a DDL table by full name, then a `CREATE
ALIAS|SYNONYM`, then its unqualified name when exactly one DDL table has it;
`LIKE t` takes t's columns. A used name that resolves to a DDL table already in place under its declared name (`DECLARE BANK.ACCOUNT`, `FROM ACCOUNT`) adds no second copy, which would make every column ambiguous. What the DDL cannot supply (no CREATE TABLE, a
view, two unqualified candidates) goes to `ddl["not_in_ddl"]` with a reason,
and the program's own DECLARE TABLE (if any) still applies. `ddl["drift"]`
lists every column where the DECLARE TABLE and the DDL disagree
(`missing-in-ddl`, `missing-in-declare`, `type`, `nullable`); `_column_type`
folds synonyms and DB2 defaults (`DEC` = `DECIMAL(5,0)`, `CHARACTER` =
`CHAR`) so two spellings of one type are no drift. `ddl` is `None` without
DDL. Tests: `tests/cobol/unit/analysis/test_dclgen_check_ddl.py`.

**Why it is nearly free:** both halves are already parsed.
`HostVariableResolver` pairs a host variable with its DATA DIVISION item;
`DeclareTableStatement.columns` carries the DB2 side with
`db2_type_to_cobol_pic()` / `db2_type_to_cobol_usage()` already applied. The
checker resolves nothing itself — it only says whether a pair agrees — so a
fix to the type mapping fixes the check too.

**The name normalization is load-bearing.** DB2 columns are underscored
(`CUST_ID`); the host variables DCLGEN generates are hyphenated (`CUST-ID`),
because `_` is not a COBOL data-name character. `_normalize()` (the
resolver's `dclgen_name()`: `_` -> `-`, upper-cased) is applied to both sides via `_column_index()`. Without it the
checker reports that no column matches *any* host variable — i.e. it checks
nothing while looking like it had. That was the first bug found in
development, and `test_an_underscored_column_is_matched_to_its_hyphenated_host_variable`
pins it.

**Null indicators are not host variables here.** An indicator (`:X:IND`, `:X
INDICATOR :IND`) is picked up by the `:name` scan like any host variable but
binds to no column; names in any statement's `null_indicators` are dropped
from the checked set (unless a column of that name exists) rather than each
being reported as `unchecked`.

| kind | severity | what it costs at runtime |
|------|----------|--------------------------|
| `category` | error | CHAR column into a numeric item (or the reverse); the binding does not mean what it says |
| `scale` | error | `DECIMAL(9,2)` into `PIC S9(7)V9` — the cents are silently rounded away on every fetch, and no status code says so |
| `precision` | error | too few integer digits; SQLCODE -304, but only once a row actually exceeds it |
| `length` | error / info | `CHAR(30)` into `PIC X(20)` truncates every fetch (error); the reverse only wastes space (info) |
| `usage` | warning | DISPLAY where DCLGEN generates COMP-3; DB2 converts every row rather than moving it (IBM synonyms are folded first: `BINARY`/`COMP-4`/`COMP-5` all count as `COMP`, since on z/OS `COMP-5` is the same big-endian storage and is IBM's recommended integer host variable -- #259) |
| `sign` | warning | unsigned host variable; a negative value arrives as its absolute value |
| `null-indicator` | warning | nullable column with no indicator variable on an **output** host variable (an `INTO` list of SELECT/FETCH/VALUES/EXECUTE, the target of `SET :hv =`); SQLCODE -305 the first time the column is actually null. An input (INSERT VALUES, UPDATE SET, WHERE, OPEN USING) needs none -- it just cannot write NULL (#530). A variable of unknown direction (a stored-procedure `CALL` argument, an unmodelled statement type) gets an `unchecked` entry for this one check instead (`_host_variable_directions`); it stays in `checked` for the others |

Pinned by `tests/cobol/unit/analysis/test_dclgen_check.py`.

**A `category` finding stands alone.** Every later check would be comparing
digits against characters, so `_compare` returns immediately after one rather
than dragging four confusing restatements along with it.

**Indicator pairing is program-wide, and read off the statement text.**
`ExecSQLStatement` keeps the indicator *names* but not which variable each
belongs to, so `_INDICATOR_RE` re-scans `sql_text` for both forms
(`:VAR:IND` and `:VAR INDICATOR :IND`). The whitespace between name and
separator is matched **once, before the alternation** — putting it inside the
`INDICATOR` branch leaves that branch with no space left to match, which is
exactly the bug the first draft had. Program-wide rather than per-statement:
a variable given an indicator on its FETCH and not on its SELECT INTO is a
different (and much rarer) bug than never having one, and flagging the second
statement would bury the finding that matters.
A structure-qualified variable (`:DCLCUST.CUST-VAL:IND`) pairs by its last
component, like the SQL model's host-variable list (otherwise the structure
name would be the "host variable" and nothing would be checked).

**What it declines to check, and says so.** `report.unchecked` is
`name: reason` for every host variable that could not be compared — no
DECLARE TABLE names a column of that name, the program has no DECLARE TABLE
at all, `VARCHAR`/`CLOB` (which bind to a *group* item: a length halfword
plus the text, so one elementary PICTURE is the wrong thing to compare), or
a type with no COBOL PICTURE (`BLOB`, `XML`, ...). A clean report is never
mistaken for a checked one. `ambiguous_columns` names a column two tables
both declare; the first declaration wins the comparison, matching
`HostVariableResolver`'s own rule, and the collision is stated rather than
assumed away.

The lint rule folds `unchecked` and `ambiguous_columns` into
`LintReport.caveats` (one line with a count, not one finding per variable)
rather than emitting findings for them.

## SqlCicsAnalyzer

A COBOL program that talks to DB2 and CICS carries two failure surfaces the
COBOL compiler says nothing about, because neither `EXEC SQL` nor `EXEC CICS`
is COBOL: the precompiler rewrites the block and moves on. Whether the program
then looked at what came back is nobody's job to check. This module makes it
somebody's job.

```python
from lucille.cobol.analysis.sql_cics_lint import SqlCicsAnalyzer

report = SqlCicsAnalyzer().analyze(ast)      # SqlCicsReport
report.violations                 # source-ordered SqlCicsViolation list
report.worst_severity()           # "error" | "warning" | "info" | None
report.violations_of_kind(KIND_NO_SQLCODE_CHECK)   # KIND_* constants hold the kind strings below
report.has_violations
report.unchecked                  # what this run could not check, and why
report.sql_statements / report.cics_statements
```

| Kind | Why it is a defect, not a style note |
|------|--------------------------------------|
| `SQL_NO_SQLCODE_CHECK` | An executable `EXEC SQL` whose outcome is never looked at: no `SQLCODE`/`SQLSTATE`/`SQLCA` mention in the statements that follow, no `WHENEVER SQLERROR` in effect. DB2 does not raise — it sets a number and returns, and the program commits whatever it was going to commit. The most common real defect in DB2 COBOL and the cheapest to find. |
| `SQL_DYNAMIC_CONCATENATION` | A host variable handed to `PREPARE` / `EXECUTE IMMEDIATE` whose content was assembled by `STRING` or moved in from another item — SQL injection with a mainframe accent. Parameter markers (`EXECUTE ... USING :HV`) are the fix and are never flagged. Writers are counted program-wide, except that a `MOVE` written directly in the PREPARE's paragraph, before it, that overwrites the whole item (no reference modification, not `CORRESPONDING`) cuts off everything before it: then only that MOVE, the writers between it and the PREPARE (conditional ones and those in PERFORMed paragraphs included) and, inside an inline `PERFORM` loop, the loop's later writers count (#395). A `STRING` never cuts the trace — it leaves bytes past what it transfers as they were. |
| `SQL_HARDCODED_CREDENTIALS` | A literal user id or password in `EXEC SQL CONNECT`. It is in the source, the listing, the load library, and every copy anyone took of any of them. |
| `SQL_SELECT_WITHOUT_INTO` | A singleton `SELECT` with no `INTO` and no cursor. The precompiler accepts it; the row goes nowhere. (`into_variables` is populated from parsed source; the `INTO\s*:` text check stays as a backstop.) |
| `CICS_NO_RESP_HANDLING` | An `EXEC CICS` command with no `RESP`/`RESP2`, no `NOHANDLE`, no `HANDLE CONDITION` in effect. The default action for most CICS conditions is to abend the task, so the failure mode is a dropped transaction mid-update, not a wrong answer. `IGNORE CONDITION` ("take no action": nothing abends, execution continues) counts as handling, the same as a `HANDLE CONDITION` label; only `ERROR` covers every condition, a narrower set goes to `unchecked`. A bare `HANDLE CONDITION X` restores the abend (#396). Commands in `CICS_NO_RESP_EXEMPT` (RETURN, XCTL, ABEND, SEND, ASKTIME, SUSPEND) are never reported; those in `CICS_NO_RESP_LOW_RISK` (ASSIGN, FORMATTIME, ENDBR, SYNCPOINT: conditions that are programming or set-up faults) are reported as **info**, each with its reason in the table. |
| `CICS_ABEND_WITHOUT_HANDLER` | `EXEC CICS ABEND` with no `HANDLE ABEND`. **Info** — frequently deliberate, worth seeing rather than worth fixing. |

`SqlCicsViolation` carries `kind`, `severity` (always `SEVERITY_BY_KIND[kind]`),
`message`, `location`, `symbol` (the SQL statement type, the CICS command verb,
or for a dynamic-SQL finding the untrusted host variable) and a machine-readable
`detail` dict — the traced assignment, the option keyword, the active handler.

**It does not guess.** Three things in the parsed form of an EXEC block are
lossy, and each is answered with an entry in `unchecked` rather than a finding
-- e.g. a CONNECT operand with neither colon nor quotes that matches a
declared DATA DIVISION item. EXEC SQL text keeps a literal's quotes, so `USING
'S3CRET'` is always a literal and `USING 'WS-KEY'` is never mistaken for the
data item WS-KEY. A quiet report with a populated `unchecked` is not a clean
program, it is an unexamined one.

The search for a status check after an `EXEC SQL` stops at the next
executable `EXEC SQL` written directly in a paragraph (also inside a
PERFORMed one): it resets the SQLCA, so `DELETE` / `COMMIT` / `IF SQLCODE`
reports the DELETE (one check is never credited to both). SQL inside an
IF/EVALUATE body may not run and does not end the search; neither does a
declaration or `WHENEVER`. The search follows every PERFORM (transitively)
and an unconditional single-target `GO TO` written directly in the paragraph
(`_go_to_block_indexes`): control never comes back, so the target paragraph
or section's check is this statement's check, and nothing after the GO TO in
the paragraph is looked at (#557). A conditional `GO TO` and `GO TO ...
DEPENDING ON` are not followed.

`DECLARE GLOBAL TEMPORARY TABLE` is executable and is graded;
DECLARE CURSOR / TABLE / STATEMENT / VARIABLE are not
(`_NON_EXECUTABLE_SQL_TYPES`). A `DECLARE TABLE` or `INCLUDE` in the DATA
DIVISION is not counted in `sql_statements`.

The lint rule id is `sql-cics-check` — the subcommand's own name, per the lint
convention. Tests: `tests/cobol/unit/analysis/test_sql_cics_lint.py`.

**Known gaps**: a VARCHAR host structure
written through its subordinate `49` item is not traced to `PREPARE ... FROM
:hv`; SQLCODE checked in a `PERFORM UNTIL` guard, or in the calling paragraph
rather than after the statement, is not seen.

## IMSSegmentAnalyzer

```python
from lucille.cobol.analysis import IMSSegmentAnalyzer
calls: list[IMSDLICall] = IMSSegmentAnalyzer().analyze(ast)
# IMSDLICall: location/interface/function_code/function_code_var/pcb_name/
#             io_area_name/ssa_names/segment_names, .primary_segment (property)
# also .get_all_segment_names(calls), .get_entry_points(ast) -> list[IMSEntryPoint]
```

Analyses IMS DL/I calls -- `CALL 'CBLTDLI'/'AIBTDLI'/'CEETDLI'` and `EXEC
DLI` (GU/GN/GNP/ISRT/DLET/REPL, ...) -- resolving each call's SSAs to segment
names.

**Site wrappers.** `IMSSegmentAnalyzer(wrappers)` takes the wrapper programs
`lucille.toml` declares (`lucille.core.wrappers`, `{PROGRAM: Wrapper}`): a CALL
to one is an `IMSDLICall` too (`_build_wrapper_calls`), `interface` the
wrapper's name, its function code, PCB, I/O area and SSAs read at the
positions the table states (no parameter-count operand is skipped; the SSAs
are the argument at `ssa_arg` and every later one,
less the function code, PCB and I/O area when those follow it), or its
fixed `function` / `segments` (the fixed segments are also the call's
`ssa_names`, so it does not read as an unqualified call). A `CALL variable`
counts when a possible value of the variable (`possible_values`, else its
VALUE and MOVEs) is a wrapper. `report().is_ims_program` is true for a
program that only calls a wrapper. `lu cobol analyze ims-dli` passes the
wrappers of the config nearest the program file; the config nearest the
current directory is read only when the program has no config above it.

**Function code.** A function-code variable resolves to every value its VALUE
clause and MOVEs give it (propagated through `MOVE var TO var` as a fixpoint,
so a MOVE in an init paragraph written below the CALL still counts, #865),
joined by the "/" convention (`CHNG/GU/ROLB`); only
values that cannot be a function code -- blank, or a figurative such as
`VALUE SPACES` -- are dropped. An unquoted literal is recognised against
`IBMEnterpriseCobol.IMS_COMMANDS`, the one DL/I call-code list. Keeping only
candidates in a (then incomplete) local list reported `GU` at every call of a
variable also set to `CHNG` / `ROLB` (#595). The candidates are the union over
the whole program, not per call site.

**Optional parmcount.** `CALL 'CBLTDLI' USING parmcount, function, pcb, ...`
(also AIBTDLI; CEETDLI takes none): a first operand that is a numeric literal
or a data item with a purely numeric PICTURE (function codes are always `PIC
X(4)`) is skipped, so it is never read as the function code. Pinned by
`TestParmcountOperand` in `tests/cobol/unit/ims_segment_analyzer/test_real_world.py`.

**Segment name = first 8 *bytes* of the SSA.** `_group_segment_candidates`
walks a group SSA's leaves in storage order (`_ssa_leaves`: REDEFINES skipped,
a sub-group with its own VALUE/MOVE taken whole), each leaf contributing VALUE
∪ MOVEs padded/cut to its width (`calculate_size()`), until 8 bytes are known,
so a name split across leaves (`05 A PIC X(4) VALUE 'CUST'. 05 B PIC X(4)
VALUE 'OMER'.`) reads `CUSTOMER`. Candidates combine (capped at 16, joined by
the "/" convention), and a leaf with unknown content before byte 8 leaves the
name `None` rather than truncated. Only values from an actual MOVE are merged
in (a separate `_moved_values` dict, not `_variable_values`): VALUE clauses are
keyed by *bare* name, and two SSAs whose child fields share a name would
otherwise cross-contaminate (the shape `test_multiple_ssas_path_call` pins).
Qualified MOVEs match against the SSA *and* every intermediate group name. An
elementary SSA with a VALUE also merges MOVEs into it. Pinned by
`tests/cobol/unit/analysis/test_ims_ssa_segment_resolution.py` and
`tests/cobol/unit/analysis/test_ims_psb_check.py::TestA4IMSMovedSegmentName`.

**EXEC DLI.** `_build_exec_dli_calls` produces one `IMSDLICall` per
`ExecImsStatement` (interface `"EXEC DLI"`, `function_code` = command word,
`pcb_name` `"PCB(n)"`, `io_area_name` from `INTO`/`FROM`, `segment_names` from
every `SEGMENT(...)`), merged with the `CBLTDLI` calls in source order. `EXEC
DLI ... SEGMENT((area))` (doubled parens = a data area) resolves through
`_resolve_ssa_segment(area)`; `None` when unknown.

**`primary_segment` is the target segment** (see #398). In DL/I the **last**
SSA (or `SEGMENT(...)` option of `EXEC DLI`) names the segment retrieved /
inserted / replaced; the earlier ones only qualify the path. The property
returns `segment_names[-1]`, and `None` when that last one is unresolved -- a
resolved parent is never reported in the target's place.
`TestPrimarySegmentIsTarget` in `tests/cobol/unit/ims_segment_analyzer/test_real_world.py`.


## DL/I calls against the PSB

```python
from lucille.cobol.analysis.ims_psb_check import check_against_psb
report = check_against_psb(ast, parse_psb(text).psbs[0])  # calls= to reuse an analysis
# report.pcb_parameters (parameter -> PCB or IO_PCB), .call_pcbs (per call),
# .findings: list[PsbFinding], .caveats: list[str], .io_pcb_passed, .to_dict()
```

Backs `ims-dli --psb FILE` (`psb` key, plus `psb_pcb` on each call). Joins
`IMSSegmentAnalyzer`'s calls to the PSB's PCBs: which database each call
reads, and the calls IMS will refuse -- `segment-not-sensitive` (an SSA names
a segment the PCB has no SENSEG for) and `procopt` (ISRT without I/A/L, REPL
without R/A, DLET without D/A, a get without G/R/D/A -- R and D include G;
the target SENSEG's PROCOPT wins over the PCB's, no PROCOPT means A). The
message names the SENSEG only when its PROCOPT differs from the PCB's (the
PSB reader copies the PCB's PROCOPT onto a SENSEG that has none). A REPL or
DLET with no SSA (the usual coding: it acts on the segment the last
get-hold call retrieved, which is not tracked) or whose last SSA names a
segment that could not be resolved (`_HELD_CALLS`, `_check_procopt`) is
judged against every SENSEG of the PCB: a finding when none grants R / D,
nothing when all do, and a caveat giving that reason and naming the
SENSEGs that grant it and those that do not when they disagree (#553).

**The PCB alignment is exact or absent.** The PCB parameters come from
`ENTRY 'DLITCBL' USING`, else `PROCEDURE DIVISION USING`. IMS passes the
PSB's listed PCBs in order (a `LIST=NO` PCB is not passed and takes no
slot, #216), after the I/O PCB in online/BMP regions and in DL/I
batch only with `PSBGEN CMPAT=YES` (parsed into
`ProgramSpecificationBlock.cmpat`). So parameters are mapped when CMPAT=YES
or when there is exactly one parameter more than the PSB has PCBs; any other
count depends on the region type and is a caveat with nothing mapped.
`EXEC DLI PCB(n)` is mapped only with CMPAT=YES (PCB(1) = I/O PCB). AIBTDLI
(PCB named through the AIB), a PCB operand that is no parameter, and
unresolved function codes / SSA segments are caveats. `cli/commands/
definitions.py`'s `_load_psb` picks the member's only PSB, else the one whose
PSBNAME is the PROGRAM-ID. Tests: `tests/cobol/unit/analysis/test_ims_psb_check.py`.
## LanguageEnvironmentAnalyzer

```python
result: LEAnalysisResult = LanguageEnvironmentAnalyzer().analyze(ast)
# result.intrinsic_usages: list[LEFunctionUsage] — every FUNCTION <name> intrinsic reference
# result.le_service_calls: list[LEServiceCall]   — CALL "CEExxxx" to IBM LE callable services
#                                                 (static, or dynamic via possible_values)
# properties: uses_intrinsic_functions / uses_language_environment /
#             unique_functions / unique_services / service_categories
```

Detects COBOL intrinsic function references (`FUNCTION LENGTH`,
`FUNCTION UPPER-CASE`, ...) and calls to IBM LE callable services
(`CEEGTST`, `CEEDAYS`, `CEEHDLR`, ...). `to_dict()` uses the same two keys.

**Intrinsic references are words in code, not text.** `_collect_text_fields`
(backed by `_FieldCollector` and per-construct helpers `_collect_operands`,
`_collect_condition`, `_collect_when_clauses`, `_collect_inspect_fields`)
skips operands that are quoted literals (`_FieldCollector.add` ignores
`DISPLAY 'FUNCTION KEYS ARE DISABLED'`, which names no function `KEYS`).
`FUNCTION` must be its own word (no name-character before it, so
`WS-FUNCTIONAL` / `DLI-FUNCTIONS` are data names), and the no-blank form
(`FUNCTIONLENGTH`) is accepted only for a known intrinsic.
`function_references(stmt, user_functions)` is the same scan as a public
helper returning the names in order; a name in *user_functions* (a REPOSITORY-
declared user-defined function) is accepted in the no-blank form too. The
codebase graph uses it for `function` edges.
IF / PERFORM UNTIL conditions (their operands live on the condition tree),
`COMPUTE` expressions, and STRING's split `"FUNCTION"`, `"UPPER-CASE ( X )"`
operands are scanned too, with embedded quoted literals blanked first
(`_strip_embedded_literals`) so `'FUNCTION LENGTH(B)'` inside a condition or
expression names no intrinsic. EVALUATE WHEN selectors (`text`, `value`, range
`start`/`end`; a quoted selector literal is skipped by its `quoted` flag),
SEARCH WHEN `condition` text (likewise unquoted first), and every
INSPECT TALLYING / REPLACING / CONVERTING operand and BEFORE / AFTER delimiter (#506,
`tests/cobol/unit/test_language_env_analyzer.py` / `tests/cobol/unit/test_initialize_inspect_parsers.py`)
are scanned as well.
SEARCH WHEN conditions are read through `ClauseAttr.WHEN_CLAUSES`. The
SQL/CICS lint's `_iter_statements` walks AST children plus
`iter_clause_bodies()` (it kept a copy of `NESTED_BODY_ATTRS` before
2026-11-24). Pinned by
`tests/cobol/unit/test_language_env_analyzer.py::TestA3FunctionInsideLiteralIsProse`
and `TestIntrinsicReferenceBoundaries` in
`tests/cobol/unit/test_language_env_analyzer.py`.

### Call signatures (`dialects/le_signatures.py`)

The analyzer answers "is this an LE service?"; `le_signatures.py` answers the
next question — **what does the CALL need?**

```python
from lucille.cobol.dialects.le_signatures import (
    le_service_signature, intrinsic_signature,
    LE_SERVICE_SIGNATURES, INTRINSIC_FUNCTION_SIGNATURES,
    services_without_signature, catalog_to_dict,
)

sig = le_service_signature("CEEDAYS")     # case-insensitive; None when unknown
sig.parameters                            # tuple[LEParameter]: name, direction
                                          # ("input"/"output"/"input/output" --
                                          # constants IN/OUT/INOUT), type_id,
                                          # description, optional, repeats
sig.required_parameters                   # the ones that may not be omitted
sig.call_example()                        # 'CALL "CEEDAYS" USING ...'
p.data_type                               # LEDataType: declaration, byte_length,
                                          # snippet (VSTRING / feedback code)
intrinsic_signature("NUMVAL-C").returns   # "numeric"
catalog_to_dict()                         # the le-info JSON; CATALOG_VERSION "1"
```

Also public: `LEServiceSignature`, `IntrinsicSignature`, `IntrinsicArgument`,
and `LE_DATA_TYPES` (type id -> `LEDataType`). As of 2026-10-15 the catalogue
holds 33 service signatures (`services_without_signature()` lists 44 more
recognised services since #529) and 81 intrinsic signatures.

**The recognised-service list is SA38-0683's.** `IBM_LE_SERVICE_CATEGORIES`
(name -> category) is the source of truth and `IBM_LE_CALLABLE_SERVICES` is
its key set; categories are `datetime` / `storage` / `condition` / `runtime` /
`environment` / `locale` / `math` / `ims`. Rebuilt from the reference's
service list in #529: it had missed CEERAN0 / CEEDCOD / CEENCOD / CEE3INF /
CEEMGET / CEE3DLY / ... (reported `is_known_service: false`) and carried 24
names that are not LE services (CEEDUMP for CEE3DMP, CEEABND for CEE3ABD,
CEETIME, CEESG, ...), so a typo read as valid. The CEESxyyy math services are
not listed. Pinned against a checked-in copy in
`tests/cobol/unit/test_ibm_enterprise.py` / `tests/cobol/unit/test_language_env_analyzer.py`.

**Coverage is partial and says so.** `services_without_signature()` lists the
LE services `IBM_LE_CALLABLE_SERVICES` recognises but this module cannot
describe exactly — so a consumer can say "known service, signature not
catalogued" rather than guess a parameter list or show nothing. The intrinsic
half *is* complete, pinned by
`tests/unit/test_le_signatures.py::TestIntrinsicSignatures::test_every_ibm_intrinsic_has_a_signature`.

**The intrinsic set is Enterprise COBOL 6.4's, not COBOL-85's.**
`IBM_INTRINSIC_FUNCTIONS` and the catalogue cover the 1989 amendment's 42
functions plus the 37 later ones (3.x/4.x Unicode, 6.1 date-time / TEST-* / E
/ PI / TRIM, 6.3 BIT-/HEX-, 6.4 UUID4), each with IBM's arity (optional
trailing operands marked). Pinned by
`test_le_signatures.py::TestEnterpriseSixIntrinsicSignatures` and
`test_language_env_analyzer.py::TestEnterpriseSixIntrinsics`.

**Service operand lists are checked against SA38-0683**, operand by operand;
`TestServiceOperandsMatchIbm` pins the ones that have been wrong. Points that
are easy to get wrong: `CEE3ABD`'s second operand (`clean-up`) is 0 for the
abend *without* clean-up and 1 after normal enclave termination; `CEEISEC`
has 9 operands including `input_milliseconds`; `CEEGMT` / `CEEUTC` are
`(output_GMT_Lilian, output_GMT_seconds, fc)` -- the third `output_Gregorian`
CHAR17 operand belongs to `CEELOCT` only; `CEEFMDA` / `CEEFMDT` / `CEEFMTM`
take a leading `country_code` (CHAR2, input; blanks or `OMITTED` for the
current setting -- positional, so it is *not* `optional`, which in this
catalogue means "may be dropped from the end of the USING list");
`CEE3DMP`'s `options` is a fixed `PIC X(255)` (`char255` type), not a
halfword-prefixed `vstring`. Adding a type id does not change
`CATALOG_VERSION` (same dict shape). A CALL copied from `le-info` (and the
COBOL Analyzer extension's hover, which reads it) is only as right as these
lists.

Categories are cross-checked against
`IBMEnterpriseCobol.IBM_LE_SERVICE_CATEGORIES` per service by the same test
module.

Exposed to non-Python consumers as `lu cobol analyze language-env --lookup` (see `.okf/cobol/cli.md`),
which is what the VS Code extension's LE hover reads.

## Caveats

`IMSSegmentAnalyzer.report(ast)` returns an `IMSDLIReport` (`is_ims_program`, `entry_points`, `calls`, `caveats`; `to_dict()` is exactly what `ims-dli` prints, now with `caveats` naming calls whose function code or a segment name is not known statically). `analyze()` still returns the plain list. `DclgenReport` and `HostVarResolutionReport` turn `unchecked` / `ambiguous_columns` / `unresolved` / `ambiguous` / `column_name_collisions` into `caveats` sentences; `SqlCicsReport.caveats` is the shared gaps followed by `unchecked`; `LEAnalysisResult` carries unresolved dynamic CALLs (they may name an LE service). The shared shape: [analysis.md](../analysis.md#calling-conventions) ("Honest reports").

**Unit scope (#87).** `LanguageEnvironmentAnalyzer`, `IMSSegmentAnalyzer`'s entry points and the PSB check's PCB parameters read `own_statements(ast)`: a nested program's statements belong to that unit.

## See also

* [../index.md](../index.md) -- the layer order; imports go at module level
  (`tests/cobol/contracts/test_local_imports.py`)
* [../analysis.md](../analysis.md) -- routing page, calling conventions (module-level imports only), module map
* [../dialects.md](../dialects.md) -- `ExecSQLStatement` / `ExecCicsStatement` /
  `ExecImsStatement`, `DeclareTableStatement`, the DB2 → COBOL type mapping
* [lint.md](lint.md) -- `dclgen-check` and `sql-cics-check` as lint rules
* [flow.md](flow.md) -- CICS terminators and SQL WHENEVER handlers in the CFG
* [data-use.md](data-use.md) -- `MoveTypeChecker`'s use of intrinsic signatures
* [../cli.md](../cli.md) -- `dclgen-check`, `sql-cics-check`, `ims-dli`,
  `language-env`, `le-info`
* [history](../history/analysis.md) -- dated fix write-ups behind these rules
