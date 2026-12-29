---
type: Module
title: Dialects
description: COBOL dialect specifications (CobolDialect, DialectDiagnostic, get_dialect, IBMEnterpriseDialect, AnsiCobolDialect, GnuCobolDialect, MicroFocusDialect), IBMEnterpriseCobol lookup tables, the le_signatures call-signature catalogue, and notes on the EXEC SQL statement model.
tags: [dialects, ibm-enterprise, ansi-cobol, gnu-cobol, micro-focus, exec-sql, exec-cics, exec-ims, intrinsic-functions, le-services]
timestamp: 2026-12-25T00:00:00Z
---

# Dialects

`src/lucille/cobol/dialects/` holds the frozen dialect specifications
(`base.py`, `ibm_enterprise.py`, `ansi_cobol.py`, `gnu_cobol.py`,
`micro_focus.py`), the IBM Enterprise COBOL lookup tables (`IBMEnterpriseCobol`),
and the LE / intrinsic call-signature catalogue (`le_signatures.py`). This file
also documents the EXEC SQL statement model the parser builds
(`models/sql_statements.py`). Start with [Dialect specifications](#dialect-specifications)
or [IBMEnterpriseCobol](#ibmenterprisecobol), or
[EXEC SQL model](#exec-sql-model-modelssql_statementspy) for host variables
and tables.

## Dialect specifications

```python
from lucille.cobol.dialects import (
    CobolDialect, DialectDiagnostic, get_dialect,
    IBMEnterpriseDialect, AnsiCobolDialect, GnuCobolDialect, MicroFocusDialect,
)
from lucille.cobol.plugins.options import DialectType

spec: CobolDialect = get_dialect(DialectType.GNU_COBOL)  # or "gnu-cobol"
diagnostics: list[DialectDiagnostic] = spec.validate_ast(ast)
```

* `base.py` -- `DialectDiagnostic(code, message, severity, line, column, construct)`
  with `.to_dict()`, frozen `CobolDialect` (`dialect_type`, `name`,
  `intrinsic_functions`, `extra_reserved_words`, `unreserved_words`,
  `allows_exec_sql`, `allows_exec_cics`, `allows_exec_ims`,
  `allows_screen_section`, `allows_comp_3`, `allows_comp_5`, `allows_display_1`,
  `allows_free_directives`, `allows_dollar_set`, `is_intrinsic_function()`,
  `validate_ast(ast)`), AST helpers (`node_position`, `iter_data_division_sql`,
  `extract_function_calls`, which skips unquoted literal payload fields such as
  `called_program`/`stop_type`/`program_names`/`entry_name`, quoted `EVALUATE`
  `Literal` selectors, and `EXEC` blocks to avoid false positives on string
  literals), and registry (`register_dialect`, `get_dialect`).
  `extra_reserved_words` maps uppercase words to `TokenType` member names so
  `dialects` (layer 3) never imports `lexer` (layer 3).
* `ibm_enterprise.py` -- `IBMEnterpriseDialect` (`DialectType.IBM_ENTERPRISE`,
  default): empty `extra_reserved_words` / `unreserved_words` and
  `validate_ast() -> []`, preserving exact existing lexer/parser behavior.
* `ansi_cobol.py` -- `AnsiCobolDialect` (`DialectType.ANSI_COBOL`): standard
  COBOL-85/2002 intrinsics (`ANSI_INTRINSIC_FUNCTIONS`), unreserves IBM-only
  keywords (`EJECT`, `SKIP1`-`SKIP3`, `SERVICE`, `READY`, `RESET`, `CHAIN`,
  `EXHIBIT`, `EXAMINE`, `TRANSFORM`), forbids `>>` directives, and
  `validate_ast()` flags `EXEC CICS`, `EXEC SQL` (PROCEDURE and DATA DIVISION),
  `EXEC DLI`/`EXEC IMS`, `COMP-3`/`COMP-5`/`DISPLAY-1`/`COMP-X`, `SCREEN SECTION`,
  and IBM-only / non-standard intrinsic functions.
* `gnu_cobol.py` -- `GnuCobolDialect` (`DialectType.GNU_COBOL`): adds GnuCOBOL
  fixed-size/vendor usages (`BINARY-CHAR`, `BINARY-SHORT`, `BINARY-LONG`,
  `BINARY-DOUBLE`, `BINARY-C-LONG`, `SIGNED-*`, `UNSIGNED-*`, `COMP-X`, `COMP-6`,
  `FLOAT-*`, `PROGRAM-POINTER`), allows `SCREEN SECTION` and `>>`/`$SET`
  directives, includes GnuCOBOL intrinsics (`CONCATENATE`, `SUBSTITUTE`,
  `STORED-CHAR-LENGTH`, `MODULE-*`, `EXCEPTION-*`, ...), and warns on z/OS-only
  `EXEC CICS` / `EXEC DLI`.
* `micro_focus.py` -- `MicroFocusDialect` (`DialectType.MICRO_FOCUS`): supports
  `SCREEN SECTION`, `COMP-5`/`COMP-X`/`COMP-6`/`BINARY-*`, `$SET` and `>>`
  directives, IBM middleware compatibility, and Micro Focus intrinsics.

Pinned by `tests/cobol/unit/test_dialects.py`.

## IBMEnterpriseCobol

Two modules:

* `ibm_enterprise.py` -- `IBMEnterpriseCobol`: class-level lookup tables
  only (`IBM_INTRINSIC_FUNCTIONS`, `IMS_COMMANDS`, `EXEC_DLI_COMMANDS`,
  `IBM_LE_CALLABLE_SERVICES`, `IBM_LE_SERVICE_CATEGORIES`); it is never
  instantiated.
  `IBM_LE_CALLABLE_SERVICES` is the key set of `IBM_LE_SERVICE_CATEGORIES`,
  rebuilt from the LE Programming Reference in #529 (see
  [analysis/sql-cics-ims.md](analysis/sql-cics-ims.md)). The analyzers read
  the tables directly (`analysis/xref.py`, `analysis/language_env_analyzer.py`).
  `lucille.cobol.dialects` exports `IBMEnterpriseCobol` alongside the dialect
  specifications (`CobolDialect`, `DialectDiagnostic`, `get_dialect`,
  `IBMEnterpriseDialect`, `AnsiCobolDialect`, `GnuCobolDialect`,
  `MicroFocusDialect`).
* `le_signatures.py` -- per-operand call signatures for LE callable services
  and intrinsic functions (backs `le-info`; see
  [LE / intrinsic signature catalogue](#le--intrinsic-signature-catalogue-dialectsle_signaturespy)).

```python
from lucille.cobol.dialects.ibm_enterprise import IBMEnterpriseCobol

"UPPER-CASE" in IBMEnterpriseCobol.IBM_INTRINSIC_FUNCTIONS
IBMEnterpriseCobol.IBM_LE_SERVICE_CATEGORIES.get("CEEDAYS")
```

The parser builds EXEC nodes from `models/sql_statements.py`
(`ExecSQLStatement` and subclasses) and
`models/exec_statements.py` (`ExecCicsStatement` / `ExecImsStatement`, node
types `EXEC_CICS` / `EXEC_IMS`; public through `lucille.cobol.ast`, and still
re-exported from `parsers/statements/ibm_exec_statements.py`). The
[EXEC SQL model](#exec-sql-model-modelssql_statementspy) section describes
the parser's SQL model. For per-operand LE and intrinsic signatures, use
`le_signatures.py`.

## Command sets

* `IMS_COMMANDS` (a frozenset) is the one list of DL/I **call** function
  codes -- the first operand of `CALL 'CBLTDLI'/'AIBTDLI'/'CEETDLI'`:
  database calls with their hold forms (GHU/GHN/GHNP, FLD, POS), message calls
  (CHNG/CMD/GCMD/PURG/AUTH/SETO) and system services (CHKP/XRST/SYNC/ROLB/ROLL/
  ROLS/SETS/SETU, APSB/DPSB/PCB/TERM, INIT/INQY/LOG/STAT/ICAL/...).
  ENQUEUE/DEQUEUE/XDLT/XRPL and `ROLLB` are not DL/I calls and are not in it
  (#481). `IMSSegmentAnalyzer._IMS_FUNCTION_CODES` reads this set (#595).
* `EXEC_DLI_COMMANDS` is the command-level (`EXEC DLI`) vocabulary, which
  the parser's `ExecImsStatement.ims_call_type` reads
  (`ibm_exec_statements._IMS_CALL_TYPES` is this set, #481). It differs from the call codes: no hold forms
  (holds are implicit) and no message calls, but LOAD/SCHD/SYMCHKP/QUERY/
  REFRESH/RETRIEVE/ACCEPT. So `EXEC DLI GHU` is `UNKNOWN`. Only the
  abbreviated command word is listed; the spelled-out `GET UNIQUE` /
  `SCHEDULE` forms are not (#481).

Pinned by `tests/cobol/unit/analysis/crud_matrix/` (see #341) and
`tests/cobol/unit/test_ibm_enterprise.py` / `tests/cobol/unit/test_exec_cics_ims_parser.py` / `tests/cobol/unit/analysis/test_ims_psb_check.py`.

## EXEC SQL text: literals and `--` comments (`parsers/statements/_utils.py`)

`collect_exec_sql_text(stream, sql=True)` (EXEC SQL, procedure and data
division) re-delimits every string literal the lexer handed over unquoted
(`'...'`, embedded `'` doubled; a typed literal such as `X'C1'` keeps its
`raw_value`; one the source wrote with `"` -- `Token.quote` -- is
re-delimited with `"`, since under APOSTSQL that is a DB2 *delimited
identifier*, a table/schema/column name, #597) and drops a `--` comment -- two MINUS tokens in adjacent columns
-- up to its NEWLINE (never past END-EXEC). Both must reach the SQL model's
scrubber, or `WHERE B = 'X:FAKE'` reports host variable `FAKE`, `'FROM T9'`
reports table `T9`, and a comment's `:WS-C` is a host variable. EXEC CICS /
DLI text is collected unquoted (option values are read bare by the codebase
graph and signature extractor). Pinned by
`tests/cobol/unit/test_exec_sql_literals_comments.py`.

## EXEC SQL model (`models/sql_statements.py`)

### Delimited identifiers

`_strip_sql_literals_and_comments` blanks `'...'` strings but keeps a
`"..."` delimited identifier, unquoted and verbatim (doubled `""`
unescaped), when its text is identifier-shaped
(`_SQL_DELIMITED_IDENT_RE`), so `FROM "PROD"."CUST"` reads as
`FROM PROD.CUST` in both table passes and `tables == ["PROD.CUST"]`. One
that is not (`"MY TABLE"`) is still blanked: no scan downstream can carry it
as one name. Table extraction reads the placeholder `_OPAQUE_NAME` there
instead and then drops every table holding it, so a correlation name after
it (`MERGE INTO "ORDER LINES" T`) is not a table and a schema before it
(`SCH."CUST-HIST"`) is not glued to the next keyword (#365,
`regression/test_issue_365_sql_delimited_table_alias.py`). QUOTESQL (where `"` delimits strings) is not modelled. Pinned by
`unit/test_sql_statements.py` / `tests/cobol/unit/analysis/crud_matrix/`.

### Null indicators

`ExecSQLStatement.null_indicators` gets both indicator forms: `:X:IND` and
`:X INDICATOR :IND`. The EXEC SQL parser rebuilds `sql_text` without a blank
before a colon (`INDICATOR:IND`), so `_SQL_INDICATOR_KW_RE` takes `\s*`, not
`\s+` -- with `\s+` the keyword form is recognised only in hand-written test
strings, never in parsed source. Indicators also appear in `host_variables`
(the plain `:name` scan). Pinned by
`test_sql_statements.py::TestHostVariables::test_null_indicator_keyword_as_parsed_from_source`.

### Structure-qualified host variables

`:DCLEMP.EMPNO` is EMPNO OF DCLEMP. `host_variables`, `null_indicators`,
`into_variables` and `using_variables` carry the **last component**
(`EMPNO`) -- what a DATA DIVISION or DCLGEN lookup needs; the qualifier is
dropped (`_SQL_HV_QUALIFIERS`). The indicator of `:DCLEMP.SAL:IND` is seen as
one. `dclgen_check._INDICATOR_RE` reads the same form. Pinned by
`test_exec_sql_host_variable_lists.py` and `test_dclgen_check.py`.

### `into_variables` / `using_variables`

Every host variable of the `INTO` (SELECT / FETCH) or `USING` (PREPARE /
EXECUTE) list, in order, **indicators included** (they are written by the
INTO too). The list regexes (`_SQL_HV_LIST`) take `\s*` after the keyword
-- the collector writes `INTO:WS-A`, so `INTO\s+:` never matches parsed
source -- and an item may carry an indicator (`:A:IND`, `:A INDICATOR :IND`)
or a qualifier (`:REC.FLD`); an indicator does not end the list. `io_logger`
and `sql_cics_lint` still carry text-regex fallbacks for these lists.
Pinned by `tests/cobol/unit/test_exec_sql_host_variable_lists.py`.

### `FetchStatement` cursor / orientation

`_parse_fetch_clause()` reads `FETCH [SENSITIVE|INSENSITIVE] [WITH CONTINUE]
[orientation] [FROM] cursor [FOR n ROWS]` positionally: `cursor_name` is the
first word none of those may be, `fetch_direction` the orientation word
(NEXT default; PRIOR/FIRST/LAST/CURRENT/BEFORE/AFTER/ABSOLUTE/RELATIVE, the
ROWSET forms included) and `fetch_count` the `FOR n ROWS` size. Reading it
any other way breaks real shapes: `FETCH NEXT ROWSET FROM C1` must not name
cursor `ROWSET`, `FETCH PRIOR FROM C1` must name `C1` (or the CRUD matrix
loses the cursor's read), and a substring test for the direction makes
`INTO :WS-LAST-NAME` a FETCH LAST. Pinned by
`tests/cobol/unit/test_exec_sql_fetch_orientation.py`.

### `cursor_name` on positioned UPDATE/DELETE

`UPDATE ... WHERE CURRENT OF C1` / `DELETE FROM T WHERE CURRENT OF C1` set
`cursor_name` to the cursor (`_SQL_CURRENT_OF_RE`); a searched UPDATE/DELETE
leaves it `None`. `tables[0]` is the target table, so `io_logger`'s `target`
is the table. Pinned by
`test_sql_statements.py::TestCursorOperations::test_positioned_update_delete_names_the_cursor`.

### `tables`

Source order, with the statement's **target first** for INSERT / UPDATE /
DELETE / MERGE (`io_logger` and the CRUD matrix rely on `tables[0]`); the
rest are tables a subquery, `INSERT ... SELECT` or `MERGE ... USING` reads
(INSERT/UPDATE subquery tables included). A FROM that
separates function arguments -- `EXTRACT(YEAR FROM D)`, `TRIM(... FROM C)`,
`SUBSTRING(N FROM 1)` -- is blanked first (`_blank_function_argument_froms`:
a FROM directly inside a parenthesised group not opening with SELECT/WITH),
so the column after it is not reported as a table.

`TRUNCATE [TABLE] t ...` has `sql_type == "TRUNCATE"`
(`SQLStatementType.TRUNCATE`, see #341) and `tables == [t]`.

## LE / intrinsic signature catalogue (`dialects/le_signatures.py`)

```python
from lucille.cobol.dialects.le_signatures import (
    le_service_signature, intrinsic_signature, services_without_signature,
    catalog_to_dict, LE_SERVICE_SIGNATURES, INTRINSIC_FUNCTION_SIGNATURES,
)
sig = le_service_signature("CEEDAYS")   # LEServiceSignature | None
sig.parameters                          # tuple[LEParameter, ...]: direction, data_type (LEDataType), optional, repeats
sig.required_parameters; sig.call_example()
intrinsic_signature("NUMVAL-C")         # IntrinsicSignature | None (.returns, .arguments, .required_arguments)
services_without_signature()            # [{"name", "category"}] -- known LE services not catalogued
catalog_to_dict()                       # whole catalogue, CATALOG_VERSION = 1
```

Coverage: 33 of the dialect's 62 LE services have a
signature (the other 29 are reported by `services_without_signature()`,
never hidden); all 81 intrinsic functions do (pinned by a test). Full
API notes: [analysis.md](analysis.md) ("Call signatures").

## See also

* [index.md](index.md) -- the layer order; imports go at module level
  (`tests/cobol/contracts/test_local_imports.py`)
* [ast-models.md](ast-models.md) — `models/sql_statements.py` node fields, `PictureClause` P-scaling
* [analysis.md](analysis.md) — "Call signatures", `MoveTypeChecker` P-scaling, CRUD matrix, `dclgen-check`
* [parser.md](parser.md) — EXEC SQL / CICS / IMS statement parsers
* [history](history/dialects.md) — archived dated notes (pre-fix behaviour of the SQL model and tables)
