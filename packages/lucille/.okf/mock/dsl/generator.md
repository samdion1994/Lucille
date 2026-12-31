---
type: Module
title: DSL generator (scaffolder package)
description: Architecture of src/lucille/mock/dsl/generator/ and entry_parameters.py -- module layering, scaffold_cut placeholder and shared rules, directive_snippet, and domain helpers for files, SQL, CICS, MQ, DL/I, branch reach, and batch state stubs.
tags: [dsl, generator, scaffold, cics, ims, mq, files]
timestamp: 2026-12-23T00:00:00Z
---

# DSL generator (`dsl/generator/` & `entry_parameters.py`)

`src/lucille/mock/dsl/generator/` turns a `MockSurface` (and optionally a `FixtureBundle`)
into runnable starter `.cut` text via `scaffold_cut`. It emits text directly — there is no
round-trip `MockTestSuite -> .cut` serializer. For the bundle-driven path (`generate
--with-data`, `--fixtures`, `--rows`, `--placeholder`), see
[bundle-scaffold.md](bundle-scaffold.md).

## Contents

- [Module layout & layering](#module-layout--layering)
- [Shared & placeholder scaffolding (`scaffold.py`, `directives.py`)](#shared--placeholder-scaffolding-scaffoldpy-directivespy)
- [Entry parameters (`dsl/entry_parameters.py`)](#entry-parameters-dslentry_parameterspy)
- [File I/O replies & `AT END` / `INVALID KEY` (`files.py`)](#file-io-replies--at-end--invalid-key-filespy)
- [DL/I, MQ, CICS, and looped `CALL`/`ACCEPT` replies](#dli-mq-cics-and-looped-callaccept-replies)
- [Branch reach & output stubs (`branch_reach.py`, `cics_sent.py`, `state.py`)](#branch-reach--output-stubs-branch_reachpy-cics_sentpy-statepy)
- [See also](#see-also)

## Module layout & layering

`src/lucille/mock/dsl/generator/__init__.py` re-exports the package's public and test-used
names (`from lucille.mock.dsl.generator import scaffold_cut`, `directive_snippet`,
`ProgramContext`, `file_op_key`, `_bundle_rendered_value`, ...). Submodules are strictly
layered lowest-first (each imports only from modules above it):

| Module | Responsibility |
|---|---|
| `keys.py` | `split_read_files`, `split_open_files`, `open_site_key`, `read_site_key`, `file_op_key`, `_unique_prefix`, `_directive_header`, boundary key-set join & mismatch warnings |
| `_context.py` | `ProgramContext` (per-program facts: captures via `_capture_lines_by_key` / `_capture_line_for_arg` / `_unique_capture_target`, COMMAREA setup, dynamic targets, UNSTRING layouts, status-driven reads, `main_line_thru`, `thru_exit`, `dli_interfaces`, `dli_orders`), `CallCountOverride`, `MOCK_OUTCOME_FIELD` (`UT-MOCK-STATUS`) |
| `sql.py` | SQLCODE status lines, `_sql_output_layout`, `_is_looped_fetch`, `_sql_wants_rows` |
| `cics.py` | CICS/console-ACCEPT loop-end replies, `_cics_operand_roles`, `_cics_output_layout`, `receive_map_layout`, `_cics_resp_names` |
| `cics_sent.py` | `cics_sent_stub_lines` — `*> STUB EXPECT` lines for CICS outbound operands and uncounted task-ending commands |
| `mq.py` | `_mq_success_reply` (`CompCode` = 0, `Reason` = 0) |
| `rows.py` | `_bundle_rendered_value` (`MAX_TEXT_LITERAL` = 8,000), `_row_move_line(s)` (`OCCURS_SETUP_CAP` = 10), `_delimited_value`, `_record_length_move`, `_single_row_body` |
| `ims.py` | `dli_interfaces`, `dli_call_names`, `dli_arg_position`, `call_reply_count_known`, `_dli_success_reply`, `_dli_guard_end_status`, `_dli_end_lines_by_function`, `_call_loop_end_lines`, `_sentinel_reply`, `_without_loop_control` |
| `files.py` | `_read_body`, `_at_end_handling`, `_lifted_at_end_lines`, `_read_exhaustion_lines`, `_status_only_body`, `_merged_status_only_body`, `invalid_key_routes`, `route_through_invalid_key` |
| `directives.py` | Bundle-less placeholder directives: `_directive_for` (`_call_directive_for`, `_accept_directive_for`, `_exec_directive_for`), `_placeholder_body_for`, `directive_snippet` |
| `bundle.py` | Bundle-driven directives: `_bundle_directive_for`, `_bundle_directive_for_group`, `_dli_rows_directive` (`_dli_site_maps`, `_dli_grouped_rows`, `_dli_row_branch_lines`), `_sql_rows_directive`, `_bundle_mock_directives` |
| `counts.py` | `_render_expectation`, `_conditional_call_count_keys`, `_once_per_site_counts`, `_early_exit_read_keys` |
| `normalize.py` | Pre-scaffold bundle normalization passes (`_with_site_lines`, `_with_read_forms`, `_with_open_modes`, `_with_site_call_counts`, `_with_error_outcomes`, `_sql_statement_counts`, `_with_accept_keys`) |
| `branch_reach.py` | `branch_reach_lines` (`_arm_reach_checks`), `REACH_CHECK_MARK` (`*> reach check`) |
| `state.py` | `state_stub_lines` — batch WORKING-STORAGE result stubs |
| `scaffold.py` | `scaffold_cut`, `_scaffold_placeholder`, `_scaffold_with_bundle`, `_first_paragraph`, `_entry_parameter_lines`, `_entry_copy_lines`, `_uncounted_output_lines` |

> **Monkeypatching note**: tests patching generator helpers must patch the defining
> submodule (e.g. `generator.files.lift_clause_bodies`, `generator.scaffold._first_paragraph`),
> not the `__init__.py` re-export.

## Shared & placeholder scaffolding (`scaffold.py`, `directives.py`)

`scaffold_cut(suite_name, surface: MockSurface, bundle=None, placeholder_keys=frozenset(), ...)`
runs `_scaffold_placeholder` when `bundle is None`:

- **Paragraph grouping & reachability**: creates one `TESTCASE` per named paragraph with at
  least one usable site (`site.category is not None` and, if nested, a validated `span`).
  Unnamed boundaries before the first paragraph header are listed as a `*>` comment under
  `TESTSUITE` instead of emitting an invalid bare `PERFORM `. Each case mocks **all**
  boundaries reachable from its `PERFORM` (`_reachable_sites` via
  `ProgramContext.reachable_from`), falling back to the paragraph's own sites if
  reachability cannot be computed.
- **Duplicate & shared paragraph names**: skips any paragraph name defined twice within the
  same `SECTION` (`duplicated_paragraph_names(program, every=True)`) because `PERFORM` of
  it will not compile. A name shared across two `SECTION`s is qualified as `PERFORM X OF S`
  (`flow_targets.qualify_shared_paragraphs`, and `_qualify_entry` in `_scaffold_with_bundle`
  for bare scenario entries).
- **Whole main line (`ProgramContext.main_line_thru`)**: when a scenario enters the first
  paragraph and execution continues past it (no trailing terminator) and
  `find_terminator_plans` accepts all reached terminators, the case emits `PERFORM <first>
  THRU <last>` and computes mocks over the full range (unless the program also `PERFORM`s
  its terminator's paragraph or `engine/generate_suite.py`'s `_main_line_or_bare` detects
  that bare `PERFORM` produces fewer lint refusals).
- **`--per-paragraph` `THRU` exits**: uses `ProgramContext.thru_exit` when every `PERFORM
  X` in the program specifies the same `THRU` exit paragraph, preventing `GO TO X-EXIT`
  from falling through.
- **Directive keys (`keys.py`)**:
  - `EXEC` (`SQL`/`CICS`/`DLI`): shortest word-prefix of `site.match_text` unique on a
    whole-name boundary (`_unique_prefix`, `_exec_prefix_matches`). When one site's full
    text prefixes another (`SYNCPOINT` vs `SYNCPOINT ROLLBACK`), the shorter text is used
    for both so one `MOCK` answers both without `AMBIGUOUS_MOCK`.
  - `READ` / `OPEN`: qualified with access form (`NEXT`/`PREVIOUS`/`KEY [<alt>]`) or mode
    (`INPUT`/`OUTPUT`/`I-O`/`EXTEND`) only when the program uses multiple forms/modes for
    that file (`split_read_files`, `split_open_files`).
  - Multi-file `OPEN`/`CLOSE`: keyed via `file_op_key` on a file that also appears as a
    single-file site of the same verb (else `keys[0]`) so one directive covers both sites.
  - Sites with no captured key are skipped (`None` from `_directive_for`).
- **Placeholder bodies (`_placeholder_body_for` & `directive_snippet`)**:
  - `CALL`/`DYNCALL` -> `MOVE 0 TO RETURN-CODE` (plus `CompCode`/`Reason` = 0 for MQ;
    `MOVE SPACES TO <pcb>(11:2)` for DL/I); `SQL` -> `MOVE 0 TO SQLCODE`; `ACCEPT` ->
    `INITIALIZE <target>` (safe for numeric and alphanumeric items alike); `READ`/`RETURN`
    -> end-of-file placeholder (`_end_of_file_placeholder`: `AT END` exhaustion lines or
    `MOVE "10" TO <status>` for sequential `READ`s with `FILE STATUS` so loops terminate
    instead of timing out); other file-ops -> empty body.
  - `directive_snippet(site, surface, file_status_fields=...)` is the single source of
    truth shared by `_scaffold_placeholder`, `RefusalReason.suggested_fix`, `generate
    --fill` (`engine/generate_suite.py`'s `_fill_cut_file`), and `generate --real`.
- **Dynamic CALL dispatch (`_per_target_body`)**: wraps `MOCK CALL <identifier>` in
  `EVALUATE <identifier> WHEN "<pgm>" ... WHEN OTHER ... END-EVALUATE` when
  `ProgramContext.dynamic_targets` (from `DynamicCallAnalyzer`) yields 2–5
  (`_MAX_TARGET_BRANCHES`) unique targets; lists targets in a comment otherwise.
- **Synthesized argument captures**: emits `CAPTURE ARG <n> INTO UT-CAP-<key>-<n>` first in
  the mock body plus a `*> STUB EXPECT <target>` after `PERFORM` for every mirrorable
  argument that all sites of the key agree on (checked via `captures._site_argument`;
  quoted literals are never captured).
- **Row & literal caps (`rows.py`)**:
  - `MAX_TEXT_LITERAL` = 8,000 characters (staying under GnuCOBOL's 8,191 literal limit;
    `_delimited_value` budgets UNSTRING parts within the same cap).
  - `OCCURS_SETUP_CAP` = 10 per dimension (higher indices left at reset value with one
    comment naming the tables).
  - Ambiguous qualified names (`ProgramContext.reaches_one` false) emit a `*>` comment
    instead of a `MOVE`.
  - Suite and case names pass through `_quote_safe` (`"` -> `'`).
- **System copybooks**: `src/lucille/mock/copybooks/system/` ships `DFHAID` and `DFHBMSCA`,
  searched after user copybooks (`discovery.with_system_copybooks`).

## Entry parameters (`dsl/entry_parameters.py`)

Populates `PROCEDURE DIVISION USING` parameters for called subprograms:

- `add_entry_parameters` augments fixture bundles with generated values for subprogram
  linkage inputs via `fixture_generator`.
- `entry_parameter_fields(program_path, copybook_paths)` returns elementary `USING` fields
  in order (used by `jobstream/runner.py`'s `parm_moves` for `PARM=` setup).
- In `scaffold.py`, `_entry_parameter_lines` emits `MOVE` lines before `PERFORM` (emitting
  a `*>` comment for `POINTER` items, which reset to `NULL` automatically; `INDEX` items
  are skipped). For CICS programs, `ProgramContext.setup_lines` (`_commarea_setup_lines`)
  adds `MOVE LENGTH OF DFHCOMMAREA TO EIBCALEN` when an `IF EIBCALEN ... EXEC CICS ABEND`
  guard is detected; when `Scenario.entry_copies` is present, `_entry_copy_lines` emits
  `MOVE <record> TO DFHCOMMAREA(<start>:<length>)` after `EIBCALEN`.

## File I/O replies & `AT END` / `INVALID KEY` (`files.py`)

- **`AT END` handling (`_at_end_handling`)**:
  1. First queries `analysis/clause_bodies.py` (`lift_clause_bodies`, `_HEADERS`,
     `_LIFTABLE`, `_body_problem`, `scan_words`). When the splicer will re-run the `READ`'s
     own `AT END` clause after the mock, the exhaustion branch emits **only** the EOF
     status (`fixture.terminal` or `MOVE "10" TO UT-MOCK-STATUS`) plus a comment so the
     clause is not executed twice.
  2. Otherwise tries all-or-nothing AST replication (`_replicated_at_end_statements`: literal
     / figurative `MOVE`s and single-group `SET ... TO TRUE|FALSE`). If any statement is
     non-replicable, AST replication returns nothing.
  3. Falls back to verbatim source lifting (`_lifted_at_end_lines`, using `split_source_lines`
     and `_extract_at_end_imperative` over normalized lines outside quotes) with provenance
     comments naming source lines.
  4. If no `ProgramContext` or extraction fails, emits a non-hanging fallback loop-exit
     statement alongside a `*> TODO:` note.
- **Status-driven sequential reads**: `ProgramContext.status_read_eof` detects sequential
  `READ` files with `FILE STATUS` and no `AT END`/`INVALID KEY`, synthesizing `terminal =
  {<status>: "10"}` and `CallCountOverride(count=rows + 1, cascades=False)` when looped.
- **Keyed `READ` `INVALID KEY` routing (`invalid_key_routes`, `route_through_invalid_key`)**:
  branch scenarios targeting an arm behind a keyed `READ`'s `INVALID KEY` answer `"23"`
  with no record (preserving an existing `2x` fixture status like `"24"`, and skipping
  retry `INVALID KEY` clauses that jump back to the same or an earlier paragraph).

## DL/I, MQ, CICS, and looped `CALL`/`ACCEPT` replies

- **MQ (`mq.py`, `ims.py`)**: `_mq_success_reply` forces `MOVE 0` to `CompCode`/`Reason`
  (last two `USING` arguments) unless pinned by the scenario. Any `MQGET` inside an `UNTIL`
  loop gets `MOVE 2` / `MOVE 2033` gated on `IF <tally> > 1` (unconditional in
  placeholders) with `VERIFY ... 2 TIMES`.
- **DL/I (`ims.py`, `bundle.py`)**: `dli_interfaces` covers `CBLTDLI`, `CEETDLI`, and
  `ims_call_names` / `[wrappers.NAME] wraps = "dli"` (`ProgramContext.dli_orders`;
  `dli_call_names` and `dli_arg_position` map wrapper argument positions and fixed
  functions). `_dli_success_reply` appends `MOVE SPACES TO <pcb>(11:2)` after row data.
  Multi-fixture `CBLTDLI` mocks (`_dli_rows_directive`) dispatch on captured function code,
  `UT-PASSED-ARG-2` (PCB), and `UT-CALLING-PARAGRAPH` when one function/PCB is called from
  multiple paragraphs (e.g., priming + loop `GHN`, using `UT-SITE-TALLY > 1`). End-of-data
  replies (`_dli_guard_end_status`, `_dli_end_lines_by_function`) choose `GB` (`GN`/`GHN`),
  `GE` (`GU`/`GHU`/`GNP`/`GHNP`), `QC` (I/O PCB `GU`), or `QD` (I/O PCB `GN`), gating
  nested get loops by first-call order (`GN > 1`, `GNP > 2`), falling back to `*> TODO` on
  overlapping end replies (`_overlapping`) or incompatible layouts.
- **CICS (`cics.py`)**: `_cics_output_layout` strips input-only operands (`FROM`, `FILE`,
  `RIDFLD` on writes, `COMMAREA` on `RETURN`/`XCTL`, etc.); `receive_map_layout` trims
  unread `RECEIVE MAP ... INTO` fields (starting the body with `MOVE LOW-VALUES TO <INTO>`
  when trimmed); `_cics_resp_names` sets unpinned `RESP`/`RESP2` to `0`. Looped
  `READNEXT`/`READPREV`/`READQ` mocks emit `_cics_loop_end_lines` (`20` ENDFILE, `26`
  ITEMERR, `23` QZERO) gated on `<tally> > 1` (fallback non-hanging exit + `*> TODO` when
  heterogeneous).
- **Generic looped `CALL` & `ACCEPT` (`ims.py`, `cics.py`)**: `_sentinel_reply` finds
  loop-exit literals/level-88s on a `CALL`'s arguments (via `loops.flag_branch_comparisons`
  including `EVALUATE`) and emits a gated sentinel reply (`call_reply_count_known` fixes
  count = 2 for single looped site). `_without_loop_control` drops `VARYING`/`AFTER`/`UNTIL`
  control variables from `CALL` rows to prevent infinite loops. `_accept_loop_end_lines`
  terminates `ACCEPT` control-card loops via `loops.loop_exit_literal`.

## Branch reach & output stubs (`branch_reach.py`, `cics_sent.py`, `state.py`)

- **`branch_reach.py`**: emits `VERIFY BRANCH "<PARA>@<line>[:<col>]/<arm>" WAS TAKEN AT
  LEAST ONCE *> reach check` (`REACH_CHECK_MARK`) for verified reachable branch arms (via
  `_arm_reach_checks`), falling back to `VERIFY PARAGRAPH` if the arm's layout blocks a
  branch probe or sits inside a mocked clause (`flow_probes.boundary_clause_owner`). Added
  after duplicate-case deduplication so unreachable clones are still dropped. Under `run
  --record-expectations`, failed marked reach checks are demoted to `*> NOTE:`
  (`record_rewrite.demote_reach_checks`), and a recording run whose only failures were
  demoted exits OK.
- **`cics_sent.py`**: `cics_sent_stub_lines` appends uncounted CICS command comments
  (`RETURN`, `XCTL`) and `*> STUB EXPECT <field> -- sent by CICS "..."` for outbound
  operands (`FROM`, `<MAP>O`, `COMMAREA`, variable `TRANSID`/`PROGRAM`), up to
  `MAX_FIELDS_PER_GROUP` (40) per group (skipping duplicates, tables, `FILLER`, level 88).
- **`state.py` & `scaffold._uncounted_output_lines`**: `state_stub_lines` emits up to 12
  `*> STUB EXPECT` lines for batch WORKING-STORAGE targets written by arithmetic/`COMPUTE`/
  literal `MOVE` (listing every `GIVING`/target receiver, skipping tables, subscripts, and
  qualified receivers) plus `RETURN-CODE`. `_uncounted_output_lines` adds count comments
  for `WRITE`/`REWRITE`/`DELETE` mocks lacking a `VERIFY`.

## See also

- [bundle-scaffold.md](bundle-scaffold.md) — bundle-driven scaffolding, normalization, counts, and `--placeholder`
- [model-and-parser.md](model-and-parser.md) — `MockTestSuite`, `pictures.py`, `stub_expectations.py`
- [real-and-screens.md](real-and-screens.md) — `module_suite.py`, `real_branches.py`, `real_file_suite.py`
- [../analysis.md](../analysis.md) — `MockSurface`, `exact_counts`, `loops`, `row_stops`, `flow_probes`
