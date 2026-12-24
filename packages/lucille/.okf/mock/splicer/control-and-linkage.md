---
type: Module
title: Splicer Control and Linkage
description: ENTRY/LINKAGE neutralization, SET ADDRESS OF handling on folded items, terminator neutralization (Approach B, main-line end, call-frame RETURN, CICS terminators), GO TO exit-paragraph simplification, and per-case WORKING-STORAGE/FILE/LOCAL-STORAGE reset.
tags: [splicer, linkage, terminators, goto-exit, reset]
timestamp: 2026-12-19T00:00:00Z
---

# Splicer Control and Linkage

Control-flow neutralization and per-case memory reset in `src/lucille/mock/splicer/`: `linkage.py` and `reset.py`, paired with `analysis/linkage.py` and `analysis/refusal/` (terminator and `GO TO`-exit planning).

## Contents

- [ENTRY and LINKAGE neutralization](#entry-and-linkage-neutralization)
- [SET ADDRESS OF on folded items](#set-address-of-on-folded-items)
- [Terminator neutralization](#terminator-neutralization)
- [GO TO exit-paragraph simplification](#go-to-exit-paragraph-simplification)
- [Per-case storage reset](#per-case-storage-reset)
- [See also](#see-also)

## ENTRY and LINKAGE neutralization

The test driver `PERFORM`s the program's paragraphs inside one compilation unit instead of `CALL`ing the program or an `ENTRY '<name>' USING ...` (such as IMS `ENTRY 'DLITCBL'` or CICS `DFHCOMMAREA`). Without neutralization, LINKAGE SECTION storage is unbound and dereferencing it causes SIGSEGV (exit 139).

- **Detection & guardrails**: `analysis.linkage.linkage_plan(program)` returns a plan whenever LINKAGE SECTION is non-empty (`ENTRY` statements are optional). `refusal.check_linkage_layout(program, lines)` refuses `UNSUPPORTED_LINKAGE_LAYOUT` unless:
  1. The default `PROCEDURE DIVISION` header is delimitable (`procedure_header_clause_spans`: no `CHAINING`, and a closing period exists after any `USING`/`RETURNING` list of any length).
  2. `LINKAGE SECTION` is the last DATA DIVISION section (so folding cannot absorb another section).
  3. The computed header line textually verifies as `LINKAGE SECTION`.
- **Line-preserving transform (`splicer.linkage.neutralize`)**:
  - Comments out every `ENTRY` statement span (`statement_span`, unioned with each `ENTRY` line so consecutive `ENTRY`s do not swallow each other) and the `LINKAGE SECTION.` header line via `_source_edits.comment_and_replace(..., replacement=[])`.
  - Blanks any default-entry `PROCEDURE DIVISION USING ... [RETURNING ...]` clause across all wrapped lines up to its closing period via width-preserving `replace_columns`.
  - Because zero lines are inserted or removed, `neutralize` runs safely early (right after `normalize_fixed_format`) without shifting any AST line numbers. With the header gone, GnuCOBOL folds the LINKAGE items directly into WORKING-STORAGE.
- **Reset & snapshot**: promoted items still sit in the AST's LINKAGE section, so `reset_move_lines` does not walk them. `linkage.extra_reset_lines(plan, decimal_comma=...)` reuses `reset.reset_lines_for_items` and localizes `MOVE` literals via `_decimal.localize_move_line` when `DECIMAL-POINT IS COMMA` is active to reset them before every case (and `splicer/snapshot.py` snapshots them after `BEFORE-ALL`).

## SET ADDRESS OF on folded items

Once folded into WORKING-STORAGE, LINKAGE items have real storage — making `SET ADDRESS OF <folded-item> TO <ptr>` a GnuCOBOL compile error (`not BASED or a LINKAGE item`). Marking everything `BASED` would reintroduce NULL-pointer SIGSEGV for pointers that come from mocked `CALL`s (e.g. IMS `CBLTDLI` / `UIBPCBAL`).

`analysis.linkage.address_of_sites(lines, plan)` detects occurrences **textually** by tokenizing the whole source (skipping literals and `*>` comments) because `lucille.cobol`'s `SetStatement` drops target-side `ADDRESS OF`. Walking backward from `ADDRESS OF <folded-item>` classifies per statement:

- **Receiving side (`SET ... ADDRESS OF X TO ...`)**: rewritten unless kept as a real rebind below. Multi-line splits (`SET ADDRESS OF` / `LK-ITEM TO P`) blank earlier words (`AddressOfSite.blanked`) and write `UT-ADDR-SINK` on the item's line; splits with fewer than 12 columns of room refuse `UNSUPPORTED_LINKAGE_ADDRESSING`.
- **Value side / `CALL` / `EXEC`**: `SET ptr TO ADDRESS OF X`, `CALL ... USING ADDRESS OF X`, and `EXEC ... END-EXEC` operands are legal on WORKING-STORAGE items (or replaced wholesale) and are left untouched.

Two strategies handle receiving sites:

1. **Real rebinds (`analysis.linkage.rebindable_sites` + `splicer.linkage.mark_based`)**: kept as live rebinds when the sending operand is `ADDRESS OF <item>`, or a pointer written exclusively by `SET <ptr> TO ADDRESS OF ...` (and, when `cics_sets=True` in CICS session wire mode, pointers filled by `EXEC CICS SET(...)` and tested against `NULL`). `mark_based` inserts `BASED` after the item name on its 01/77 declaration line (no line shift), records `LinkagePlan.rebindings`, allocates `UT-LKB-nnn PIC X(n)` backing storage (`snapshot._max_bytes`) via `extra_working_storage`, and resets the pointer back to that storage *before* folded-item resets so a prior case's alias is never overwritten (`BEFORE-ALL` snapshots save/restore its address via `SET` ahead of data).
2. **Redirect to sink (`splicer.linkage.redirect_address_of`)**: every other receiving site (pointers from mocked `CALL`/`EXEC`, `NULL`, `MOVE`-touched, qualified/subscripted) overwrites `ADDRESS OF <item>` with `DISCARD_POINTER` (`UT-ADDR-SINK`, space-padded via width-preserving `replace_columns`). `UT-ADDR-SINK` is declared via `extra_working_storage_lines` only when needed. Each redirected 01/77 item (`LinkagePlan.unbound`) gets `MOVE LOW-VALUES` via `unbound_reset_lines` after its ordinary reset so control-block pointer-chain walks (e.g. z/OS TIOT loops) terminate cleanly instead of spinning on spaces.

## Terminator neutralization

`refusal.find_terminator_plans` plans every reachable `STOP RUN`, `GOBACK`, `EXIT PROGRAM`, and `EXEC CICS RETURN`/`XCTL`/`ABEND` (`mock_surface.is_terminator_site`). Neutralization picks the lightest safe `TerminatorPlan.exit_kind` in priority order:

### 1. Approach B — flag propagation (`PARAGRAPH` / `SECTION`)

Used when the terminator's paragraph and every intermediate paragraph back to the case's `perform_target` are reached exclusively via plain, unconditional, single-shot `PERFORM` edges (`_plain_perform_edges_from`, excluding `UNTIL`/`VARYING`/`TIMES` where `EXIT PARAGRAPH` only leaves one iteration; out-of-line `PERFORM para VARYING` is guarded by `PARSE_WARNING`), never a `GO TO` target (`_go_to_targets`), and for `SECTION` members entered in one consistent mode (`_section_member_modes`):

- **Terminator replacement** (`injector.build_terminator_neutralization`): `MOVE "Y" TO UT-EARLY-EXIT` + `EXIT PARAGRAPH` (or `EXIT SECTION` when entered via `PERFORM <section-name>`).
- **Chain checks** (`injector.build_chain_check`, via `_source_edits.insert_lines_after`): inserts `IF UT-EARLY-EXIT = "Y" EXIT PARAGRAPH|SECTION END-IF` immediately after each intermediate chain `PERFORM` (`chain_exit_kinds` uses `EXIT SECTION` for a chain `PERFORM` inside a section's first paragraph). Nested chain `PERFORM`s inside `IF`/`EVALUATE`/inline loops use `nested_statement_span` (`TerminatorPlan.chain_spans`); an unspliceable nested chain `PERFORM` refuses `UNSUPPORTED_TERMINATOR_LAYOUT`.
- **Driver**: `UT-EARLY-EXIT` is reset to `"N"` at each case start; no paragraph restructuring is needed.
- **Test/hook `PERFORM X THRU Y`**: `_plans._thru_tail_problem` refuses unless every paragraph after `X` in the THRU range is exit-only (`X-EXIT. EXIT.`) or a phantom `"."`.

### 2. Main-line end (`PROGRAM`)

When a case `PERFORM`s `THRU` the program's last paragraph (`refusal.program_last_paragraph`) and chain rules refuse, a terminator becomes `MOVE "Y" TO UT-EARLY-EXIT` + `GO TO UT-PROGRAM-END` (`refusal.PROGRAM_END_PARAGRAPH`) provided no in-program `PERFORM`, THRU range, section `PERFORM`, or `SORT`/`MERGE`/`XML` procedure can reach its paragraph (`_perform_frame_reach`, falling back to `_reachable_paragraphs` if `EXEC SQL`/`CICS` is present). The driver runs `PERFORM ... THRU UT-PROGRAM-END` (`build_driver(program_end=...)`), and `insertion._insert_end_of_program_trap` places `UT-PROGRAM-END. EXIT.` right after the last paragraph.

### 3. Call-frame fallback (`RETURN`)

Last resort when neither Approach B nor `PROGRAM` fits (e.g. `GO TO` target, `PERFORM THRU`/`TIMES`/`VARYING`, mixed-mode section member, conflicting exit kinds across cases):

- The driver runs every case inside `CALL "LUCILLE-RUN-CASE"` (`driver.CALL_FRAME_ENTRY` / `call_frame_lines` appends `UT-RUN-CASE` with `ENTRY "LUCILLE-RUN-CASE"`, `EVALUATE UT-CURRENT-CASE`, and `GOBACK`), and `insertion.mark_recursive` adds `IS RECURSIVE` to `PROGRAM-ID`.
- The terminator becomes `MOVE "Y" TO UT-EARLY-EXIT` + `GOBACK`, unwinding any depth of open `PERFORM` frames cleanly per GnuCOBOL's per-`CALL` PERFORM stack.
- Refused (`_plans._return_problem`) only when reachable from an `XML PARSE` procedure (`_perform_frame_reach(procedures_only=True)`), unspliceable on its line, or reachable from a hook `PERFORM` (hooks run outside the frame). Leaving a `SORT`/`MERGE` procedure is allowed (GnuCOBOL ends the active sort on return).

### EXEC CICS terminators and `RETURNING`/`GIVING`

- **`EXEC CICS RETURN`/`XCTL`/`ABEND`** (`CICS_TERMINATOR_COMMANDS`): stay mockable CICS sites, planned like `GOBACK` (supporting `PARAGRAPH`/`SECTION`, `PROGRAM`, and `RETURN`). `injector.build_cics_terminator_exit` appends the exit after `END-EVALUATE` so the mock body runs first. With `RESP(field)` or `NOHANDLE` (`resp_field = "EIBRESP"`), the field is preset to `0` and the exit is guarded by `IF <resp_field> = 0` so simulated failures return control.
- **`STOP RUN`/`GOBACK RETURNING|GIVING n`**: prepends `MOVE n TO RETURN-CODE` (`TerminatorPlan.return_code`); non-integer/multi-word operands refuse `UNSUPPORTED_TERMINATOR_LAYOUT`.

## GO TO exit-paragraph simplification

`refusal.find_goto_exit_plans(program, scope_map, lines)` is a whole-program, fail-safe optimization (declining is always safe) for the `IF cond GO TO MAIN-EXIT END-IF ... MAIN-EXIT. EXIT.` idiom:

- Splices the `GO TO` itself at its call site into `EXIT PARAGRAPH` (`injector.build_goto_exit_replacement`; no `UT-EARLY-EXIT` flag, no chain checks).
- **Preconditions**: target paragraph body is a single bare `EXIT.` (`_is_exit_only_paragraph`); enclosing paragraph is top-level (SECTION-scoped paragraphs are declined so cleanup paragraphs after the exit are never skipped), not in `_go_to_targets`/`_go_to_fallthrough_targets`, immediately precedes the exit paragraph in source order, and is not the end of any in-program `PERFORM` or `SORT`/`MERGE`/`XML` range (`_in_program_range_ends`, preventing hiding forgotten-`THRU` bugs; `.cut`/hook `PERFORM` without `THRU` is deliberately allowed).
- **All-or-nothing per target**: every `GO TO` naming the exit paragraph (including computed/multi-target `GO TO` scanned by `_go_statement_raw_targets`) must be eligible, or the target is declined.
- **Span safety**: nested `GO TO`s use `source_map.nested_statement_span` (not `statement_span`, which would swallow an enclosing `END-IF`). `GotoExitPlan.span` is precomputed and applied verbatim by `orchestrator.splice_program`.
- `find_terminator_plans` removes fully neutralized `GotoExitPlan` targets from `_go_to_targets` before deriving `_go_to_fallthrough_targets`, unlocking Approach B chains behind this idiom.

## Per-case storage reset

Because one compiled binary serves the entire suite, `splicer/reset.py` generates `UT-RESET-WORKING-STORAGE` (called at the top of every `UT-TESTCASE-NNN`) covering top-level (`01`/`77`) items in `WORKING-STORAGE`, `LOCAL-STORAGE`, and `FILE SECTION` (first record of each FD), plus neutralized LINKAGE items via `reset_lines_for_items(items)`.

### Reset rules (`_elementary_reset` and group handling)

| Item shape | Generated reset | Rationale |
|---|---|---|
| Elementary with `VALUE` | `MOVE <value> TO <target>` | Restores initial value (routed through `reset.cobol_literal` to ensure even quote runs for embedded `"` like `DFHAID`'s `DFHTRIG`, handling `ALL <lit>`). |
| Elementary numeric/numeric-edited `DISPLAY`, non-numeric/`ZERO` `VALUE` (`PIC ZZ,ZZ9.99 VALUE SPACES`) | `MOVE <value> TO <target>(1:)` | `cobc` rejects moving `SPACES`/alphanumeric literals to numeric items; ref-mod byte move matches `VALUE`. |
| Elementary alphanumeric/national-edited with `VALUE` (`PIC XX/XX/XX VALUE "12/31/99"`) | `MOVE <value> TO <target>(1:)` | Prevents `MOVE` from re-applying the editing mask (`reset.is_text_edited`). |
| Elementary `JUSTIFIED` with quoted-literal `VALUE` | `MOVE "<right-padded>" TO <target>` | `VALUE` ignores `JUSTIFIED` while `MOVE` (and GnuCOBOL 3.1 `WS-J(1:)`) right-justifies; padding to full size preserves exact bytes. |
| Elementary, no `VALUE`, numeric/numeric-edited PIC | `MOVE 0 TO <target>` | `_is_numeric` checks `_ALPHA_CATEGORY_CHARS` (`X`/`A`/`N`/`G`) first so mixed PICs (`PIC X(2)9(4)`) stay alphanumeric; otherwise `9 V P Z * $ + -` are numeric. |
| Elementary, no `VALUE`, alphanumeric PIC | `MOVE SPACES TO <target>` | Deterministic default. |
| Elementary, no PIC, `POINTER`/`PROCEDURE-POINTER`/`FUNCTION-POINTER`/`PROGRAM-POINTER` | `SET <target> TO NULL` | Pointers only accept `SET`. |
| Elementary, no PIC, `COMP-1`/`-2` or `BINARY-CHAR`/`-SHORT`/`-LONG`/`-DOUBLE`/`BINARY-C-LONG`/`FLOAT-SHORT`/`-LONG`/`-EXTENDED` (`_PICLESS_NUMERIC_USAGES`) | `MOVE 0 TO <target>` | Picture-less numeric usages reject `MOVE SPACES`. |
| Elementary, no PIC, `USAGE INDEX` | Saved/restored via `SET` (see below) | Accepts neither `MOVE 0` nor `MOVE SPACES`; table-nested or duplicate-named items report in `unreset_items`. |
| Elementary, no PIC, unrecognized `USAGE` | *(skipped, fail-safe)* | Reported by `unreset_items` as a run/lint note. |
| Group, no `VALUE` | `INITIALIZE <target>` (+ modifiers/child restores below) | Zeros numeric children and space-fills alphanumeric children. |
| Top-level `REDEFINES` | *(skipped unless strictly wider)* | Shares base storage. Strictly wider top-level `REDEFINES` (`len(B) > len(A)`, `_wider_redefines_by_base`) are emitted *before* the base item to clear tail bytes while letting base `VALUE`s win. |

### Group, table, FILLER, and index details

- **`DECIMAL-POINT IS COMMA`**: when `decimal_point_is_comma(program)` is true, `reset_move_lines` passes every line through `lucille.mock._decimal.localize_move_line` so decimal `VALUE`s emit commas.
- **`_is_group` invariant**: counts only children carrying a `level` attribute (`lucille.cobol` mixes clause nodes like `PictureClause` into `children`).
- **Child `VALUE` restoration (`_child_value_restores`)**: recursively restores every named child's `VALUE` using full enclosing named-group qualification (`REC-FLAG OF HDR OF OUT-REC`, skipping `FILLER` levels). If two identical child names exist under the same group (`_has_ambiguous_value_child`), falls back to `INITIALIZE <group> [WITH FILLER] ALL TO VALUE THEN TO DEFAULT`.
- **`OCCURS` with `VALUE` & `FILLER` `VALUE`/padding**: groups with `VALUE` under an `OCCURS` (`_has_occurs_value`) use `INITIALIZE <group> ALL TO VALUE THEN TO DEFAULT`; groups with any `FILLER` `VALUE` (`_has_filler_value`) add `WITH FILLER`; groups with `VALUE`-less `FILLER` padding (`_has_filler`) add `WITH FILLER` to their plain `INITIALIZE` so padding bytes cannot leak.
- **`OCCURS DEPENDING ON` (ODO)**: `_odo_counter_lines` brackets the group's reset with `MOVE <max> TO <qualified-counter>` before and the counter's own reset after (on the `ALL TO VALUE` path, uses plain `INITIALIZE`, restore `<max>`, then `INITIALIZE ... ALL TO VALUE`, because an internal ODO counter drops to `0` mid-statement). When an internal ODO counter declares its own `VALUE` clause (< max) alongside a `VALUE`-bearing ODO table, `_internal_odo_loop_resets` (`_internal_value_odo_tables`) follows with a `PERFORM VARYING UT-RST-IDX` loop at `<max>` so occurrences `(VALUE+1)..max` keep their `VALUE`s before restoring the counter (`needs_reset_index` includes these groups).
- **`01 FILLER` transparency & ambiguous top-level names**: `reset_targets` expands `01 FILLER` groups into their named children and qualifies ambiguous 01/77 groups through uniquely qualified children (`_name_index` / `_unique_reference`; unqualifiable elementary duplicates are skipped). Bounded named `OCCURS` tables directly under `01 FILLER` or ambiguous top-level groups (`_nested_occurs_items`) are reset via `PERFORM VARYING UT-RST-IDX` (`_table_loop_reset`, bracketing ODO via `_odo_bracket_for_clauses`; `driver._reset_index_ws` declares `01 UT-RST-IDX PIC 9(9) VALUE 0.` when `needs_reset_index` is true). Unresettable nested tables (`FILLER OCCURS`, unbounded, unresolvable ODO, `USAGE INDEX`) surface via `_unreset_nested_tables` in `unreset_items`.
- **`INDEXED BY` & `USAGE INDEX` items**: `reset.index_names` collects every `INDEXED BY` name (qualified through named ancestors if duplicated across tables) plus non-table unique `USAGE INDEX` data items. `index_working_storage_lines` declares `UT-IDX-SAVED` + `UT-IDX-SAVE-NNN USAGE INDEX`; `index_reset_lines` captures startup values on the first reset and restores them on every reset (wired through `engine/checks.py` for all four pipelines).

## See also

- [pipeline.md](pipeline.md) — orchestration passes and `_source_edits.py` primitives
- [driver-and-recording.md](driver-and-recording.md) — `BEFORE-ALL` snapshot interaction with reset, `UT-RST-IDX`, and call-frame driver
- [analysis.md](../analysis.md) — refusal gates for linkage, terminators, and `GO TO` exits
