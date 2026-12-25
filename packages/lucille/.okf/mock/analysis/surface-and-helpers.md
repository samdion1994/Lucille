---
type: Module
title: Analysis -- Mock Surface & Helpers
description: mock_surface boundary classification, fail-closed statement allowlist, nested body walking, clause bodies, I/O layout/host-variable shapes, dependencies, CICS/linkage/declaratives/ALTER/loops/exact-counts/source-map helpers.
tags: [analysis, mock-surface, clause-bodies, io-copy, cics, linkage, declaratives]
timestamp: 2026-12-23T00:00:00Z
---

# Mock Surface & Supporting Analysis Modules

## `mock_surface.py` — boundary classification

`analyze(program)` walks `PROCEDURE DIVISION` (all top-level and section
paragraphs via `_all_paragraphs`) and returns a `MockSurface` carrying
`call_sites`, `boundary_sites`, `non_interactive_accepts`, `whenever_sites`,
`use_procedures`, `alter_resets`, `pure_sort_keys`, and v1 paragraph sets
(`file_io_paragraphs`, `exec_paragraphs`, `console_accept_paragraphs`).

`analyze_file_status_fields(program)` separately walks `ENVIRONMENT DIVISION`
`FILE-CONTROL SELECT` entries, mapping each uppercased file name to its
declared `FILE STATUS IS <field>` (preserving qualifiers like `FS-CODE OF
CUST-STAT` from `SelectStatement.file_status_qualifiers` so shared copybook
status groups stay unambiguous).

### Statement classification (`_classify_statement`)

`_classify_statement` runs `(matches, classify)` pairs from `_CLASSIFIERS` in
order. Anything unclaimed is passthrough iff its class name is in
`_PASSTHROUGH_STATEMENT_NAMES`, else an unmockable catch-all site.

| Statement type | `MockCategory` | Keys / Match text | Notes |
|---|---|---|---|
| `CallStatement`, static | `CALL` | literal program name (exact case) | Sets `is_mq` if in `MQ_API_NAMES` (`MQCONN`, `MQGET`, `MQPUT`, ...) |
| `CallStatement`, dynamic with identifier | `DYNCALL` | uppercased identifier | Identifier is the static key; splicer never resolves runtime target |
| `CallStatement`, dynamic without identifier | `None` | — | Label `"dynamic CALL"` -> `DYNAMIC_CALL` |
| `IOOpenStatement` / `IOCloseStatement` | `OPEN` / `CLOSE` | all `.file_names` | Multi-file `OPEN`/`CLOSE` capture every file |
| `IOReadStatement` / `IODeleteStatement` / `IOStartStatement` / `IOUnlockStatement` | `READ` / `DELETE` / `START` / `UNLOCK` | `.file_name` | One file each |
| `IOWriteStatement` / `IORewriteStatement` | `WRITE` / `REWRITE` | first word of `.record_name` | Keyed by record, not FD; strips `IN`/`OF <file>` qualifiers |
| `SortStatement` / `MergeStatement`, plain (`USING ... GIVING ...`, no procedure) | `SORT` / `MERGE` | `.file_name` (SD, uppercased) | In `FILE_OP_CATEGORIES`, not `FILE_STATUS_CATEGORIES` |
| `SortStatement`, pure procedure (`INPUT` + `OUTPUT PROCEDURE`, no `USING`/`GIVING`) | not recorded | — | Runs real/unspliced; BFS follows both procedure clauses. `pure_sort_keys` holds SD + SD record names only when **every** `SORT` on that SD is pure-procedure |
| `SortStatement` / `MergeStatement`, mixed (file + one procedure) | `SORT` / `MERGE` | `.file_name` (SD) | `BoundarySite.sort_procedure = ("INPUT"\|"OUTPUT", first, thru)` via `mixed_sort_procedure`; splice PERFORMs that procedure before (`INPUT`) or after (`OUTPUT`) the mock; invalid both-procedures+file shapes stay `None` (`UNSUPPORTED_SORT_MERGE`) |
| `ReleaseStatement` / `ReturnStatement` | `RELEASE` / `RETURN` | `.record_name` / `.file_name` (SD) | `RETURN` supports `ROWS`/`TERMINAL`, not in `FILE_STATUS_CATEGORIES` |
| `CancelStatement` | `None` | `.program_names` | Label `"CANCEL"`; covered when every name is mocked via `CALL`/`DYNCALL`, else `UNMOCKED_CANCEL`; never spliced |
| `StopStatement` (`RUN`) / `GobackStatement` / `ExitStatement` (`PROGRAM`) | `None` | — | Labels `"STOP RUN"` / `"GOBACK"` / `"EXIT PROGRAM"` (`_TERMINATOR_LABELS`); neutralized via `find_terminator_plans` |
| `ExecSQLStatement` (all subclasses) | `SQL` | normalized `sql_text` | Detected via `isinstance` (base `node_type` is hardcoded `"Statement"`) |
| `ExecCicsStatement` | `CICS` | normalized `"{cmd} {text}"` | `RETURN`/`XCTL`/`ABEND` (`CICS_TERMINATOR_COMMANDS`) are also terminators (`is_terminator_site`) |
| `ExecImsStatement` | `DLI` | normalized `"{cmd} {text}"` | Covers both `EXEC IMS` and `EXEC DLI` |
| `IOAcceptStatement` (console / unrecognized source) | `ACCEPT` | `accept_key(.target)` (bare data-name before `(` / `OF` / `IN`) | Full text kept in `site.accept_target` for scaffold body; fail-closed on missing or unknown `FROM` |
| `IOAcceptStatement` (`_NON_INTERACTIVE_ACCEPT_SOURCES`) | not recorded | — | `DATE`/`DAY`/`DAY-OF-WEEK`/`TIME`/`COMMAND-LINE`/`ENVIRONMENT`/`ARGUMENT-*` recorded in `non_interactive_accepts`. `promote_clock_accepts(surface, mocks)` promotes `CLOCK_ACCEPT_SOURCES` (`DATE`/`TIME`/`DAY`/`DAY-OF-WEEK`) to opt-in `BoundarySite(opt_in=True)` when a mock names them |
| `InitiateStatement` / `TerminateStatement` / `GenerateStatement` | `INITIATE` / `TERMINATE` / `GENERATE` | `.report_names` / `.report_name` | `REPORT_WRITER_CATEGORIES`; splice-only mocks, no `ROWS`/`FILE-STATUS` |
| `StopStatement` (`stop_type != "RUN"`) / screen `DisplayStatement` (`is_screen_display`) | `None` | operand / text | Labels `"STOP literal"` / `"screen DISPLAY"` (`ANSWERED_LABELS`); spliced to `CONTINUE`, refused only if nested or unspliceable (`UNSUPPORTED_STOP_LITERAL` / `UNSUPPORTED_SCREEN_DISPLAY`) |
| `InvokeStatement` / `ChainStatement` / Communication (`Send`/`Receive`/`Enable`/`Disable`/`Purge`) | `None` | object+method / target / `.cd_name` | Labels `"INVOKE"` / `"CHAIN"` / `"communication"` -> `UNSUPPORTED_INVOKE` / `UNSUPPORTED_CHAIN` / `UNSUPPORTED_COMMUNICATION` |
| `XmlJsonStatement` | not recorded | — | `XML PARSE` `PROCESSING PROCEDURE` is a BFS edge; `on_exception`/`not_on_exception` walked; unparsed clause text falls back to `"unsupported statement"` |
| Plain `DISPLAY` | not recorded | — | Passthrough forever |
| Any other class not in `_PASSTHROUGH_STATEMENT_NAMES` | `None` | `.statement_type` | Catch-all label `UNSUPPORTED_STATEMENT_LABEL` (`"unsupported statement"`) -> `UNSUPPORTED_STATEMENT` when reachable |

`normalize_exec_text` uppercases and collapses whitespace. `tests/mock/unit/test_verb_coverage_fail_closed.py` pins that `_PASSTHROUGH_STATEMENT_NAMES` contains only real `lucille.cobol` statement classes and no example produces a catch-all site.

### Nested body walking & `BoundarySite`

`_nested_statement_lists(statement)` (`_program_walk.py`) delegates to
`lucille.cobol.ast.iter_clause_bodies(statement)` so `IF`, `EVALUATE`, `SEARCH`,
inline `PERFORM`, arithmetic `ON SIZE ERROR`, `STRING`/`UNSTRING` overflow,
`WRITE` EOP, `CALL` exception/overflow, `RECEIVE` data, and I/O clauses all come
from one canonical walker. Code reading a specific clause uses `ClauseAttr`.

- `nested=True` for every statement at depth >= 1; `False` only at paragraph top level.
- `nested_in_boundary` is sticky once recursion enters any `_BOUNDARY_STATEMENT_TYPES`
  clause body (`CallStatement`, file I/O, `SORT`/`MERGE`/`RELEASE`/`RETURN`,
  `EXEC SQL`/`CICS`/`DLI`, `IOAcceptStatement`). Sites inside liftable clause
  bodies (`READ`/`RETURN`/`WRITE`/`REWRITE`/`DELETE`/`START`/`CALL`) can still
  receive a validated span from `source_map.annotate_nested_sites`.
- `span` (nested sites) and `unspliceable_reason` (nested and top-level own-line
  guard) are populated later by `source_map.annotate_nested_sites`.
- Paragraph attribution stays on the enclosing paragraph name regardless of depth.
- `mock_surface._mark_cics_states` stamps both `HANDLE CONDITION` and `HANDLE AID`
  states onto CICS sites.

## Supporting analysis modules

### `clause_bodies.py`
`clause_bodies_liftable(statement)`, `lift_clause_bodies(statement, lines)`, and
`clause_lift_problem` (backed by `_lift`, split into `_locate_clause_offsets`,
`_match_clause_headers`, `_find_last_clause_end`, and `_build_lifted_clause`)
decide whether a mocked `READ`/`RETURN`/`WRITE`/`REWRITE`/`DELETE`/`START`/
`CALL` can have its handler clauses (`HANDLER_CLAUSE_PHRASES`) lifted and re-run
after the mock guarded by `UT-MOCK-STATUS`. Anything unliftable fails closed
(`UNLIFTABLE_CLAUSE_BODY`). `scan_words` (shared with `dsl.generator`) tokenizes
words and sentence periods outside quoted literals while skipping inline `*>`
comments.

### `io_copy.py`
Computes data layouts (`DataLayout`) for host variables, file records, and
`READ ... INTO` / `WRITE ... FROM` implicit moves:
- `DataLayout.numeric`: numeric host variables sent/received as numbers by the broker splice, storing full 01-qualified dotted paths (skipping `FILLER`) plus unambiguous bare leaf names (removing any bare leaf shared with a non-numeric item so qualified alphanumeric fields never collide).
- `DataLayout.varchars`: DB2 `VARCHAR` groups (two level-49 items: length + text), keyed by 01-qualified path skipping `FILLER` (`REC.V`) -> `(length_name, text_name)`.
- `DataLayout.shapes` (`item_shape`, `_varchar_shapes`): numeric digits/scale or text length per host variable keyed by both full 01-qualified path (`REC.V`) and bare leaf name (items whose only children are level-88/66 are elementary; conflicting bare names drop the bare alias while keeping qualified `REC.V`).
- `DataLayout.groups` & `DataLayout.occurs`: elementary items of host structures / indicator arrays and `OCCURS` counts.
- `into_move`: copies back from the `INTO` item to the FD record only when the mock body assigns the `INTO` item (`_assigned` splits statement segments outside quoted literals and inspects receiving targets per verb via `_receivers`).

### `dependencies.py`
`group_dependencies(ast, surface, origin_line) -> DependencyList` groups boundary
sites by dependency (`call:<NAME>`, `dyncall:<item>`, `file:<FILE>`,
`sql:<line>`, `cics:<line>`, `dli:<line>`, `accept:<target>`,
`initiate:`/`generate:`/`terminate:<name>`), keying statement IDs by original
program line (`origin_line`; ties get `.2`). `SORT`/`MERGE`/`RELEASE`/`RETURN`
fold onto their SD file. Files sharing an `OPEN`/`CLOSE` become `partners`
(`_mark_partners`: one non-real partner forces all partners mocked). A file is
real-eligible iff its organization is in `model.REAL_ORGANIZATIONS` (including
`INDEXED` with `FROM` records) and it has file facts. MQ calls (`is_mq` /
`mq_target`) are always mocked; terminators and `ANSWERED_LABELS` are excluded
from `unsupported`. Also exports `real_file_refusal`, `select_assigns`,
`ddname_of_assign`, and `file_of_key`. Feeds `lu mock dependencies` and
`generate --real-file` ([cli.md](../cli.md)).

### `cics_resp.py`, `_cics_cvda.py`, `cics_handle.py`, `cics_eib.py`
- `cics_resp.py` / `_cics_cvda.py`: width-preserving expansion of single-line
  `DFHRESP(<cond>)` (table lives in `runtime.cics_resp_codes` to obey layering)
  and `DFHVALUE(<cvda>)` (IBM CICS TS 6.x table in `_cics_cvda.py`), ignoring
  quoted literals and inline `*>` comments. `expand_dfhvalue_source` runs before
  parsing (using `split_source_lines` so U+2028 inside literals never splits the
  scanner) so `VALUE DFHVALUE(...)` initializers parse cleanly.
- `cics_handle.py`: static source-order tracking of `EXEC CICS HANDLE CONDITION`
  and `HANDLE AID` (`aid_states`; cancelled keys under `ANYKEY` stay with label
  `""`; `handler_labels` includes `AID` labels for `RECEIVE` lacking a `RESP`
  option via `_RESP_OPTION_RE`; `PUSH`/`POP` programs suppress static handle
  state). `_dynamic_handle_problem` and `dynamic_aid_problem` check local
  straight-line dominance (`_local_dominating_names` / `_statement_ancestor_chain`,
  stopping at `PERFORM`, `GO TO`, or nested `HANDLE` barriers) before consulting
  program-wide `_procedure_cics_with_nesting`: locally dominated registrations
  pass, while conditionally or conflictingly re-registered keys without local
  dominance fail closed (`UNSUPPORTED_CICS_CONDITION`).
- `cics_eib.py`: `cics_eib_plan(program, lines)` detects undeclared CICS EIB
  fields (`EIBCALEN`, `EIBAID`, ...) / `DFHEIBLK` for synthesis in
  [splicer.md](../splicer.md).

### `linkage.py`
- `linkage_plan(program)` detects unbound `LINKAGE SECTION` layouts (any
  non-empty `LINKAGE SECTION`, `ENTRY` optional) for `splicer.linkage.neutralize`.
- `address_of_sites` classifies `SET ADDRESS OF <folded item>` textually (since
  `SetStatement` drops target-side `ADDRESS OF`): `CALL ... USING ADDRESS OF X`,
  value-side `SET p TO ADDRESS OF X`, and `EXEC ... END-EXEC` operands are legal
  after folding; only unrewritable split target occurrences refuse
  `UNSUPPORTED_LINKAGE_ADDRESSING`.
- `rebindable_sites(..., cics_sets=...)` keeps real `BASED` rebinding when a
  pointer is program-owned (`_only_set_to_addresses` via
  `_is_program_owned_assignment` and `_is_program_owned_non_assign_use`,
  including qualified/subscripted `ADDRESS OF` via `_set_source`, pointer
  arithmetic `SET ptr UP/DOWN BY`, read-only `IF ptr = NULL`, and pointers
  populated by `EXEC CICS SET(ptr)` under `cics_sets=True`).
- `redirected_rebind_warnings` emits `LINKAGE_REBIND_REDIRECTED` warnings for
  reachable redirected `SET ADDRESS OF` sites.

### `declaratives.py`, `alter.py`, `sql_whenever.py`
- `declaratives.py`: `analyze_declaratives` and `use_procedures` model
  `USE AFTER STANDARD EXCEPTION/ERROR` (by file or open mode `INPUT`/`OUTPUT`/
  `I-O`/`EXTEND`, tracked via `UT-OPEN-MODE-<n>`, guarded by `USE_GUARD` after
  the statement's own clauses; file ops inside `DECLARATIVES` never re-enter)
  and eligible `TYPE IS DETAIL` `USE BEFORE REPORTING` procedures without
  `SUPPRESS`. `USE FOR DEBUGGING` never runs (`COB_SET_DEBUG=N`). Unsupported
  forms refuse `UNSUPPORTED_DECLARATIVES`.
- `alter.py`: `alter_problem` refuses `UNSUPPORTED_ALTER` only when an altered
  paragraph is not a single plain `GO TO` or is a trailing `GO TO.` with no
  following paragraph/section; otherwise `extend_altered_go_tos` unions all
  `ALTER` targets (plus fall-through target for bare `GO TO.`) and records
  `MockSurface.alter_resets` (`ALTER P TO PROCEED TO <own target>`).
- `sql_whenever.py`: `parse_whenever` accepts `SQLERROR`/`SQLWARNING`/`NOT FOUND`
  with `CONTINUE` or `GO TO [:]<paragraph>`; unreadable forms refuse
  `UNSUPPORTED_SQL_WHENEVER`. `whenever_can_fire` delegates per-directive checks
  to `_rows_can_fire` and `_body_can_fire`. `_DECLARATIVE_RE` /
  `is_sql_declaration` excludes executable `DECLARE GLOBAL TEMPORARY TABLE` so
  it stays a SQL `BoundarySite`, receives `WHENEVER` checks, and is refused as
  `UNTRANSLATABLE_SQL` under `USE REAL SQL`.

### `flow_targets.py`, `source_map.py`, `loops.py`, `exact_counts.py`, `row_stops.py`
- `flow_targets.py`: `normalize_flow_targets(ast)` uppercases targets, detaches
  contained `PROGRAM-ID` units (`detach_contained_programs`), expands `ALTER`s,
  and runs `qualify_shared_paragraphs` (renaming every paragraph name shared
  across multiple `SECTION`s to `X OF S` and rewriting unambiguous `PERFORM`/
  `THRU`/`GO TO`/computed `GO TO`/`SORT`/`MERGE`/`XML PARSE`/`ALTER` references;
  ambiguous references stay bare and refuse `UNRESOLVED_FLOW_TARGET`).
  `section_name_hint` advises the right spelling in refusal messages.
- `source_map.py`: builds statement spans and `ScopeMap` (accepts pre-lexed
  `tokens=`) with a lazily-built line index (`at_line`/`iter_after_line`,
  `invalidate()`) and flattened `_exec_line_index` so nested-site annotation
  stays linear. Filters phantom `"."` paragraphs in `collect_boundaries` and
  stops spans before nested `IDENTIFICATION DIVISION` / `END PROGRAM`.
- `loops.py`: `looped_paragraphs_and_statements` combines looping `PERFORM`
  targets, inline looping `PERFORM` bodies, and backward `GO TO` loops
  (`goto_loop_paragraphs`) to answer `site_in_loop` for scaffold `ROWS` and
  exact-count decisions.
- `exact_counts.py`: `exact_count_scope(..., thru=)` computes paragraphs with
  exact call counts (`_layout`, `_collect_edges`, `_tainted_paragraphs`,
  `_exact_paragraphs`, and `_before_first_conditional_stop` via
  `_ConditionalStopWalker`; returns empty when `USE` procedures exist;
  `_start_range` tracks straight fall-through `PERFORM first THRU last` up to
  the first terminating or `EXIT PARAGRAPH`/`EXIT SECTION` paragraph).
- `row_stops.py`: `RowStops` (`_Walk`, with `_walk_perform`, `_walk_go`, and
  `_walk_clause_bodies`) tracks row-driven loop exits via `row_fields`
  (`_build_field_hierarchy`, `_close_related_fields`) and `written_words`
  (`_attr_written_words`, `_clause_written_words`).
