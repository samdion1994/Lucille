---
type: Module
title: Splicer Dispatch and Clauses
description: Site and flow-mock dispatch generation, default-success/status injection, ROWS sequencing, WHENEVER/HANDLE emulation, CAPTURE ARG synthesis, DFHRESP expansion, CICS EIB/DLIDIB synthesis, lifted clause bodies, and merged case branches.
tags: [splicer, injector, captures, cics-eib, dfhresp, clause-bodies, rows]
timestamp: 2026-12-19T00:00:00Z
---

# Splicer Dispatch and Clauses

Dispatch and clause codegen in `src/lucille/mock/splicer/`: `injector.py`, `captures.py`, and `cics_eib.py`, paired with `analysis/cics_resp.py`, `analysis/clause_bodies.py`, `analysis/sql_whenever.py`, `analysis/cics_handle.py`, and `analysis/io_copy.py`.

## Contents

- [Site and flow-mock dispatch](#site-and-flow-mock-dispatch)
- [Default-success and I/O copy injection](#default-success-and-io-copy-injection)
- [ROWS dispatch](#rows-dispatch)
- [WHENEVER, SQL declarations, and HANDLE CONDITION](#whenever-sql-declarations-and-handle-condition)
- [CAPTURE ARG and synthesized targets](#capture-arg-and-synthesized-targets)
- [DFHRESP expansion and CICS EIB/DLIDIB synthesis](#dfhresp-expansion-and-cics-eibdlidib-synthesis)
- [Clause bodies re-run after mock](#clause-bodies-re-run-after-mock)
- [Boundaries inside clause bodies](#boundaries-inside-clause-bodies)
- [Merged case branches and magic tokens](#merged-case-branches-and-magic-tokens)
- [See also](#see-also)

## Site and flow-mock dispatch

`injector.build_site_dispatch(site, suite, registry, file_status_fields=None, ...)` builds one `EVALUATE UT-CURRENT-CASE` block per physical **site** (not per mock key — different cases can match the same `OPEN INPUT A OUTPUT B` statement via different keys). `_SiteDispatch.case_branch` assembles each matching case's `WHEN "NNN"` branch from step helpers: `_trace_lines`, `_success_lines`, `_file_status_lines`, `_capture_lines`, `_behaviour_lines`, `_answer_lines` (`_file_rows` / `_sequenced_rows` / `_sql_rows` / `_body_lines`), and `_closing_lines` (and `_real_sql_lines` threads `decimal_comma` and uppercased indicators to `broker_dispatch_lines`).

- **Multi-file statements**: a single `OPEN`/`CLOSE`/`INITIATE`/`TERMINATE` naming multiple files may match one directive per distinct file (`refusal.per_file_matches`). `build_site_dispatch` sorts matches in the statement's file order, increments every directive's tally, defaults every declared file status to `"00"`, applies each directive's `FILE-STATUS IS` override to its own file, and emits each directive's body lines. Two directives naming the same file remain `AMBIGUOUS_MOCK`.
- **`WHEN OTHER` (`_when_other`)**: for ordinary mocked sites, emits a loud runtime trap (`__LUCILLE__ ERROR: ... reached from unmocked test case`). For opt-in promoted clock `ACCEPT` sites (`passthrough=True`), runs the real statement instead.
- **`build_exec_trap(kind, line)`**: replaces every **unmocked** `EXEC SQL`/`CICS`/`DLI` site program-wide (GnuCOBOL cannot compile raw `EXEC` blocks even in unreachable paragraphs) with a runtime error trap.
- **Mixed-form `SORT`/`MERGE`**: a site carrying `BoundarySite.sort_procedure` emits `PERFORM first [THRU thru]` before its dispatch for an `INPUT PROCEDURE` and after its dispatch for an `OUTPUT PROCEDURE` (`orchestrator.site_replacement`), letting the mock stand for the file side while the real procedure runs with mocked `RELEASE`/`RETURN`.
- **Flow-mock header dispatch (`build_flow_dispatch`)**: replaces only the `PARAGRAPH`/`SECTION` header line with: re-emitted header (using `flow_targets.bare_name` for `X OF S` so `X.` stays in its section), `EVALUATE UT-CURRENT-CASE` (mocking cases increment tally + run mock body; `WHEN OTHER` performs `UT-REAL-<n>[-<KEY>]`), then the `UT-REAL-<n>[-<KEY>] [SECTION].` header directly above the physically unmoved original body lines. Because body lines never move, all body-internal splice spans remain valid; flow spans bypass trailing-period propagation.

## Default-success and I/O copy injection

Every mocked branch resets shared outcome fields to realistic success values *before* captures, `ROWS`, and the mock body (so any explicit `FILE-STATUS IS`, `ROWS` row, `TERMINAL`, or hand-written `MOVE` overrides them):

- **`FILE-STATUS` (`FILE_STATUS_CATEGORIES`)**: covers `OPEN`, `CLOSE`, `READ`, `DELETE`, `START`, `UNLOCK`, `WRITE`, `REWRITE`. Looks up `site.keys` (and FD record names → their file's status field) in `file_status_fields`; emits `MOVE "00" TO <status>` for every file in `site.keys` that declares a `FILE STATUS`, followed by `MOVE "<code>" TO <status>` when the directive uses `FILE-STATUS IS`. Files with no declared `FILE STATUS` get neither (and `FILE-STATUS IS` on such a file is refused upfront as `UNRESOLVED_FILE_STATUS_TARGET`).
- **EXEC CICS defaults & mirroring (`cics_resp.py`)**: emits `MOVE 0 TO <item>` for single-name `RESP(item)`/`RESP2(item)` operands (`cics_resp.resp_operands`; subscripted operands are left to the body) and for `EIBRESP`/`EIBRESP2` when the program names or synthesizes them (`eib_resp_names`). After the body/`ROWS`, `cics_resp.cics_resp_mirror` syncs `RESP`↔`EIBRESP` and `RESP2`↔`EIBRESP2` (`IF <resp> NOT = 0 MOVE <resp> TO EIBRESP ELSE MOVE EIBRESP TO <resp>` — `RESP` wins if both changed). `CONDITION IS X` then moves `DFHRESP_VALUES[X]` to `EIBRESP` before any `HANDLE CONDITION` jump.
- **Other boundary defaults (`injector._success_defaults`)**:
  - **Static/dynamic `CALL`**: `MOVE 0 TO RETURN-CODE` (skipped on `USE REAL CALL`).
  - **MQI calls (`BoundarySite.is_mq` / `mq_target`)**: also `MOVE 0` (`MQCC_OK` / `MQRC_NONE`) to the last two `USING` arguments (`_mq_reply_fields`: CompCode and Reason).
  - **`EXEC SQL`**: `MOVE 0 TO SQLCODE` (and `MOVE "00000" TO SQLSTATE` if the program names `SQLSTATE`) when the program has `SQLCA`/`SQLCODE` (`sqlcode=True`), plus `MOVE SPACE` to `SQLWARN0`/`SQLWARN1` when present so a prior real-SQL warning does not linger.
  - **`EXEC DLI`**: `MOVE SPACES TO DIBSTAT` when the program declares or synthesizes a DIB (`dibstat=True`).
- **`READ ... INTO` / `WRITE ... FROM` (`analysis/io_copy.py`)**: copies `FROM` → FD record before the body, and FD record → `INTO` after each `ROWS` row or body (skipped if the body/rows already reference the `INTO` item or a subordinate). When `status_field is None` and `lifted_clauses` is non-empty on a hand-coded mock (`directive.rows is None`), `into_move` is guarded by `OUTCOME_FIELD` (`UT-MOCK-STATUS`) so a hand-coded EOF (`MOVE "10" TO UT-MOCK-STATUS`) does not overwrite the `INTO` target.

## ROWS dispatch

`build_rows_block(tally_name, rows, *, row_prefix_moves, row_suffix_moves, exhausted_moves)` is category-generic: it emits `EVALUATE TRUE` / `WHEN <tally> = N` (using `naming.assign` for every `field = value` assignment, plus `driver.split_long_move` for long literals) and `WHEN OTHER` for exhaustion:

- **`CALL` / `DYNCALL` / `DLI` (`SEQUENCED_CALL_CATEGORIES`)**: no implicit prefix/suffix; `exhausted_moves` is the mandatory `TERMINAL` group. Row N fires on the key's Nth call across all sites matching that key.
- **`SQL`**: `row_prefix_moves` sets `MOVE 0 TO SQLCODE` (plus `MOVE "00000" TO SQLSTATE` when `sqlstate=True`) *before* row moves so a mid-cursor error row wins; `exhausted_moves` sets `MOVE 100 TO SQLCODE` (plus `MOVE "02000" TO SQLSTATE`). `TERMINAL` is not accepted on SQL `ROWS`.
- **`READ` / `RETURN`**: `row_suffix_moves=[]` (default `MOVE "00"` already ran). `exhausted_moves` is additive: starts with `MOVE "10" TO <status>` whenever the file has a `FILE STATUS` field, then appends any `TERMINAL` moves so explicit overrides win. If a `READ` has neither a status field, a `TERMINAL` group, nor a lifted `AT END` clause (whose `"10"` in `UT-MOCK-STATUS` ends the loop), `build_site_dispatch` raises `ValueError` (gated upfront as `UNRESOLVED_FILE_STATUS_TARGET`).

## WHENEVER, SQL declarations, and HANDLE CONDITION

- **PROCEDURE DIVISION SQL declarations**: `EXEC SQL DECLARE ... CURSOR/TABLE`, `INCLUDE`, and `BEGIN/END DECLARE SECTION` (`sql_whenever.is_sql_declaration`) are placed in `MockSurface.whenever_sites` (label `SQL DECLARATION`) and spliced to `CONTINUE` — no mock, no `VERIFY`, no `SQLCODE` clobber.
- **`EXEC SQL WHENEVER`**: kept in `whenever_sites` and spliced to `CONTINUE`. Every mocked SQL dispatch appends `analysis.sql_whenever.whenever_check_lines(site.whenever_checks)` for conditions active in physical source order (`SQLERROR`: `IF SQLCODE < 0 GO TO x END-IF`; `SQLWARNING`: `IF SQLWARN0 = "W" OR (SQLCODE > 0 AND SQLCODE NOT = 100) ...`; `NOT FOUND`: `IF SQLCODE = 100 ...`). Unmocked traps get no checks. `sql_whenever.whenever_can_fire` lets reachability and terminator planning skip unreachable WHENEVER handlers on cases whose mocks provably cannot trigger them.
- **`EXEC CICS HANDLE/IGNORE CONDITION` (`analysis.cics_handle`)**: kept in `whenever_sites` (label `CICS HANDLE`) and spliced to `CONTINUE` (`UNSUPPORTED_CICS_HANDLE` if unreadable). `handle_states` tracks `condition -> label | IGNORE | default` in physical source order on `BoundarySite.cics_handle_state`. A mock with `CONDITION IS X` sets `EIBRESP` and ends its branch with `GO TO <label>` (`label_in_state`: `X`'s entry, else `ERROR`'s; no jump if `IGNORE`). `HANDLE AID` / `HANDLE ABEND` remain ordinary CICS boundaries; `PUSH`/`POP HANDLE` refuses raised conditions.

## CAPTURE ARG and synthesized targets

For a `CALL`/`DYNCALL` directive with `directive.captures`, `build_site_dispatch` emits `MOVE <arg> TO <target>` before `directive.body_lines`, resolved against `site.statement.using_parameters[n - 1]`:

- **Literal recovery (`_call_using_literals`)**: `lucille.cobol` strips quotes from literal `USING` arguments, making `"ABC"` look like a data-name. `_call_using_literals` re-scans `statement_text` (the site's sliced span, parsing non-literal operands via `_consume_data_operand` and verifying 1-to-1 parser agreement via `_match_using_operands`) and emits literals verbatim when its operand list matches the parser's operand-for-operand via `_operand_key` (which consumes balanced subscripts/reference modifications like `WS-ENT(WS-I)` or `WS-A(1:2)` and drops whitespace/commas). Preserves `DECIMAL-POINT IS COMMA` spelling.
- **Synthesized `UT-CAP-*` targets (`splicer/captures.py`)**: targets starting with `CAPTURE_TARGET_PREFIX` (`UT-CAP-`) are declared automatically by `plan_captures(program, suite, surface, lines=...)` (via `_plan_single_capture`, `_resolve_single_argument_declaration`, and `_register_capture_plan`), using the same `_site_argument` resolution (checking existing program declarations first before synthesizing a shared-layout capture).
  - Literal arguments get `_literal_declaration` (`PIC X(len)` or `PIC [S]9(i)[V9(d)]`; `X`/`N`/`G`-prefixed literals refused).
  - Alphanumeric-edited arguments (`PIC XX/XX/XX`) synthesize `PIC X(<byte_length>)` so `MOVE` does not re-apply the edit mask.
  - `_declaration_for` classifies any picture containing `X`/`A`/`N`/`G` (even mixed with `9`, e.g. `PIC X(2)9(4)`) as alphanumeric, resetting with `MOVE SPACES`.
  - Unmirrorable targets (tables, PICTURE-less `COMP-1`/`POINTER`, groups containing non-DISPLAY bytes, or conflicting layouts across sites matched by one directive) fail closed as `UNRESOLVED_CAPTURE_TARGET`.
  - `capture_working_storage_lines` and `capture_reset_lines` route through `engine/checks.py`'s `extra_working_storage` / `extra_reset_lines_for` so `run`, `debug`, `export`, and `mutate` all declare and reset captures between cases (preventing stale values from leaking or inflating mutation scores).

## DFHRESP expansion and CICS EIB/DLIDIB synthesis

### DFHRESP expansion (`analysis/cics_resp.py`)

- `expand_dfhresp(lines)` replaces `DFHRESP(<condition>)` with its IBM EIBRESP integer from `DFHRESP_VALUES` (`DFHRESP(NORMAL)` → `0`, `DFHRESP(MAPFAIL)` → `36`) using width-preserving `_source_edits.replace_columns`, so no `SourceLocation` moves.
- Runs in step 5b of `run_static_checks` (and in `generate`) **before** `check_cics_eib_layout[_scoped]`, skipping string literals. Only unexpanded items (`DFHVALUE`, unknown conditions, cross-line calls) reach the refusal gate.
- `expand_dfhresp_text(line)` is the `.cut` parser-side counterpart (skips strings and `*>` comments; unknown conditions fail parsing).

### CICS EIB and DLIDIB synthesis (`splicer/cics_eib.py`)

- `analysis.cics_eib.cics_eib_plan(program, lines, suite_lines=None)` detects references to undeclared IBM EIB fields (`EIBCALEN`, `EIBAID`, `EIBRESP`, ...) or `EXEC DLI` DIB fields (`DIBSTAT`, ...) across both program source and non-comment `.cut` lines (also treating `EXEC CICS RETURN/XCTL/ABEND NOHANDLE` without `RESP` as an `EIBRESP` reference).
- `splicer/cics_eib.py`'s `working_storage_lines(plan)` emits `01 DFHEIBLK.` (29 named fields + 2 alignment `FILLER`s) and/or `01 DLIDIB.`; `reset_lines(plan)` emits `INITIALIZE DFHEIBLK` / `INITIALIZE DLIDIB`. Because this inserts physical lines, it never edits `lines` directly — it flows through `engine/checks.extra_working_storage` / `extra_reset_lines_for` into `driver.build_driver` and `insertion.insert_driver`.
- Refusal guardrails (`check_cics_eib_layout` / `check_cics_eib_layout_scoped`): refuses `UNSUPPORTED_CICS_DFHCOMMAREA` (referenced but never declared) and `UNSUPPORTED_CICS_MACRO` (`DFHVALUE` / unexpanded `DFHRESP`). In scoped mode (`run`/`lint`/`export`/`debug`), an unreachable `UNSUPPORTED_CICS_MACRO` is waived and overwritten in place with `-1` via width-preserving `replace_columns`.

## Clause bodies re-run after mock

`analysis.clause_bodies.lift_clause_bodies(site.statement, lines)` extracts `AT END`, `NOT AT END`, `INVALID KEY`, `NOT INVALID KEY`, `ON EXCEPTION`, `NOT ON EXCEPTION`, and `ON OVERFLOW` bodies for every mocked site (top-level or nested with a validated span) so `build_site_dispatch(..., lifted_clauses=...)` re-runs them after the mock instead of deleting them.

Outcome routing uses `UT-MOCK-STATUS` (`PIC XX`, declared by `driver.build_driver`):

1. `MOVE SPACES TO UT-MOCK-STATUS` before `EVALUATE UT-CURRENT-CASE` (unmocked traps select no clause).
2. `MOVE "00" TO UT-MOCK-STATUS` at the top of each mocked case branch (skipped for `USE REAL CALL`, where the real statement runs its own clauses).
3. `MOVE "10" TO UT-MOCK-STATUS` first in a `READ`/`RETURN` `ROWS` exhaustion branch.
4. `MOVE <file_status_field> TO UT-MOCK-STATUS` at the end of a `FILE_STATUS` branch when a status field exists (so default `"00"`, `FILE-STATUS IS`, or hand-written status moves drive clause selection).

After `END-EVALUATE`, `clause_guard_lines` emits a single `EVALUATE TRUE` (evaluated once before any lifted body can run another mock and overwrite `UT-MOCK-STATUS`): `(1:1) = "1"` → `AT END`, `(1:1) = "2"` → `INVALID KEY`, `(1:1) = "0"` → `NOT`-clauses, `= "EX"` → `ON EXCEPTION`/`ON OVERFLOW`.

- **Verbatim lines & coverage**: lifted body lines (`LiftedClause.source_lines`) keep their original source text and indentation verbatim so `report.coverage.build_original_line_map` maps coverage/breakpoints accurately; synthetic `END-IF`/`END-EVALUATE`/`END-SEARCH` closers needed when the last body ended at a sentence period ride separately in `LiftedClause.closers`.
- **Fail-closed refusal**: `clause_lift_problem` / `refusal.check_clause_bodies` refuses `UNLIFTABLE_CLAUSE_BODY` when a body contains unliftable statements (`GOBACK`, `STOP RUN`, `EXIT PROGRAM`, `ALTER`, `NEXT SENTENCE`, `CANCEL`, `EXEC`, `SORT`/`MERGE`, `RECEIVE`, `INVOKE`, report-writer verbs), an unterminated nested conditional phrase (`_PHRASE_OWNERS`; `SIZE` only before `ERROR`), an open `IF`/`EVALUATE`/`SEARCH` before the next clause header, or a non-liftable clause (`WRITE ... AT END-OF-PAGE`). `GO TO` inside a clause body *is* lifted.

## Boundaries inside clause bodies

A nestable boundary (`_NESTABLE_BOUNDARY_TYPES`: `CALL`, file ops, `RELEASE`, `RETURN`, `ACCEPT`) inside another liftable boundary's clause body (`READ`/`RETURN`/`WRITE`/`REWRITE`/`DELETE`/`START`/`CALL`) is spliced to arbitrary depth:

- **Spans**: `collect_scope_map` records clause headers (`ScopeBoundary.clause_header`) via `clause_bodies.clause_header_positions`. When only the clause header precedes an inner site on its line (`AT END CALL "X"`), `BoundarySite.span_lead` stores the header text.
- **Lift**: `_walk` does not descend into nestable inner boundary bodies; inner statements of the outer's own kind require explicit `END-<verb>` terminators.
- **Recursive splice**: `orchestrator.splice_program` computes `boundary_parents`. Under a mocked ancestor, `_splice_into_lifted` splices the inner replacement directly into the ancestor's `LiftedClause` copy by `LiftedClause.source_line_numbers`; under a trap it disappears with the ancestor; an unmocked inner site stays copied and is gated by `UNMOCKED_*`. No line is ever spliced twice.

## Merged case branches and magic tokens

- **`merge_identical_branches`**: at the end of `build_site_dispatch`, identical case branches collapse into stacked `WHEN`s, and 3+ consecutive case IDs collapse into `WHEN "a" THRU "b"` (`_case_selectors`; `"SUITE"` stays separate). Because `UT-CURRENT-CASE` (`PIC X(9)`) compares alphanumerically and IDs are 3-digit padded, `"1000"` sorts between `"100"` and `"101"` — `_case_selectors` splits a run whenever another case ID in the dispatch sorts lexicographically between two neighbors.
- **Per-site magic tokens** expanded inside mock bodies:
  - `UT-PASSED-ARG-<n>` (`passed_argument_names`) → quoted name of the site's n-th `USING` argument (lets one `MOCK CALL "CBLTDLI"` distinguish PCB sites).
  - `UT-CALLING-PARAGRAPH` → quoted name of the site's enclosing paragraph.
  - `UT-SITE-TALLY` → `UT-SITE-<line>-TALLY` (`TallyRegistry.site_tally`), auto-resetting whenever `UT-SITE-<line>-CASE` changes case and counting only that physical site (declared by the driver via `TallyRegistry.site_tallies` after splicing).

## See also

- [pipeline.md](pipeline.md) — orchestration pass order, span detection, naming, and SQLCA
- [control-and-linkage.md](control-and-linkage.md) — linkage neutralization, terminators, and reset
- [real-files-and-wire.md](real-files-and-wire.md) — `USE REAL SQL`, CICS/DL-I session wire, and `EXEC CICS SET`
- [dsl.md](../dsl.md) — `ROWS`, `CAPTURE ARG`, `FILE-STATUS IS`, and `CONDITION IS` grammar
