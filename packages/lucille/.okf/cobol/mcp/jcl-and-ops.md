---
type: Module
title: MCP JCL, Claims, Floorplan & Command Tools
description: JCL tools (jcl_index, jcl_common, jcl_job, jcl_programs, jcl_datasets, sort_layout, link_decks), check_claims (claims.py), floorplan_map, maintenance tools (check_changes, unused_code, ask), and CLI/scan command runners (commands.py).
tags: [mcp, jcl, sort, claims, commands, floorplan, security]
timestamp: 2026-12-19T00:00:00Z
---

# MCP JCL, Claims, Floorplan & Command Tools

Covers the JCL tools, DFSORT layout mapping, link-edit decks, claim
verification, floorplan queries, and child-process maintenance / CLI / scan
command runners under `src/lucille/workspace/agent/`. See
[../mcp.md](../mcp.md) for the routing page.

## JCL tools & index (`agent/tools/jcl_*.py`)

JCL tools import `lucille.jcl` at call time and read JCL through
`lucille.cobol.jcl`.

* **`jcl_index.py`:** builds and caches the `jcl` index (`jcl_index`,
  `JclIndex`, `JclFile`, `Libraries`) and `_Locator` (job file vs cataloged
  procedure member). `Libraries.for_text()` builds the PROCLIB concatenation
  (first match wins): `JCLLIB ORDER=` directories (`_jcllib_names()` via
  `lucille.jcl.api.jcllib_order`, resolving earlier `SET` symbols, skipping
  `//*` comments and in-stream `DD *`/`DD DATA`/`DLM=` cards via `_job_cards()`;
  missing libraries -> `JclFile.missing_libraries` -> `incomplete-analysis`),
  then `configured` (`Workspace.proc_directories()` + dirs containing `PROCLIB`,
  `LIBRARY_SUFFIXES`: none, `.prc`, `.proc`, `.jcl`, `.cntl`; `.jcl` there is
  not read as a job), then `discovered` (dirs with `.prc`/`.proc` only, so
  `.cbl` never shadows a PROC). Suffix-less JCL members with a `JOB` card are
  discovered via `Workspace.job_members` (regular files inside root, stamped).
  `JclFile.stamps` lets `jcl_index` reuse unchanged files (`JclFile.current`)
  persisted via `FactsStore.save_extra("jcl", ...)`. Helpers: `run_by()`,
  `programs_run_by_jcl()`, `step_dds()`, `program_dds()`.
* **`jcl_common.py`:** shared `_dd_row()`, `_step_row()`, `explain_condition()`
  (`COND=`/`EVEN`/`ONLY` + `if_condition` via `add_condition()`), `run_order()`,
  `_carry_index()` (spells out only gaps in files relevant to the query via
  `_mentions()`, counting the rest), `_access()` / `_normal_disposition()` (via
  `lucille.jcl.api.parse_disposition`), `_utility_uses()` (SORT, IEBGENER,
  ICETOOL, IDCAMS, IEFBR14 DELETE), `_idcams_named()`, `_ControlMembers`
  (`CONTROL_SUFFIXES`, `_control_lines()`), and `_ProgramUses` (reads stored
  `FileFacts.uses` / `program_dd_uses` from `ScopeDatabase` via
  `jcl_common.file_uses` when available, falling back to parsing).
* **`jcl_job(file, job, step, limit)` (`agent/tools/jcl_job.py`):** returns `jobs`
  (steps with `runs` via `effective_programs()`, DDs with `access` /
  `access_from`, `instream_lines` capped at `MAX_INSTREAM_LINES` 20,
  `unapplied_override`, `concatenated`), `run_order`, `program_sources`,
  `procedures` (`in-stream`, member path, `lu jcl template` for IBM-supplied
  PROCs, or `expanded: false`), `procedure_libraries`, `symbols`, `errors`, and
  for SORT steps `sort_layout` (`_sort_layout()`, `_Layouts` up to
  `SORT_LAYOUT_PROGRAMS` 6, `map_sort()`, `output_read_as` via
  `_sort_output_layout()`, cap `SORT_READ_BACK_FIELDS` 40). `_Locator` cites
  member steps in the member file, DD overrides in the job file only when the
  line is `//PROCSTEP.DD `, and unnamed concatenations via `flattened()`.
* **`jobs_running(program, limit, follow_calls)` (`agent/tools/jcl_programs.py`):**
  matches `PGM=` / `effective_programs()` (`JclParseResult.steps_running()`),
  locating source by stem or `_declaring_file()` (`PROGRAM-ID.` scan — no parse
  for utilities; `_also_named()` flags duplicates). Adds `files` (`_selects()`
  with `normalize_ddname`), `dds_not_coded`, `jobs` (`_job_flow()`, up to
  `JOB_FLOWS_SHOWN` 5 jobs x `JOB_FLOW_STEPS` 40 steps: `condition_means`,
  `reads`/`writes` via `_step_access()`, `fed_by`, `control` capped at
  `FLOW_CONTROL_LINES` 12), and with `follow_calls` `calls` via
  `codebase_index.call_chain()` (depth `CALL_CHAIN_DEPTH` 6) + `languages_run`.
* **`dataset_users(dataset, limit)` (`agent/tools/jcl_datasets.py`):** matches
  z/OS filter wildcards (`_matcher()`, `_filter_regex()`: `%`, `*`, `**`, base
  name unless `(` present) over `_cards()` (`all_dd_statements()` +
  `_Locator.flattened()`). Reports `by_access`, `jobs_by_effect` (`change_it`
  vs `only_read_it`, merging reads among changes with `(reads it too)`), `uses`
  (`_step_access()` combining COBOL OPEN modes via `_ProgramUses.because()`
  with DISP, utility DD roles + `copied_from`/`copied_to`, IDCAMS SYSIN
  commands), plus:
  * **DB2 utility SQL (`_db2_utility_uses()`):** DSNTEP2/DSNTEP4/DSNTIAD/DSNTIAUL
    (direct or TSO `RUN PROGRAM` via `lucille.jcl.api.launched_programs`),
    parsing SYSIN (`_sql_statements()`, `_sql_tables()`, `access_from: db2 sql`).
  * **`sql_programs` (`_sql_programs()`):** `statements` index / `ScopeDatabase`
    EXEC SQL rows (`navigation.statements_of`), marking dual read+write statements
    with `READS_TOO`.
  * **`cics_programs` (`_cics_programs()`):** parses `.csd` decks
    (`CSD_SUFFIXES`, `lucille.defs.api.parse_csd`) matching `DSNAME`, paired
    with `UnitFacts.cics_files` (`codebase_index.cics_file_uses()` /
    `io_facts.cics_file_facts()`; untraced `FILE(data-item)` or missing CSD ->
    `incomplete-analysis`).
  * **`ims_programs` (`_ims_programs()`):** reads IMS DL/I segment users from
    the scan database inside one `read_snapshot` verified to belong to this
    checkout (`_scan_of` / `scope_store.read_scan`), classifying candidates
    (`ISRT`/`REPL` -> `change_it` keeping read lines too; reads -> `only_read_it`;
    unresolved -> `access_unknown`, kept even when the program also only reads).
  * Empty matches give `ddname_hint` or up to 5 `_similar_datasets()`
    suggestions (excluding `&&` temporaries).

## DFSORT (`sort_layout.py`) & link-edit decks (`link_decks.py`)

* **`sort_layout.py`:** maps DFSORT control statements onto byte layouts:
  `parse_sort_control()` -> `SortControl` (`_sort_keys()`, `_operands()`,
  quote-aware `_tests()` preserving `C'...'` case via `_upper_outside_quotes()`
  and field-to-field comparisons, INREC/OUTREC `FIELDS=`/`BUILD=` `Segment`s,
  `_unread()` marking edit masks/bare `p`/OVERLAY/IFTHEN/FINDREP -> `not_mapped`
  + `inrec_unread`/`outrec_unread`, `_outfil()` -> `not_mapped` +
  `outfil_reformat`, `_joinkeys()` -> `not_mapped` + `joined` (`JOINED_NOTE`),
  `_sum()` handling `SUM FIELDS=NONE` / `SUM FIELDS=(p,m,f)`), `map_sort()`
  (INCLUDE runs before INREC; SORT/SUM read through INREC; `input_not_copied`),
  `read_back()` (marks summed fields via `_summed()`, maps OUTREC through
  INREC via `_input_words()`, returns `not mapped` on unread/joined/OUTFIL
  reformats), and `fields_at()`.
* **`link_decks.py`:** `link-decks` index over `.lnk`/`.lked`/`.lkd`/`.lkedit`/
  `.link`/`.bind` files via `files_named()` (every deck stamped; unreadable
  decks skipped rather than failing). `parse_decks()` splits at each `NAME`
  into one `LinkDeck` per load module (continuations joined; `parse_deck()`
  reads the first: `INCLUDE`, `NAME`, `ENTRY`); `own_decks()` and `bound_into()`
  feed `program_brief` and `callers_of`.

## Claim checking (`claims.py`) & `floorplan_map`

* **`check_claims(claims)` (`claims.py`):** checks up to `MAX_CLAIMS` (25)
  claims (`CLAIM_KINDS`, `_CHECKERS`) returning `summary`, `results` (`confirmed`
  / `contradicted` / `not_checkable`, `why`, up to 10 `evidence` locations),
  and `legend` (aliases `program`/`caller`/`callee`/`dataset`/`member`/`field`/
  `paragraph`/`procedure`/`target` for `subject`/`object`; `reachable`/
  `unreachable` accept `procedure`/`paragraph`/`name` as subject or `file` in
  `subject` + procedure in `object`). A `ToolError` becomes `not_checkable`.
  * `calls` / `copies`: `programs` index `UnitFacts.calls` (incomplete dynamic
    candidates -> `not_checkable`) / `copy_sites`.
  * `performs` / `reachable` / `unreachable`: `callers_of` (`FALL_THROUGH` is
    not a transfer).
  * `writes_field` / `sets_only_in`: requires `file` and `object`; checks
    `find_statements(operand, role="write", file)`, storage aliases
    (`_storage_aliases`: parent group, REDEFINES/RENAMES, sibling FD/SD 01s),
    `_record_io_writes` (READ/RETURN possible write; WRITE/REWRITE/RELEASE FROM
    record write), EXEC SQL `INTO :X` (only parsed `SELECT`/`FETCH`, masking
    SQL literals and `/* */` comments), and EXEC CICS `INTO(X)`/`SET(X)`.
    Partial overlaps, table elements, duplicate names, `INITIALIZE REPLACING`,
    or unplaceable fields -> `not_checkable`.
  * `flows_to`: `impact_of_change` field mode matching whole names only (never
    substrings); `may_be_overwritten` is contradicted iff every overwrite is a
    MOVE, else `not_checkable`; inexact -> `not_checkable`.
  * `reads_dataset` / `writes_dataset`: combines batch `dataset_users` steps
    (DISP-only -> `not_checkable`) with online CICS/SQL (`_online_evidence`,
    `_reading_command` incl. `READS_TOO` / `(reads it too)`) and IMS DL/I
    evidence (`_unresolved_dli` -> `not_checkable` for writes).
* **`floorplan_map(command, query, id, to, kind, limit)`
  (`agent/tools/floorplan_map.py`):** queries `<root>/floorplan/graph.json` via
  `lucille.workspace.floorplan.query.GraphQuery` (`overview`, `find`, `show`,
  `path`, `impact`, `crud`; `query.KINDS`: `module`/`file`/`endpoint`/`symbol`/
  `function`/`external`). Refuses `facts` if the map's SQLite scan DB resolves
  outside root (`Workspace.under_root`); configured PostgreSQL URLs from
  `map_scan_db` bypass the filesystem path check.

## Maintenance, CLI & scan command runners

* **`MaintenanceTools` (`agent/tools/maintenance.py`):** `check_changes`,
  `unused_code`, and `ask` run `python -P -m lucille.cobol check|unused|ask`
  via `core.selfexec.module_command` (`_run_cli()`, `COMMAND_TIMEOUT` 600 s,
  stdin `DEVNULL`, `-P` so root never enters `sys.path`, own process group
  polled every 0.25 s so `Workspace.check_cancelled()` kills the full tree).
  Writes the server's effective config (`_effective_config`, refused copybook
  dirs stripped, `callee_path`/`proc_path` restricted to root with caveats) to
  a temp `--config` outside root so the child ignores root `lucille.toml`.
  `ask` runs with `read_only=True` (`LUCILLE_READ_ONLY=1`) and hides the temp
  `--config` from `ran[].command`. `check_changes` passes `--fail-on never`;
  `unused_code` passes JCL/PROC folders when `Workspace.has_jcl()` and moves
  programs started by CSD `DEFINE TRANSACTION(T) PROGRAM(P)` (matching
  PROGRAM-ID or stem; CSD warnings forwarded as `incomplete-analysis`) into
  `started_by_transaction`. Both pass `--` before positional paths.
* **`CommandTools` (`agent/tools/commands.py`):**
  * `run_command` (`readOnlyHint=True`, `_READS_ONLY`, sets
    `LUCILLE_READ_ONLY=1`, restricts to `READ_COMMANDS` — incl. `cobol chunks`,
    `cobol format`, `cobol rename`, `field-impact`, `pr-impact`, `slice`,
    `spec` — refuses `WRITE_FLAGS` incl. `--out`, `--summary-file`,
    `--scaffold-mocks`, `--run-mocks`, `--cache-dir`, `--fix`, and `--in-place`
    via `_writes()` using cached `--help` option resolution `_parse_options()`
    / `_parse_valued()` so `-i` is blocked when aliasing `--in-place` or inside
    unrecognized short clusters in `_cluster_writes` without blocking read-only
    `-i` flags, allows `--help`/`-h` before `--`) and
    `run_write_command` (`destructiveHint=True`, `_WRITES_FILES`, any
    `COMMANDS` entry, including write/AI commands such as `mock improve`,
    `floorplan describe`, and `testdata`). Both run `python -P -m lucille ARGS`
    (timeout up to `MAX_TIMEOUT` 3600 s). `NOT_SERVED` excludes daemons and
    global cache clears (`mcp`, `floorplan serve`, `mock dashboard`/`debug`/
    `runner`, `cache clear`); `PREFER` maps CLI commands to typed tools.
    `tests/workspace/agent/test_run_command.py` checks `COMMANDS` + `NOT_SERVED`
    + `lucille.cli.RETIRED` against `tests/cli/golden_commands.tsv`.
  * **Path, config, glob & list-file containment:** refuses unknown first words,
    `--` before the subcommand, any path outside root (`_outside()`: absolute,
    `~`, `..`, symlink escaping root even for missing targets, or newline in
    name), `.lucille` / `_GENERATED` (`lucille-connections.db`, `floorplan`,
    `docs`, `testdata`) resolving outside root, and any `lucille.toml` /
    `pyproject.toml` search path (`[cobol.project]`/`[cobol]` `copybook_path`,
    `callee_path`, `proc_path`, `[cobol.lint] baseline`, `[preprocess] modules`,
    `[mock]` `copybook_path`/`test_root`/`source_root`/`copybook_aliases`/
    `profiles.*.cut`) or configured SQLite `[scan] db` resolving outside root
    (`_check_config_paths()` in `_check_args()`, inspecting root config,
    explicit `--config`/`--config=` files, subdirectory configs along argument
    paths, and configs encountered during `_check_folder()` walks). `ask`
    without `--root` gets `--root .`. `_check_indirect_paths()` validates
    `--files-from` (including argparse abbreviations; capped at `_LIST_FILE_MAX`
    bytes), directory arguments (following in-root dir symlinks, skipping hidden
    entries), and
    `--glob` patterns part-by-part (`_walk_tree` scandir stack, `_glob_match`
    matching fnmatch / case-folded superset, rejecting patterns with two `**`
    parts, enforcing `_GLOB_WALK` folder cap and shared `_GLOB_SECONDS`
    deadline; known limit: child re-expands the glob).
  * **Scan DB tools:** `entry_points`, `call_tree`, and `metrics`
    (`_UPDATES_SCAN_DB`: `readOnlyHint=False`, `destructiveHint=False`,
    `idempotentHint=True`) run `lu entry-points|call-tree|metrics --format json`
    (`_scan_json()`, `_check_names()` rejects leading `-`). Accepts SQLite
    files under root or PostgreSQL URLs (`LUCILLE_DB_URL` / `[scan] db`);
    `_foreign_default_db()` validates configured SQLite `[scan] db` and default
    DBs stay under root (`_resolve_default_sqlite_db()`), refusing symlink or
    config escapes outside `workspace.root`, and passes `--db` read-as-is with
    a caveat when the DB's last `scans.repo_root` (including via
    `_foreign_postgres_db`) is outside the workspace.

## See also

* [../mcp.md](../mcp.md) — routing page
* [tools.md](tools.md) — core, analysis, navigation & language tools
* [workspace-and-indexes.md](workspace-and-indexes.md) — `Workspace`, `FactsStore`, `ScopeDatabase`
* [server-and-envelope.md](server-and-envelope.md) — envelope, server wiring, tests
