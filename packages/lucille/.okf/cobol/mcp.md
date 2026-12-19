---
type: Module
title: MCP Server
description: src/lucille/workspace/agent/ and `lu mcp` -- an MCP server (stdio) that lets AI agents question COBOL source; tools as plain functions (the tools/ package, one CobolTools mixin per area, plus the JCL tools), the task prompts (prompts.py), the response envelope and caveat kinds (envelope.py), the workspace guard, lucille.toml and parse cache (workspace.py), the root-wide cross-program indexes (codebase_index.py), the public facade other packages import (agent/__init__.py), and the SDK-importing server and `lu mcp` command, which live in the shared `lucille.mcp` package (src/lucille/mcp/cobol.py, src/lucille/mcp/api.py).
tags: [mcp, ai, agents, tools, stdio, caveats, source-map]
timestamp: 2026-11-24T00:00:00Z
---

# MCP Server

<!-- okf:external add_tool FastMCP Prompt from_function -->

`lu mcp --root DIR` serves COBOL analysis tools to AI agents over
the Model Context Protocol, on stdin/stdout. User guide:
`design/cobol/mcp-server.md`. Start with `CobolTools` in `src/lucille/workspace/agent/tools/__init__.py`.

`lucille.workspace.agent` (`src/lucille/workspace/agent/__init__.py`) is the only module
of the agent other packages import (`.importlinter`; the agent moved out of
`lucille.cobol` in R11, reaching cobol only through `lucille.cobol.api`,
`lucille.cobol.ast` and `lucille.cobol`; the deprecated lucille.cobol.agent alias
was removed in 2.0.0, pinned by `tests/test_removed_module_aliases.py`):
`CobolTools`,
`Workspace`, the envelope names, and, loaded on first use through a module
`__getattr__` (`lucille.core.lazy.lazy_exports(..., cache=False)`, imported as `_lazy_exports`) so a CLI
question does not pay for them, the config loader,
`FactsStore`, the tool groups, hints, prompts, the two cross-program
indexes the server warms and `warm_indexes()`, which warms them. The lazy names are looked up on every access, never
cached, so a test patching the defining module is seen through the facade.

| Module | Holds | Imports the SDK |
|---|---|---|
| `src/lucille/workspace/agent/envelope.py` | `Response` (caveats + truncation), `Caveat`, `CAVEAT_KINDS`, `ToolError`, `MCP_SURFACE_VERSION`, limits | no |
| `src/lucille/workspace/agent/workspace.py` | `Workspace` (path guard, `lucille.toml`, LRU parse cache), `ParsedProgram` (unit selection, `locate()`), `stdout_to_stderr()` | no |
| `src/lucille/workspace/agent/tools/__init__.py` | `CobolTools`: one mixin per area below (each extends `BaseTools`), plus `read_procedure` / `find_statements` / `slice` / `check_claims` and `jcl_job` / `jobs_running` / `dataset_users` delegating to their modules | no |
| `src/lucille/workspace/agent/tools/common.py` | `BaseTools` (`workspace`, `_relative()`, `_other_language_path()`) and the helpers several tools share: `_attempt()`, `_notes()`, `_listed()`, `_carry_parse_caveats()`, `_carry_index_caveats()`, `_coverage()`, `_declared_elsewhere()`, `_reachability()`, `_flow()`, `_file_facts()`, `_worth_showing()` (a unit's own statements: `lucille.cobol.models.walk.own_statements`) | no |
| `src/lucille/workspace/agent/tools/structure.py` | `StructureTools`: `read_source` (`MAX_SOURCE_LINES`, `_source_lines()`), `explain_symbol`, `record_layout`; the data-item walk (`_walk_data_items()`) and layout helpers (`_layout_index()`, `_layout_for()`, `_renames_records()`) | no |
| `src/lucille/workspace/agent/tools/brief.py` | `BriefTools`: `program_brief` (`BRIEF_*` caps, `_calls()`, `compare_sources()`, `_unreachable_reasons()`) | no |
| `src/lucille/workspace/agent/tools/callers.py` | `CallersTools`: `callers_of`, program-level `_program_callers()` | no |
| `src/lucille/workspace/agent/tools/impact.py` | `ImpactTools`: `impact_of_change` (member mode `_copybook_impact()`), `where_from` (`_lineage()`, `_hit()`, `_trail_ends()`); `ReachTools`: `value_reach` (`_LazyPrograms` parses a program only when the flow reaches it; `_LazyOrigins` maps its lines to files on disk for the evidence) | no |
| `src/lucille/workspace/agent/tools/scope.py` | `ScopeTools`: `change_scope` (every referring line, the records that change length and the programs to recompile, for one field) | no |
| `src/lucille/workspace/agent/tools/overview.py` | `OverviewTools`: `codebase_overview` (`OVERVIEW_TOP`, `OVERVIEW_CLONE_MEMBERS`) | no |
| `src/lucille/workspace/agent/tools/analysis.py` | `AnalysisTools`: `lint` (`_run_lint()`, also `program_brief`'s), `business_rules`, `diff_programs` | no |
| `src/lucille/workspace/agent/tools/maintenance.py` | `MaintenanceTools`: `check_changes`, `unused_code`, `ask`, each running `python -P -m lucille.cobol check` / `unused` / `ask` in a child process rooted at `Workspace.root`, stdin `DEVNULL` so a child never reads the stdio protocol channel (`-P`: the root is not put on `sys.path`, so a planted `argparse.py` / `json.py` there is never imported, #150; `_run_cli()`, `COMMAND_TIMEOUT` 600 s; the child runs in its own process group and is waited on in 0.25 s steps, so a cancelled request, `Workspace.check_cancelled()`, kills its whole tree and frees the lock at once, #160), never importing `lucille.cobol.cli`; `lucille.toml` copybook folders passed as absolute `--copybook-path`, `check` with `--fail-on never`, `unused` given every JCL / PROC folder under `path` when the root holds JCL (`Workspace.has_jcl()`), and both pass `--` before positional file/folder paths so leading-`-` names are not parsed as flags; JSON caveat strings become `incomplete-analysis` caveats, lists capped by `limit`; `ask`'s text split into `ran` (`command`, `output`) | no |
| `src/lucille/workspace/agent/tools/commands.py` | `CommandTools`: `run_command` (read-only: only `READ_COMMANDS`, and `_writes()` refuses any of `WRITE_FLAGS` (incl. `--summary-file`) after resolving each option as argparse does against the command's alias groups, `_parse_options()` of its `--help`, cached per path in `_OPTIONS_CACHE`: an exact option first (`--json`), else every long option the abbreviation starts (`--o` = `--output`), each letter of a `-xyz` cluster up to the first one that takes a value (`_parse_valued()`: an option whose `--help` spelling has a metavar or `{choices}`, so `-cbook.cpy` is `-c` with a value; with no help read, only a leading `-o` counts); any command with `--help` / `-h` before a `--`) and `run_write_command` (every offered command), both `python -P -m lucille ARGS` through `MaintenanceTools._run_child(module="lucille", timeout=...)` (default `COMMAND_TIMEOUT`, at most `MAX_TIMEOUT` 3600 s); `COMMANDS` (offered), `NOT_SERVED` (`mcp`, `floorplan serve`, `mock dashboard`, `mock debug`, `mock runner`: they run until stopped; `cache clear`: it deletes the per-user cache outside the root, with `--all` the toolchains and plugins too), `PREFER` (command -> typed tool); refuses an unknown first word and any argument (or `--opt=` / `-oVALUE` value) naming a path outside the root (`_outside()`: absolute, `~`, `..` climbing out, or a relative path that resolves, through a link, outside it: a missing file too, under a folder linked out of the root, and a value holding a newline, legal in a POSIX name (PR 193)); answer `command`, `exit_code` (non-zero is a result), `json` when stdout parses, else `stdout`, the last `STDERR_CHARS` of stderr; no args lists the commands (the read tool adds `write_commands`, `write_flags`). The scan database tools `entry_points` (`count`, `by_kind`, `entry_points` capped by `limit`), `call_tree` (`trees`; `summary` drops each `tree`; `call_tree` and `metrics` refuse a name starting with `-`, `_check_names()`) and `metrics` (the CLI JSON; a list as `items`) run `lu entry-points` / `call-tree` / `metrics --format json` (`_scan_json()`: `db` checked under the root and refused when it is not an existing file there (the CLI would create and scan it), else `Workspace.scan_db`, else the CLI default `.lucille/lucille-connections.db`, scanned when missing; `_foreign_default_db()` refuses it when it is a link leading out of the root or, missing, would be created through a `.lucille` linked out of it (`_resolves_under()`); `_check_args()` refuses every command while the root's `.lucille`, or what the commands write in it unasked (`_GENERATED`: `lucille-connections.db`, `floorplan`, `docs`, `testdata`), resolves outside it (the commands write their database, map and pages there unasked), names it with `--db` (read as it is) when its last `scans.repo_root` is outside the root, with a caveat; a successful run's stderr becomes an `incomplete-analysis` caveat); a non-zero exit or non-JSON output is a `ToolError`. The child reads the root's own `lucille.toml`. `tests/workspace/agent/test_run_command.py` checks `COMMANDS` + `NOT_SERVED` + `lucille.cli.RETIRED` + groups against `tests/cli/golden_commands.tsv` | no |
| `src/lucille/workspace/agent/tools/data.py` | `DataTools`: `decode_record` (`DEFAULT_DECODE_RECORDS`, `MAX_DECODE_BYTES`), `gen_fixtures` (`DEFAULT_FIXTURE_ROWS`, `MAX_FIXTURE_ROWS`) | no |
| `src/lucille/workspace/agent/tools/jcl_index.py` | the `jcl` index (`jcl_index`, `JclIndex`, `JclFile`, `Libraries`), `_Locator` (job file vs procedure member), and which steps run a program (`run_by()`, `programs_run_by_jcl()`, `step_dds()`, `program_dds()`); reads JCL through `lucille.cobol.jcl` (`Libraries.for_text()` lists each procedure library with its `library_members()`) | no |
| `src/lucille/workspace/agent/tools/jcl_common.py` | what the JCL tools share: `_dd_row()`, `_step_row()`, `explain_condition()`, `run_order()`, the index caveats (`_carry_index()`), control members, utility dataset uses (`_utility_uses()`, `_idcams_named()`), `_ProgramUses` | no `_access()` and `_normal_disposition()` read a `DISP=` with `lucille.jcl.api.parse_disposition`. |
| `src/lucille/workspace/agent/tools/jcl_job.py` | `jcl_job`; SORT control cards over record layouts (`_Layouts`, `_sort_layout()`) | no |
| `src/lucille/workspace/agent/tools/jcl_programs.py` | `jobs_running` (`_job_flow()`, `_follow_calls()`) | no |
| `src/lucille/workspace/agent/tools/jcl_datasets.py` | `dataset_users` (DB2 utility SQL, `_sql_programs()`, `_jobs_by_effect()`) | no |
| `src/lucille/workspace/agent/languages.py` | PL/I and assembler sources read through the sibling parsers' public modules (`lucille.pl1.api` / `lucille.asm.api`, which own the suffixes, member suffixes and the `LIMITS` text; the suffix tuples are copied here, kept equal by `test_mcp_languages.py`, and the parsers and `LIMITS` load on first use): `LANGUAGE_SUFFIXES`, `SourceFacts`, `read_facts()`, the `languages` index (`languages_index`, `LanguagesIndex`, `source_files`), `facts_for()`, `LIMITS` | no |
| `src/lucille/workspace/agent/claims.py` | `check_claims()`, `CLAIM_KINDS`, `MAX_CLAIMS` (25), one checker per kind (`_CHECKERS`) | no |
| `src/lucille/workspace/agent/sort_layout.py` | DFSORT control statements over a byte map: `parse_sort_control()` (`SortControl`: SORT / MERGE keys read one by one by `_sort_keys()`, a key's own format over the statement's own `FORMAT=` (`_operands()`; a key with neither, or an order other than A / D -> `not_mapped`, #221), INCLUDE / OMIT tests, INREC / OUTREC `FIELDS=` / `BUILD=` as `Segment`s; an edit mask, a `p` with no length, OVERLAY / IFTHEN / FINDREP -> `not_mapped` and `inrec_unread` / `outrec_unread` (`_unread()`, #266: after an unread INREC, SORT and SUM positions get no `fields`, a `positions_note` and no `input_not_copied`; an unread OUTREC, or an unread INREC with no OUTREC, gives `read_back()` `not mapped` rows); INCLUDE / OMIT tests are read quote-aware (`_tests()`), `C'...'` constants kept in the case they are coded in (`_upper_outside_quotes()`, #222), a field-to-field comparison (`p1,m1,f1,EQ,p2,m2,f2`) kept as a `(p2, m2)` value, an unreadable condition -> `not_mapped`; OUTFIL parameters (`_outfil()`) -> `not_mapped` and `outfil_reformat`, so `read_back()` gives `not mapped` rows for a reformatted output, #795; JOINKEYS / JOIN / REFORMAT found at a statement start outside constants (`_joinkeys()`, each statement named whole by `_statement_text()`) -> `not_mapped` and `joined`: every position is then in the joined record, so `map_sort()` gives positions with no `fields`, a `positions_note` (`JOINED_NOTE`) and no `input_not_copied`, and `read_back()` `not mapped` rows, #252; SUM FIELDS=NONE -> `sum_none`, SUM FIELDS=(p,m,f) -> `sums` (`_sum()`, a field's format over the SUM's own `FORMAT=`, one unread field sends the whole statement to `not_mapped`; SUM in a `FIELDS=COPY` -> `not_mapped`)), `map_sort()` (`sort_keys`, `record_tests`, `sum` / `sum_fields` (read through INREC like the keys), `inrec_layout` / `outrec_layout` with lengths, `input_not_copied`; keys read through INREC, tests not: INCLUDE runs first), `read_back()` (a field holding SUM totals says `totalled by SUM FIELDS`, `_summed()`, also with no reformat; with INREC and OUTREC, OUTREC's sources read back through INREC, `_input_words()`), `fields_at()` | no |
| `src/lucille/workspace/agent/slicing.py` | `slice_field()` (the `slice` tool), `MAX_SLICE_STATEMENTS` | no |
| `src/lucille/workspace/agent/navigation.py` | `read_procedure()`, `find_statements()`, `statement_rows()` / `StatementRow`, the `statements` index (`statements_index()`), `statement_verb()` | no |
| `src/lucille/workspace/agent/hints.py` | `add_hints()`: the `next` calls per tool, `MAX_HINTS` | no |
| `src/lucille/workspace/agent/prompts.py` | `PROMPTS` (`PromptSpec`): `explain_program`, `review_program`, `plan_change`, `document_business_rules`, `onboard_codebase`, each a plain function returning the request text | no |
| `src/lucille/workspace/agent/codebase_index.py` | `programs_index` / `lineage_index` / `health_index`: assembled from per-file facts, cached by `Workspace.index()` | no |
| `src/lucille/workspace/agent/facts.py` | `FileFacts` (one parse's facts for every index), `compute_facts()`, `FactsStore` (current facts kept, stale ones recomputed in a spawn pool, kept in one SQLite row per file under `cache_dir` with `HEAVY_FIELDS` in their own column, `warm()`, `load_extra()` / `save_extra()`, `timeout_seconds`), `DEFAULT_MAX_FILE_BYTES` / `DEFAULT_FILE_TIMEOUT_SECONDS` (#42), `store_for()`, `surveyed()`, `default_cache_dir()` | no |
| `src/lucille/workspace/agent/warmup.py` | `warm_indexes()`: facts, then the `programs` and `jcl` indexes, built in a background thread when the server starts; plain threading, no SDK | no |
| `src/lucille/workspace/agent/tool_groups.py` | `TOOL_GROUPS`, `ALL_TOOLS`, `select_tools()`: kept apart from the server so `mcp --help` can list and check the tools without the `[mcp]` extra | no |
| `src/lucille/mcp/cobol.py` | `build_server()`, `run_stdio()` (the server is named `lucille`; it calls `lucille.workspace.agent.warm_indexes()`): one `ToolSpec` per tool in the `TOOLS` table (name = the `CobolTools` method, description, `_arg()` parameters with their annotations and defaults, `progress` when it takes the request context), turned by `_tool_function()` into an async function with that signature that runs the method positionally through `off_loop`, and registered by `_register()` (read-only, `compact_schema()`, wrapped by `_on_the_wire()`, see the envelope); `tests/mcp/test_cobol_server.py` checks every row lists its method's argument names, and the tools/list golden (`tools/mcp_surface.py`) pins the rest, `PROMPTS` through `Prompt.from_function`; `serverInfo.version` is the package's `__version__` (FastMCP takes none and the low-level server would report the SDK's) | **yes** (`[mcp]` extra) |
| `src/lucille/mcp/api.py` | `main(argv, prog, *, prepare_process=False)`, `build_parser()`: the `lu mcp` command (the controller's `mcp` backend, also `python -m lucille.mcp`, which passes `prepare_process=True`, as the controller does, so the mock runners' termination handler is installed and the move of the old mock state directory into the per-user layout is armed, unless `--no-mock`; the move itself happens when a mock runner first picks the toolchain), its flags incl. `--config` / `--no-config` (full spellings only: `allow_abbrev=False`; checked before `--tools none` too), `--max-file-bytes` / `--file-timeout` (`_file_limits()`, #42: the flag, else `lucille.toml`'s `limits`, else 16 MiB / 300 s; `0` is none); `--help` lists every tool by group from `TOOL_GROUPS`, so it needs no `[mcp]` extra; usage and setup errors print `error: ...` and return 2 | only when serving |

## Contents

- [Tools](#tools)
- [Prompts](#prompts)
- [Envelope](#envelope)
- [Workspace](#workspace)
- [Cross-program indexes](#cross-program-indexes)
- [Packaging and tests](#packaging-and-tests)
- [See also](#see-also)

## Tools

Tools answer questions, not subcommands: one call joins analyzers and
returns a small payload. Seven are also CLI subcommands calling the same
`CobolTools` method (`slice`, `brief`, `callers-of`, `where-from`,
`find-statements`, `dataset-users`, `jobs-running`; see
[../workspace/index.md](../workspace/index.md#question-subcommands)). Every list is capped (`limit`, default 50, max 500).

| Tool | Answers | Built on |
|---|---|---|
| `read_source(file, line, before, after)` | numbered lines around a citation, at most `MAX_SOURCE_LINES` (200); the cut trims context, never `line`: `line` and its `after` lines first, the rest of the budget from `before` (#537), with a `truncated` entry | the file, streamed through the guard (`newline=""`: splits as `split_source_lines` does) in the encoding the parse detected (`_source_lines`, #522; EBCDIC / UTF-16 converted whole); only up to `MAX_SOURCE_LINES - 1` lines either side of `line` are kept |
| `lint(file, rules, min_severity, limit)` | findings worst first, `summary` counts, `rules_run` | `LintAnalyzer` over **every** unit, `add_parse_errors`; defaults from `lucille.toml`'s `lint:` |
| `program_brief(file, program, limit)` | `size` (own statements only: `get_all_statements()` walks into contained units), `entry_points`, `interface` (entry points, parameters, `call_example`) and `interface_notes`, `files` (C/R/U/D string, open modes, organization, records, key, status field; EXEC CICS file-control files included, a data-item `FILE(...)` reported as `incomplete-analysis`, #538), `sql_tables`, `calls` (one row per target; dynamic `candidates` from `DynamicCallAnalyzer`, trailing blanks stripped by `_call_targets()` so a padded `MOVE 'ACCTVAL ' TO WS-PGM` matches `ACCTVAL` (#754); CICS LINK/XCTL `PROGRAM`; `via: "FUNCTION"` for each user-defined function the REPOSITORY declares and a `FUNCTION name(...)` invokes, so program-level `callers_of` of a FUNCTION-ID lists its invokers; `FACTS_VERSION` 5, 7 since the lineage reports gained `picture` / `usage` / `redefines` and `overlays`, 8 since candidates are stripped), `cics_commands` / `exec_dli_commands` counts, `unreachable_procedures` (`DeadCodeAnalyzer`'s, via `_reachability()`; the flow graph's only if it raises), `unreachable_reasons` (`_unreachable_reasons()`, one `{procedure, reason, location}` row each: what names it (nothing, or only unreachable code, with the `GOTO from X at file:line`; FALL_THROUGH and `*_THRU` edges do not count) and why control does not fall in from the procedure before it (unreachable too, reached only as a PERFORM ... THRU end, ends with its exit statement at file:line, only PERFORMed)), `perform_cycles`, `health`, `lint` (whole file: summary + `BRIEF_LINT` worst), `call_tree` with `follow_calls` (`_brief_call_tree()`: `codebase_index.call_chain()` rows, at most `BRIEF_CALL_TREE` (25), each COBOL one with its own `files` / `sql_tables` (C/R/U/D, `_program_uses()`) and `cics_commands`; a callee with several COBOL sources (`also_in`) gets `implementations` (`_implementations()`, at most `BRIEF_IMPLEMENTATIONS` (4): each source's files, `sql_tables`, `dds` (`jcl_tools.program_dds()`: SELECT DDs not OPTIONAL, not SD, not ASSIGN USING) and `dds_coded_by` (`jcl_tools.step_dds()`: the steps running the brief's program whose DDs include every one, with `datasets`)) and an `implementation_note` naming the version those steps are set up to run, or saying none is; also for a PL/I or assembler brief), `runs_as` (`_brief_runs_as()`: `{runs_as, because}` from `RunsAs`, absent when nothing says), `control_flow_notes` (`_control_flow_notes()`: no node with `has_stop_run` / `has_goback` / `has_exit_program` / `has_cics_exit` / `has_abend_call` -> falls off the end of the last procedure; more than one paragraph, no PERFORM or GO TO anywhere and nothing ends before the last -> the fall-through chain; `_file_open_close_notes()`: FD files (`FileFacts.record_type == "FD"`, not a SORT/MERGE USING or GIVING file) never OPENed, or OPENed with no CLOSE naming them), `also_declared_in` (`_brief_also_declared()`: other `programs` index nodes with the same PROGRAM-ID, at most `BRIEF_ALSO_DECLARED` (5), each `compare_sources()`: difflib over `split_source_lines`, `identical` / `comments_only` (column 7 `*` or `/`) / `differing_lines` (first `_DIFF_LINES_SHOWN`) / `differing_line_count` / `comparison`), `link_edit` / `link_edited_into` (`link_decks.own_decks()` / `bound_into()`: `.lnk` / `.lked` / `.lkd` / `.lkedit` / `.link` / `.bind` files under the root, `parse_decks()` splits a deck at each NAME into one `LinkDeck` per load module (a deck with none takes the file stem; continuation cards joined, #794), `parse_deck()` (the first) reads INCLUDE `DD(MEMBER,...)` or bare members, NAME (else the file stem) and ENTRY; a `link-decks` workspace index), `run_by` (outermost unit only: the JCL steps that run the PROGRAM-ID or the file stem, `{job, step, file, location}`, at most `BRIEF_RUN_BY` (10); `jcl_tools.run_by()`, left out without `lucille.jcl` or JCL; an other-language brief carries it too, and its "no callers" note only when neither is found) | `ProgramFlowAnalyzer`, `DeadCodeAnalyzer`, `ProgramSignatureExtractor`, `CRUDMatrixGenerator`, `ProgramLayoutIndex.file_facts`, `TechnicalDebtAnalyzer`, `LintAnalyzer`; each section through `_attempt()`, so one analyzer raising costs only its section (`analyzer-failed`) |
| `callers_of(file, name, program, limit)` | per matching paragraph/section: `callers` (`from`, `type`, location, `thru`, `via_range`, `perform_type`, `condition`, `loop`; a `FALL_THROUGH` out of a THRU range end also gets `note` and `entered_by_goto`, the GO TO edges onto that end, `_note_range_end_run_on()`), `callers_by_type`, `reachable`, `is_entry_point`. `file=None`, or a name that is no procedure of `file`: `_program_callers()` (`kind: program`, `scope: workspace`): `callers` (`program`, `via`, location, `copied_at` (`_copied_at()`: for a site in a copybook, the program's COPY line from `index.copy_sites`), `from` (the paragraph), `dynamic`/`target_from`), `call_type` per caller row (`_call_type()`: a COBOL CALL literal is static unless compiled with DYNAM, a CALL identifier dynamic, EXEC CICS LINK / XCTL dynamic, a PL/I CALL to an ENTRY declared `OPTIONS(FETCHABLE)` (`languages._fetchable_entries()`, a text scan of `DCL name ... ENTRY ... FETCHABLE`; a parenthesized name list is not read) dynamic, other PL/I EXTERNAL ENTRY static; none for assembler), `runs_as` per caller row and `runs_as_because` per program (`_label_runs_as()` over `codebase_index.RunsAs`: `online (CICS)` when the unit issues EXEC CICS (copybooks included) or its LINKAGE SECTION declares DFHCOMMAREA, `batch` when a JCL step runs it (`jcl_tools.programs_run_by_jcl()`), `IMS` for DL/I calls, else what its callers are one hop up (`a subroutine; its callers run ...`), else absent; `UnitFacts.services` / `commarea` from `unit_services()` / `unit_commarea()`, a PL/I or assembler source's `services` kinds), `calling_programs`, `declared_in`, `coverage` (`_coverage()`: `files_read` by language, `files_not_analyzed`, `files_failed`), `sources_not_analyzed` (also when the name is declared), `unresolved_dynamic_calls` scoped by `_unresolved_near()` to sites in the top folder of a declaration or caller or in a file whose text names the program (the rest counted in `unresolved_dynamic_calls_elsewhere` `{count, folders}`); all of them only counted, with their own caveat (`_unresolved_unnamed()`), when `_held_as_value()` finds no quoted literal of the name under the root (program files and every file in the `copybook_path` folders; comment lines skipped) other than a `CALL` / `PROGRAM(` target: no data item can then hold it, `link_edited_into` (`link_decks.bound_into()`: decks of another load module that INCLUDE it; the "called by nobody" `note` then says it is bound into those instead), a `note` when it is external or called by nobody. `units_named()` skips FACTORY / OBJECT / METHOD units, which no CALL can reach (#500). Nested programs are scoped (#532): a `_calls` row carries `nested` (a static CALL COBOL scope sends to a program nested in the caller's compilation unit) or `nested_candidates`; a caller reaching one is marked `nested`; when every declaration is nested, the other CALLs go to `out_of_scope_callers`; `contained` / `depth` are the source nesting (a stacked unit is outermost), and `duplicate-declaration` counts outermost declarations only. ENTRY names count (#521): `UnitFacts.entries`; a CALL to one of the program's ENTRY names is a caller (with `entry`), and `units_named()` falls back to the units declaring an ENTRY of that name (`declared_in` then names the `program`) | flow edges in `_CONTROL_EDGES`; a THRU is two edges (opener + `*_THRU` closer), so only openers count and `range_members` gives `via_range`. `reachable` is `DeadCodeAnalyzer`'s (memoized `_reachability()`), not `flow.unreachable_nodes`, which misses the paragraph after a PERFORMed one; a `FALL_THROUGH` edge is a caller only when it is in `DeadCodeReport.fall_through_edges` or leaves the first entry point (#486). Program level: the `programs` index's per-unit `_calls` rows: a static target, or a dynamic one whose traced `candidates` include the name; an incomplete dynamic row is listed, not counted. A dynamic row whose sites carry their own `candidates` / `candidates_complete` (`brief._site_candidates()`: the site's `site_values` metadata, what the MOVE just before it in its own statement list leaves, `DynamicCallAnalyzer._reaching_move()`; the row's `candidates` are the union over its sites) is split per site (`_per_site()`), so `MOVE 'UPDPGM' TO TO-PGM` then `XCTL PROGRAM(TO-PGM)` in one WHEN branch is a caller of UPDPGM only |
| `impact_of_change(name, file, program, depth, limit)` | member mode (a member suffix, or `file=None` and a name in `graph.members`): `copied_by` (program, file, `copy_sites`, each with `statement`: `COPY`, `EXEC SQL INCLUDE` (`_include_statement()`: the site line and the two after it, SQL before INCLUDE), `++INCLUDE` or `-INC`), `commented_out` + `commented_out_note` (`_commented_out()`: programs in the copying programs' folders whose only COPY / INCLUDE of the member is on a comment line, column-7 `*` / `/` or after `*>`, `{file, line, text}`), `not_affected` (`_unaffected_neighbours()`: `count`, `programs` (at most `_NEIGHBOURS_SHOWN` (25) PROGRAM-IDs), `folders`, `note`: programs in the folders of the copying files that copy it neither directly nor through another member; absent when there are none), `brought_in_by` (`_statement_counts()`: programs per statement kind, only when there are two kinds), `copied_through_other_members` (chains), `fields`, `resolved_to`, `coverage`; `member_files_to_change` (`_other_language_members()`: `resolved_to` plus the other languages' `member_files`, with a `note`; only when COBOL copies the member and another language includes its own file); `included_by_other_languages` rows carry `member_files` (`languages.member_files()`: the PL/I / assembler include files of that member name, by `MEMBER_SUFFIXES`). Otherwise field mode, as `where_from` but forward | `CopybookImpactAnalyzer` over the `programs` index's `CodebaseGraph`, COPY lines from `graph.copy_sites`; field mode `LineageGraph.impact` |
| `where_from(field, file, program, depth, limit, full_paths)` | `programs`, `tables`, `datasets`, `by_confidence`, `trail_ends` (`_trail_ends()`: hits no other path passes through), `may_be_overwritten` (count), `hits` sorted exact first, then those without `may_be_overwritten` (`ImpactHit.overwritten` rendered `FIELD by STATEMENT at file:line`), then by path length, each path shortened by `_share_paths()` to what it adds to the earlier hit it continues (`from_hit`, `after_step`) unless `full_paths`; impact_of_change field mode the same (each: `program`, `field`, `node_kind`, `derived`, `confidence`, `file`, `location` of the statement that reaches it, `path` as one string per step `NODE (STATEMENT at file:line)`) | `LineageGraph.impact(..., "backward")` over the `lineage` index; `file` limits the start to that file's units (`program` to one). A declared field with no value flow is `found: true` with no hits and the graph's `notes`; `found: false` only for a name matching no item, and its `suggestions` never hold the name asked for (#546). A bare name matching several fields of one program gets an `ambiguous-name` caveat (from `ImpactResult.ambiguous`, #540) and every match is traced. A caveat the JCL joins raised (`LineageGraph.join_caveats`: a reformatting utility, control cards or SYSTSIN not in-stream) is shown only when it names a program, table or dataset the trails reach; the others are one counting caveat (`_trail_caveats()`); impact_of_change field mode the same |
| `value_reach(field, file, program, limit, dataset)` | `written_by_start_program` (DD -> qualified fields), `final_datasets` (dataset -> fields nothing reads further), `datasets` (`ReachedDataset.to_dict()`: ranges, fields per writer, `read_by`, `copied_to`), `runs` (per program run: entry, writes with `partial` / `controlled` / `evidence` / `origin`, decisions, caveats, `explanation` when it reaches no WRITE), `why_nothing_reached` (program -> explanation) when no dataset is reached, `legend`; `found: false` for a name no program declares | `reach_across_jobs` over the `lineage` index's `program_files`, `bindings`, `passthroughs`, `jcl_caveats` (kept on `LineageIndex` for it); `file` picks the start program when it holds one unit; `dataset` starts in every program a step reads it with (answer gains `dataset`); unknown `program` is a `ToolError`. A program is parsed only when the flow gets to it: `_LazyPrograms` sets `loads_on_demand`, and with neither `program` nor `dataset` the start is looked up only in the programs it can be found in (`_may_declare()`: `lucille.cobol.api.may_start` over `LineageIndex.start_names`, the names `start_names(unit)` gave when the facts were computed, kept per unit in `LineageFacts.start_names` and so in the scan database's `heavy` column; a program with no stored names, or read from another file than the index read it from, is parsed to see). Before, every program under the root was parsed on each question |
| `codebase_overview(limit, language, path)` | `index`, `programs` (a filter scopes every section, `scope` says so: call-graph lists, edge count and cycles over the matched programs, copybook use counted among them, health and index caveats over their files, clone groups with a member among them and only those members; clone `members` at most `OVERVIEW_CLONE_MEMBERS` (3) with one `duplicated_code.groups[].members` truncation entry; filtered by `language` (`_language_named()`: COBOL / PL/I / assembler and aliases such as `asm`, `pli`; another name is a `ToolError`) and `path` (`_path_matches()`: a folder prefix or an `fnmatch` glob), with `programs_filter` and `programs_matched`; grade, score, `calls`, `called_by` -- both 0 on a FACTORY / OBJECT / METHOD row, whose CALLs count on its class, and such a name never hides an external callee from `not_in_workspace`, #500 -- `contained`, `unit_kind`), `call_graph` (`entry_programs`, `most_called`, `not_in_workspace`, `in_workspace_not_analyzed` (a callee whose name `Workspace.other_sources()` finds: a non-COBOL source by stem, or an assembler `CSECT` / `START` label / `ENTRY` name; suffixes in `OTHER_SOURCE_LANGUAGES`), `cycles`, `unresolved_dynamic_calls`); `index.other_sources_not_analyzed` counts them by language; program-level `callers_of` of such a name gives `sources_not_analyzed` and a note instead of "external", `copybooks` (`most_used`, `not_found`), `health` (`grades`, `worst`), `duplicated_code` (groups, members capped) | `programs` + `health` indexes; top lists are `OVERVIEW_TOP` (10) long, `limit` only lowers them |
| `record_layout(file, record, program, limit)` | `records[]`: `qualified_name` (`X OF Y`), `section`, `declared_at`, offset/length, `redefines`, `fields` in source order each with `declared_at`; an FD name gives every record of the file (`file`); a level-66 RENAMES name gives its range (`level` 66, `renames`: the record, the record's `fields` inside the range; `_renames_records`, #563; one it cannot place is `found: false` with an `incomplete-analysis` caveat) | `compute_record_layout` per 01 plus `flag_record_layout` (SYNC slack it does not model, in or next to a REDEFINES or an OCCURS group -> `offset_ambiguous` + an `incomplete-analysis` caveat, #488; a partial level-88 line gets a caveat whose effect leaves offsets exact; `explain_symbol` carries the same caveat for its item's record); `_declarations()` matches the n-th layout entry of a qualified name to its n-th declaration (FILLER repeats) and re-sorts, since the layout emits a group after its members |
| `explain_symbol(file, name, program, limit)` | each declaration matching `name` (or `X OF Y` / `X IN Y`, partial chains allowed, resolved by `XrefReport.entries_named`, #541): on a bare copybook (`ParsedProgram.is_copybook`) a `copybook_note` says its references are only its own and names `find_statements(operand=...)` for the programs' uses (also the first `next` hint); `declared_at`, `layout` (PICTURE, USAGE, `byte_offset`, `byte_length`, REDEFINES, level-88 values; a level-66 RENAMES item gets the byte range `data-items` places it at, or an `incomplete-analysis` caveat when it cannot be placed, #485, #563; a SPECIAL-NAMES name is found with its xref kind, `mnemonic-name` / `class-name` / ..., declared at the CONFIGURATION SECTION, #519), `references` with role/statement/paragraph, `references_by_role`; `suggestions` when not found | `XrefAnalyzer`, `compute_program_data_items`; not found: `special_register` from xref's `is_special_register()` (no suggestions then) |

| `business_rules(file, program, kind, procedure, include_technical, limit)` | `summary` (whole program: per-kind counts, `technical_rules_excluded`, `rules_in_dead_code`), `rule_count` (after the filters), `rules` (`_rule()`: `rule_id`, kind, statement, procedure/section, `location`, `condition` or `formula` -- a calculation's condition is its formula and is dropped --, `branches` with `actions` (`text`, `location`, nested `rule_id`), `guards`, `reached_via`, `inputs`, `outputs`, `classification`; empty fields left out), `condition_names` (only those the shown rules test), a `note` when technical rules were left out, `suggestions` for a `procedure` matching nothing | `BusinessRuleExtractor`, memoized as `rules` / `rules+technical`; its heuristics caveat passed on as `incomplete-analysis` |
| `diff_programs(old_file, new_file, old_program, new_program, category, rename_threshold, limit)` | `old` / `new` (`program_info`), `summary` (whole diff: `by_category`, `by_kind`), `changes` (`_change()`: kind, category, symbol, detail, `old` / `new` values, `old_location` cited through the old parse, `new_location` through the new one; `None` keys dropped), a `note` when nothing changed | `ProgramDiffer` on the two selected units; its caveats as `incomplete-analysis` |
| `decode_record(copybook, data_file, record, view, skip, max_records, fields, charset, endian, record_format, record_separator, record_length, limit)` | `record_name`, `record_length`, `framing_length` (the stride the file is cut at: a whole program's FD LRECL when longer than the record), `view`, `views` (name, redefines, offset, length), `fields` (name, offset, length, picture, usage: once, not per record); with a data file `records` (`index`, `file_offset`, `length`, `values` name -> value, `absent`, `errors`), `record_count`, `more_records`, `error_count`, `next` (the `skip` of the next page) | `RecordDecoder.from_copybook_source` (the copybook read with `Workspace.read_text`, COPYs expanded from the config's copybook dirs; each unexpanded member an `unresolved-copybook` caveat), `decode_bytes` on at most `MAX_DECODE_BYTES` (16 MiB) of the file -- a cut file reports no trailing bytes. Fixed format with no separator: the read starts at `skip * (record_length or framing_length)` (indexes and offsets shifted back); any other framing reads from byte 0, and a page the window cut short (`window_spent`) gets a caveat and no `next`, so following `next` cannot loop. Encoding: argument, else `config.data`, else built-in (`_encoding_options`). Default page `DEFAULT_DECODE_RECORDS` (10) |
| `gen_fixtures(file, program, mode, seed, rows, scenario, limit)` | `program_id`, `mode`, `seed`, `bundle_version`, `rows_per_sequence`, `coverage`, `scenario_count`, `scenarios` (`_scenario()`: name, intent, entry, `fixtures` (`boundary` `CATEGORY:KEY`, paragraph, `location`, direction, provenance, `columns`, `rows` as lists aligned to `columns`, terminal, status, unresolved), `expectations`, `unconstrained`, `verification` (`status` + `reasons`, as the CLI prints them)), `arm_coverage` for branches/all (counts + `missed_arms` with reason and `location` from the arm key's `@line`), `replay` | the workspace parse, not `analyze_from_file` (which re-parses with strict copybooks): `ProgramLayoutIndex.build(unit)`, `ProgramFixtureGenerator._resolve_callees` over `Workspace.callee_directories()` (`callee_path` under the root only; the rest a caveat), each file found vetted by `accept=` -> `Workspace.under_root()` (a link out of the root is not read; a caveat names it), `BoundaryInventoryAnalyzer`, `generate_with_scenarios`. Seed: argument, else `config.seed`, else 0 (idempotent; the CLI's default is random). `rows` default `DEFAULT_FIXTURE_ROWS` (3), max 100. `bundle.unresolved` folded into one caveat |
| `jcl_job(file, job, step, limit)` | `file`, `jobs` (name, `location`, `parameters`, job-level `dds`, `step_count`, `steps`: `_step_row()` -- name, `location`, `program`, `runs` (a launcher's `effective_programs()`), `from_procedure` / `invokes_procedure`, `parm`, `condition`, `dds`: `_dd_row()` -- `ddname`, `kind` (dataset/temporary/sysout/dummy/instream/unnamed), `dataset`, `disposition`, `access` (`_access()`: SHR read, OLD exclusive, NEW or omitted create, MOD extend; a utility's own DD role first, `access_from: utility`, via `_utility_uses()`, which also reads IEFBR14: a normal disposition of DELETE is `delete`), `sysout_class`, RECFM/LRECL, `unapplied_override`, `instream_line_count` + first `MAX_INSTREAM_LINES` (20) `instream_lines`, `concatenated`), `run_order` (`run_order()`: `STEP (PROGRAM, when it runs)` joined by `->`, the `explain_condition()` words after "so it"), and for a SORT step `sort_layout` (`_sort_layout()`: the SYSIN cards (`_sysin_lines()`, in-stream or member), the SORTIN dataset's layout (else SORTJNF1's, whatever the DD order) from `_Layouts` (every DD naming its base name in a non-utility step, the step's programs and their COBOL callees two levels deep (`call_chain`), the SELECT for that DD, candidate records = the FD records, `READ ... INTO` targets, `WRITE` / `REWRITE ... FROM` sources, the one with most elementary items through `record_layout`, at most `SORT_LAYOUT_PROGRAMS` (6) program DDs), `map_sort()`, then `output_read_as` (`_sort_output_layout()`: the SORTOUT dataset, or what a later IDCAMS REPRO of the same job writes from it, read back through its layout, at most `SORT_READ_BACK_FIELDS` (40)); with no reader, `input` + a `note`), `program_sources` (PGM -> COBOL file by stem: a load module is named after its source member), `procedures` (`in-stream`, a member path, `lu jcl template` (an IBM-supplied procedure found nowhere under the root, #744), or `expanded: false`), `symbols`, `errors` (cited) | `JclParser(library=members)`, *members* from `Libraries.for_text()`, a PROCLIB concatenation (first member of a name wins): the file's `JCLLIB ORDER=` libraries (`_jcllib_names()`: `lucille.jcl.api.jcllib_order`, the parser's own reading, upper-cased, each once; a parenthesized list may run over several cards, and the comment after a continued list's comma or the sequence field of a numbered card is not a name, #547; a `JCLLIB ORDER=&HLQ..PROCS` gets the earlier `SET` value; a `//*` comment card and in-stream data (`_job_cards()`: after `DD *` up to `/*` or the next `//` card, after `DD DATA` or a `DLM=` up to its delimiter, e.g. a job submitted through INTRDR; a `//*` card is never the DD that starts it) are not read, #749; a directory under the root named exactly so, `by_name`; one with none -> `JclFile.missing_libraries` -> `incomplete-analysis`), then `configured` (`Workspace.proc_directories()` + any directory whose name contains `PROCLIB`; members with `LIBRARY_SUFFIXES`: none, `.prc`, `.proc`, `.jcl`, `.cntl`; a `.jcl` file there is not a job), then `discovered` (directories holding `.prc` / `.proc`; only those suffixes, so a same-named `.cbl` never shadows one); answer `procedure_libraries` = `JclFile.libraries`, the directories searched; skipped proc_path entries -> caveat (`_carry_libraries`); `errors` -> `partial-parse`, `unresolved` -> `incomplete-analysis`. A file in the `jcl` index is reused; another suffix is parsed on the spot. `_Locator`: a step expanded from a cataloged member is cited in the member; its DD in the job file only when that line really is `//PROCSTEP.DD ` (the two share line numbers); an unnamed concatenation member after such an override in the job file only when that line is an unnamed `// DD` card and the dataset name does not settle it for the member (`flattened()`); lines read with `split_source_lines` |
| `jobs_running(program, limit, follow_calls)` | `program`, `jcl_files`, `step_count`, `steps` (`file`, `job` + `_step_row()`; with the source: DD rows carry `cobol_files` and the access the program's OPEN mode gives (`_program_access()` over `_step_access()`, `access_from: program`, as the job flow's `reads` / `writes`), and `dds_not_coded` lists non-OPTIONAL, non-SD SELECTs whose DD the step lacks), `source` (`program_info`), `files` (`_selects()`: `file_name`, `ddname` via `normalize_ddname`, `optional`, `assign_using` (DD unknown), `sort_work_file`, `declared_at`), `sources` + a `duplicate-declaration` caveat when several sources (any language) declare the name (`_also_named()`), `jobs` (`_job_flow()`, the first `JOB_FLOWS_SHOWN` (5) jobs, each with `step_count` and `run_order()`, `JOB_FLOW_STEPS` (40) steps each: `step`, `program` / `runs`, `from_procedure` / `invokes_procedure`, `condition`, `condition_means` (`explain_condition()`: COND=(code,op[,step]) and EVEN / ONLY in words, also on `_step_row()`; both through `add_condition()`, which adds `if_condition` when the step also sits inside an IF, #896), `runs_the_program`, `reads` / `writes` as `DD=DATASET` by `_step_access()` (and IDCAMS SYSIN commands as `DELETE DSN (delete)`) (STEPLIB-like DDs, SYSOUT, DUMMY and NULLFILE left out), `fed_by` (dataset -> the earlier step that wrote its base name), `control` (in-stream lines, at most `FLOW_CONTROL_LINES` (12), or a SYSIN / SYMNAMES member `LIB(MEMBER)` found under the root by `_ControlMembers` (stem, `CONTROL_SUFFIXES`, nearest folder first) with `_control_lines()`); for a utility, `_NoProgramUses`, so no program is parsed), with `follow_calls` `calls` (`codebase_index.call_chain()`: breadth first to `CALL_CHAIN_DEPTH` (6) over static targets and dynamic candidates, each program once with `also_called_by`; rows `program`, `called_by`, `via`, `depth`, `at` (first call site), `dynamic`, `language`, `file`, `also_in`, `analyzed: false` / `in_workspace: false`; notes for untraced dynamic calls and the depth limit) and `languages_run`, a `note` when no step runs it. JCL gap caveats (`_carry_index()`) are spelled out only for files in the answer or whose text (or a procedure it names) mentions the program (`_mentions()`); the rest are one counting caveat; `dataset_users` scopes them the same way by the dataset's base name | steps matched by `PGM=` or `effective_programs()` across the `jcl` index; source by file stem, else `_declaring_file()` (a `PROGRAM-ID.` text scan, never a parse: a utility such as SORT costs no parse of the root); a source that does not parse is an `analyzer-failed` caveat, the steps still answered; matched with `JclParseResult.steps_running()`; SELECTs of the unit only (`_contained_node_ids`), SD from `_file_facts` |
| `dataset_users(dataset, limit)` | `dataset`, `use_count`, `by_access` (access -> programs, `JOB.STEP` for a DD with no program), `jobs`, `jobs_by_effect` (`_jobs_by_effect()`: `change_it` {count, jobs: job -> every use in card order, `STEP: access` or the IDCAMS command, `by` its programs, `from` / `to` a utility's other datasets}, any access but read; `only_read_it` {count, jobs}), `uses` (dataset as coded, file, job, step, `programs`, ddname, disposition, `access` (`_step_access()`: a COBOL program's OPEN mode for the DD through `_ProgramUses` (SELECT -> DD, `CRUDMatrixGenerator` open modes; INPUT read, OUTPUT write, I-O update, EXTEND extend, `_combine()` with DISP: create when NEW, extend when MOD), else a utility's DD roles (`_utility_uses()`: SORT SORTIN/SORTOUT/OUTFIL FNAMES, IEBGENER SYSUT1/SYSUT2, ICETOOL FROM/TO, IDCAMS REPRO INFILE/OUTFILE or INDATASET/OUTDATASET), else DISP), plus one row per IDCAMS command in an in-stream SYSIN that names the dataset itself (`_idcams_named()`: DELETE, DEFINE ... NAME, RELATE, REPRO/BLDINDEX/PRINT INDATASET, OUTDATASET; `ddname: null`, `command`, `access` delete / define / read / write), `access_from` (program / utility / idcams command / disp), `disposition_access` when not disp, `copied_from` / `copied_to` on a utility's write / read (`_utility_datasets()`: the DDs and REPRO INDATASET / OUTDATASET it reads or writes), `access_because` when from the program (`_ProgramUses.because()`: each program's OPEN of the file behind the DD, mode and on-disk line via `_open_lines()` and `ParsedProgram.locate()`, plus, for DISP=SHR / OLD, that DISP says nothing about reading or writing), `location`, `temporary`), plus one row per DB2 table a DSNTEP2 / DSNTEP4 / DSNTIAD / DSNTIAUL step's SQL names (`_db2_utility_uses()`: the program direct or as the first TSO `RUN PROGRAM(...)` that `lucille.jcl.api.launched_programs` finds in SYSTSIN, else in PARM (`_first_run_program()`), `_control_dd()` in-stream or the member under the root, `_sql_statements()` split on `;` with literals blanked and `--` comments cut, `_sql_tables()` the changed table (`_SQL_CHANGES`) and FROM / JOIN reads; DSNTIAUL without `PARMS('SQL')` unloads each SYSIN table whole, an unload's SYSRECnn dataset in `copied_to`; `access_from: db2 sql`, `command`, `runs_as`, `sql`, `sql_from`, `sql_location`; matched qualified or by the last qualifier), `sql_programs` (`_sql_programs()`: `statements` index EXEC SQL rows naming the table, `change_it` / `only_read_it` {count, programs: program -> `VERB [cursor C] in PARA at file:line`}), `cics_programs` (`_cics_programs()`: the CSD decks under the root (`CSD_SUFFIXES`: `.csd`) read by `parse_csd` (from `lucille.defs.api`), each FILE whose `DSNAME` matches in `files` {`cics_file`, `dataset`, `group`, `location`}; the `programs` index's `UnitFacts.cics_files` (`codebase_index.cics_file_uses()`, from `io_facts.cics_file_facts()`: EXEC CICS READ / WRITE / REWRITE / DELETE / browse, `FILE(data-item)` resolved by `DynamicCallAnalyzer.resolve_variable`, trailing blanks dropped) naming one, split into `change_it` / `only_read_it` like `sql_programs`; an untraced `FILE(data-item)` is an `incomplete-analysis` caveat, and so are CICS file commands with no CSD deck under the root), `temporary_note`, and when nothing matched a self-explaining empty answer: `ddname_hint` (`ddname`, `datasets`) with a `note` saying the query was a DD name, else `suggestions` (at most 5 near dataset names: a qualifier run the query continues, or difflib near via `_similar_datasets()`; `&&` temporaries never suggested), else the bare `note` | `_cards()`: `all_dd_statements()`'s order (job-level DDs included, step `None`) with each concatenation member placed by `_Locator.flattened()`; `_matcher()`: base name (member / GDG generation stripped) unless the pattern has `(`; `_filter_regex()`: z/OS filter wildcards, `%` one character, `*` within a qualifier, `**` any number of qualifiers |

| `read_procedure(file, name, program)` | `name`, `kind`, `line_count`, `segments` (`file`, `start_line`, `lines`: consecutive lines of one file, a COPY member's its own), `section` / `paragraphs` | `ProcedureIndex` over the unit's PROCEDURE DIVISION; the range ends before the next header at its level (`_procedure_end()`); the last procedure runs from its last statement to the next Area A line or `END PROGRAM` (at most `_TAIL_LINES`); each expanded line through `locate()`, text from the file on disk; `MAX_PROCEDURE_LINES` (300) |
| `find_statements(verb, operand, role, literal, paragraph, file, program, limit)` | `scope` (file / workspace), `filters`, `match_count`, `by_verb`, `file_count`, `by_file` (top `BY_FILE_SHOWN`), `statements` (`location`, `program`, `verb`, `paragraph`, `section`, `text` (the on-disk line, fixed-format areas cut, `MAX_TEXT`), `operand_roles`), `other_forms` (`_other_forms()`: for verb `EXEC DLI`, the CALL rows naming a `_DLI_MODULES` literal, and the reverse for a CALL search that matched one: `form`, `statement_count`, `programs`, `note`), `also_check` when an operand search matched EXEC SQL (DB2 utility steps: `dataset_users`), with `operand` `programs_by_role` (`_programs_by_role()`: `changed_by` {count, programs: program -> `VERB at file:line`} for any role but read / condition, `only_read_by` {count, programs}, from every match before the `limit` cut), `suggestions` when nothing matched | `statement_rows()`: `own_statements()` of every unit, `statement_verb()` (`EXEC CICS X` / `EXEC DLI X` / `EXEC SQL X` / `statement_type`), operands from `XrefAnalyzer` references keyed by (line, statement class) (an item a `COPY ... REPLACING` member declares also under the name the member spells it with, from `ParseResult.expansion_replaced_names`: `operand=":P:-AMT"` finds `CURR-AMT`), plus an EXEC SQL statement's tables (`_sql_table_roles()`: qualified and bare, role `insert` / `update` / `delete` / `merge` for a data change's target, `read` otherwise, an OPEN / FETCH reading its cursor's tables via `_cursor_tables()`; a row whose line is only `EXEC SQL` shows the SQL text; `FACTS_VERSION` 9; 10 since `UnitFacts.cics_files` and per-site call candidates; 11 since lineage reports carry `written_names`); without `file` the `statements` index (`Workspace.index`, rebuilt like the others); a verb matches by word prefix; `literal` only on the first line (a caveat says so) |
| `change_scope(field, program, copybook)` | `field`, `copybook` when given, `found`, `reference_count`, `references` (file -> sorted lines: every xref reference of every matching data item, copybook lines in the copybook, declarations and comments out; the xref puts a statement's operands on its first line and counts a name once per statement, so each reference is widened to every line of that statement naming the field, up to the next line where a statement, paragraph, section or data item begins (at most 200 lines): a multi-line IF's reference-modified operands, an EXEC CICS `RIDFLD (X)` plus `KEYLENGTH (LENGTH OF X)`), `records` (the outermost ancestor of each match, as each program names it), `record_detail` (`record`, `programs`, `notes` for a REDEFINES or OCCURS DEPENDING ON at or above the field), `recompile` (programs declaring the field in their own source plus every program `CopybookImpactAnalyzer` finds COPYing a declaring member, directly or nested), `declared_in`, `recompile_through` when several members declare it, `note`; each program's `unresolved-copybook` caveats, prefixed with its file; an `ambiguous-name` caveat when the declarations sit in more than one file and no `copybook` was given. `copybook` (member name or file name, any case) keeps only declarations located in that member: AWS CardDemo's CUSTREC and CVCUS01Y both declare `CUSTOMER-RECORD` and its fields, so a change to one is not a change to the other's programs | `src/lucille/workspace/agent/tools/scope.py`: `Workspace.program_files()` each `cached_or_parse`d, `XrefReport.entries` of kind data-item or condition-name, with a definition (an undeclared name the xref lists for its references is not a declaration, CMD-C1), matched by name or by the name a `COPY ... REPLACING` member spells it with (`ParseResult.expansion_replaced_names`), qualifiers against `XrefEntry.ancestors`; the `programs` index for the copybook graph |
| `slice(file, field, direction, program, limit, aliases)` | `matched`, `statement_count`, `by_role`, `fields` (other fields of the slice), `ports`, `paragraphs` (`paragraph`, `statements`: `location`, `verb`, `role` data / control / decision / controlled, `text`, `flows` `SRC -> DST` or `tests F`), `aliases_not_followed`; `found: false` + `suggestions` | the unit's memoized `lineage` report in a one-report `LineageGraph`: starts from `_start_groups()`, a BFS over `_in` / `_out` with the alias-class rule, stopping at ports; an inexact alias edge (`overlay_class` and not exact) is skipped unless `aliases`. Rows keyed by parsed line (`_EdgeInfo.seq_line`), located with `ParsedProgram.locate()`; `control` rows are the `CobolStatement` ancestors of each data row's innermost statement (`_statements_by_line`, `_enclosing`); forward, `decision` rows are xref `condition` references to a slice field (qualified from `XrefEntry.ancestors`, a level-88 counting for its item) and `controlled` their `_statements_under()`; capped at `MAX_SLICE_STATEMENTS` (200) or `limit`. #796: the traversal is a pending-names loop (`follow_graph`) over an `_XrefIndex` (xref writes / tests keyed by qualified name, `written_on` / `tested_on` by line): a field with no lineage edge is still `found` when it is a lineage item (`matched`); backward, a literal / figurative / `SET` write of a slice field is a `data` row (`sets X`) and every field a `control` row tests joins the slice; forward, the writes of `controlled` statements are followed; a field with no flows gets a `note`. The walk is a `_SliceWalk` (`run`, `follow_graph`, `add_controls`, `_add_writes`, `_add_tests`); `_shown_rows` locates and orders its rows, `_slice_answer` builds the answer |
| `check_changes(files, since, report_all, limit)` | `lu cobol check edits --format json`: `findings` (`rule`, `severity`, `message`, `file`, `line`, `symbol`, `program`), `summary`, `checked`, `baseline` | the child `check` run (git baseline, `plan_check`, `ReferenceChecker`) |
| `unused_code(path, limit)` | `lu cobol analyze unused --format json`: `unused_copybooks`, `uncalled_programs`, `jcl_entry_points`, `summary` | the child `unused` run (`CodebaseGraphBuilder`, `UnusedCodeAnalyzer`) |
| `ask(question, max_lines)` | `question`, `ran` (`command`, `output`), or `note` when nothing was run | the child `ask` run (`plan()`, `answer()` in `lucille.workspace`'s `cli/ask.py`) |
| `run_command(args, timeout_seconds)` / `run_write_command(args, timeout_seconds)` | `command`, `exit_code`, `prefer_tool`?, `json` or `stdout`, `stderr`; no args: `commands`, `prefer_tool`, `not_served`, `usage` (+ `write_commands`, `write_flags` from `run_command`) | the child `python -P -m lucille` run (`src/lucille/workspace/agent/tools/commands.py`); `run_command` annotated `readOnlyHint=True` (`_READS_ONLY`), `run_write_command` `destructiveHint=True` (`_WRITES_FILES`) |
| `entry_points(kind, db, limit)`, `call_tree(names, depth, summary, db)`, `metrics(names, by, top, fields, db)` | the `lu scan` database readers' JSON (see `commands.py` above) | `lu entry-points` / `call-tree` / `metrics` in a child; annotated `readOnlyHint=False`, `destructiveHint=False`, `idempotentHint=True` (`_UPDATES_SCAN_DB`: they write only `.lucille/lucille-connections.db`) |
| `floorplan_map(command, query, id, to, kind, limit)` | `<root>/floorplan/graph.json` (`lu floorplan build`): `overview` (project, top-level parts and their children, flows, counts, recent work), `find` -> `items` (`id`, `type`, `name`, `description`, `path`), `show` (one item: `partOf`, children / files / endpoints, `dependsOn` / `usedBy`), `path` (`found`, `hops`), and, not yet in its description, `impact` and `crud` (*id*: `impact.impact_of` / `crud.crud_of`; a `crud` row or column is capped at `limit`, the cut in `truncated`); every answer carries `map_scanned_at`; `kind` (find only) is `module` / `file` / `endpoint` / `symbol` in any case, or the item types `function` (= symbol) and `external` (only parts outside the codebase), `query.KINDS`, #392 | `src/lucille/workspace/agent/tools/floorplan_map.py` over `lucille.workspace.floorplan.query.GraphQuery`; no map, an unknown id or an unknown kind is a `ToolError` |
| `check_claims(claims)` | `summary` (verdict -> count), `results` (`claim` echoed, `verdict` confirmed / contradicted / not_checkable, `why`, `evidence` up to 10 locations), `legend` naming every kind and the key aliases each claim accepts (`program` / `caller` / `callee` / `dataset` / `member` / `field` / `paragraph` / `procedure` / `target` for `subject` and `object`; a `reachable` / `unreachable` claim may put the file in `subject` and the procedure in `object`, swapped only when `subject` is present so an omitted `subject` never sets `file: None`; a key the claim already carries is never overwritten) | each kind answered from what the other tools use: `calls` the `programs` index's `UnitFacts.calls` (a dynamic row without `candidates_complete` makes a miss `not_checkable`); `copies` its `copy_sites`; `performs` / `reachable` / `unreachable` `callers_of(file, name)`'s procedure (FALL_THROUGH is no transfer); `writes_field` / `sets_only_in` `find_statements(operand, role="write", file)` for O and for every item sharing its bytes (`_storage_aliases`, from the `data-items` layout: an ancestor group, a REDEFINES / RENAMES item or another 01 record of the same FD / SD covering O is a sure write, cited `through` it; `_record_io_writes` adds a `READ` / `RETURN` of the file whose record area holds O as a possible write and `WRITE` / `REWRITE` / `RELEASE` record `FROM` x as a write of that record, #788; a partial overlap, a table element, a duplicated name or `INITIALIZE ... REPLACING` makes the claim not_checkable; when O cannot be placed a `sets_only_in` that would be confirmed is not_checkable, #778); `flows_to` `impact_of_change` field mode (a hit, dataset or table whose whole name is O -- a field's own or qualified name or a path step's, a dataset equal to O or its GDG base, a table or its unqualified name; never a substring, #776; a `may_be_overwritten` hit is contradicted when every overwrite is a MOVE, else not_checkable; an inexact one not_checkable); `reads_dataset` / `writes_dataset` `dataset_users` rows of steps running S (`access` in write/create/extend/update or read/update; only `access_from: disp` -> not_checkable). A `ToolError` (missing field, unknown program or procedure) is `not_checkable` with its text; claims past `MAX_CLAIMS` are cut with `truncated` |

Invariants:

- A reference location carries **no column**: xref's column is the
  statement's, not the operand's, and would mislead.
- `byte_offset` 0 is reported (`_worth_showing`): `0 in (None, [], False)` is
  True in Python.
- xref's notes about undeclared names are passed on only when the answer is
  about an undeclared or unknown name (`_UNDECLARED_CAVEATS`); elsewhere they
  are tokens a model pays for and cannot use.
- Lint keeps errors when the list is cut: ordering is severity, then source.
- Enumerated arguments are case-insensitive: `lint`'s `rules` and
  `min_severity` like `business_rules`' `kind`, `diff_programs`' `category`
  and `gen_fixtures`' `mode`.
- `where_from` / `impact_of_change` with `program` and no `file` limit the
  start to that PROGRAM-ID wherever it is declared (an unknown one is a
  `ToolError` with close names); before, `program` was dropped and every
  program answered.
- A name `explain_symbol`, `record_layout` or `callers_of` cannot find in the
  selected unit, but another unit of the same file declares, gets
  `declared_in_program_units` and a `hint` to pass `program=`
  (`_declared_elsewhere`): the default unit is the outermost, so a name only
  a nested program declares otherwise reads as missing.

Locking: a `ToolSpec` with `locked=False` (`_UNLOCKED`: the `scan` and `cli` tools, which only run a child process and read nothing the server caches) runs without `Workspace.lock`, under `Workspace.cancel_scope()` (a thread-local cancel flag; `check_cancelled()` reads it instead of `Workspace.cancel` while it is set, and a call cancelled while queued never runs), so a long command leaves the other tools answering; hints and the answer budget apply as for the locked calls.

Tool selection (`tool_groups.py`): `TOOL_GROUPS` (`core`, `data`, `jcl`, `edit`, `map`, `scan`, `cli`) and
`select_tools(spec, workspace)`; `--tools auto` (the CLI default) is `core`,
`edit`, `scan` and `cli`, plus `jcl` when `Workspace.has_jcl()` and `map` when the root holds `.lucille/floorplan/graph.json`; `build_server(workspace)` defaults to
`all`. `instructions_for(enabled)` sends `INSTRUCTIONS` (incl. the
"search so that nothing is missed" checklist: start with a tool, trace every
branch, every form of a service, repeat what the tools flag, JOB card and
file, counts that match) plus one guide paragraph per offered group and
names the tools left out. `compact_schema()` strips pydantic's
`title`s and the `anyOf [T, null]` / `default: null` of optional arguments
from each advertised input schema (arguments are still validated against
the signature), and the docstrings and `Field` descriptions are one line:
together about 43% fewer schema characters for `all` than before.

### PL/I and assembler

`languages.py` reads every `.pli` / `.pl1` (through `lucille.pl1.api`) and `.asm` / `.s` / `.hlasm` / `.alc` / `.mlc` / `.assemble` / `.asmpgm` (through `lucille.asm.api`;
`.mac` stays a source not analyzed) file under the root
that `lucille.toml` does not count as COBOL (PL/I with COLLECT_ALL: a
statement the parser cannot read is skipped and named in a `partial-parse`
caveat, and the lexer's problems, such as an unterminated string, get one
too; assembler likewise with COLLECT_ALL since #74: a statement that raises,
such as an unreadable macro member, is skipped with a `partial-parse` caveat
and the file keeps its other calls), into a `SourceFacts`: `program_id`
(PL/I `program_name` / the first CSECT, else the stem), `entries` (stem,
PL/I `ENTRY` and the main procedure's `entry_names`, assembler CSECTs and
`_assembler_names()`), `sections`, `calls` in the `_calls` row shape
(PL/I: one row per `(target, CALL|FETCH)`, an aliased call's
`external_name` half skipped so the row is the real program with
`local_name`; an entry variable or dynamic call is `dynamic` with no
candidates; assembler: `subprogram_call` deps by `command`, an `EPLOC=`
one `dynamic` with the `DC` value as complete `candidates`, `EXEC CICS
LINK` / `XCTL` from `PROGRAM(...)` in `raw_operands`), `includes`,
`services` (assembler CICS / SQL / MQ / IMS). The `languages` index
(`Workspace.index`, tree stamps plus each file's) re-reads only files whose
stamp changed (both parsers ship with lucille: no "not installed" path,
removed 2026-11-19). It is not part of `FactsStore`: the parses are
cheap, but the index itself is saved with `FactsStore.save_extra("languages")`
and reloaded on a restart, so only changed files are re-read.
`MEMBER_SUFFIXES` name a language's include files (PL/I `.inc` / `.incl` /
`.plinc` / `.pli` / `.pl1`, assembler `.mac` / `.maclib` / `.asm` /
`.asmcopy`; never `.cpy`, a COBOL copybook); `member_files()` finds them.

`_absorb_other_languages()` (end of `_build_programs`) adds each analyzed
source as a `UnitFacts` (`language`), its includes to `copy_sites` (with
`language`), and rewrites the graph's `call_edges`: an edge to a foreign
unit's entry name goes to the unit (`entry` set, like #521), and each
foreign row becomes edges (`cics-link` / `cics-xctl` by `via`, else
`call`). So `codebase_overview` (`language`, `program_units_by_language`,
`_other_language_caveats()`: one per read language with `LIMITS`), program-level `callers_of`,
`check_claims` `calls` (the callee's entry names count) / `copies`, and the
JCL tools (`_other_language_source()`: `jobs_running`'s `source`,
`jcl_job`'s `program_sources`, looked up once per program name per call) all see them. `program_brief` and
`callers_of` on such a file dispatch through `_other_language_path()`
(`_other_language_brief()`); every other file tool hits
`Workspace._refuse_other_language()`, a `ToolError` naming the tools that
read it. `Workspace.other_sources()` leaves out suffixes whose parser
imports. `impact_of_change` treats a name in `copy_sites` as a member and
lists `included_by_other_languages`.

## Prompts

`prompts.py`: one function per prompt, returning the request text (a
user message); `PromptSpec.description` is the function's docstring. Each
names the tools to call in order and ends with the shared `_METHOD`
paragraph (cite `file:line`, read the caveats, narrow a truncated list).
The prompt *names and arguments* are surface (interface-contract.md); the
text is not. A test checks every prompt names real `CobolTools` methods.

## Envelope

`Workspace.read_text` decodes a program as the CLI does
(`read_program_source`, #522): a cp1252 / Latin-1 program is parsed, not
refused, and a lossy decode is an `incomplete-analysis` caveat on every
answer about it. The plain text scans (`jcl_index`, `jcl_common`,
`callers`: PROGRAM-ID, dataset and literal searches) read through
`lucille.core.source_io.read_source` too, instead of latin-1 or UTF-8 with
replacement, so they see the same text. The `read_source` tool
(`structure._source_lines`) picks its codec with
`lucille.core.source_io.detect_file_encoding`, which checks a UTF-8 / cp1252
verdict over the whole file as the parse does, then streams.

Every tool returns `{"surface_version", "answer", "caveats", "truncated",
"program"?, "next"?}` (`Response.build`). `surface_version` is
`MCP_SURFACE_VERSION` (2 since `floorplan_map`, 3 since `run_command`, 4 since `run_write_command` and the `scan` group, 5 since `metrics` took `minimum` and `unreachable` (bug hunt 1212), 6 since the golden also pins the 18 lucille.mock tools served beside them (`tools/mcp_surface.py` adds them with `add_mock_tools`), when 11 were added (2026-12-15)); `tests/mcp/golden_tools_list.json` pins the
the MCP tools list it stands for (names, read-only hints, input schemas without
prose; `tools/mcp_surface.py --update` refuses a changed surface under the
same version, #63). Two passes in `lucille/mcp/cobol.py`'s
`off_loop`, not in `CobolTools` (a Python caller gets neither): `hints.add_hints()`
adds `next`, at most `MAX_HINTS` (2) `tool(arg="v")` strings derived from the
answer alone, naming only offered tools, and never failing the call; then
`envelope.fit_budget(result, max_answer_bytes)` (`--max-answer-bytes`,
`DEFAULT_ANSWER_BYTES` 24000) halves the answer's
largest list from the end until it fits, each cut a `truncated` entry with
`reason: "answer budget"` (an earlier `limit` cut keeps its `total`); once
every list is down to one item, the answer's longest strings (over 200
characters) are halved, each cut with `shown_chars` / `total_chars`. The
size is `envelope.wire_size()`: the `structuredContent` plus the text copy
sent beside it, JSON-escaped. `_on_the_wire()` makes each tool return a
`CallToolResult` whose text copy is `wire_text()` (compact JSON): left to
FastMCP it was pretty-printed, and an answer cut to 24000 compact bytes
went out at about three times that. Still over once every list is at one
item and every long string halved, `_trim_envelope` cuts the envelope (sweep
O5: `codebase_overview` asked for 2 KB answered 4.4 KB, most of it caveats
and the cut records): `next` goes, `caveats` are halved (never below one; a
`caveats` entry in `truncated`), the `answer budget` entries fold into one
(`field` the comma-joined cut fields, `fields` their count). Then, on a trial
copy (`_drop_to_fit`): the answer's one-item lists are emptied largest first,
the last caveat goes, and the folded entry drops `field` (keeping
`fields`), each only while still over -- the record of the cuts goes last.
The trial is kept when it fits; otherwise (a budget below the scalars and
short strings, which are never cut) the one-item lists stay. The old rule
emptied lists only when emptying all of them fit, so 2,000 bytes asked got
2,184 (root-cause table 2026-11-13, O5). A location anywhere in `answer` is
`{"file", "line", "column"?}` in the file on disk, root-relative when it can
be; `null` with an `unmapped-location` caveat when the source map has no
entry. `caveats[].kind` is closed: <!-- okf:gen mcp-caveat-kinds -->`unresolved-copybook`, `partial-parse`, `analyzer-failed`, `incomplete-analysis`, `ambiguous-name`, `duplicate-declaration`, `unmapped-location`, `program-unit-selected`<!-- /okf:gen -->.
A new kind or a changed shape bumps `MCP_SURFACE_VERSION`. A request that
cannot be answered at all (path outside the workspace, unknown program unit,
bad severity) raises `ToolError`, which the SDK returns as an error result.

## Workspace

- **Shared analysis facts.** `ParsedProgram.context(unit)` keeps one
  [`ProgramContext`](analysis.md#calling-conventions) per unit per parse;
  `.xref(unit)` / `.flow(unit)` read it under `stdout_to_stderr()`. Tools use
  these instead of constructing `XrefAnalyzer` / `ProgramFlowAnalyzer`
  (`common._flow`, `navigation.statement_rows`, `explain_symbol`, the slice's
  `_XrefIndex`, `program_brief`'s debt and the codebase index's health).
  `ParsedProgram.report(name, unit, build)` still memoizes the other reports.
- **Guard.** `Workspace.resolve()` resolves symlinks, then `_within()`
  accepts anything under the root and, under a kept copybook directory
  outside the root (`_outside`), only a *member* (`_member_of`): suffix in
  `COPYBOOK_MEMBER_SUFFIXES` (lower-cased `CopybookSearchPath().extensions`:
  `.cpy`, `.cbl`, `.cob`, `.copy`, `.dcl`, `""`) and no dot-named component below the
  directory. A non-member there gets "not a copybook member"; anything else
  "outside the workspace". The index walk (`program_files()`,
  `files_named()`) applies the same `_within()`, so a symlink out of the
  root is never indexed (#544). The link-edit deck index (`link_decks.py`)
  is built from `files_named()` too, stamps every deck it reads (an edit in
  place leaves the directory mtime alone) and skips a deck it cannot read
  rather than failing `program_brief` / `callers_of` (#84).
- **Refused copybook directories (#544).** `_use_config()` asks
  `_refusal(dir)` of each resolved `copybook_path` entry: under the root is
  always fine; refused are the filesystem root, an ancestor of the root, the
  home directory or an ancestor of it (`Path.home()`), anything under
  `REFUSED_SYSTEM_DIRS` (`/etc`, `/proc`, `/sys`, `/dev`, `/boot`, `/run`,
  `/var/run`), and a path with a dot-named component. Refused entries are
  removed from the config itself (`dataclasses.replace`), so the parse and
  `CodebaseGraphBuilder` never search them, and listed as `(entry, reason)`
  in `refused_copybook_dirs`. `_parse()` adds an `unresolved-copybook`
  caveat naming them only when the parse has an unexpanded COPY, or a COPY
  expanded from a bundled stand-in in `SYSTEM_COPYBOOK_DIR` (the real member
  may sit in a refused directory; `_bundled_members` reads the source map,
  and the caveat names the stand-ins) (no new caveat kind); `lu mcp` (`lucille.mcp.api`) prints one stderr warning per
  refused directory.
  The same rules apply to every config source (found, `--config`, built in
  code).
- **Bare copybooks.** `_parse()` wraps a source with no division header
  (`lucille.cobol.layout.copybook.wrap_copybook_fragment`, the gen-data skeleton) so `record_layout` on a
  `.cpy` finds its records, and `_unwrap_source_map()` maps the wrapped lines
  back to the file's own (skeleton lines map to nothing) -- through the
  expansion source map when copybook dirs are set (#536). A wrapped copybook
  with no 01 / 77 then has its items grouped under gen-data's made-up
  `<STEM>-RECORD` (`Workspace._group_fragment`, through `group_fragment_records`) with one `incomplete-analysis`
  caveat naming it (offsets and SYNC slack count from its start), so `record_layout` / `explain_symbol` give the offsets
  gen-data writes (`FB OF F3-RECORD` at 3, not 0); a level 02-49 item still
  outside every 01 (before a copybook's first one) gets the
  `flag_record_layout` line "outside any 01 record", whose effect
  `_unresolved_layout_effect` words (#555). Only a file that is
  not a program file by suffix is wrapped (a `.cbl` with no division header
  stays a failed program, not a `COPYBOOK-LAYOUT` one in the codebase
  indexes), and every answer on a wrapped file carries an
  `incomplete-analysis` caveat: the skeleton's PROGRAM-ID, procedures and
  "every field unused" are not facts about a program.
- **Config.** `_root_config_file(root)`: `lucille.toml` (or `pyproject.toml` with `[tool.lucille]`) in the
  root itself, never the CLI's walk-up (`find_config_file`) -- a parent's
  file does not count. Unless the CLI was given
  `--config`/`--no-config` (`args._config_explicit`), which passes the
  config in and fixes it. Otherwise `refresh_config()` (run by `config` and
  `resolve()`) re-checks the root's `lucille.toml` and compares its `(mtime_ns, size)`; a
  change reloads it, recomputes the guard's directories and clears the
  cache. A `ConfigError` (`lucille.core.config`) becomes a `ToolError` and is retried next call.
  Copybook paths, source format, `debug_lines` and `define` come from it (`define: [X=]` is
  the empty value, as the CLI reads `--define X=`); no
  tool takes them.
  `project.abend_programs` too: `Workspace.site_settings()` wraps
  `using_site_abend_programs()` (thread-local, so the warm-up thread and a
  tool call cannot cut each other's list) around every public tool method
  (`BaseTools.__init_subclass__` wraps them), every `compute_facts()` and
  each warm-up index build; the facts key includes the list (#900).
- **Parse.** Always `COLLECT_ALL`. With copybook paths it expands with
  `skip_missing_copybooks=True`, so a missing member is left as written and
  the rest still expand; the bundled CICS stand-ins are appended to the
  config's paths (`with_system_copybooks`), so `COPY DFHAID` and
  `COPY DFHBMSCA` expand the same way they do for the single-file CLI. Any
  other `PreprocessingError` (circular COPY, a
  size or nesting limit) falls back to a plain parse with an
  `unresolved-copybook` caveat rather than failing. Each "COPY X was not
  expanded" parse warning becomes its own caveat; parse errors become
  `partial-parse`. `>>DEFINE` symbols are applied before a plain parse, as
  the CLI does.
- **Locations.** `ParsedProgram.locate()` maps an expanded-text line through
  `expansion_source_map` (identity when nothing expanded) and adds
  `source_column_offsets()` ([analysis/lint.md](analysis/lint.md)) to a
  known column.
- **Cache.** LRU keyed by resolved path (`--cache-size`, default 32). An
  entry is reused only while the stamp of the program and of every
  copybook its source map names (`(content digest, size)`), **and of every
  copybook directory and its immediate subdirectories** (its listing: names,
  kinds, link targets with their target's inode, and program roles,
  `_facts_cache._entry_key`) is
  unchanged. The directories are what catch a member that was missing and
  has since been added, or a skipped `.cbl` program that became a record:
  the parse read no file of it. A file replaced under its name by one of
  the same kind and role leaves the directory's stamp as it was.
- **Threads.** `Workspace` is not thread-safe (cache, `redirect_stdout`).
  `lucille/mcp/cobol.py` runs each tool through `anyio.to_thread.run_sync(...,
  abandon_on_cancel=True)` holding `Workspace.lock`, so the event loop stays
  free and calls run one at a time. A cancelled request sets the call's
  `threading.Event` (`Workspace.cancel`, #59): `Workspace.report_progress`
  calls `check_cancelled()` before each file, so the abandoned thread raises
  `Cancelled` there and frees the lock; a pooled compute drops the files not
  started and waits for none running (`pool.shutdown(wait=False,
  cancel_futures=True)`), drops the pool failures it had not retried yet,
  nothing is saved, and a call cancelled while still queued for the lock
  never starts; a call waiting on a pooled warm-up checks every 0.1 s; a
  child `lu cobol` run (`check_changes`, `unused_code`, `ask`) is
  checked every 0.25 s and killed with its process tree (#160).
  `Cancelled` is a `BaseException`, so a tool's `except Exception` never
  turns it into a caveat. The warm-up (`cancellable=False`) is never
  cancelled.
- **Logging and status (#65).** `facts.py` and `warmup.py` log through
  `logging.getLogger(__name__)` (the `lucille` tree): a cache or row that
  cannot be read or written, a dead worker, a failed warm-up at WARNING;
  each compute's file count and time at INFO. `lu mcp --log-level`
  (default WARNING) / `--log-file` set it up (`mcp/api.configure_logging`,
  stderr unless a file: stdout is the protocol; the stderr handler writes to
  whatever `sys.stderr` is at emit time). The `lucille://status`
  resource (`mcp/cobol.server_status`, `FactsStore.status()`) is read
  without the locks.
- **Per-file caps (#42).** `Workspace.max_file_bytes` (None in the
  library) is checked in `_parse()` with `lucille.core.isolated.oversize_reason`
  before the file is read: a tool call on a larger program raises
  `ToolError`, and its facts are a failure (not transient, so kept on disk).
  `FactsStore(timeout_seconds=)` goes to `iter_isolated`, so a pooled parse
  that overruns has its worker stopped and the file fails with
  `timed out after ...` (not transient: not retried, kept on disk). A parse
  in the server process (`--workers 1`, or under `PARALLEL_THRESHOLD` files)
  cannot be stopped. With no `timeout_seconds`, `iter_isolated` takes
  `$LUCILLE_ITEM_TIMEOUT` (`inherited_timeout()`, set by `lu scan` for the
  commands that store its results), and `_compute` then pools even a few
  files, so the deadline holds. Each pool worker keeps its copybook lookups
  for its life (`keep_copybook_lookups()` in `_set_up_worker`). The pool's workers get the cap through
  `_init_worker(root, config, max_file_bytes)`. Both limits are part of
  `_config_key()`, so changing either starts afresh, and so is the root's
  preprocessor fingerprint (`lucille.core.preprocessors`, #197); each file's
  `_stamp` (the facts cache's) holds its own nearest config's, so a parse
  cached before a hook edit is not served after it.
  `Workspace.program_files()` sniffs a suffix-less member (or a program
  suffix in a copybook folder) with `_has_program_id`: a PROGRAM-ID in the
  first 64 KiB and no JOB or PROC statement (any name, `//@jobname@ JOB`
  too): a JCL member compiling programs from in-stream data is no program
  (#197). `_MEMBER_JOB` takes any job name likewise; neither takes a name
  with a `*` (`//0001* JOB ...` is a COBOL comment line: sequence area, then
  `*` in column 7), and the verb ends at a blank or the line's end
  (`//0001 PROC.` is a COBOL paragraph). `lu mcp` and the
  mock server's COBOL tools (`mcp/mock._cobol_server`) default them on
  (`lucille.toml`'s `[cobol.limits]` first); the library defaults are off.
- **Progress.** The cross-program tools take a FastMCP `Context` (annotated
  with the bare class, `MCPContext`: `Context[...]` is not detected).
  `off_loop` sets `Workspace.progress` for that one call; `FactsStore._compute()`
  in `facts.py` reports `(done, total, "reading FILE")` per file, sent
  through `anyio.from_thread.run(ctx.report_progress, ..., token=...)` at
  most once a `PROGRESS_INTERVAL`. The token is taken on the event loop in
  `off_loop`: a call waiting on the warm-up thread's pooled build is
  reported from that thread, which anyio did not start; the warm-up build
  reports too (it used to compute with reporting off, so no progress was
  ever sent while the first call waited on it). A listener that raises is dropped, never fails the
  build.
- **Members read badly.** `_parse()` maps every lexer / parser problem's
  line (`_member_diagnostics()`: `ParseError.line_number`, or "line N" in a
  warning) through the source map; each COPY member one lands in gets an
  `incomplete-analysis` caveat ("copybook X was read with N lexer or parser
  problem(s)", most often a member read in the wrong source format), and
  `ParsedProgram.degraded_names` holds the data names its text declares
  (`names_declared_in()`, read in both formats; the fixed-format reading through `code_area` / `is_fixed_comment_line`, [preprocessing.md](preprocessing.md#column-helpers)). `lint` withholds the
  undefined-name findings about those names (`_without_degraded_undefined()`,
  with a caveat); `record_layout` (not found) and `explain_symbol`
  (undeclared) add `declared_in_degraded_copybook` and a `hint`
  (`_degraded_declaration()`). `decode_record` compares the decoded
  record's fields with the PICTURE entries of that record in the member's
  text (`_missing_fields_caveat()`). The `partial-parse` caveat and the
  "not expanded" warnings cite each line as `file:line` on disk
  (`_describe_error()`, `_cite_expanded_lines()`), not as a line of the
  expanded text past the end of the program.
- **Report memo.** `ParsedProgram.report(name, unit, build)` keeps each
  analyzer report beside the parse, so `program_brief` and `callers_of`
  share one flow graph and the cache drops both together.
- **Lint grading.** `_copybook_item_names()` takes from the source map the
  data items declared only inside a COPY member, so `lint` grades an unused
  copybook field as info, as the CLI does (the CLI finds the same set by
  diffing an unexpanded parse).
- **Indexes.** `Workspace.index(name, build)` keeps one value per name with
  the stamps its build returned, and rebuilds when any changed; `_use_config`
  drops them all. `tree_stamps()` stamps every directory under the root, so
  an added or removed program is noticed without re-reading every file.
  `_stamp` stamps a directory by its listing (`facts_stamp(path,
  hidden=True)`: the names in it, hidden ones too, each one's kind, where
  each link points and whether each regular file, `.cpy` too, is a
  program: a configured program extension may be `.cpy`; PR 161), not its mtime, so a file replaced under its own name stales only
  its own stamp, not every program that stamped its folder; a member that
  becomes a program (or a folder) still changes it.
- **stdout.** Over stdio stdout is the protocol; tools run library code
  under `stdout_to_stderr()`, and the server logs at WARNING.
- **End of input.** `run_stdio` serves through `_serve_stdio`, not
  `FastMCP.run("stdio")`: the SDK ends the session as soon as stdin closes
  and drops a request still in flight, so a client that writes its requests
  and closes stdin lost the last answer (CMD-C8, found by parser-harness).
  `_DrainingInput` holds end of input until `_OwedAnswers` has seen an
  answer (or a `notifications/cancelled`) for every request id read;
  `_AnsweringOutput` notes the answers written. Only a request the SDK will
  answer is owed (`_is_request()`: `"jsonrpc": "2.0"`, a string method, a
  string or integer id, `params` absent or an object); one failing that gets
  a log notification only. The wait is bounded by `DRAIN_LIMIT_SECONDS`
  (2400, past the longest call), so an unanswered request cannot keep the
  process alive after the client is gone (#335).

## Cross-program indexes

### What is kept so a question parses nothing

Three things a whole-root answer used to parse again on every command are
kept in the facts store's cache directory (2026-11-28; `FACTS_VERSION` 13; 14 since `FileFacts.uses`; 15 since `LineageFacts.start_names`):

* `FileFacts.scope` (`ScopeFacts`): whether the file is a copybook, its
  unit names, the COPY members it could not expand, and `declared`, every
  data item and condition name it declares (`XrefAnalyzer.declared_names`)
  under each spelling a `COPY ... REPLACING` gives it. `None` when the file
  did not parse or the names could not be read: `change_scope` then parses
  the file as before.
* The facts themselves are in the scan database too (schema 7): `scope_store.write` stores each file's `facts_json.encode(facts)` (everything but the `HEAVY_FIELDS` and the scope rows, as JSON: the scan database is in the checkout and may be shared, so it never holds a pickle) in `scope_files.core`, and `FactsStore._load` starts every file the per-user cache does not hold from `ScopeDatabase.core_facts()` (`facts_json.decode`, an equal `FileFacts` with `heavy` False). A row is used under the same key and stamps as a cached one; one that cannot be decoded is left out and that file is computed. So the `programs` index and what reads it (`callers_of`, `program_brief`'s call tree, `dataset_users`, `jobs_running`, `change_scope`'s recompile list) answer without a parse on a machine whose own cache is empty.
* The `HEAVY_FIELDS` are there as well (schema 8): `scope_files.heavy` holds `facts_json.encode_heavy(facts)` (the lineage reports with their `edge_files`, `lineage_problems`, the statements), and `FactsStore._load_heavy_scan` puts them back for the files the per-user cache has no heavy row for (`ScopeDatabase.heavy_facts(paths)`, same key, same stamps), then marks those files to be saved in the per-user cache. `where_from` and the other readers of the `lineage` index so need no parse either.
* `scope_store.synced()` also keeps the call-graph part of each file it writes where the call-graph commands look for it (`_keep_graph_parts`: `CodebaseGraphBuilder.keep` into the scan database's `file_results`, namespace `graph`, under the file's path from the root), so `lu cobol analyze copybook-impact . --cache-dir DB` and `codebase-graph` run from the root do not parse that file again. Only when the process is at the root and the config changes nothing about the parse but the copybook path (`_parses_as_graph_command`: no `define`, `source_format`, `debug_lines`, `abend_programs`); a part with errors is never kept.
* `synced()` writes while the facts are computed: `FactsStore.on_computed` (a `(thread id, callback)` pair; `_announce` calls it from `_keep` and the serial compute, only on that thread, never for transient facts, and logs a failing callback instead of raising) hands each file's facts to `_Streamed`, a writer thread that writes them 64 at a time (`ScopeDatabase.write`, then `_keep_graph_parts` inside `batched_cache_writes()`). When the computation is stopped (Ctrl+C) or fails, `close(discard=True)` drops what is still queued (what was committed stays). A batch that fails to write (a database another writer keeps locked) stops the streaming the same way, so the rest wait one timeout in the final write, not one each. After the computation only the facts it did not write are written, so the parent no longer holds every file's facts until the end. `ScopeDatabase.write` uses `synchronous = NORMAL` and returns whether it wrote. `_field_flow` and `_file_facts` take the unit's `parsed.context(unit)`, so lineage and the record layout share the xref and value tracker the other indexes built.
* When the checkout has a scan database with the scope tables (`lu scan`, schema 6 or later), `change_scope` reads them through `scope_store.py` (`ScopeDatabase.known(paths, leaf)`: each file's unit names and unexpanded COPYs, and through the `scope_names` index which files declare the field; `rows(path)` for those only) and does not load the facts store; a file with no current row comes from the facts store and is then written there (`write`). Rows are valid for `FactsStore.config_key()` while their stamps hold.
* `find_statements` over the root reads the same database (`navigation._root_statements`): `scope_store.synced()` first gives every program file a current row (the files without one come from the facts store with their statements and are written), then `ScopeDatabase.statements(verb=, operand=)` hands back only the rows of that verb or naming that operand (the `statements` and `statement_operands` tables) and `find_statements` applies its own tests to them, so the answer is the one the `statements` index gives; `survey()` gives the failed files and caveats, `verbs()` the verbs to suggest from. A search that matches nothing by operand reads the rows again without the operand cut for its suggestions. With no scan database, or a file the database could not take, the `statements` index answers as before. `dataset_users` takes the EXEC SQL statements naming a table the same way (`navigation.statements_of`).
* The DDs a program opens (`jcl_common._ProgramUses`, behind `dataset_users`, `jobs_running` and the step tools) come from the scan database too: `FileFacts.uses` (`jcl_common.file_uses`: per program unit, DD -> open modes and each OPEN's file and line, computed with the file's other facts) is written to `scope_files.uses` and as rows to `program_dd_uses`, and `_ProgramUses._stored` reads it for the source file of the program a step runs. A file whose uses were not kept (its file use could not be analyzed) is parsed as before, so the caveat is still reported.
* `FileFacts.scope_rows` (kept in the `scope` column of the file's row and read back one file at a time by `FactsStore.scope_rows()`, so the tools that load the `HEAVY_FIELDS` do not pay for it): for each
  program unit, one `tools.scope.ScopeRow` per declared name with the
  declaring file, its ancestors, the layout notes and the lines of the
  statements that refer to it (`tools.scope.file_rows`, the same code the
  parsed path runs). `change_scope` adds the rows up (`_Totals`): a file
  whose `declared` lacks the field contributes only its unit names and
  unresolved COPYs; one that has it contributes its kept rows; only a file
  without scope facts is parsed. Same answers as before on 144 fields of 7
  parser-eval shops; on a 310-program copy of CardDemo 33 s became 2.2 s,
  and `lu ask` about a field (which runs it) 34 s became 2.9 s.
* The `jcl` index: `JclFile.stamps` holds the stamp of the file, the
  procedure libraries searched and their members; `jcl_index` serves a file
  of the last build again while those hold (`JclFile.current`) and the
  `Libraries` are the ones that build searched, and saves the index with
  `FactsStore.save_extra("jcl", ...)`, so the next command parses only the
  JCL that changed (`jobs_running` on 380 jobs: 2.1 s to 1.1 s).

Tests: `tests/workspace/agent/test_mcp_change_scope.py` (kept rows equal the
parsed answer, a second command parses nothing, an edited program alone is
parsed; the scan database gives the same `change_scope` and
`find_statements` answers without a parse), `tests/workspace/agent/mcp_jcl_tools/test_program_uses_database.py` (`dataset_users` and `jobs_running` from the scan database), `tests/workspace/agent/test_facts_scan_database.py` (the JSON forms give back equal facts and heavy fields; an empty facts store answers from the scan database, `where_from` included; the call-graph command reads the parts the facts pass kept, row for row what it writes itself) and `tests/workspace/agent/mcp_jcl_tools/test_jcl_index_reuse.py`.


`codebase_index.py`, over `facts.py`. Every index is assembled from the
per-file `FileFacts` of `Workspace.program_files()` (`lucille.toml`
`extensions`, default `.cbl`/`.cob`/`.cobol`; hidden directories and
copybook directories inside the root skipped), given by
`facts.surveyed()` -> `store_for(workspace).facts()`. `compute_facts()`
parses a file once with `cached_or_parse()` (a current cached parse is
reused, a fresh one never enters the LRU) and takes from that parse what
every index needs: `UnitFacts` (`_unit_facts`), its `GraphPart`
(`CodebaseGraphBuilder.absorb()`; the index joins them with `assemble()`),
`LineageFacts` per unit, health rows and redundancy fingerprints, and
`StatementRow`s. `FileFacts.stamps` are the parse's stamps (the file, every
copybook the expander opened -- the source map's files plus
`ParseResult.expansion_copybooks`, so a member that only COPYs another is
stamped too, #763 -- and the copybook directories), so after an edit only the
stale files are recomputed; the index's own `tree_stamps()` still notice an
added or removed program.

`FactsStore` (`Workspace.facts_store`; `store_for` makes an in-process,
memory-only one when the CLI set none): with `workers > 1` and at least
`PARALLEL_THRESHOLD` (12) stale files, `lucille.core.isolated.iter_isolated`
with a `spawn` context (#58), whose warm-up (`_init_worker`) dup2s stderr
over stdout and builds its own `Workspace` from the vetted config (a set-up
that fails is recorded, and each file then fails with `RuntimeError: worker
start-up failed: ...`); a worker that dies costs only its file (`failed`),
never a neighbour or the index. A failure that is the pool's (a dead worker,
a result that could not be sent back, `MemoryError`, a worker that could not
set up: `_transient(reason)`, `transient=True`) is never written to the disk
cache, so a restart computes the file again (#56); within one server those
files run once more on their own in a one-worker pool (`_retry_alone`), and
a file that fails its retry is in `FactsStore._retried` and served as failed
until it changes, never re-run in-process. A cancelled request closes the
generator, which stops the workers (#59). Workers that keep dying while starting up (`iter_isolated`'s `RuntimeError`) fail the files left transiently, not the request. With `cache_dir` the facts are kept in
`facts-<sha of root>.sqlite` (stdlib `sqlite3`, #57), one row per file
(`path`, `core`, `heavy`), under a key of
`FACTS_VERSION`, `lucille.core.build_fingerprint()` (the running code, #61), the Python version and the config,
held in its `meta` table; another key rewrites every row, an unreadable
database is deleted with its journal files (`_drop_database`) and is no cache, a locked one is only skipped. `_save()` writes, in one `BEGIN IMMEDIATE` transaction (the key check and the writes atomic against another server; `DB_TIMEOUT` 2 s, then a counted save failure, the rows kept dirty),
only the rows of the files in `_dirty` (computed since the last save) and
deletes those in `_gone` (left the root) or now transient, so an edit costs
one row, not the whole cache. `HEAVY_FIELDS`
(`lineage`, `lineage_problems`, `statements`, ~90% of the bytes) are kept
out of the `core` column (`FileFacts.heavy` false there) in the `heavy`
column, checked against the file's stamps and key on read, all in one read (`_load_heavy(paths)`), loaded only by `facts(heavy=True)` /
`surveyed(heavy=True)` -- the `lineage` and `statements` builds; a heavy
column that is missing or stale recomputes that file. Each column is a
compressed pickle (`_pack`: zlib level 1 over the pickle; `_unpack` reads
a bare pickle written before that as it is, told apart by its first
byte), about a sixth of the room: a 5,000-program checkout's facts were
1.7 GiB of the 2 GiB the per-user caches may hold. The pickle cache of
earlier versions (`facts-<sha>.pickle` and its shard folder) is removed on
first load (`_drop_legacy`). Re-validation is cheap: `FileFacts.current()`
takes a memoized stamp function so a copybook shared by N programs is
stat-ed once per check, and `Workspace.program_files()` keeps each
directory's resolved listing while the directory's `(mtime_ns, size)` holds
(`_resolved_in`, `_stat_stamp`; not kept while it is younger than `_SETTLED_NS`, dropped once the directory is no longer walked), so an
unchanged tree costs a `stat` per directory, not a `resolve()` per file. So a
restart loads the core in about a second and pays for lineage only on the
first `where_from`. `load_extra(name)` / `save_extra(name, value)` keep
other pickles under the same key (the `languages` index uses it).
`warm_indexes()` (`agent/warmup.py`, called from `run_stdio`) runs `warm()`, then builds
the `programs` index and, with `lucille.jcl`, the `jcl` index, each
under `Workspace.lock`, in a background thread, so the first
cross-program call does not pay for them. The CLI default
is `default_cache_dir()`, the per-user layout's `cache/facts`
(`lucille.core.state`, #66; its first call moves the old
`$XDG_CACHE_HOME`-or-`~/.cache` `/lucille/mcp` there), never under the root,
so a checkout cannot plant a cache. After its first save a store in that
layout evicts other roots' least recently used caches past the cap
(`_evict_once`, every `facts-<sha>*` file of its own root kept; a failure there is logged, never a save failure); a `--cache-dir` the user chose is never evicted. Opening a database touches it, so eviction's mtime order is last use. Only the first call looks at the old directory (then it writes `cache/.facts-legacy-checked`), and nothing ever removes it: one that cannot be moved (the new one exists, or another filesystem) stays, and a `--cache-dir` naming it later is never moved or deleted (#151). `warm()` (started by `run_stdio` unless `--no-warm-up`) computes
every stale file in a thread: pooled, outside `Workspace.lock`, with
`_busy` cleared so `facts()` waits rather than recomputing; in-process, one
file at a time under `Workspace.lock` then `FactsStore.lock` (the order a
tool call takes them), so calls interleave. Measured on an 80-program root
(4 CPUs): every index from cold 9.5 s in one process, 2.8 s with 4
workers, 0.1 s after a restart from disk; before, each index parsed the
root itself (4-5 s each). Every index records
`failed` (file -> reason) and `file_caveats`; tools fold them into a few
aggregated caveats (`_carry_index_caveats`, `_notes`: `NOTES_SHOWN` named,
then a count), with the root cut from library notes (`_relative`; a note
built from native Windows paths gets `/` too).

| Index | Built on first | Keeps |
|---|---|---|
| `programs` | program-level `callers_of`, `impact_of_change`, `codebase_overview` | `UnitFacts` per unit (id, file, depth, `unit_kind`, `graph_id` (the graph's id, `OUTER/INNER` for a nested unit), `entries`, `_calls` rows with on-disk sites); the `CodebaseGraph` from `CodebaseGraphBuilder.assemble()` over the files' `GraphPart`s (no second parse); `copy_sites` |
| `lineage` | field-mode `impact_of_change`, `where_from` | every unit's `FieldFlowAnalyzer` report (after `apply_source_map`) in one `LineageGraph`; JCL under the root (`.jcl`/`.job`, less the members of `configured` procedure libraries) through `load_jobs(jcl, proc_path=...)` (PROCs from `Workspace.proc_directories()`, then `jcl_tools.procedure_libraries()`'s `configured`, the JCLLIB-named directories (`jcllib_directories`) and `discovered`: the libraries the JCL tools read, every file in them stamped; proc_path folders outside are skipped with a problem; with none at all, an unexpanded PROC adds a hint naming `.prc` / PROCLIB / `project.proc_path`; the steps `bindings_from_jobs` could not read become the graph's `join_caveats`), else `jcl_note`; `edge_files` |
| `health` | `codebase_overview` | grade/score per unit (`TechnicalDebtAnalyzer` sharing the memoized flow and redundancy reports); `cross_file_clone_groups` over a hand-built `ScanReport` (fingerprints stamped with `origin` and, as `scan` does, `body_origin`, #470), members placed on disk |

Lineage locations: a `LineageGraph` hop carries its edge's origin line and,
when the report was source-mapped, its origin file (`Hop.origin_file`, from
the edge's `origin.file`), which `_hop_location` cites directly (#489: a
program line and a PROCEDURE DIVISION copybook line of one number used to
share a key, and the last written won). Without it, `edge_files` maps
`(PROGRAM, line, kind, statement)` to the file from the report's own edges
(`None` when two files claim one key -- never guessed); a program parsed
without expansion uses its own file; anything else is `null` with
`unmapped-location`. Join hops (dataset,
table, CALL) have no line and no `location`.

Cost: on 459 NIST programs with copybooks, the `programs` index takes about
a minute (56 s measured); `extract_copy_statements` (the COPY lexer) is the largest single cost,
which is why the index reuses the builder's COPY scan for its COPY lines
rather than running its own.

## Packaging and tests

- Coverage floor: `lucille.mcp` must stay at 87% or above (`mcp = 87` in
  `[tool.lucille.coverage-floors]`, checked by `tools/coverage_floors.py`
  after a full run; 88.8% measured on 2026-11-21).
- `[mcp]` extra (`mcp>=1.10,<2`, also in `[dev]`). mypy ignores missing
  `mcp`/`pydantic` imports, so the typecheck job needs no extra. Tools are
  registered with `add_tool()` rather than decorators, which
  `disallow_untyped_decorators` would reject when the SDK is untyped.
- `lu mcp` without the extra exits 2 naming the `[mcp]` extra.
- The repository is a Claude Code plugin marketplace: the root
  `.claude-plugin/marketplace.json`'s `cobol` entry (its own manifest,
  `source: "./"`) ships `ai/skills/cobol-analysis` and starts this server as
  `uvx --from "${CLAUDE_PLUGIN_ROOT}/packages/lucille[mcp]" lu mcp --root .`: the
  plugin's own copy of lucille, so what runs is the installed plugin's version,
  never the default branch (#85).
  lucille is not on PyPI, so there is no MCP registry entry. release-please
  bumps the entry's version; `tests/cobol/contracts/test_claude_plugin.py`
  checks paths and versions.
- It is also a GitHub Copilot CLI plugin marketplace:
  `.github/plugin/marketplace.json` lists one plugin, `lucille` (`source: "./"`),
  whose legacy-format manifest `.github/plugin/plugin.json` ships all four
  skills of the two Claude Code plugins and the same server, with
  `${PLUGIN_ROOT}` (Copilot's name for the plugin root) in place of
  `${CLAUDE_PLUGIN_ROOT}`. It ships no hooks: Copilot's hook events and
  outputs differ, so `AGENTS.md` asks the agent to call `check_changes`
  instead (`design/cobol/ai-agents.md`, "Set up GitHub Copilot").
  release-please bumps both versions; `tests/cobol/contracts/test_copilot_plugin.py`
  checks paths, versions, and that skills and server match the Claude plugins.
- `lu mcp --help` gives a `claude mcp add` and a `copilot mcp add` example.
- `lucille.pl1.api` and `lucille.asm.api` are read only by `languages.py`, which
  imports them only when it reads a PL/I or assembler file or builds
  `LIMITS`; a COBOL-only session loads neither parser.
- The JCL tools import `lucille.jcl` at call time, not at import. It ships
  with lucille, so there is no install-hint path (`jcl_available` /
  `require_jcl` / `INSTALL_HINT` were removed 2026-11-19).
- Tests: `tests/workspace/agent/` (`tests/workspace/agent/mcp_tools/`,
  `test_mcp_v3_tools.py` (business rules, diff, decode, fixtures, prompts),
  `tests/workspace/agent/mcp_jcl_tools/` (the JCL tools over `tests/cobol/samples/lineage/` +
  `tests/cobol/samples/jcl/` and a cataloged procedure member)
  and `test_mcp_codebase.py`, the cross-program tools over copies of
  `tests/cobol/samples/enterprise/` and `tests/cobol/samples/lineage/`)
  need no SDK. `tests/mcp/` holds the server's own tests:
  `test_cobol_server.py` (an in-memory client session and `lu mcp`),
  `test_server_wiring.py` (instructions, budget and hints over a session,
  the edit tools, version, progress, `--help`), `test_mock_server.py` (the
  mock tools over a session; #244: a cancel, a timeout or a cancelled MCP
  request kills the child run and its grandchild; the cancel waits for the
  child to have written its pid), `test_cobol_session.py` (the answer budget
  measured on what is sent, A11, whose tool side is in
  `tests/workspace/agent/mcp_tools/`) and `test_stdio_drain.py`.
  It imports as `tests.mcp` (`tests/` is a package), so it does not shadow
  the SDK.

**Best-effort hints.** `_declared_elsewhere` (`src/lucille/workspace/agent/tools/common.py`) skips a file whose declaration check raises, `_also_named` (`src/lucille/workspace/agent/tools/jcl_programs.py`) leaves out the other sources when they cannot be listed, and `Workspace.report_progress` turns progress off after a callback raises. Every such fallback logs at debug with the traceback (`logging.getLogger(module)`), so `logging.basicConfig(level=logging.DEBUG)` shows why an answer was left out (in the process doing the work: an `iter_isolated` worker started by spawn or forkserver has no handlers, so a parallel run drops these records); `tools/silent_except_ratchet.py` keeps new catch-alls from swallowing silently.

## See also

- [cli.md](cli.md) -- `lucille.toml`
- [analysis/lint.md](analysis/lint.md) -- `LintAnalyzer`, source-map origins
- [analysis/data-use.md](analysis/data-use.md) -- `XrefAnalyzer`
- [integration.md](integration.md) -- the other external surfaces

`lu mcp --tools none` checks `--root` is a directory before starting the mock-only server, so a bad root is the usual `error:` line and exit 2, not a `MockyToolError` traceback (#103).

`check_changes`, `unused_code` and `ask` (`src/lucille/workspace/agent/tools/maintenance.py`) run their child `lu cobol` with `--config <temp>/lucille.toml` holding the server's effective config (`_effective_config`: refused copybook directories already dropped, `callee_path` / `proc_path` only under the root), written outside the root; the child never reads a `lucille.toml` itself, so `lu mcp --config` / `--no-config` and the copybook guard hold for these tools too (#102). Each answer names a dropped outside-root callee / PROC directory in an `incomplete-analysis` caveat, an unwritable config value is a `ToolError`, and `ask`'s `ran[].command` is shown without the temporary `--config`.

## run_command is read-only by default

The MCP `run_command` tool starts its `lu` child with `LUCILLE_READ_ONLY=1`,
so a read-only command (`ask`, which runs `lu metrics`) no longer refreshes
the scan database, and `--cache-dir` counts as a write flag. The
`floorplan_map` tool answers the facts the map's nodes carry, and refuses
`facts` when the map's scan database (links resolved) is outside the root
(`Workspace.under_root`); the resolved path it checks is the path it opens. The README
install lines take the `[mcp]` extra that `lu mcp` needs.
The workspace facts key includes `LUCILLE_COPYBOOK_ORDER`, so facts parsed
under the scan's nearest-copybook order are not served to a plain run.

2026-12-09 (bug hunt 1209): the `ask` tool runs `lu ask` read-only (`_run_cli(read_only=True)`). `run_command` / `run_write_command` refuse a `--` before the command's own words, refuse a `--files-from` list naming a path outside the root and a glob matching through a link out of it (`_check_indirect_paths`), and offer `cobol analyze FILE` (read-only), `jcl analyze` and `--version`.

CodeRabbit on PR 140 (2026-12-09): `run_command`: an `ask` that names no `--root` gets `--root .` (stays in the workspace, as the typed `ask` tool does); every abbreviation argparse takes for `--files-from` gets the list-file containment check; a glob matching more than the checked limit is refused instead of half-checked.

CodeRabbit on PR 140, second review (2026-12-09): `run_command` checks a `--glob` pattern by expanding it as the command does (`glob.iglob(..., root_dir=root, recursive=True)`, which follows a linked folder), so a recursive pattern through a link out of the root is refused.

CodeRabbit on PR 140, third review (2026-12-09): `run_command` also checks an absolute glob inside the root match by match; a `**` pattern is refused when its walk (links followed) passes `_GLOB_WALK` folders before it is expanded; a `--files-from` list over `_LIST_FILE_MAX` bytes is refused unread.

CodeRabbit on PR 140, fourth review (2026-12-09): `run_command`'s `**` walk leaves out hidden folders below the pattern's literal start (as glob's `**` does); a hidden folder the pattern names is still walked. The glob checks of one command stop after `_GLOB_SECONDS`, and a `--files-from` list is checked on the bytes read (at most `_LIST_FILE_MAX` + 1). Known limit: the child expands the glob and reads the list again, so a link created between the check and the run is not seen.

CodeRabbit on PR 140, fifth review (2026-12-09): every wildcard pattern is walked first (as deep as its parts reach, any depth under `**`), so the folder cap and time budget bound a pattern that matches nothing; all the patterns of one command share one `_GLOB_SECONDS` deadline (set in `_check_indirect_paths`).

CodeRabbit on PR 140, sixth reply (2026-12-09): when a part after the literal start names a hidden folder (`*/.hidden/**`), the walk takes every hidden folder, so it always lists at least what glob lists.

CodeRabbit on PR 140, seventh reply (2026-12-09): adjacent `**` parts are checked as one (`_one_recursive_part`), and a pattern with two separate `**` parts is refused, since each one multiplies the folders glob scans past what the walk counts.

CodeRabbit on PR 140, eighth review (2026-12-09): the glob walk follows the pattern part by part as glob does (a wildcard part lists only matching folders, a literal part goes straight to its folder, `**` walks the tree below without hidden folders), so unrelated folders no longer count; any pattern with two `**` parts is refused (adjacent too), so the command never expands one the check did not count.

CodeRabbit on PR 140, ninth reply (2026-12-09): the parts after `**` are followed from every folder the `**` walk reaches (`**/.hidden/*/*.none` counts the hidden tree it names), so the walk lists every folder glob lists.

CodeRabbit on PR 140, tenth reply (2026-12-09): the check no longer runs glob; it matches the last part itself in the folders the walk reached (`_matches`: fnmatch with letter case ignored, a superset of glob; hidden names only for a dotted part; a literal last part checked with lexists), with the deadline checked at every entry read, so one large folder with no match is bounded too.

CodeRabbit on PR 140, eleventh reply (2026-12-09): `_glob_match` matches as glob does (fnmatch) or with letter case ignored, so never fewer names than glob (lowercasing alone missed `İ.cbl` for `?.cbl`); folder wildcard listings check the deadline at every entry too.

CodeRabbit on PR 140, twelfth reply (2026-12-09): the `**` walk (`_walk_tree`) reads folders with its own scandir stack, the deadline checked at each entry, instead of os.walk (which reads a whole folder before yielding it).

Second 2026-12-09 bug hunt (tests/mcp/test_bug_hunt_1209b.py, tests/workspace/cli/test_bug_hunt_1209b.py):
- `run_command` lists every folder argument (links to folders inside the root followed, hidden
  entries skipped, under the glob budget) and refuses one holding a link out of the root.
- A read-only tool leaves the scan database as it is: the server sets `Workspace.read_only`
  while a readOnlyHint tool runs (`_READ_ONLY_TOOLS`), `run_command`'s child has
  `LUCILLE_READ_ONLY=1`, and `scope_store.synced` then returns None (the facts store answers)
  instead of writing missing rows.
- `lu mcp` refuses a root that is the disk root or the home folder.

Second 2026-12-09 install/CLI bug hunt: `Workspace._stamp` stamps a file by content (`facts_stamp`, the same stamp the COBOL
facts cache keeps, so parts kept from the workspace stay valid there); a directory by
`(mtime_ns, size)` as before. An mtime-only change no longer invalidates a parse.

CodeRabbit on PR 142 (2026-12-09): A file listing kept by `_resolved_in` carries the stamps of the members it sniffed for a PROGRAM-ID (an overwritten member is sniffed again); a resolved path outside the guard is skipped before it is opened; a folder below a copybook folder counts as one.

CodeRabbit round 3 on PR 142 (2026-12-10): A member sniffed for a PROGRAM-ID is stamped by `(mtime_ns, size)` (`_stat_stamp`), never hashed whole; a config change clears the directory listings.

2026-12-10 bug hunt (`tests/mcp/test_bug_hunt_1210_mcp.py`): `_is_request` accepts an explicit `"params": null` so stdin EOF waits for its answer; `_AnsweringOutput.write` flushes before clearing `_OwedAnswers`; `_serve_stdio` detaches its temporary `TextIOWrapper`s in `finally` so GC never closes `sys.stdin.buffer` / `sys.stdout.buffer`; `_check_root` still refuses the disk root when `Path.home()` fails.

2026-12-12 (bug hunt 1212): `unused_code` moves a program a CSD transaction in the checkout starts (`DEFINE TRANSACTION(T) PROGRAM(P)`) out of `uncalled_programs` into `started_by_transaction` with its transactions (COACCT01, CODATE01, COPAUA0C were listed as uncalled). The scope store writes `statements.operands` with sorted keys, so two scans of the same code store the same bytes.

2026-12-13 (PR 152 review): `unused_code` matches a CSD `PROGRAM()` against the program's source member name as well as its PROGRAM-ID, and passes the CSD parser's warnings on as `incomplete-analysis` caveats.

2026-12-13 (bug hunt 1213): `check_claims` confirms `writes_field` from EXEC SQL `INTO :X` and EXEC CICS `INTO(X)`/`SET(X)`, answers `not_checkable` (not contradicted) for a field it cannot place or a dataset only online code or SQL uses, and settles reads/writes_dataset of CICS files and DB2 tables from `dataset_users`; reachable/unreachable take `procedure`/`paragraph`/`name` as the subject. A tool given an argument it does not have fails (`extra=forbid`) instead of dropping it. The workspace counts suffix-less PDS members with a PROGRAM-ID as programs and JCL members with a JOB card as jobs (`job_members`, `has_jcl`). The overview counts `.mac`/`.maclib` sources as `assembler macro`. Data-group tools say they are opt-in (`prefer_tool_note`).

CodeRabbit on PR 154 (2026-12-13): `check_claims` needs `file` and `object` for `writes_field` (not_checkable, no KeyError), counts EXEC SQL `INTO :X` only for SELECT and FETCH (INSERT INTO names a table), and confirms `reads_dataset` from CICS/SQL evidence only when one of the program's commands reads (READ, browse, SELECT, FETCH, OPEN; `_reading_command`); a write-only program is not_checkable for a read. `--tools auto,data` works: `auto` inside a list adds the default set (`tool_groups._auto_tools`). `Workspace.job_members` opens only regular files inside the root and stamps every member it reads, so the JCL index notices an edit.

CodeRabbit round 2 on PR 154 (2026-12-13): `check_claims` weighs the CICS and SQL evidence together (`_online_evidence`): a CICS read no longer hides a SQL change; a changing SQL statement that also reads the table carries `READS_TOO` in `dataset_users` and counts as a read; `writes_field` takes INTO targets only from a statement parsed as SELECT or FETCH.

CodeRabbit round 3 on PR 154 (2026-12-13): `Workspace._resolved_in` checks `is_file()` before it sniffs a program-suffixed member of a copybook folder for a PROGRAM-ID, so a FIFO named `X.cbl` there is never opened (`test_a_fifo_with_a_program_suffix_in_a_copybook_folder_is_not_opened`).

CodeRabbit round 4 on PR 154 (2026-12-13): `check_claims` masks SQL literals and `/* */` comments before it looks for the INTO receivers (`SELECT 'INTO :X' INTO :Y` writes Y only); `jcl_datasets` marks a read merged among a program's changes with `(reads it too)`, so DELETE FROM D plus INSERT ... SELECT FROM D still confirms a read of D.

2026-12-14 (issue #158): `Workspace.scan_db`, `scope_store.ScopeDatabase` (`open_for`), and `src/lucille/workspace/agent/tools/commands.py` (`_scan_json`, `_foreign_default_db`) accept PostgreSQL URLs (`postgresql://` / `postgres://`, including via `LUCILLE_DB_URL` or `[scan] db`) alongside SQLite scan database files via `lucille.scan.api.connect_database`. With a PostgreSQL database configured, `_foreign_default_db` reads its last scan's `repo_root` (`_foreign_postgres_db`) and names it with `--db` when that root is outside the workspace (read as it is, never refreshed from there), as for a SQLite file; `ScopeDatabase` logs name the database by `redact_db_url` (`shown`); the `floorplan_map` tool's `facts` takes a configured PostgreSQL URL from `map_scan_db` without the under-root check a path gets.

2026-12-14 (bug hunt 1214): the standalone `lu` binary says it has no MCP server (`_load_run_stdio`). `dataset_users` lists IMS segment users from the scan database (`ims_programs`, DL/I calls: change_it / only_read_it), and `check_claims` takes those as evidence (GU/GN/GNP/GHU... are reads). Child commands start through `core.selfexec.module_command`. `scope_store.read_scan` / `scan_target` name the scan a tool reads.

CodeRabbit on PR 192 (2026-12-15): `read_scan` logs the database URL with its password redacted; the IMS segment users of `dataset_users`/claims come only from a scan whose `repo_root` is this checkout (`_scan_of`), never another checkout's configured database.

CodeRabbit on PR 192, second batch (2026-12-15): `dataset_users`' `ims_programs` classifies each DL/I function candidate the scan recorded (`ISRT/REPL`): any changing one is a change, only reading ones a read, and an unresolved code goes to `access_unknown` (no evidence either way); `check_claims` reads `GU/REPL` as reading too.

CodeRabbit on PR 192, review body (2026-12-15): a program that both reads and changes a segment (GU and REPL) keeps its read lines in `change_it`, as the SQL and CICS blocks do, so `check_claims` still finds the read.

2026-12-15 (PR 192 review, round 3): the IMS segment evidence of `jcl_datasets` (`_ims_programs`) checks the scan owner and reads the rows inside one `read_snapshot`, so a PostgreSQL scan replaced in between cannot answer for another checkout.

2026-12-15 (PR 192 review, round 4): `_ims_programs` keeps a program in `access_unknown` when it also only reads the segment, and `check_claims` answers not_checkable (not contradicted) for a write claim on such a program (`_unresolved_dli`).
