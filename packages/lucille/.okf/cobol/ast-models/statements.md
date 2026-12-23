---
type: Module
title: Statement, SQL & EXEC AST Models
description: models/statements/*.py, models/sql_statements.py, and models/exec_statements.py — nested statement bodies (ClauseAttr, iter_clause_bodies), stacked WHENs, expression trees, EXEC SQL extraction, and per-statement field reference.
tags: [ast, models, statements, sql, cics, ims, clause-bodies]
timestamp: 2026-12-19T00:00:00Z
---

# Statement, SQL & EXEC AST Models

Covers `src/lucille/cobol/models/statements/`,
`src/lucille/cobol/models/sql_statements.py`, and
`src/lucille/cobol/models/exec_statements.py`. See
[../ast-models.md](../ast-models.md) for the full models map.

## Statement modules (`models/statements/`)

| File | Node classes |
|------|--------------|
| `base.py` | `CobolStatement`, `CobolExpression`, `ArithmeticExpression`, `ConditionalExpression`, `LogicalExpression`, `FunctionCall`; `ClauseBody`, `ClauseAttr`, `iter_clause_bodies`, `walk_statements`, nested-body attribute lists, `EXPRESSION_TREE_UNAVAILABLE` |
| `arithmetic.py` | `ArithmeticStatement`, `AddStatement`, `SubtractStatement`, `MultiplyStatement`, `DivideStatement`, `ComputeStatement` (mixin `_Rounding`) |
| `call.py` | `CallParameter`, `CallStatement`, `EntryStatement` |
| `communication.py` | `SendStatement`, `ReceiveStatement`, `EnableStatement`, `DisableStatement`, `PurgeStatement` (`_EnableDisableStatement`) |
| `control.py` | `IfStatement` (`ended_by_end_if`, `period_after_end_if`, not serialized), `EvaluateStatement`, `WhenClause`, `PerformStatement`, `GoStatement`, `StopStatement`, `SearchStatement`, `RaiseStatement`, `ResumeStatement` |
| `data.py` | `MoveStatement`, `DisplayStatement`, `InitializeStatement`, `InspectStatement`, `SetStatement`, `StringStatement`, `UnstringStatement`, `ValidateStatement` |
| `io.py` | `IOReadStatement`, `IOWriteStatement`, `IOOpenStatement`, `IOCloseStatement`, `IOAcceptStatement`, `IORewriteStatement`, `IODeleteStatement`, `IOStartStatement`, `IOUnlockStatement` (`InvalidKeyClauseMixin`) |
| `legacy.py` | `ExhibitStatement`, `ExamineStatement`, `TransformStatement`, `EnterStatement`, `NoteStatement`, `ChainStatement`, `TraceStatement`, `ServiceStatement`, `TitleStatement` |
| `misc.py` | `SelectStatement`, `CopyStatement`, `ContinueStatement`, `NextSentenceStatement`, `EjectStatement`, `SkipStatement`, `ExitStatement`, `GobackStatement`, `CancelStatement`, `AlterStatement`, `GenerateStatement`, `XmlJsonStatement`, `ReleaseStatement`, `ReturnStatement`, `UseStatement`, `SortStatement`, `MergeStatement`, `CommitStatement`, `RollbackStatement`, `InvokeStatement`, `AllocateStatement`, `FreeStatement` |
| `report_writer.py` | `InitiateStatement`, `TerminateStatement`, `SuppressStatement` (`_ReportNameListStatement`) |

Every statement carries `statement_type` (e.g. `"MOVE"`) and `operands` (data
names appended via `_add_unique_operand()`, read by xref and unused-variables).
`ExecCicsStatement` and `ExecImsStatement` (`models/exec_statements.py`,
re-exported by `parsers/statements/ibm_exec_statements.py`) extend
`CobolStatement` (`statement_type` `"EXEC CICS"` / `"EXEC IMS"`, `node_type`
`"EXEC_CICS"` / `"EXEC_IMS"`) so `get_all_statements()` includes them.

`NextSentenceStatement` (`statement_type` `"NEXT-SENTENCE"`) is distinct from
`ContinueStatement`: `NEXT SENTENCE` jumps past the rest of the current
sentence rather than falling through.

## Nested statement bodies

`models/statements/base.py` owns the **single** list of attributes holding
nested statement bodies (exported from `lucille.cobol.models.statements`):

| Name | Holds |
|------|-------|
| `BRANCH_BODY_ATTRS` | `then_statements`, `else_statements` |
| `LOOP_BODY_ATTRS` | `inline_statements` |
| `HANDLER_CLAUSE_PAIRS` | `(positive, negative)` pairs: AT END, INVALID KEY, AT END-OF-PAGE, ON SIZE ERROR, ON OVERFLOW, ON EXCEPTION, NO DATA / WITH DATA |
| `HANDLER_CLAUSE_ATTRS` / `HANDLER_CLAUSE_PHRASES` | flattened pairs / attr -> COBOL phrase (`"AT END-OF-PAGE"`) |
| `WHEN_ARM_ATTRS` | `when_clauses`, `default_when` (EVALUATE `WhenClause` nodes, SEARCH `{"condition", "statements"}` dicts) |
| `STATEMENT_LIST_ATTRS` / `NESTED_BODY_ATTRS` | all `list[CobolStatement]` attrs / those plus WHEN arms |
| `ClauseAttr` | one constant per attribute name (`ClauseAttr.THEN`, `ClauseAttr.AT_END`, `ClauseAttr.WHEN_CLAUSES`, …) |

Code outside `models/` and `parsers/` never spells a clause attribute name as a
string literal — always use `ClauseAttr` or the tuples above.

* `iter_clause_bodies(stmt, *, include_handlers=True, include_loops=True,
  include_empty=False)` (also `CobolStatement.iter_clause_bodies()`) yields
  `ClauseBody(attr, kind, statements, position, clause)` in source order: IF
  arms, inline PERFORM, handlers, WHEN arms (`position` 1-based, `clause` the
  `WhenClause`/dict), WHEN OTHER (`kind` is `"branch"`, `"loop"`, or
  `"handler"`). Empty lists are skipped unless `include_empty`; `None` never
  yields.
* `CobolStatement.iter_child_statements()` flattens one level;
  `walk_statements(statements, *, include_handlers=True, include_loops=True)`
  does iterative depth-first traversal (each node once).
* Enforced by `tests/cobol/unit/test_statement_bodies.py` (annotation scan,
  corpus check, probe walk on every `CobolStatement` subclass, and ban on raw
  attribute string literals outside `models/` and `parsers/`).

## Stacked WHENs & expression trees

* **`WhenClause.condition_trees`:** parallel to `selectors`; holds the
  structural tree for `Condition` selectors (`WHEN A > 1 AND B = 'X'`), else
  `None` (not serialized; read by constraint extractor for `EVALUATE TRUE`).
* **Stacked WHENs (`EvaluateStatement.when_groups()`):** `WHEN 'A' WHEN 'B'
  stmt` creates one `WhenClause` per phrase (`when_clauses[0].statements == []`),
  with the parser setting `stacked=True` purely from tokens (nothing but layout
  before the next non-OTHER WHEN, and no `TokenStream.omitted_source_lines`
  from an unexpanded COPY; never inferred from empty `statements`; not in
  `to_dict()`). `when_groups()` joins each `stacked` clause to the next so
  `group[-1].statements` is the shared body. Per-*arm* consumers (business
  rules, program flow `BranchArm`s, constraints/scenarios) must iterate
  `when_groups()`; per-*phrase* consumers (xref, unused variables, complexity,
  diff) keep `when_clauses`.
* **Expression trees (additive to raw strings):**
  * `ComputeStatement.expression_tree` (`set_expression_tree()`; in `to_dict()`
    when set; raw `.expression` unchanged).
  * `CobolExpression.condition_tree` (`set_condition_tree()`, registered as
    child; used on PERFORM UNTIL's `until_condition`, in `to_dict()` when set).
  * `EXPRESSION_TREE_UNAVAILABLE` (`metadata["expression_tree_unavailable"] =
    True`): set by `set_expression_tree(None)` on COMPUTE and by PERFORM UNTIL's
    builder (copied to `PerformStatement` by `set_until_clause`,
    `set_varying_clause`, `add_after_clause`) when a tree could not be built —
    metadata only, never an error/warning.
  * `SearchStatement.when_clauses[i]` holds `condition`, `statements`, and
    optional `condition_tree` (serialized in `to_dict()`).

## SQL statement nodes (`models/sql_statements.py`)

`ExecSQLStatement` (extends `CobolStatement`) and subclasses
`DeclareCursorStatement`, `DeclareTableStatement`, `FetchStatement`,
`DynamicSQLStatement`, `TransactionControlStatement`, plus `SQLStatementInfo`,
`SQLStatementType`, `DB2ColumnDefinition`, and `parse_exec_sql(sql_text,
location)`. `ExecSQLStatement` classifies statements from `_SQL_PREFIX_TYPES`,
extracts table names via `_TABLE_PATTERNS` and `_extract_tables_tokenized()`
(assisted by `_add_sql_table`, `_read_sql_table_list`, and
`_matches_single_table_clause`), and splits `_parse_sql_statement()` across
`_extract_cte_names()` and `_merge_extracted_tables()`.

* **`tables`:** holds full qualified names (`BANK.ACCOUNT`,
  `LOC.SCHEMA.TABLE`) via `_SQL_TABLE_NAME`, allowing `#`, `@`, `$` anywhere
  including first char (`T#TAB`, `SCH#.T@B`). DB2 delimited identifiers
  (`FROM "PROD"."CUST"`) are stored unquoted verbatim (`PROD.CUST`; see
  [../dialects.md](../dialects.md#delimited-identifiers)); non-identifier-shaped
  tokens are ignored without grabbing trailing aliases or schema prefixes.
* **MERGE & CTEs:** `MERGE INTO tgt USING src` has `sql_type == "MERGE"` with
  target first, then USING table or subquery tables (`USING (VALUES ...)` adds
  none). `_split_common_table_expressions()` strips leading `WITH [RECURSIVE]
  x AS (...)` (also in `INSERT INTO t [(cols)] WITH ... SELECT`; trailing
  `WITH UR` is not a CTE), taking the main verb's `sql_type` and excluding CTE
  names from `tables`.
* **TRUNCATE & scalar assignments:** `TRUNCATE [TABLE] t ...` sets `sql_type ==
  "TRUNCATE"` (`SQLStatementType.TRUNCATE`) and `tables == [t]`
  (`_SQL_TRUNCATE_TABLE_RE`). `SET :hv = (SELECT ... FROM t)` and `VALUES
  (SELECT ... FROM t) INTO :hv` keep `sql_type == "UNKNOWN"` but extract read
  tables via `_SQL_ASSIGNMENT_RE`.
* **Host variables, cursors & transactions:** `into_variables` and
  `DynamicSQLStatement.using_variables` include indicators; structure-qualified
  `:DCLEMP.EMPNO` records `"EMPNO"`. `FetchStatement` extracts `cursor_name`,
  `fetch_direction`, `fetch_count` positionally for scroll/rowset FETCHes.
  `DeclareTableStatement.table_name` keeps `"SCHEMA.TABLE"`.
  `ExecSQLStatement._extract_cursor_info` ignores `IMMEDIATE` in `EXECUTE
  IMMEDIATE` rather than storing it as `prepared_statement_name`.
  `TransactionControlStatement.set_sql_text` matches `WORK` on word boundaries
  over masked SQL so savepoints like `MY_WORK_SP` do not set `is_work`.

## Statement field reference

Fields that are easy to miss, grouped by module:

### Arithmetic (`arithmetic.py`)

* `ArithmeticStatement.targets` / `.givings` hold all comma/space-separated
  `TO`/`FROM` and `GIVING` receivers (`.target` / `.giving` keep the first).
* Shared `_Rounding` mixin (also on `ComputeStatement`): `.rounded` (back-compat
  any-receiver bool), `.rounded_targets: list[str]`, `.rounding_modes:
  dict[str, str]` (both in `to_dict()` when non-empty), `rounding_of(receiver)`
  -> `""` / `"ROUNDED"` / `"ROUNDED MODE IS m"`. `.is_corresponding: bool` on
  ADD/SUBTRACT.
* `MultiplyStatement`/`DivideStatement` format 1 (no `GIVING`) populate
  `.target`/`.targets` (in-place receivers); format 2 (`GIVING`) deliberately
  leaves `.target` unset.
* `DivideStatement.remainder` (`REMAINDER r`) and `division_mode` (`"BY"` or
  `"INTO"` in `to_dict()`, used by `const_fold`).
* `ArithmeticStatement.source_operands: list[str] | None` (not serialized):
  operands before TO/FROM/GIVING with duplicates preserved (ADD/SUBTRACT and
  MULTIPLY/DIVIDE GIVING; `None` for format-1 MULTIPLY/DIVIDE), read by
  `analysis/const_fold.py` because `operands` deduplicates.
* `on_size_error` / `not_on_size_error` hold arbitrary statement nodes
  registered as AST children.

### CALL / ENTRY / INVOKE / misc (`call.py`, `misc.py`)

* `CallStatement.using_parameters`: `list[CallParameter]` (`name`,
  `passing_mode` persisting across commas within one `BY REFERENCE`/`CONTENT`/
  `VALUE` group). `possible_values` is `[]` both before analysis and when empty;
  `possible_values_tracked` (in `to_dict()`, skipped by
  `redundancy._DETAIL_SKIP_KEYS`) flips `True` on `set_possible_values()`.
* `EntryStatement`: `using_parameters` + parallel `parameter_modes`
  (`"REFERENCE"`/`"VALUE"`, serialized).
* `InvokeStatement`: `object_name`, `method_name`, `method_is_literal`,
  `using_parameters`, `returning_target`; `set_method_name` adds to `operands`
  unconditionally.
* `AllocateStatement`: `is_characters`/`size_expr` xor `data_item`,
  `initialized`, `returning_target`. `FreeStatement`: `pointer_names`.
* `ContinueStatement`: `delay_expression` (in `to_dict()` when set) and
  `delay_expression_tree` (not serialized).
* `CancelStatement`: `program_names` + parallel `program_names_literal`
  (serialized when any name is a literal).

### Control & Data (`control.py`, `data.py`)

* `GoStatement`: `target_paragraphs` (all computed-GO-TO targets),
  `target_paragraph` (first), `depending_on_variable`.
* `PerformStatement.after_clauses`: `[{"variable", "from_value", "by_value",
  "until_condition"}]` added via `add_after_clause(...)` (registers condition as
  child; serialized when non-empty). Omitted `BY` sets `by_value="1"` and
  `"by_implied": True` on `varying_clause` or the `after_clauses` entry.
* `StopStatement`: `returning` (`STOP RUN RETURNING x`), and keeps literal
  operands (`STOP 'RUN'`) distinct from `STOP RUN` so following paragraphs are
  not treated as dead.
* `UnstringStatement`: `tallying_variable`, `delimiters` (all `OR`-joined).
* `StringStatement.groups`: `[{"sources": [...], "delimiter": d}]` (serialized
  as `"groups"`, alongside legacy flat `operands`/`delimiters`).
* `SetStatement.groups`: additional `targets TO/UP/DOWN value` groups with
  per-group `"value_is_entry"` (`SET p TO ENTRY 'X'`). `targets_are_address_of`
  (`SET ADDRESS OF x TO p`).
* `InitializeStatement`: `to_value_category` (`"ALL"` or category name) and
  `to_default: bool` (both always in `to_dict()`).

### I/O, FILE-CONTROL & other (`io.py`, `misc.py`, `communication.py`)

* `IOOpenStatement.file_modes: dict[str, str]` (per-file open mode; `.open_mode`
  keeps only the first mode group — `crud_matrix`, `io_logger`, `ast_diff`
  consult `file_modes` first); `.no_rewind`, `.with_lock`, `.reversed_mode`
  (serialized `"no_rewind"`, `"with_lock"`, `"reversed"`).
* `IOWriteStatement`: `advancing_clause` (`{"type", "value", "unit"}` with
  `unit` `"LINES"` / `"CHANNEL"` (`PAGE`) / `"MNEMONIC"`), `at_eop_clause` /
  `not_at_eop_clause`, `invalid_key_clause` / `not_invalid_key_clause`.
* `IORewriteStatement.from_clause`, `IOStartStatement.key_name` /
  `key_condition`, `ReleaseStatement.set_from_source()`, and
  `ReturnStatement.set_into_target()` all register their data items in
  `operands`.
* `IOAcceptStatement`: `environment_name`, `on_exception` / `not_on_exception`
  (children, omitted when empty), and `.secure` (`set_secure`, asterisk-masked,
  distinct from `.with_no_echo`).
* `SelectStatement` (`misc.py`): `alternate_keys`, `file_status_vsam`,
  `reserve_areas`, `padding_character`, `record_delimiter`, `password`,
  `lock_mode`/`lock_on`/`lock_with_rollback`, `sharing_mode`,
  `assign_device_type`, `assign_using` (data-name for `ASSIGN USING`, else
  `None`), plus qualifier chains (`record_key_qualifiers`, per-alternate
  `qualifiers`, `file_status_qualifiers`, `file_status_vsam_qualifiers`,
  `relative_key_qualifiers` — innermost first; bare names stay on
  `record_key`/`key`; set via `set_record_key` / `add_alternate_key`).
* `XmlJsonStatement`: `verb`, `action`, `primary_operand`, `from_item`,
  `clause_text`, `processing_procedure` / `processing_procedure_thru`,
  `on_exception` / `not_on_exception`, plus `count_in`, `into_item` (xref
  `write`), and `clause_items` (xref `read`) — all in `.operands`.
* `UseStatement.report_groups` (`USE BEFORE REPORTING`);
  `ReceiveStatement.no_data_clause` / `with_data_clause` register statements as
  children.

## See also

* [../ast-models.md](../ast-models.md) — routing page
* [program.md](program.md) — `CobolProgram`, traversal, `models/walk.py`
* [data-items.md](data-items.md) — `CobolDataItem`, `PictureClause`, `_storage.py`
* [../parser.md](../parser.md) — statement parsers
* [../dialects.md](../dialects.md) — EXEC SQL / CICS / IMS details
