---
type: Module
title: Analysis -- Refusal Gate, Reachability & Plans
description: The refusal/ package (_types, _gates, _reachability, _plans, _explanations), whole-program and per-case checks, reachability BFS and GO TO fall-through closures, terminator and GO-TO-exit planning, flow_mocks, flow_probes, and real_programs.
tags: [analysis, refusal, reachability, terminators, flow-mocks, real-programs]
timestamp: 2026-12-23T00:00:00Z
---

# Refusal Gate, Reachability & Plans

`src/lucille/mock/analysis/refusal/` splits into `_types.py` (codes,
`RefusalReason`, `suggested_fix`), `_gates.py` (whole-program and per-case
checks), `_reachability.py` (BFS and fall-through closures), `_plans.py`
(terminator and `GO TO`-exit plans), and `_explanations.py` (`REFUSAL_EXPLANATIONS`
for `lu mock explain`), all re-exported from `lucille.mock.analysis.refusal`.

## Whole-program checks (`_gates.py`)

| Check | Code(s) | Trigger & Scoping |
|---|---|---|
| `check_source_format` | `UNSUPPORTED_SOURCE_FORMAT` | Raw source (before copybook expansion) is free-format per `detect_fixed_format` (splicer normalizes cols 8–72). Checked after parse so unparseable text still reports `PARSE_ERROR`. |
| `check_whole_program` / `_scoped` | `PARSE_ERROR`, `PARSE_WARNING` | Parse failure or any warning (dropped AST content). Ignored benign warnings: active-at-EOF `REPLACE` and tolerated missing `.` after `PROGRAM-ID` (fixed by `splicer.headers.terminate_program_id`). `_scoped` (`run`/`lint`/`export`/`debug`) holds back warnings with a line (`_WARNING_LINE_RE`) proven strictly inside one paragraph (`_paragraph_owning_line`, vetoed by `_has_unaccounted_label`) and waives them if outside `union_executed_paragraphs` (which iterates `_expand_union_fallthrough_step` over `_section_members_map` and `_entry_case_seeds`). |
| `check_whole_program` (`_check_unsupported_control_flow`) | `UNSUPPORTED_NESTED_PROGRAM`, `UNSUPPORTED_DECLARATIVES`, `UNSUPPORTED_ALTER`, `UNSUPPORTED_PHANTOM_PARAGRAPH` | OO `CLASS-ID` units (`_has_class_unit`; nested/stacked `PROGRAM-ID`s are detached and accepted); delegates to `_check_declaratives` (`declaratives.unsupported_use`, plus legacy `"DECLARATIVES"` paragraph / bare `UseStatement` fallbacks), `_check_alter` (`alter.alter_problem`), and `_check_phantom_paragraphs` (exact phantom names `END-ADD`/`END-SUBTRACT`/`END-MULTIPLY`/`END-DIVIDE`/`END-COMPUTE`). |
| `check_expansion_warnings` | `EXPANSION_WARNING` | Only `CopybookExpansion.statistics.warnings` containing `"Lossy decode of"` (U+FFFD substituted). Advisory copybook lint warnings do not refuse. |
| `check_unresolved_copybooks` / `_scoped` | `UNRESOLVED_COPYBOOK` | Textual re-lex (`CobolLexer(free_form=True)`) finds `TokenType.COPY` (an unresolved `COPY` leaves zero AST trace). `_scoped` waives single-line procedural `COPY MEMBER.` owning its line (`_copy_own_line_span`) when unreached, commenting the line out in `run_static_checks`. |
| `check_nested_exec` | `NESTED_EXEC`, `UNSPLICEABLE_EXEC`, `UNSUPPORTED_SQL_WHENEVER` | Program-wide (ignores reachability, since `cobc` cannot compile raw `EXEC`): nested `EXEC` with `span is None`; top-level `EXEC` with `unspliceable_reason`; unreadable `EXEC SQL WHENEVER`. |
| `check_linkage_layout` | `UNSUPPORTED_LINKAGE_LAYOUT`, `UNSUPPORTED_LINKAGE_ADDRESSING` | Unneutralizable `LINKAGE SECTION` (`CHAINING`, unterminated `USING`/`RETURNING`, `LINKAGE` not last DATA section, header verification failure); unrewritable multi-line target `SET ADDRESS OF <folded item>`. |
| `check_cics_eib_layout` / `_scoped` | `UNSUPPORTED_CICS_MACRO`, `UNSUPPORTED_CICS_DFHCOMMAREA` | After `expand_dfhresp` and masking `EXEC` blocks + literals (`_mask_exec_blocks`), remaining `DFHRESP(...)`/`DFHVALUE(...)` refuses `UNSUPPORTED_CICS_MACRO`. `_scoped` waives single-line procedural calls outside `union_executed_paragraphs` (`label_scan_to_line=True`) by overwriting columns with `-1` (`CICS_MACRO_PLACEHOLDER`). Undeclared `DFHCOMMAREA` is never scoped. |
| `check_mock_body_line_length` | line-length refusal | Checks mock bodies, `ROWS`, `TERMINAL`, `MOVE` (case + hook steps), and `EXPECT` lines against `cobc -free`'s 512-byte limit. |
| `check_clause_bodies` | `UNLIFTABLE_CLAUSE_BODY` | Program-wide over mocked `READ`/`RETURN`/`WRITE`/`REWRITE`/`DELETE`/`START`/`CALL` (skipping `is_real`/`real_file` directives, including `before_all_mocks`) whose clause bodies cannot be lifted. |

## Per-case checks (`check_test_case` / `_TestCaseGate`)

`check_test_case` executes `_TestCaseGate` steps in order: `reach`,
`match_flow_mocks`, `check_reached_sites`, `check_unreached_sites`,
`check_unmatched`, `check_verifications`, `check_file_status`, `check_captures`,
`check_cics_condition`. Accepts `checked_shared_out` so aliased
`BEFORE-EACH`/`BEFORE-ALL` directives run whole-program checks once per suite.

### Matching rules (`directive_matches_site` & `matching_directives`)

1. `site.category is not directive.category` -> never matches (keeps quoted
   `CALL` and bare `DYNCALL` strictly disjoint).
2. `EXEC_CATEGORIES` (`SQL`/`CICS`/`DLI`):
   - `directive.real_sql` and `directive.real_cics` match by exact normalized
     text, and an explicit `MOCK SQL`/`MOCK CICS` overrides them in
     `matching_directives`.
   - Regular `MOCK` directives prefix-match `site.match_text` after
     `_exec_match_form` (collapsing whitespace around `. , ( ) :`) with a word
     boundary (`_exec_prefix_matches`: `"FETCH C1"` never matches `"FETCH C10"`,
     `"READ"` never matches `"READQ TS"`, `"GN"` never matches `"GNP"`).
3. `MockCategory.CALL`: exact case-sensitive match (`directive.key in site.keys`).
4. File ops, `ACCEPT`, `DYNCALL`: `directive.key.upper() in site.keys`.

### Per-site and post-loop refusals

| Condition | Code | Notes |
|---|---|---|
| `category is None` (`dynamic CALL`, `SORT/MERGE`, `INVOKE`, `CHAIN`, `communication`, `STOP literal`, `unsupported statement`) | `DYNAMIC_CALL`, `UNSUPPORTED_SORT_MERGE`, `_UNSUPPORTED_SITE_CODES` | `CANCEL` is covered when every name in `site.keys` has a matching `CALL`/`DYNCALL` mock (marking those directives matched), else `UNMOCKED_CANCEL`. |
| 0 directives match (non-`opt_in` site) | `UNMOCKED_CALL` / `_FILE_OP` / `_SQL` / `_CICS` / `_DLI` / `_CONSOLE_ACCEPT` / `_REPORT_WRITER` | Carries `suggested_fix` rendered by `suggest_fix` (`dsl.generator.directive_snippet`). `DYNCALL` uses `UNMOCKED_CALL`; `SORT`/`MERGE`/`RELEASE`/`RETURN` use `UNMOCKED_FILE_OP`. |
| 2+ directives match one site | `AMBIGUOUS_MOCK` | Except one directive per file of multi-file `OPEN`/`CLOSE` or per report of `INITIATE`/`TERMINATE` (`per_file_matches`). |
| 1 match, `site.nested and site.span is None` (not `_all_pass_through`) | `UNSUPPORTED_NESTED_MOCK_TARGET` | Unvalidated nested span could swallow block terminators; skipped for `USE REAL FILE` pass-throughs. |
| 1 match, `not site.nested and site.unspliceable_reason` (not `_all_pass_through`) | `UNSUPPORTED_MOCK_TARGET_LAYOUT` | Statement does not own its line(s) (code ending a prior sentence on the line is preserved via `span_lead`); skipped for `USE REAL FILE` pass-throughs since nothing is spliced. |
| `CAPTURE ARG <n>` exceeds `len(using_parameters)` or arg `n` is `OMITTED` | `CAPTURE_ARG_OUT_OF_RANGE` | Checked against **all** matching sites program-wide. |
| Unused directive in `case.mocks` | `UNMATCHED_MOCK` or `UNMOCKABLE_ACCEPT_SOURCE` | `MOCK ACCEPT` naming a non-promoted system register (`surface.non_interactive_accepts`) reports `UNMOCKABLE_ACCEPT_SOURCE`. |
| `VERIFY` with no matching `(category, key)` mock | `VERIFY_WITHOUT_MOCK` | Prevents referencing undeclared tally counters. |
| `FILE-STATUS IS` on file without `FILE STATUS`, *elif* `MOCK READ`/`RETURN ... ROWS` with no `TERMINAL` and no `FILE STATUS` (unless every matched site has liftable `AT END`, `_at_end_ends_rows`) | `UNRESOLVED_FILE_STATUS_TARGET` | Single `if`/`elif` avoids duplicate refusals on the same directive. |
| Dynamic `EXEC CICS HANDLE CONDITION` / `HANDLE AID` without local dominance | `UNSUPPORTED_CICS_CONDITION` | Checked via `cics_handle`. |

**Program-wide re-check (`check_unreached_sites`):** Because
`splicer.orchestrator.splice_program` splices every matching site in
`surface.boundary_sites` without reachability filtering (even inside flow-mocked
bodies), `check_test_case` re-checks `AMBIGUOUS_MOCK`,
`UNSUPPORTED_NESTED_MOCK_TARGET`, `UNSUPPORTED_MOCK_TARGET_LAYOUT`, and
`CAPTURE_ARG_OUT_OF_RANGE` against all remaining unfiltered sites.

## Reachability BFS & `GO TO` fall-through (`_reachability.py`)

`_reachable_paragraphs` runs a self-contained BFS (cached thread-safely per AST
via `_per_program`, using AST `__dict__` / `WeakKeyDictionary`):
- **Edges:** `PERFORM` (paragraph, `SECTION`, or `THRU`), `GO TO` (every target
  in `target_paragraphs`, including `DEPENDING ON`), `SORT`/`MERGE`
  `INPUT`/`OUTPUT PROCEDURE [THRU]`, `XML PARSE` `PROCESSING PROCEDURE [THRU]`,
  `DECLARATIVES` `USE` sections for reached file ops, and `EXEC CICS` `HANDLE`
  / `HANDLE AID` labels. `CALL` is a leaf.
- **Name resolution:** Resolves via `lucille.cobol.api.ProcedureIndex`
  (`_FlowTargets.names`) after `qualify_shared_paragraphs`. Missing in-program
  targets refuse `UNRESOLVED_FLOW_TARGET`; missing driver seeds refuse
  `UNKNOWN_PARAGRAPH`. Leading code before a `SECTION`'s first paragraph is
  keyed per section (`_NAMELESS_KEY_PREFIX` + section name) during traversal and
  formatted via `_where`.
- **Ambiguous duplicates:** `duplicated_paragraph_names` refuses
  `AMBIGUOUS_PARAGRAPH` when a paragraph is defined twice in one section (or
  outside any) and reached. Inert duplicates (bodies holding only `EXIT` /
  `CONTINUE`, `_inert_body`) are ignored unless named by a `PERFORM`/`THRU`/
  `GO TO` or opening a jumped-to section (`_named_paragraphs`), though
  `duplicated_paragraph_names(program, every=True)` still refuses them as a
  case's driver `PERFORM` target.
- **`PERFORM THRU`:** `_source_ordered_paragraphs` requires strictly increasing
  line numbers (else `UNSUPPORTED_PERFORM_THRU`). `_expand_thru_range` tolerates
  phantom `"."` paragraphs, accepts `SECTION` endpoints for in-program ranges,
  and refuses `SECTION` endpoints on the test case's own driver `THRU`.
- **Flow-mocked names:** Passed as `skip_traversal`: marked reached but never
  traversed into. Refuses `UNSUPPORTED_FLOW_MOCK_TARGET` if a flow mock targets
  the case's own `PERFORM` entry point.

### Fall-through closure, stops & warnings

1. **Fall-through closure (`_walk_fallthrough_from`):** Walks source order
   forward from every reached `GO TO` target until `_falls_through` returns
   False, feeding fallen-into paragraphs back into the BFS to a fixpoint.
2. **Fall-through boundary warning:** Sites reached only via the closure
   (`reachable - direct`, via `direct_out`) emit `FALLTHROUGH_BOUNDARY` warning
   (when `warnings_out`/`traps_out` are supplied) and receive a runtime
   `build_unmocked_trap` instead of refusing upfront; `BEFORE-EACH`/`BEFORE-ALL`
   mocks matched only via closure warn `FALLTHROUGH_ONLY_MOCK`. `CANCEL`,
   unresolved dynamic `CALL`, unsupported statements, and unspliceable sites
   still refuse.
3. **Neutralized `GO TO` narrowing:** `neutralized_goto_targets` (from
   `find_goto_exit_plans`) removes fully neutralized `GO TO` edges and seeds
   from `_reachable_paragraphs` (`union_executed_paragraphs` stays un-narrowed).
4. **Section-end stop:** `_fallthrough_safe_sections` (split into
   `_section_ownership_maps` and `_collect_external_section_entries`) +
   `_paragraph_safe_section_map` stops fall-through walks at the end of a
   `SECTION` entered exclusively via `PERFORM <section>` (and not entered
   directly by a case seed). `_exposed_sections` drops any safe section whose
   first paragraph a walk reached from prior code and re-walks.
5. **Closed `PERFORM`-range stop (`_closed_perform_ranges`):** Collects flow
   references via `_collect_closed_range_refs` (`_collect_paragraph_procedure_refs`)
   and filters via `_is_closed_range_candidate` to stop walks originating inside
   an isolated `PERFORM A [THRU B]` range at `B`; dynamically drops the range
   and re-walks if an outside walk enters `A`. Ignores phantom `"."` paragraphs.

**Linear-time scaling:** `_fallthrough_flags` + `_first_non_fallthrough`
precompute fall-through stops once per program and `_go_to_fallthrough_targets`
breaks early on already-walked indices (comparing walk end indices when section
stops apply), keeping static checks linear in program size
(`tests/mock/unit/test_static_check_scaling.py`). `_section_member_modes`
(`_collect_section_entry_refs`, `_expand_all_thru_members`,
`_collect_section_mode_members`, `_classify_section_member`,
`_section_member_modes_fallback`) and `_plain_perform_edges_from`
(`_resolve_plain_target`, `_resolve_section_plain_members`,
`_enqueue_plain_targets`) feed terminator planning.

## Planning & Real-program modules

### Terminator & `GO TO`-exit plans (`refusal/_plans.py`)
- **`find_terminator_plans`:** Split into `_TerminatorProgram.build` (caches
  layout, `_section_member_modes`, neutralized `GO TO`s, per-case hazards via
  `hazards()` honoring section-end and closed-PERFORM-range stops),
  `_CaseChain.build` (plain-PERFORM chain + `_chain_problem`), and
  `_TerminatorPlanner` (`_SITE_CHECKS`, `_main_line_problem` -> `GO TO
  UT-PROGRAM-END` when `program_last_paragraph` exists and site is outside
  `DECLARATIVES`, `_last_resort` -> call-frame `RETURN` via `GOBACK`, using
  `_perform_frame_reach` via `_resolve_frame_range` and `_trace_precise_frame`).
  - `_return_problem` refuses the `IS RECURSIVE` + `CALL "LUCILLE-RUN-CASE"`
    call-frame fallback when `_has_local_storage` detects a `LOCAL-STORAGE
    SECTION` (a recursive `CALL` allocates a fresh `LOCAL-STORAGE` frame and
    discards it on `GOBACK`, breaking `.cut` setup/assertions).
- **`find_goto_exit_plans`:** Whole-program monotonic fixpoint loop (backed by
  `_GotoExitContext` and `_collect_exit_only_gotos`) replacing `GO TO <adjacent
  bare-EXIT paragraph>` (allowing phantom `"."` paragraphs in
  `_GotoExitContext.immediately_follows`, top-level only — section-scoped
  enclosing paragraphs declined) with `EXIT PARAGRAPH` all-or-nothing per
  target. Accepts precomputed `plans=` in `neutralized_goto_targets`.

### `flow_mocks.py` & `flow_probes.py`
- `flow_mocks.find_flow_mock_plans` (`_FlowMockPlanner`) validates `MOCK
  PARAGRAPH`/`MOCK SECTION` targets, refusing `UNRESOLVED_FLOW_MOCK_TARGET` or
  `UNSUPPORTED_FLOW_MOCK_TARGET` for unsafe entries, enclosing-section issues,
  any `THRU` range (including `SORT`/`MERGE`/`XML PARSE` procedures), qualified
  references to moved section members (`_qualified_reference_problem`,
  `_driver_qualified_problem`), or unsafe header lines. `resolved_flow_targets`
  feeds `skip_traversal`.
- `flow_probes.py` (`find_flow_probe_plans`, split into `_procedure_header_lines`,
  `_plan_branch_probe`, and `_plan_flow_probe`) plans branch reach probes
  (including `split_column` splits for same-line `IF`/`ELSE`/`WHEN` arms),
  refusing `UNRESOLVED_PROBE_TARGET` with `section_name_hint` when misqualified.

### `real_programs.py` & `USE REAL SQL` / `real_cics`
- `real_programs.py` backs `USE REAL CALL` in `engine/checks.py`:
  `collect_real_specs` (`REAL_SOURCE_NOT_FOUND`, `CONFLICTING_REAL_SOURCE`),
  `prepare_real_program` (`REAL_PROGRAM_ID_MISMATCH`; `LINKAGE` not
  neutralized), `check_real_program` (delegates per-site validation to
  `_check_real_site`, `_unsupported_site_reason`, and `_site_layout_reason`; all
  boundaries in the real callee must be mocked with no reachability narrowing;
  `STOP RUN` warns `REAL_PROGRAM_STOP_RUN`). `program_only_view` and
  `entry_program_view` split directives cleanly; dynamic `CALL`s mark `USE REAL
  CALL`s used.
- `engine/real_sql.py` (`expand_real_sql`) validates reachable `EXEC SQL` via
  `runtime.db2_sqlite.validate_db2_sql`, refusing `UNTRANSLATABLE_SQL` (unless
  overridden by `MOCK SQL`), `REAL_SQL_DDL_NOT_FOUND`,
  `REAL_SQL_SEED_NOT_FOUND`, `REAL_SQL_PATH_OUTSIDE_ROOT`,
  `REAL_SQL_DDL_UNSUPPORTED`, and `REAL_SQL_SEED_REFUSED`.
- `engine/checks.py` also checks harness `UT-*` name collisions
  (`HARNESS_NAME_COLLISION`, catalogued in `_explanations.py`).
