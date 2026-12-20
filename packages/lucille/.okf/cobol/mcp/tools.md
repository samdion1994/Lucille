---
type: Module
title: MCP Core, Analysis & Navigation Tools
description: SDK-free CobolTools mixins (common, structure, brief, callers, impact, scope, overview, analysis, data), navigation.py, slicing.py, languages.py, tool_groups.py, prompts.py, hints.py, and shared tool invariants.
tags: [mcp, tools, cobol-tools, languages, prompts, hints]
timestamp: 2026-12-19T00:00:00Z
---

# MCP Core, Analysis & Navigation Tools

Tools answer questions rather than wrapping single subcommands: one call joins
analyzers and returns a capped payload (`limit`, default 50, max 500). See
[../mcp.md](../mcp.md) for the routing page and
[jcl-and-ops.md](jcl-and-ops.md) for JCL, claims, floorplan, and command tools.

## Shared tool base (`agent/tools/common.py`)

`BaseTools` owns `workspace`, `_relative()`, `_other_language_path()`, and
shared helpers: `_attempt()` (isolates an analyzer failure into an
`analyzer-failed` caveat costing only its section), `_notes()`, `_listed()`,
`_carry_parse_caveats()`, `_carry_index_caveats()`, `_coverage()`,
`_declared_elsewhere()`, `_reachability()`, `_flow()`, `_file_facts()`,
`_worth_showing()` (uses `lucille.cobol.models.walk.own_statements`).

## Structure, data & analysis tools

* **`read_source(file, line, before, after)` (`agent/tools/structure.py`):** streams
  numbered lines (`newline=""` matching `split_source_lines`, codec via
  `lucille.core.source_io.detect_file_encoding` -> `_source_lines`; EBCDIC /
  UTF-16 decoded whole), capped at `MAX_SOURCE_LINES` (200). Budget trims
  context, never `line`: keeps `line` + `after` first, then `before` (adds a
  `truncated` entry when cut).
* **`record_layout(file, record, program, limit)` (`agent/tools/structure.py`):**
  `compute_record_layout` + `flag_record_layout` per 01 (`records[]` with
  `qualified_name`, `section`, `declared_at`, offset/length, `redefines`,
  `fields` in source order via `_declarations()`). An FD name returns all of
  its records; a level-66 RENAMES returns its range (`_renames_records`, or
  `found: false` + `incomplete-analysis` if unplaceable). Unmodelled SYNC slack
  sets `offset_ambiguous` + `incomplete-analysis`; partial level-88 lines leave
  offsets exact.
* **`explain_symbol(file, name, program, limit)` (`agent/tools/structure.py`):**
  matches bare or partial `OF`/`IN` names (`XrefReport.entries_named`),
  returning `declared_at`, `layout` (incl. level-66 byte range or caveat;
  SPECIAL-NAMES entries with xref kind at CONFIGURATION SECTION), `references`
  and `references_by_role`, or `special_register` (`is_special_register()`) /
  `suggestions` when missing. On a bare copybook (`ParsedProgram.is_copybook`),
  adds `copybook_note` pointing to `find_statements(operand=...)`.
* **`lint(file, rules, min_severity, limit)` (`agent/tools/analysis.py`):**
  `LintAnalyzer` over every unit (`_run_lint`, `add_parse_errors`, defaults
  from `lucille.toml` `lint:`), sorted worst-first then source order so errors
  survive truncation.
* **`business_rules(file, program, kind, procedure, include_technical, limit)`
  (`agent/tools/analysis.py`):** memoized `BusinessRuleExtractor` (`rules` /
  `rules+technical`), returning `summary`, `rule_count`, `rules` (`_rule()`,
  omitting empty fields; calculation condition dropped in favor of `formula`),
  `condition_names`, note when technical rules excluded, `suggestions` on
  unmatched `procedure`.
* **`diff_programs(old_file, new_file, old_program, new_program, category,
  rename_threshold, limit)` (`agent/tools/analysis.py`):** `ProgramDiffer` returning
  `old`/`new`, `summary`, `changes` (`_change()` with `old_location`/`new_location`
  cited in each parse).
* **`decode_record(copybook, data_file, record, view, skip, max_records,
  fields, charset, endian, record_format, record_separator, record_length,
  limit)` (`agent/tools/data.py`):** `RecordDecoder.from_copybook_source` (copybook
  expanded from config dirs) and `decode_bytes` on at most `MAX_DECODE_BYTES`
  (16 MiB). Fixed records with no separator seek to `skip * (record_length or
  framing_length)`; other framings read from byte 0 (cutting at `window_spent`
  drops `next` so paging cannot loop). Default page `DEFAULT_DECODE_RECORDS`
  (10); encoding falls back arg -> `config.data` -> built-in
  (`_encoding_options`).
* **`gen_fixtures(file, program, mode, seed, rows, scenario, limit)`
  (`agent/tools/data.py`):** uses workspace parse (`ProgramLayoutIndex.build`,
  `BoundaryInventoryAnalyzer`, `generate_with_scenarios`), vetting callees
  under `Workspace.callee_directories()` with `Workspace.under_root()`. Seed
  defaults arg -> `config.seed` -> 0 (idempotent); `rows` default
  `DEFAULT_FIXTURE_ROWS` (3), max 100.

## Brief, callers, overview & navigation tools

* **`program_brief(file, program, limit)` (`agent/tools/brief.py`):** joins
  `ProgramFlowAnalyzer`, `DeadCodeAnalyzer`, `ProgramSignatureExtractor`,
  `CRUDMatrixGenerator`, `ProgramLayoutIndex.file_facts`,
  `TechnicalDebtAnalyzer`, and `LintAnalyzer` (each via `_attempt()`):
  * `size` (own statements), `entry_points`, `interface` + `interface_notes`,
    `files` (C/R/U/D incl. EXEC CICS files; data-item `FILE(...)` caveated),
    `sql_tables`, `calls` (static, dynamic `candidates` with trailing blanks
    stripped by `_call_targets()`, CICS LINK/XCTL, `via: "FUNCTION"` for
    user-defined functions), `cics_commands` / `exec_dli_commands`.
  * `unreachable_procedures` (`DeadCodeAnalyzer` via `_reachability()`),
    `unreachable_reasons` (`_unreachable_reasons()`), `perform_cycles`,
    `health`, `lint` (summary + `BRIEF_LINT` worst), `control_flow_notes`
    (`_control_flow_notes()` + `_file_open_close_notes()` for unopened/unclosed
    FD files, excluding SD/SORT files).
  * `call_tree` with `follow_calls` (`_brief_call_tree()`, cap `BRIEF_CALL_TREE`
    25, using `codebase_index.call_chain()`, per-callee `_program_uses()`, and
    `_implementations()` capped at `BRIEF_IMPLEMENTATIONS` 4 matching
    `program_dds()` against `step_dds()` for multi-source callees).
  * `runs_as` (`_brief_runs_as()` from `RunsAs`), `also_declared_in` (cap
    `BRIEF_ALSO_DECLARED` 5, `compare_sources()` diffing `split_source_lines`
    for `identical`/`comments_only`/`differing_lines`), `link_edit` /
    `link_edited_into` (`link_decks.own_decks()` / `bound_into()`), and
    `run_by` (outermost unit, cap `BRIEF_RUN_BY` 10 via `jcl_tools.run_by()`).
* **`callers_of(file, name, program, limit)` (`agent/tools/callers.py`):**
  * Procedure mode: `_CONTROL_EDGES` openers (`via_range` from `range_members`),
    `FALL_THROUGH` counted only when in `DeadCodeReport.fall_through_edges` or
    leaving the first entry point, `_note_range_end_run_on()` for fall-through
    out of a THRU range end, `reachable` from `DeadCodeAnalyzer`.
  * Program mode (`file=None` or name not a procedure of `file`;
    `_program_callers()`): reads `programs` index `_calls` rows (splitting
    per-site dynamic candidates via `_per_site()` / `brief._site_candidates()`),
    adding `copied_at`, `call_type` (`_call_type()` incl. PL/I `FETCHABLE` via
    `languages._fetchable_entries()`), `runs_as` / `runs_as_because`
    (`_label_runs_as()` over `codebase_index.RunsAs`), `coverage`,
    `sources_not_analyzed`, scoped `unresolved_dynamic_calls` (`_unresolved_near()`,
    `_unresolved_unnamed()`, `_held_as_value()`), `link_edited_into`. Skips
    `FACTORY`/`OBJECT`/`METHOD` units (`units_named()`), scopes nested programs
    (`nested` / `out_of_scope_callers`), and resolves `ENTRY` names
    (`UnitFacts.entries`).
* **`codebase_overview(limit, language, path)` (`agent/tools/overview.py`):** combines
  `programs` and `health` indexes; top lists cap at `OVERVIEW_TOP` (10), clone
  members at `OVERVIEW_CLONE_MEMBERS` (3). `language` (`_language_named()`) and
  `path` (`_path_matches()` prefix or glob) scope every section (call graph,
  copybooks, health, clones, caveats). Reports `in_workspace_not_analyzed`
  (`Workspace.other_sources()`, `OTHER_SOURCE_LANGUAGES`; `.mac`/`.maclib` as
  `assembler macro`).
* **`read_procedure(file, name, program)` (`navigation.py`):** `ProcedureIndex`
  range (`_procedure_end()`, `_TAIL_LINES`), each expanded line mapped via
  `locate()` into file `segments`, capped at `MAX_PROCEDURE_LINES` (300).
* **`find_statements(verb, operand, role, literal, paragraph, file, program,
  limit)` (`navigation.py`):** `statement_rows()` over `own_statements()`,
  `statement_verb()`, xref roles (incl. `ParseResult.expansion_replaced_names`),
  and `_sql_table_roles()` (`_cursor_tables()`). Root-wide queries read
  `ScopeDatabase.statements()` (`_root_statements`) when synced, falling back
  to the `statements` index. Adds `other_forms` (`_other_forms()` cross-linking
  `EXEC DLI` and `_DLI_MODULES` `CALL`s), `also_check` (DB2 utility steps), and
  `programs_by_role` (`changed_by`/`only_read_by` before `limit`).

## Impact, lineage, scope & slicing tools

* **`impact_of_change(name, file, program, depth, limit)` (`agent/tools/impact.py`):**
  * Member mode (`_copybook_impact()` via `CopybookImpactAnalyzer`):
    `copied_by` (`statement`: `COPY`, `EXEC SQL INCLUDE` via
    `_include_statement()`, `++INCLUDE`, `-INC`), `commented_out`,
    `not_affected` (`_unaffected_neighbours()`, cap `_NEIGHBOURS_SHOWN` 25),
    `brought_in_by` (`_statement_counts()`), `copied_through_other_members`,
    `fields`, `resolved_to`, `coverage`, `member_files_to_change`
    (`_other_language_members()`), `included_by_other_languages`
    (`languages.member_files()`).
  * Field mode: forward `LineageGraph.impact` (same sorting/sharing/caveats as
    `where_from`).
* **`where_from(field, file, program, depth, limit, full_paths)`
  (`agent/tools/impact.py`):** backward `LineageGraph.impact` over `lineage` index.
  Sorts exact first, non-overwritten before `may_be_overwritten`, then shortest
  path; `_share_paths()` shares prefixes (`from_hit`, `after_step`) unless
  `full_paths`; `_trail_ends()` flags terminal hits; `_trail_caveats()` keeps
  only JCL `join_caveats` naming reached programs/tables/datasets and counts
  the rest. Declared field with no flow returns `found: true` with notes; bare
  ambiguous names get `ambiguous-name`.
* **`value_reach(field, file, program, limit, dataset)` (`agent/tools/impact.py`,
  `ReachTools`):** `reach_across_jobs` over `lineage` index (`program_files`,
  `bindings`, `passthroughs`, `jcl_caveats`). `_LazyPrograms` parses programs
  on demand; without `program`/`dataset`, `_may_declare()` filters via
  `lucille.cobol.api.may_start` over `LineageIndex.start_names` (stored in
  `LineageFacts.start_names`).
* **`change_scope(field, program, copybook)` (`agent/tools/scope.py`):** finds every
  referring line (widening each xref reference across multi-line statements up
  to 200 lines), affected `records`, `record_detail` (REDEFINES/ODO notes),
  `recompile` list (declaring programs + `CopybookImpactAnalyzer` readers),
  `declared_in`, `recompile_through`. Matches `COPY ... REPLACING` spellings
  (`expansion_replaced_names`) and qualifiers (`XrefEntry.ancestors`).
  `copybook` filters declarations to one member (e.g. CardDemo `CUSTREC` vs
  `CVCUS01Y`); multiple declaring files without `copybook` raise
  `ambiguous-name`. Reads `ScopeDatabase` / `FactsStore.scope_rows()` when
  present (`_Totals`, `ScopeRow`, `file_rows`).
* **`slice(file, field, direction, program, limit, aliases)` (`slicing.py`):**
  `_SliceWalk` (`run`, `follow_graph`, `add_controls`, `_add_writes`,
  `_add_tests`) over a single-report `LineageGraph` and `_XrefIndex`, skipping
  inexact `overlay_class` alias edges unless `aliases=True`, adding enclosing
  `control` statements, literal/`SET` writes (backward), and xref `decision` /
  `controlled` statements + their writes (forward). `_shown_rows` maps via
  `locate()`, capped at `MAX_SLICE_STATEMENTS` (200) or `limit`.

## PL/I & assembler (`languages.py`)

`languages.py` reads `.pli`/`.pl1` (`lucille.pl1.api`) and `.asm`/`.s`/`.hlasm`/
`.alc`/`.mlc`/`.assemble`/`.asmpgm` (`lucille.asm.api`, both loaded lazily on
first use; suffixes copied in `LANGUAGE_SUFFIXES`, pinned equal by
`test_mcp_languages.py`) using `COLLECT_ALL` (unreadable statements/macros
become `partial-parse` caveats) into `SourceFacts` (`program_id`, `entries`
incl. `_assembler_names()`, `sections`, `calls`, `includes`, `services`).
`MEMBER_SUFFIXES` lists non-COBOL include suffixes (never `.cpy`). Cached in
the `languages` index and persisted via `FactsStore.save_extra("languages")`.
`_absorb_other_languages()` merges foreign `UnitFacts`, `copy_sites`, and
`call_edges` into the `programs` index so `codebase_overview` (with
`_other_language_caveats()` / `LIMITS`), `callers_of`, `check_claims`,
`impact_of_change`, and JCL tools see them. `program_brief` and `callers_of`
dispatch foreign files via `_other_language_path()`; other file tools call
`Workspace._refuse_other_language()`.

## Tool groups, prompts, hints & invariants

* **`tool_groups.py`:** `TOOL_GROUPS` (`core`, `data`, `jcl`, `edit`, `map`,
  `scan`, `cli`), `ALL_TOOLS`, `select_tools(spec, workspace)` (`--tools auto`
  = `core`, `edit`, `scan`, `cli`, plus `jcl` if `Workspace.has_jcl()` and
  `map` if `.lucille/floorplan/graph.json` exists; `auto` also composes in
  lists like `--tools auto,data` via `_auto_tools`; `data` group tools carry
  `prefer_tool_note` as opt-in). `instructions_for(enabled)` returns
  `INSTRUCTIONS` (with the "search so that nothing is missed" checklist) + per-group
  guidance.
* **`prompts.py`:** `PROMPTS` (`PromptSpec`: `explain_program`,
  `review_program`, `plan_change`, `document_business_rules`,
  `onboard_codebase`), plain functions returning prompt text ending with
  `_METHOD`. Prompt names/arguments are public surface (`design/cobol/interface-contract.md`).
* **`hints.py`:** `add_hints()` appends up to `MAX_HINTS` (2) `next` calls
  derived purely from the answer, naming only enabled tools, never failing.
* **Tool invariants:**
  * Reference locations carry **no column** (xref columns are statement starts).
  * `byte_offset` `0` is preserved (`_worth_showing` guards against `0 in (None, [], False)`).
  * Undeclared-name xref caveats (`_UNDECLARED_CAVEATS`) appear only when
    querying an undeclared/unknown name.
  * Enumerated args (`lint` `rules`/`min_severity`, `business_rules` `kind`,
    `diff_programs` `category`, `gen_fixtures` `mode`) are case-insensitive.
  * `where_from`/`impact_of_change` with `program` and no `file` scope to that
    `PROGRAM-ID` (unknown -> `ToolError` with suggestions).
  * `explain_symbol`/`record_layout`/`callers_of` missing in the default
    outermost unit report `declared_in_program_units` + `hint`
    (`_declared_elsewhere`).
  * Tools reject unexpected arguments (`extra=forbid`).
  * Best-effort hint fallbacks (`_declared_elsewhere`, `_also_named`,
    `report_progress`) log at `DEBUG` with tracebacks (no silent `except`).

## See also

* [../mcp.md](../mcp.md) — routing page
* [jcl-and-ops.md](jcl-and-ops.md) — JCL, claims, floorplan, maintenance & CLI tools
* [workspace-and-indexes.md](workspace-and-indexes.md) — `Workspace`, `FactsStore`, indexes
* [server-and-envelope.md](server-and-envelope.md) — envelope, `lu mcp` wiring, tests
