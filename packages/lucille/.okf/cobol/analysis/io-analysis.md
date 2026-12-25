---
type: Module
title: File I/O, Sequence and CRUD Analyzers
description: Shared file/I/O fact extraction (_files.py, io_facts.py) and I/O analyzers -- IOLogger (io_logger.py), IOSequenceAnalyzer (io_sequence.py), CRUDMatrixGenerator (crud_matrix.py), and IOCoverageReporter (io_coverage_reporter.py).
tags: [analysis, io, io-sequence, io-logger, crud, io-facts, io-coverage]
timestamp: 2026-12-23T00:00:00Z
---

# File I/O, Sequence and CRUD Analyzers

Shared file-to-record resolution (`_files.py`), per-statement I/O facts
(`io_facts.py`), and the file/table I/O analyzers: `IOLogger`,
`IOSequenceAnalyzer`, `CRUDMatrixGenerator`, and `IOCoverageReporter`. Calling
conventions: [../analysis.md](../analysis.md#calling-conventions).

## Contents

* [Shared file helpers and `io_facts.py`](#shared-file-helpers-and-io_factspy)
* [IOLogger](#iologger)
* [IOSequenceAnalyzer](#iosequenceanalyzer)
* [CRUDMatrixGenerator](#crudmatrixgenerator)
* [IO coverage reporter](#io-coverage-reporter)
* [Caveats and unit scope](#caveats-and-unit-scope)
* [See also](#see-also)

## Shared file helpers and `io_facts.py`

**`_files.py`**: `record_to_file_map()` / `resolve_file_name()` perform the
single FILE SECTION `fd_file_name` walk shared by `crud_matrix.py`,
`io_logger.py`, and `io_sequence.py` (`resolve_file_name()` preserves direct
`file_name` case for `IOLogger`; `CRUDMatrixGenerator` uppercases).
`report_to_file_map()` / `report_writer_files()` map Report Writer reports and
report groups to their `FD ... REPORT IS` files (#499).
`same_record_area_groups(ast)` reads `I-O-CONTROL` `SAME RECORD AREA` clauses
(merged overlapping groups, uppercased; plain `SAME AREA` / `SAME SORT AREA`
ignored) so `const_fold` and `field_lineage` alias cross-FD buffers (#497).

**Per-statement I/O facts (`io_facts.py`)**: the single AST reader for which
file, SQL table, or CICS file each statement touches; formatted by
`CRUDMatrixGenerator`, `lu scan` (`scan/cobol_sql.py`, `scan/cobol_data.py`
via `lucille.cobol.api`), and MCP `codebase_index.cics_file_uses()`. Each fact
keeps its `node`:

* `file_io_facts(statements, record_files, report_files) -> list[FileIOFact]`:
  `verb` (OPEN emits one fact per file using `file_modes` then `open_mode`
  fallback; CLOSE; READ/WRITE/REWRITE/DELETE/START; SORT/MERGE `using`=read /
  `giving`=create; RELEASE; RETURN; Report Writer INITIATE/GENERATE/TERMINATE),
  `file` (uppercased via `record_files`, empty if unknown), `access`
  (`read`/`create`/`update`/`delete`, `None` for OPEN/CLOSE/START), `mode`,
  `record`.
* `sql_fact(node) -> SqlFact` / `sql_facts()`: `verb` (`EXECUTE IMMEDIATE`,
  `DECLARE GLOBAL`, etc.), `tables` normalized by `sql_table_name()`, `target`
  (single write target for INSERT/UPDATE/DELETE/MERGE/TRUNCATE: parser's first
  table, else whole text name — delimited names like `"CUST-HIST"` or `"ORDER
  LINES"` stay absent rather than matching `CUST`/`ORDER` #296/#365), `written`
  (target + nested `FROM FINAL TABLE (INSERT ...)`), `data_changes`,
  `merge_actions`, `cursor`, `prepared`, `host_variables`, `into`.
* `cics_file_fact(node) -> CicsFileFact | None` / `cics_file_facts()`: EXEC
  CICS commands with `FILE(...)` / `DATASET(...)`, fields `command`, `option`,
  `value`, `literal`, `file`, `access` from `CICS_FILE_ACCESS` (`None` for
  RESETBR/ENDBR/UNLOCK).

## IOLogger

```python
from lucille.cobol.analysis import IOLogger

report: IOLogReport = IOLogger().analyze(ast)
# report.operations: list[IOOperation]   report.program_name
# IOOperation: category/operation/direction/variables/target/line/details
```

Lists every I/O operation in categories `FILE-IO` (OPEN/CLOSE/READ/WRITE/
REWRITE/DELETE/START/UNLOCK + Report Writer as `WRITE` with `details["verb"]`;
`_collect_file_io_operations` dispatches via `_record_read`,
`_record_write_or_rewrite`, `_record_open`, `_record_close`, and
`_record_other_file_io`), `CONSOLE-IO` (ACCEPT/DISPLAY), `SQL`
(`_collect_sql_operations` using `_extract_sql_into_vars` and
`_sql_default_direction`), `CALL`, and `ENTRY`. `direction` is
program-centric (#912): `INPUT` (READ, ACCEPT, SQL INTO/SELECT/FETCH, CALL
RETURNING/GIVING), `OUTPUT` (WRITE, DISPLAY, SQL input host vars, CALL BY
CONTENT/VALUE), `BIDIRECTIONAL` (CALL BY REFERENCE, ENTRY params, CLOSE, SQL
OPEN/CLOSE/COMMIT/ROLLBACK). `variables` uses `FROM` else record for WRITE/
REWRITE, and `INTO` else every 01 record under the FD for READ (#573).

## IOSequenceAnalyzer

```python
from lucille.cobol.analysis import IOSequenceAnalyzer

report: IOSequenceReport = IOSequenceAnalyzer().analyze(ast)
# report.violations: list[IOSequenceViolation]  (kind/file_name/location/message)
# IOViolationKind: READ_BEFORE_OPEN, WRITE_BEFORE_OPEN, REWRITE_BEFORE_OPEN,
#   DELETE_BEFORE_OPEN, START_BEFORE_OPEN, DOUBLE_OPEN, CLOSE_NOT_OPEN,
#   DOUBLE_CLOSE, FILE_LEFT_OPEN, READ_WRONG_MODE, START_WRONG_MODE,
#   WRITE_WRONG_MODE, REWRITE_WRONG_MODE, DELETE_WRONG_MODE, OPEN_AFTER_LOCK,
#   REWRITE_WITHOUT_READ
```

Validates legal COBOL file-operation sequencing in **execution order** (not
source order), single-unit scoped, skipping DECLARATIVES and unreachable
paragraphs.

* **Files potentially open at entry (`_carried_files`)**: `FD f IS EXTERNAL`
  (`fd_clauses["external"]`) and every file of a subprogram (`PROCEDURE
  DIVISION USING`, not `IS INITIAL`) start in `_UNKNOWN_AT_ENTRY` (`unopened`,
  `open:`, `open:;read`) and never trigger `FILE_LEFT_OPEN` until an explicit
  OPEN/CLOSE settles state.
* **Execution walk and section-local resolution (#335)**: interleaves sections
  and paragraphs by line; follows fall-through, top-level unconditional GO TO,
  and out-of-line PERFORMs (`_resolve()` resolves `ProcedureIndex` keys using
  `_current_section` + `target_qualifier`/`thru_qualifier`). Top-level `STOP
  RUN` (not `STOP 'literal'`, gated on `stop_type == "RUN"`), `GOBACK`, `EXIT
  PROGRAM`, and static abend CALLs (`CEE3ABD`/`ILBOABN0`/site abend via
  `_abend.py`) terminate the path.
* **PERFORM range summaries (#371)**: generator-based explicit stack
  (`_drive` running `_run_paragraph`/`_process_statement` -> `_visit_statement`
  with `_is_until_loop`, `_queue_nested_gotos`, `_run_statement_procedures`,
  `_run_handler_pairs`, `_visit_unhandled_children`, plus `_run_perform`/
  `_walk_range`) avoids Python recursion limits. First execution of a range
  from a `_status` map caches `_RangeSummary` (exit state, violations, queued
  conditional GO TOs, terminated flag, and `write_exits` finalized via
  `_finalize_write_exits`) keyed by `(state, entered, guarded, _fork_depth)`
  (`_find_summary`). `_run_tracked_arm`, `_merge_recording`,
  `_replay_into_recording`, and `_replay_into_loops` propagate branch exit
  states linearly even inside `PERFORM ... UNTIL`. Violations emit once per
  `(kind, file, location, message)`.
* **Branch forking, handlers, and loops (#380)**: state is `_status: dict[file,
  frozenset]` of possible states (`open:<MODE>`, `open:<MODE>;read`, `closed`,
  `locked`, `unopened`). `_fork` runs IF/EVALUATE (`when_groups()`, absent
  ELSE/WHEN OTHER = empty arm) and `HANDLER_CLAUSE_PAIRS` (`_handler_arms`),
  merging non-terminating arms. Terminating arms (or arms ending in
  unconditional GO TO when another arm falls through) are excluded from the
  merge; GO TO arms push state to `_add_pending_goto` (`_pending_gotos` /
  `_pending_states`), resumed via `_next_pending` / `_arrive` /
  `_next_in_range` inside `_walk_range` (dropping taken-up targets from the
  range recording so replays do not leak them, #901/#903).
  * `PERFORM ... UNTIL` (without VARYING) (`_walk_loop`, `_LoopFrame`): walks
    the body once; post-loop state comes from fork arms that write a variable
    tested in UNTIL (including parent of a level-88), keeping body-end state
    for files modified afterwards.
  * Violations require **every** merged path to violate, except
    `FILE_LEFT_OPEN` (fires if open on any path at normal exit, anchored on
    `SELECT` when falling off the end; skipped when ending in a cycle
    `_ended_in_cycle`).
* **Abort/error exit handling**: `_walk_range_paths` resumes after a
  termination at the newest queued GO TO inside an active range
  (`_resumable`, suppressing `FILE_LEFT_OPEN`); `_retract_close_findings`
  retracts `DOUBLE_CLOSE`/`CLOSE_NOT_OPEN` emitted on an abort/terminating arm
  beside a live sibling path.
* **OPEN modes, lock, failed OPEN, and sequential REWRITE (#548, #735, #736)**:
  * READ/START require INPUT or I-O (`*_WRONG_MODE`, status 47); WRITE
    requires OUTPUT, EXTEND, or I-O on non-sequential / missing-SELECT files
    (48); REWRITE/DELETE require I-O (49). Report Writer `INITIATE`/`GENERATE`/
    `TERMINATE` check `WRITE_BEFORE_OPEN` (#499).
  * `CLOSE f REEL`/`UNIT` (`close_options`) keep `f` open; `CLOSE f WITH LOCK`
    sets `locked` (`OPEN_AFTER_LOCK`, status 38, leaves closed).
  * Failed OPEN (on already-open/locked paths) leaves existing open/locked
    states intact (`_handle_open`).
  * Sequential `REWRITE` tracks `;read` (`_after_io`, cleared by any other
    verb, stripped by `_mode()`); missing `;read` on all I-O paths emits
    `REWRITE_WITHOUT_READ` (warning, status 43; keyed files skipped).

Tests: `tests/cobol/unit/analysis/io_sequence/`,
`tests/cobol/unit/analysis/test_io_sequence_perform_summaries.py`,
`tests/cobol/unit/analysis/test_io_sequence_branches.py`.

## CRUDMatrixGenerator

```python
from lucille.cobol.analysis import CRUDMatrixGenerator

matrix: CRUDMatrix = CRUDMatrixGenerator().analyze(ast)
# matrix.file_entries: list[FileEntry]   (file_name/crud/open_modes/organization/access_mode)
# matrix.table_entries: list[TableEntry] (table_name/crud/cursors)
# matrix.entries (both lists), .crud = CRUDFlags(create/read/update/delete), .caveats
# matrix.to_csv() / .to_json()
```

Formats facts from `io_facts.py` (`file_io_facts`, `sql_facts`,
`cics_file_facts`) into per-file and per-DB2-table CRUD rows:

* Per-file OPEN modes from `IOOpenStatement.file_modes`; SORT/MERGE `USING`=R,
  `GIVING`=C, `RELEASE`=C, `RETURN`=R; Report Writer = C (#499).
* EXEC CICS file control (`_mark_cics_file_crud`, `CICS_FILE_ACCESS`):
  READ/READNEXT/READPREV/STARTBR -> R, WRITE -> C, REWRITE -> U, DELETE -> D;
  non-literal `FILE(WS-FNAME)` adds a caveat instead of a row (#538).
* SQL (`_mark_sql_crud`, splitting `_index_cursor_tables`, `_mark_sql_fact`,
  and `_mark_table_read`): only `target` gets write flags (subqueries/USING
  tables get R); MERGE maps `THEN INSERT|UPDATE|DELETE`; `TRUNCATE` -> D
  (#341); scalar `SET`/`VALUES` fullselects -> R (#400); DATA DIVISION
  `EXEC SQL` (`_data_division_sql()`, e.g. `DECLARE CURSOR`) is included ahead
  of procedure statements (#518).

Tests: `tests/cobol/unit/analysis/crud_matrix/`.

## IO coverage reporter

`io_coverage_reporter.py` (`IOCoverageReporter`, `CoverageStatus`, `TestType`,
`IoCoverageArtifact`) builds machine-readable IO coverage reports for
`tools/cobol/io_coverage/` (not a program analyzer). `load_pytest_results`
reads UTF-8 (#26) and raises `ValueError` on non-object JSON roots
(`tests/cobol/unit/analysis/test_io_coverage_reporter.py`).

## Caveats and unit scope

`IOLogger` carries unresolved dynamic CALLs in `caveats`; `CRUDMatrix` carries
unattributed accesses (e.g. dynamic CICS `FILE(var)`). Shared shape:
[../analysis.md](../analysis.md#calling-conventions).

**Unit scope (#87)**: `CRUDMatrixGenerator` and `IOLogger` read
`own_statements(ast)` by default; pass `include_contained=True` to cover the
whole compilation unit.

## See also

* [../analysis.md](../analysis.md) -- routing page, calling conventions, module map
* [data-use.md](data-use.md) -- `_names.py`, `UnusedVariableAnalyzer`
* [flow.md](flow.md) -- `ProcedureIndex` and shared terminators
* [lint.md](lint.md) -- `io-sequence` lint rule
* [../dialects.md](../dialects.md) · [../cli.md](../cli.md)
