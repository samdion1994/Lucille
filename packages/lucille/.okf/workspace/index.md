---
type: Module
title: Workspace commands (cross-language)
description: lucille.workspace -- the commands that compose COBOL with JCL, PL/I, HLASM and the definitions over a checkout: the question subcommands (`lu cobol analyze slice|brief|callers-of|where-from|find-statements|change-scope|dataset-users|jobs-running`), `lu ask`, `lu init`, `lu defs` and `lu jcl analyze programs`, built into lucille cobol's command line through its slots; and `lu floorplan build|describe`, an interactive map of a checkout drawn by floorplan's vendored viewer from a `lu scan` database, named by an agent through architecture.json and descriptions files.
tags: [workspace, cross-language, ask, init, defs, questions, jcl, cli, layers, floorplan, map]
timestamp: 2026-12-05T21:45:00Z
---

# Workspace commands (cross-language)

`src/lucille/workspace/` holds the work that spans a checkout and several
languages, so `lucille.cobol` keeps to COBOL (refactor R11; plan:
the 2026-11-24 workspace-layer note (removed)). Layers:
`cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core`;
`workspace-public` in `.importlinter` makes everything but
`lucille.workspace`, `lucille.workspace.api` and `lucille.workspace.agent` private.

| Module | Commands |
|---|---|
| `cli/questions.py` | `slice`, `brief`, `callers-of`, `where-from`, `find-statements`, `change-scope`, `dataset-users`, `jobs-running` (`QUESTION_COMMANDS`, also on `lucille.workspace.api`) |
| `cli/ask.py` | `ask` (route a plain question to the command that answers it; `--hook` for UserPromptSubmit), `init` (AGENTS.md / CLAUDE.md routing block, `lucille.toml`, the hooks of `cli/init_hooks.py`) |
| `cli/init_hooks.py` | The four Claude Code hooks `init` adds to `.claude/settings.json` (`HOOKS`, `merge_settings`) |
| `cli/defs.py` | `defs` (CICS CSD, BMS, DB2 DDL, IMS DBD/PSB/ACBGEN through `lucille.defs`; `--link` cross-checks IMS members with `link_ims`) |
| `floorplan/` | `lu floorplan build` and `describe` (its own parser, run by the `lucille` controller through `lucille.workspace.api.floorplan_main`; see "floorplan" below) |
| `docs/` | `lu docs` (Markdown pages per program and per job plus an index, diagrams and two cross-reference pages, written from the scan database; run through `lucille.workspace.api.docs_main`; see "docs" below) |
| `bench/` | `lu bench` (read-only, offline enterprise self-benchmark over scan, incremental, query, and floorplan latency, parse health, resolution gaps, and `--redact` scorecards; run through `lucille.workspace.api.bench_main`) |
| `testdata/` | `lu testdata` (cohesive multi-file test-data generation across JCL/COBOL datasets; `--mask` applies format-preserving PII masking via `lucille.cobol.api.mask_rows` while preserving primary/foreign key columns including every subfield overlapping a composite `table.layout.key` span, verified at EBCDIC record offsets in `tests/workspace/test_testdata_mask.py`) |
| `cli/jcl_programs.py` | `jcl`: `lu jcl analyze programs` (steps to COBOL programs and DD bindings through cobol's JCL adapter, `lucille.cobol.api.parse_jcl` / `resolve_dd_bindings`) |

## How they run

They are subcommands of `lu cobol`'s parser, which reads `lucille.toml`,
`--config` / `--no-config`, `--format` / `--json` and the output flags for
them. `lucille.workspace.api.cobol_commands()` returns
`{slot: builder}` for cobol's `COMMAND_SLOTS` (`questions`, `jcl`, `defs`,
`ask`, `init`); the `lucille` controller (`lucille.cli._cobol_main`) passes it
to `lucille.cobol.api.main(..., commands=...)` and to `command_help`, so every
path (`lu cobol analyze brief`, `lu ask`, `lu defs`,
`lu jcl analyze programs`), usage line, flag and output is what it was
when the code lived in `lucille.cobol`. The modules reach cobol only through
`lucille.cobol.api` (the CLI helpers `add_compact_arg`, `add_output_arg`,
`json_out`, `text_out`, `cli_fail`, `read_cli_source`, `Subparsers`,
`render_envelope_text`, `QUESTIONS_HELP`, `Layout`, `discover_layout`) and
`lucille.workspace.agent` (the agent tools, `agent/`; documented on
`.okf/cobol/mcp.md`).

`ask` runs its commands as `python -P -m lucille.cobol ...` children; cobol's
parser loads the workspace commands by name there (`_default_commands`,
listed in `DYNAMIC_IMPORT_ALLOWED`).

### ask and init

`cli/ask.py`. Every file it writes is UTF-8, never the
platform default (#26); the sources it reads are decoded by
`lucille.core.source_io.read_source` (detected, as a program is), and so are
`check`'s (`_read_text`) and `deps`' reads. Both start from `discover_layout(root)` (`lucille.cobol.api`) and
`Checkout.scan()`, which lists the data names declared **with a PICTURE**
in every program and copybook (columns 8-72 of fixed-format members via `code_area`, whole
lines otherwise) and every `DSN=` a JCL member or PROC codes (the "read" set:
`DISP=SHR`/`OLD`/`MOD` or no DISP).

* `plan(question, checkout)` takes the names the question spells
  (hyphen- or dot-joined tokens) and keeps only declared ones, never a
  guess: a program named with "offset"/"byte"/"length" -> `data-items`;
  with "never run"/"dead"/"unreachable" -> `dead-code`; else each declared
  field -> `reach FIELD <program dirs> --jcl <jcl dirs> --dataset DSN` per
  read dataset the question names, or `change-scope FIELD --root .` when it
  names none, with `--to PIC` when the question gives the new size
  (`new_picture`: a PICTURE spelled after "to", `to 9(12)` / `to PIC 999V99`,
  or a count, `to 12 digits|characters|positions`, applied by `resized` to
  the field's own PICTURE when every declaration agrees on it
  (`Checkout.pictures`), keeping its sign and decimal places; an edited
  PICTURE or declarations that differ give no `--to`, never a guess). Both field commands get `--copybook-path D` for each
  copybook folder the scan found (`Checkout.copybook_argv()`), unless
  `lucille.toml` sets `copybook_path`. `answer()` runs each through `python -P -m lucille.cobol` in the
  root (`-P`: Python files in the root are never imported, #150), keeps the ones with output (a non-0/2 exit is shown as "the command
  failed with exit status N" above its output), and clips each to
  `--max-lines`. A question naming no declared field is planned from what
  else it names: `dataset-users DSN --root .` for each dataset the job
  stream codes, each dot-joined name a program's code spells (a qualified
  DB2 table, `Checkout.dotted`) and each dataset a CSD defines a CICS file
  on (`Checkout.csd_datasets()`, the `.csd` files under the root read only
  when a name is still unknown) (`_dataset_plan`; a generation or member in brackets left
  off; it reads the programs, so a file written under `DISP=SHR` is a
  write, which the DISP-based lineage gets wrong); for each program
  (`_program_plan`) `callers-of` when the question asks who calls it (a
  call word before the name, "called", "callers"), `jobs-running` when it
  speaks of jobs and the checkout has JCL, else `brief`; `copybook-impact
  MEMBER <program dirs>` for each copybook named (`_copybook_plan`,
  `Checkout.copybooks`). So the prompt hook now also answers a prompt that
  names only a program, copybook or dataset. A dot-joined name is a dataset name
  (`_DATASET`) or a qualified SQL name (`_SQL_NAME`: parts over eight
  characters and underscores, `APP.ORDER_V`), both through
  `_dotted_names()` (a name inside a longer one at the same place, `APP.ORDERS` in `LOC_DB.APP.ORDERS`, is dropped); a CSD member is read only when it is a regular file
  (`_plain_file()`: no link, at most `_CSD_LIMIT` bytes). "called by X" asks
  what X calls and gets the `brief` (`_CALLED_BY`). When `plan()` finds
  nothing, `answer()` prints nothing: it no longer falls back to the
  DISP-based JCL lineage, so a dataset name only a PROC symbol resolves to
  (never spelled in the JCL) is not answered. `_jcl_lineage()` is kept
  (only its tests call it): for the dot-joined dataset
  names the question spells, it runs `python -P -m lucille.jcl <job dir> lineage
  [--proc-path BASE] --json` for each folder holding a named JOB card
  (`lucille.jcl.api.has_job_card`; `Checkout.job_dirs()`; `proc_base()` is the parent of a JOB-less
  library folder named like `SYS1.PROCLIB`, else that folder) and prints
  each named dataset's writer and reader steps (`_use_line()`: `DD x DISP=y`,
  with `, by IDCAMS REPRO OUTFILE` when a command uses the DD; `IDCAMS DEFINE
  CLUSTER (named in SYSIN)` for a command with no DD; `delete` instead of
  `reader` for a deleting use; every PROC, nested PROC,
  symbol, SET and INCLUDE resolved by lu jcl) and the job dependencies,
  under `$ lu jcl analyze lineage <dir> ...`. A name no job uses gives nothing.
* `ask --hook` reads `{prompt, cwd}` and prints `HOOK_PREAMBLE` + the answer
  as `additionalContext`; any exception is printed to stderr and the hook
  exits 0, so a prompt is never blocked. It has a time budget
  (`ASK_HOOK_BUDGET`, 60 s; `LUCILLE_HOOK_BUDGET` seconds, `0`/`off` none;
  `lucille.core.hook_budget`): each planned command gets the time left as
  its timeout (`run_command(timeout=)`, status `TIMED_OUT`), and one it
  does not cover is printed as `$ command` + "(not finished: ... Run it
  yourself and wait for it ...)" (`_unfinished`) instead of being waited
  for until Claude Code's 180 s limit drops the hook without a word. By
  hand (`lu ask QUESTION`) there is no budget, only `COMMAND_TIMEOUT`
  (300 s) per command.
* The JCL lineage answer lists only the job dependencies that lead to or
  from the jobs using the named datasets, through any number of jobs
  (`_related_dependencies`), and counts the rest in one line.
* `lu init`'s warm-up line carries `state.nearly_full()`'s warning when
  the stored facts take four fifths of the cache limit or more. Tests:
  `tests/workspace/cli/test_ask_budget.py`. The plugin runs it from
  `ai/plugins/cobol/hooks/ask-prompt.sh` (UserPromptSubmit; `COBOL_ASK_HOOK=off` turns it off;
  uvx fallback like `check-edit.sh`, but silent when neither is found).
* `init` renders cobol's `QUESTIONS_HELP` (`lucille.cobol.api`) with the checkout's program and JCL
  folders substituted into the `reach` / `copybook-impact` lines, between
  `MARK_START` / `MARK_END`; `_merge()` locates the first closing marker after
  the first opening marker and pairs it with the innermost opening marker before
  it (`existing.rfind(start, first_start, end_pos)`, so reversed or stray
  markers neither raise `IndexError` nor clobber user text on repeated runs;
  checks `lu init`'s own markers, else `LEGACY_MARKS` from `cobol-parser init` /
  `zlens init`, so a migrated checkout keeps one block) and appends otherwise. With jobs, the block also names `lu jcl analyze <dir>
  lineage` and `lu jcl analyze <dir>/JOB.jcl --explode` with the checkout's
  `--proc-path` (`_jcl_lines()`).
* `init` also adds four Claude Code project hooks to `.claude/settings.json`
  (`cli/init_hooks.py`; `--no-hooks` skips it): on UserPromptSubmit
  `lu ask --hook` and `lu mock app diff --hook`, on PostToolUse
  `lu cobol check edits --hook` (Edit, Write, MultiEdit) and
  `lu mock affected --hook` (those and Bash). The commands are strings, so
  workspace imports nothing from mock. Each is
  `[ "${SWITCH:-on}" = off ] || ! command -v lu >/dev/null 2>&1 || lu ...`:
  off by the plugin's switch (`COBOL_ASK_HOOK`, `COBOL_CHECK_HOOK`,
  `LUCILLE_MOCK_AFFECTED_HOOK`, `LUCILLE_MOCK_APP_DIFF_HOOK`), and nothing where
  `lu` is not on PATH (the file is committed; a teammate may not have
  lucille). `merge_settings()` keeps everything the file holds and adds a
  hook only when no handler of that event already has its `lu ... --hook`
  in its command, so a rerun returns the text unchanged and a user's own
  variant is left alone. The file is read as UTF-8, not through
  `read_source`. A file that is not a JSON object (or whose `hooks` has the
  wrong shape) stops init with exit 1 before any write. The plugins' hooks
  stand down where init's are: `ask-prompt.sh` and `check-edit.sh` exit when
  `lu` is on PATH and `$CLAUDE_PROJECT_DIR/.claude/settings.json` names
  their command, and the cobol-testing plugin's two commands grep the same
  file first, so nothing runs twice. Tests: `tests/workspace/cli/test_init_hooks.py`.

  Last, unless `--no-warm` or `--dry-run`, init reads every program once
  (`ask._warm`): it runs the command the ask hook runs for a field,
  `change-scope` about a name nothing declares, so the facts are kept under
  the settings that command reads them back with, and prints how many
  programs it read and how long it took. The first question then parses
  nothing (CardDemo: the hook's first answer in 1.1 s instead of 4 s; a
  310-program copy: 2.9 s instead of 34 to 78 s). A warm-up that fails
  costs only the head start. The routing block names the short answers:
  `data-items PROG.cbl --record RECORD-NAME` and `lu call-tree NAME`.

Why the hooks are init's default: on Lucille (parser-eval, 2026-11-27,
Sonnet 5.5) `lu` on PATH alone was called in 1 lineage run of 8 and cost
what no lucille did ($0.198 against $0.227), the prompt hook cost $0.025 and
the AGENTS.md block $0.059, and they needed a plugin install init did not do.

Why: parser-eval's prototype screen (2026-11-17, Sonnet, 18 lineage tasks)
had the prompt hook exact on 18/18 at about a fifth of the tools arm's
cost, and the AGENTS.md block get every run to call the parser (tools arm:
3/18). The JCL lineage fallback: the job-stream screen (2026-11-17, Sonnet,
6 tasks of about 38 jobs over a shared PROCLIB) had the lineage prompt hook
and the AGENTS.md line exact on 6/6, the raw arm 5/6, the hook at 40% of the
raw arm's cost.

### Question subcommands

`where-from FIELD FILE --statements [--aliases]` gives the backward `slice`
answer (the same `CobolTools.slice` call), and `change-scope FIELD --to PIC`
runs `lu cobol check widen FIELD ROOT --to PIC --json` through
`lucille.cobol.api.main` into a scratch file (`_widen`, `_widen_argv`;
`--usage`, `--jcl`, `--proc-path` pass through). Without a flag it passes
the copybook folders the plain form discovers (`_widen_copybook_dirs`;
none when a config names its own) and the job folders and PROC library
under `--root` (`_widen_jcl`, `ask.Checkout.job_dirs()` / `proc_base()`).
It adds `impact.tests`, the `.cut` suites under `--root` named after a
program to recompile (`_tests_for`, `lucille.scan.api.find_suites`), and
prints the JSON or `lucille.cobol.api.widening_text`; the exit status is
the check's. `lu cobol analyze slice` and `lu cobol check widen` still run
but no help lists them.

`slice`, `brief`, `callers-of`, `where-from`, `find-statements`,
`change-scope`, `dataset-users`, `jobs-running` (`cli/questions.py`,
`QUESTION_COMMANDS` maps each to its MCP tool): each builds a
`lucille.workspace.agent.Workspace` at `--root` with a `FactsStore` (`--workers`,
`--cache-dir`, `--no-disk-cache`, as `mcp`; the disk cache is shared with
the server) and calls the `CobolTools` method the server calls, under
`Workspace.lock`. A file typed from the cwd that exists is made relative to
`--root` (`_under_root`); anything else goes to the tool as given, which
resolves it under the root and refuses the rest.

* **Config:** the CLI's `lucille.toml` (cwd walk-up, `--config`, `--no-config`)
  when one applies, else `--root`'s own (`_root_config_file`); a typed
  `--copybook-path` replaces its `copybook_path`. When neither a config file nor
  `--copybook-path` sets `copybook_path` (and neither `--config` nor
  `--no-config` was passed), `_discover_copybook_dirs` auto-discovers
  conventional copybook directories under `--root` (`copy/`, `cpy/`,
  `copybook/`, `copybooks/`, `copylib/`, `cpylib/`, case-insensitive) plus
  copybook-only directories found by `discover_layout` (skipping non-conventional
  directories that also contain program files so `Workspace._walk` never hides
  programs). Listed in cobol's `_project_config.WORKSPACE_COMMANDS`, so
  `unapplied_parse_settings` never warns for them: the workspace parses with
  the whole config.
* **Change-scope caveats:** `agent/tools/scope.py` aggregates repeated
  `unresolved-copybook` caveats across programs by copybook member name (one
  caveat per missing member with program count and sample, tagging IBM-supplied
  members from `SYSTEM_COPYBOOK_DIR` plus `SQLCA`/`SQLDA`) rather than emitting
  one caveat per program file.
* **Output:** `--json` / `--format json` is the tool's envelope unchanged
  (`answer`, `caveats`, `truncated`, `program`) with no `fit_budget` and no
  `next` hints; text (cobol's `render_envelope_text`, `cli/_render.py` `render_text`, shared with every
  other subcommand's `--format text`) is the answer as indented `key: value`
  lines, a location dict as `file:line`, a list entry headed `file:line
  text`; `slice` lists statements by paragraph as `file:line  [role]  text`
  with flows under them; then `Lists cut (raise --limit for more)`, the
  legend and the caveats block (`caveats_text`, `[kind] detail -- effect`).
* **Exit codes:** `ToolError` -> `_fail` (exit 1); an answer with `found:
  false` (an unknown field, paragraph or PROGRAM-ID) -> exit 1 after printing
  it with its suggestions (#924; `jobs-running` with no steps and
  `dataset-users` with no users are answers and exit 0); a `partial-parse`
  caveat -> exit 2 after printing.

Pinned by `tests/workspace/cli/test_question_commands.py` (each `--json` equals
the tool's own answer for the same arguments) and
`tests/cobol/unit/cli/test_question_command_tables.py` (cobol's tables name
every question; the text renderer).

## Tests

`tests/workspace/cli/`: `test_question_commands.py`, `test_agent_cli.py`,
`test_ask_planted_python.py` (#150), `test_defs_cli.py`, `test_jcl_cli.py`,
and `tests/workspace/test_workspace_audit_fixes.py` (including `_merge()`
marker edge cases and repeated runs after reversed markers).
They run the commands through `lucille.cli.main` (the controller) and test
handlers directly; cobol's own tables are pinned in
`tests/cobol/unit/cli/test_question_command_tables.py`.

## floorplan

`src/lucille/workspace/floorplan/` draws a checkout as one self-contained,
offline HTML map (plan: https://claude.ai/artifact/Ewgx2J5zxtQT1z4Nyt5Nxy,
phases 1 to 4). `lu floorplan build <repo> [--out DIR] [--db FILE]
[--no-progress] [--lint]` scans the checkout incrementally into
`<out>/.cache/scan.db` (`lucille.scan.api.scan_repository`; `--db` reads an
existing scan instead), then writes `<out>/graph.json` and
`<out>/index.html` (default `<repo>/floorplan/`, which gets a `.gitignore`
of `*`). Exit 0 written, 2 for a missing repository, an unreadable database
or another scan schema version (`ScanDataError`; `SCHEMA_VERSIONS` reads 2 to 8). `agent/scope_store.py` keeps `change_scope`'s facts, the statements `find_statements` searches the DDs each program opens and, as JSON (`agent/facts_json.py`), the facts the root-wide indexes read (field-flow reports included) in the scan database's scope tables (see [the scan bundle](../scan/index.md), "Stored results"), or a folder it cannot
write.

| Module | Role |
|---|---|
| `scan_data.py` | Reads `files` (with the scan's parse `error` and `sha256`) and the forward `connections` rows of a schema-2, 3 or 4 scan database, read-only; from schema 3 also `entry_points` with their `flow_nodes` call trees (`EntryPoint`, `FlowNode`); from schema 4 `business_rules` and `program_metrics` (`ScanData.rules`); from schema 5 the scan's metrics per program (`ScanData.metrics`: risk and its reasons, what a change reaches, dead paragraphs, unused fields, tokens, last test result), which `graph._add_measures` puts in `graph.code[path].metrics` and the Developer panel shows as "Risk and reach" (`ui/10-modes.js`; `tests/workspace/floorplan/test_floorplan_metrics.py`). |
| `graph.py` | `build_graph(scan, root)`: the viewer's `floorplan/graph@1`. Top-level parts by file kind (`batch` jobs/PROCs/members, `online` BMS/CSD as "Transactions", `programs`, `scripts` REXX, `copybooks`, `db2_databases` DDL, `ims_databases` DBD/PSB, `other`); children by directory (labelled by the shortest unique trailing path) or, for one directory over 24 files, by two-letter name prefix; groups under 3 go to `<part>.other`. Then `nesting.cap_boxes` splits any box over 40 cards (files or smaller boxes) into nested boxes of names in order, cut near a prefix change and named `CB*` or `FIRST – LAST`, so no box takes ELK long to lay out. Links: resolved `calls`/`executes` -> `call`, BMS mapsets to their sending programs (`_add_bms_links`) -> `call`, `includes` -> `import`, resolved table/segment/dataset targets -> `data`; unresolved targets go to outside parts (`ext.db2`, `ext.ims`, `ext.datasets`, `ext.cics`, `ext.system` for `system` resolution, `ext.missing` for unresolved programs and copybooks). A dataset (GDG generation dropped, `&&` temporaries skipped) written by one file and read by another links them (`data`), unless that is over 40 pairs; between two jobs, only `batch.py` handoffs. CICS transactions are routes (`m: "TRAN"`) on the program they start (else on the defining member): those of CSD members and those a job's in-stream DFHCSDUP input defines (`executes` rows whose `source_kind` is `transaction`, kept in `ScanLink.source_kind`; one a CSD member defines with the same program is shown once, the CSD's; a route that sits on a job is no screen); `flows` come from `flows.py` (below), whatever the scan schema. A dataset link between two jobs is drawn only for a handoff `batch.py` finds. `health` comes from `health.py` and `screens` from `screens.py`. `meta.exported` is set, so the viewer is read-only (no Ask bar, Fix prompts or Export, which need floorplan's Node server). Names and descriptions are generated (`auto`) unless `descriptions/*.json` give them. `build_graph(scan, root, arch, descriptions, warnings)` applies the two files below. Business areas first (`areas.py`, below; not with `architecture.json`), then the parts by kind for the rest. Every dataset, DB2 table, IMS database and CICS file a link reaches is a card of its own inside its outside part (`node.dataset` for datasets, "Used by ..." summary; over 40 in one part, grouped by first qualifier); a CICS program's file command links to the dataset the CSD `DEFINE FILE ... DSNAME` names; a job's in-stream DFHCSDUP `DEFINE` is a `config` link, never a running step. Names and descriptions come without AI from `_Words`: header comments (`purpose.py`), screen headings (`online.screen_titles`) and job texts (`batch.job_text`): "COBOL program behind the “Update Account” screen: ...", jobs by JCL member (`(JOB card X)` when that differs). Each flow carries `data` (up to 10 store cards its steps use, drawn on its board); `more_flows` holds a journey for every screen and a flow for every job (`about` = the member, ids `all.*`). `project.summary` and `tour` say what the app does (screens, areas, jobs), play three journeys and the batch work (`flow` on a tour step), unless `architecture.json` gives them. |
| `purpose.py` | `purpose_of_text(text, language, name)` / `purpose(root, path, language, name)`: what a member's header comment says it does, without AI. Reads the comment lines before the code (COBOL column 7 `*` `/` and `*>`, JCL `//*`, assembler `*`, PL/I `/*`), at most 120; splits paragraphs at blank or banner lines; drops copyright/license paragraphs and tool output (DCLGEN, screen painters, a step's comment); returns a `Function:` / `Purpose:` / `Description:` (and similar) field with its continuation lines, else the first paragraph reading like a sentence (program/author/date/version fields and file names skipped). All capitals become lower case but for acronyms; 160 characters at most. |
| `areas.py` | `business_areas(senders, calls, titles, purposes)` and `extend_areas_with_batch(areas, candidates, links, purposes, data_links)`: the map's first screen. Online programs (those sending a mapset, and what they CALL or LINK to, not utilities called by 4+) are grouped by a word: the noun of the screen heading (else header comment) the most other programs share (in more than 60% of 5+ texts it names nothing); a heading 3+ programs share is skipped; sign-on and main or admin menus go to "Sign-on and menus"; a program with no word joins its callers' area when they agree. Areas need 2 programs, at most 10; each takes the BMS members only its programs send. `extend_areas_with_batch` then attaches business batch jobs/PROCs (those executing an application program, excluding utility/compile-only JCL) and non-screen programs to matching areas (filtering generic operational words like `transaction` in `_NOT_NOUNS` so reporting, interest, posting, and type-maintenance form distinct functional domains) (by execution/call links, header-comment nouns, or sole shared datasets/tables) or creates new functional areas for shared batch nouns. Labels keep the word before the noun when most headings have it, in the plural ("Credit cards"; mainframe acronyms in `_ACRONYMS` stay in capitals, never pluralized: "CICS"); summaries list the headings (else the header comments when headings are too few). |
| `nesting.py` | `cap_boxes(boxes, owner)`: every box of `_assign` over `MAX_CARDS` (40) cards becomes nested `feature` boxes of about 32 cards, names in order (the file stem upper-cased, or a child box's label), each cut moved by at most an eighth to where the shared prefix is shortest; labelled by a prefix no neighbour shares (`CB*`), else `FIRST – LAST`; ids `<parent>.<label slug>`, never an existing id. ELK took 1.5 s for 31 cards, 20 s for 380, 5 min for 310 cards with 1,840 links (CardDemo copied 10 times into one folder). Not applied to `architecture.json` parts. A box of folder boxes keeps their labels as written and says "N members in K groups". The ids follow the cuts, so adding members can rename the boxes after them (`#v=` links and saved custom-flow steps to them go stale; `descriptions/*.json` are merged whatever their file name, so they are unaffected). |
| `flows.py` | `build_flows(scan, root, routes, model)`: the Flows menu, in order: journeys through the screens (`online.py`, at most 5), scheduled chains (`batch.schedule_flows`, at most 8, the chain whose busiest job changes the most first), jobs step by step (`batch.job_flows`, at most 5), jobs no schedule runs joined by datasets (`batch.dataset_chain_flows`, at most 2), transactions no journey reaches (at most 2). Ids made unique across all (`-2`, ...). The viewer shows each step as "this step -> the next" with this step's note, so every note says what happens at its step and how the walk goes on. `build_all_flows` also returns `more` (every screen's journey from `online_all`, every job's steps from `batch.every_job_flow`, each with `about`) and `online.Moves` (how each CICS program hands control on) for `screens.py`. |
| `batch.py` | `build_batch(scan, root)` -> `BatchModel`: per job member, its steps in line order (keyed by JOB name and step, `executes` rows; a step is `utility` when its program is a system one or not here) and each DD's `DdUse` (`split_dsn`: GDG generation kept apart, `&&` temporaries, library members and libraries (`*LIB`, `SDFS*`, `SCEE*`, `SDSN*`, DD names `STEPLIB`, `SYSIN`, `DFSRESLB`, `IMS`, ...) skipped). Roles: `creates` (DISP NEW/MOD), `deletes` (normal disposition DELETE, not NEW: the IEFBR14 delete idiom; NEW,DELETE work files are skipped), `writes` (the step's program, or a program it CALLs, opens the DD OUTPUT/EXTEND, from `reads_file`/`writes_file` `operations` by DD name; or an IDCAMS in-stream `REPRO ... OUTFILE(dd)`), `updates` (opened I-O), else `reads`. In-stream input of inline steps (`_instream`) also gives `actions`: IDCAMS `DELETE` / `DEFINE CLUSTER|AIX|PATH|GDG NAME(...)`, `CEMT SET FILE(x) CLO|OPE|ENA|DIS`. A job's own reads (a generation `(+n)` it created, a dataset an earlier step wrote) are not consumed. `Handoff(writer, reader, dataset)`: one job creates or writes, another reads or updates (never a job under a `sample(s)`/`test(s)`/`example(s)` directory; over 40 pairs for one dataset hands off nothing). `prefix`: the leading qualifiers half the datasets share, left out of notes. `uses_text` / `job_text` word it ("deletes and redefines X; reads A; updates in place B; writes C; creates D; closes CICS files E"; a job's summary leaves out deleting or defining what it also writes). `schedule_flows` (`sched.<name>`): each scheduled job here says what it does and what the next one reads from it, jobs not here named; `dataset_chain_flows` (`chain.<job>`): jobs no schedule runs, linked by handoffs of datasets at most 3 jobs read (master files left out), each job after those it reads from, the largest group first; `job_flows` (`job.<name>`, path added when two share a name): the scheduled jobs then the rest, those changing the most first (`_impact`), jobs doing at least two things, every step ("Step S runs P (utility): ...") and up to two members it CALLs. `_disp` reads the stored `disp` with `lucille.jcl.api.parse_disposition`. |
| `modes.py` | The map's three modes (`MODES`: analyst, developer, architect). `default_mode(mode, audience)`: `build --mode`, else `architecture.json`'s audience (`everyone` -> analyst, `developers` -> developer), else analyst, into `meta.mode`. `build_code(scan)` -> `graph.code`: per program path, `calls` and `copies` as `[name, lines, target path or "", CICS command]` and `data` as `[name, kind, access, lines]` (`read`, `write`, `read, write` or `use`, from the connection types; up to 12 lines). `build_architect(graph, scan)` -> `graph.architect`: the online side (transaction programs, area members, and programs with CICS, DL/I or MQ calls (`architect_diagram.online_evidence`) that no job step runs, closed over resolved calls) and the batch side (jobs, PROCs, the programs their steps run, not a DFHCSDUP `DEFINE`'s `transaction` rows, closed over calls); `online` (top-level business areas, else `ui` parts), `batch` (`sched.*` flows, else the batch part's groups, else the batch part, else one card per job), `data` (stores two or more members use, at least one a program; datasets read and written from `graph.datasets`, other stores from the scan's read/write connection types to the names a `data` link carries, else only used; those both sides use first, writers and readers per side, 12 at most), `hot` (the 6 biggest programs, link count, sides, `cc` the highest cyclomatic complexity from the scan), `interfaces` (`mq`: programs whose links name `MQPUT*`/`MQGET*`; `transfer`: jobs whose steps run a `TRANSFER_PROGRAMS` member such as FTP or Connect:Direct; `in`: datasets a program reads that nothing here writes; `out`: datasets a program writes that no program here reads (a job's DD on it does not count); `&&` names left out, the most used first, 6 per kind), `counts` (`shared` counts every store both sides use) and `diagram` (`architect_diagram.py`, below). `ui/10-modes.js`: currently keeps only Analyst mode active in the UI (`MODES` holds `analyst`, hiding the mode switcher bar while preserving the underlying Developer/Architect hooks; replaces floorplan's "Show technical detail", removed from the legend by `VIEWER_TEXT`), `window.ZL_MODE` / `ZL_TECHNICAL` / `ZL_HIDDEN` (Analyst hides technical buckets when functional areas exist while keeping `db2_databases`, `ims_databases`, and `ext.datasets` as three separate data boxes; Developer hides `area.*` and splits `programs` into per-language boxes such as COBOL, PL/I, Assembler (grouping programs inside each language box by naming-prefix pattern via `groupByNamePattern`, e.g. `CBACT*`, `COCRD*`, `DOT*`, `J21*`), with distinct per-language and member-kind SVGs and labels (`fileIconOf` / `nodeIconOf` / `fileKindLabel`) across boxes and member cards; `graph.devres`, from `graph._devres` (the `ims_segment` and `table` names from `files.defines_json`, enriched with DBD/PSB segment byte layouts and DDL column schemas via `lucille.defs.api` and rendered in `ui/70-datasets.js` like Dataset record layouts), fills the IMS databases box with every IMS segment and the DB2 databases box with every DB2 table (wired to their calling programs via `devresUsers` and clickable flows in the inspector), and the Batch box lists every JCL member directly), copy links off outside Developer (on a switch, or on load when the viewer saved no legend choice), back to the first screen when the map is inside a hidden part, header buttons per mode (Analyst: no Health or Recent work; Developer: no tour; Architect: neither, plus Big picture), the `zl-mode` event, in Developer the "Complexity", "Files and tables" and "Calls and copybooks" sections on a program, and outside Analyst it ends the first-visit tour (its card is hidden there, yet it would still move the map, replace the panel and take Esc and the arrow keys). `ui/15-architect.js`: the Architect board over the map, with a Diagram | Cards switch in its heading (Diagram, `ui/16-architect-diagram.js`, by default when there is a diagram; the choice kept as `zl-arch-view`). Cards: lanes Online / Shared data / Batch, then interfaces and hot spots with a CC chip; a data or interface card lights up what uses it and lists writers and readers, or users, in the panel; an area, schedule or program opens on the map. `ui/80-ask.js` starters per mode; the Ask request carries `audience` and `query.READERS` words the answer for it. |
| `architect_diagram.py` + `ui/16-architect-diagram.js` | The Architect diagram (`graph.architect.diagram`), in the style of Archify (tt-a1i/archify; no code taken). `build_diagram(graph, scan, users, transfer_programs)`: numbered lanes `cics` (Online · CICS: transaction programs, area members, programs with CICS commands or CICS files no job runs), `ims` (Online · IMS TM & MQ: DL/I or MQ calls, no job runs them, not CICS), `batch` (jobs and PROCs that run steps; the programs a step runs, closed over calls, are `chips` on the job with up to 3 callees each, 6 chips then `more`), `copy` (up to 12 copybooks two or more drawn programs copy); a program sits in the first lane reaching it. A program nothing starts (`facts.unplaced`) is its own node in the batch lane, tagged "No job here". Columns `Entry` (transactions, BMS screens, the IMS message queue, MQ queues read, datasets only read), `Programs`, `Data` (stores read and written, boxed by kind when two or more share a lane: VSAM (a `KSDS`/`ESDS`/... qualifier, or an FD `ORGANIZATION INDEXED`/`RELATIVE` bound by DD), Datasets, DB2, IMS DB, CICS files), `Out` (datasets written that no program reads, MQ queues put to, IBM utilities, other systems by file transfer). A store sits in the lane of its first writer, else its first reader. Edge kinds: `starts`, `control` (CALL / XCTL / LINK / EXEC), `dynamic`, `reads`, `writes` ("read · write" when the same program does both), `uses`, `messages` (GU, MQGET, MQPUT, a transfer), `same` (a CICS file and the dataset its CSD `DSNAME` names), `unproven` (no CSD definition: a job's DD of the file's name, else a dataset whose name without its first qualifier spells it; `note` says why), `copy`. A route on a job (a DFHCSDUP `DEFINE` of a program not here) starts nothing. Over `DENSE_NODES` (120) nodes, `dense`: a lane's programs or jobs over 24 become one node per map part (`members`, 40 names), its entries over 12 one node, its stores past 30 (least linked) one "+N more". `ui/16-architect-diagram.js` (`window.ZL_ARCH_DIAGRAM`): each lane laid out by the vendored ELK (layered, one partition per column), sub-columns lined up across lanes, ports spread and orthogonal rounded links; style Classic / Blueprint and theme Map / Light / Dark (kept in the browser), legend toggles per node type and link kind (copybook links off at first), a click lights up a part and its links and opens its passport in the panel (comes from, goes to, steps run, group members, upstream and downstream reach, Show it on the map), Esc clears it, the overview panel says what is coupled, the links not proven and why, interfaces and hot spots; zoom and fit; Export SVG (JetBrains Mono embedded) and PNG (2x). |
| `rules.py` + `ui/20-rules.js` | Business rules and complexity per COBOL program, read from the scan's `business_rules` and `program_metrics` tables (`ScanData.rules`, scan schema 4; an older scan has none and the map shows none). The wording is the scan's (`lucille.scan.rules`); nothing is parsed again. `build_rules(scan)` -> `graph.rules[path]` (`rules` as `[text, kind, line, from, paragraph, copybook]`, at most `MAX_RULES` = 60 per program, `counts` of all; a program with nothing to list or count left out) and `graph.code[path].complexity` (`max`, `total`, `procedures`, `worst` paragraph). `ui/20-rules.js`: in Analyst, a Business rules section on a program, its BMS map or transaction (one program; a mapset several programs send lists them as an area does; 12 rules then Show all, messages first, "from the code" marked, paragraph and line) and on an area (its programs with the most readable rules first, 4 rules each, 8 programs), and a count on the overview. |
| `schedules.py` | `find_schedules(root)`: CA-7 and Control-M schedules in the checkout (not scanned members): files named `*.ca7`, `*.controlm`, `*.ctm`, or `*.xml`/`*.txt`/`*.lst` with sched/ca7/controlm/ctm in their relative path (or any file with `sched` in it), up to 4 MB, 40,000 files walked, hidden dirs, `floorplan`, `node_modules`, venvs skipped; sniffed by content. `read_controlm`: one `ScheduledChain` per `FOLDER` / `SMART_FOLDER` / `TABLE` / `SMART_TABLE` / `SCHED_TABLE`, jobs (`MEMNAME`, else `JOBNAME`) ordered by `OUTCOND` -> `INCOND` (`SIGN="-"` deletes, ignored), ties and cycles in listed order; read with regular expressions, never an XML parser. `read_ca7`: `LJOB,JOB=` listings in order; a job continues the latest chain whose last job triggers it (`TRIGGERED JOBS`, `JOB= SCHID=`) under the same SCHID, else starts a chain; 12 jobs at most. `chain_names`: the jobs in at most half of the chains (framing jobs like CLOSEFIL/OPENFIL left out), up to 3. Chains of fewer than two jobs are dropped. |
| `online.py` | `online_flows(scan, root, routes, mapsets)`: `Screen` per CICS program (one a transaction starts or one with XCTL/LINK): its transaction, title (the first BMS `INITIAL` literal of two words or more, letters only, from the mapsets its source sends, else the BMS named like it or like it less its last letter), CICS files read and changed (WRITE/REWRITE/DELETE), DB2 tables, IMS segments, CALLed members, XCTL/LINK targets, `fallbacks` (literal programs under `IF EIBCALEN = 0`), `when` (the IF condition a literal XCTL sits under, `otherwise` in ELSE), `pseudo` (`RETURN TRANSID`). Entry: the transaction program most others fall back to (at least two), else transactions no screen transfers to. Breadth first from it over XCTL/LINK, never fallbacks; a transfer to a screen no farther away is a return. Journeys (`online.<program>`): to screens two levels down (one when the app is that shallow), ranked by what they change then read, the menus with most options first taking turns, skipping a screen whose changes the menu's earlier journeys already show; steps entry -> menu -> screen -> the screen it returns to. Transactions the walk misses: `tran.<id>` with the members they XCTL/LINK/CALL. Dates and placeholders (`dd mmm yyyy`) are never a title. A copybook's CICS commands count for every program copying it; a dispatcher (`LINK PROGRAM(BANK-NEXT-PROG)`) reaches the programs that MOVE a literal into its item (`nav` `NEXT`, `via`); LINK targets join the walk, and a journey goes on into the unmapped programs a screen LINKs to (`_below`, utilities called by 4+ programs left out). `online_all` returns the journeys, `every` (a journey per screen) and `Moves`. |
| `architecture.py` | `<out>/architecture.json` (floorplan's schema, trimmed): `project`, `audience` (`everyone` / `developers`), `nodes` (`id`, `label`, `kind` from floorplan's kinds, `parent`, `summary`, `details`, `paths` and `exclude` globs, `tags`), `edges`, `flows`, `tour`. `parse_architecture` collects every problem by field into one `ArchitectureError` (the build exits 2). Globs: `**`, `*`, `?`, `{a,b}`, `[a-z]` / `[!a-z]` (never `/`), a pattern with no wildcard also a folder; node ids `unassigned` and `ext.*` are lucille' own and refused; JSON files may start with a byte order mark. `assign_files`: the deepest matching node wins, then the longer literal prefix, then the first declared (warned); `exclude` is inherited by descendants; unclaimed files go to an `unassigned` part. Flow steps, tour stops and edge ends resolve to a node id (outside parts included), a scanned path or `TRAN <id>`, else `ArchitectureError`. `<out>/descriptions/*.json` (`files` by path, `routes` by `TRAN <id>`, each `{name, d}`; entries with an empty `d` are ignored) replace generated names and drop `auto`. |
| `health.py` | The Health panel (`graph.health.issues`, floorplan's issue shape). From the scan: `scan:parse` (members whose parse status is not `ok`, with the error), `scan:missing-copybook` (medium) and `scan:missing-program` (low) for unresolved targets, `scan:dynamic-call` (CALLs through a variable). With `--lint`, `cobol_lint` runs `lucille.cobol.api.parse_cobol` + `LintAnalyzer` on each COBOL program alone: one `lint:<rule>` issue per rule with error (high) or warning (medium) findings; `undefined-name`, `unused-variables` and `uninitialized` are skipped for programs that COPY anything. Up to 40 references per issue. `supplied_copies_only`: programs only partly read because they COPY IBM-supplied members (system-resolved includes: DFHAID, SQLCA, CMQ*) or the symbolic map of a BMS map in the repository are no parse problem: one low `scan:supplied-copybooks` issue says that is normal, and those map names are no missing copybooks. |
| `screens.py` | The Transactions menu (`graph.screens`): one per CSD transaction whose program is here (`screen:tran:<id>`, one per program), one per BMS mapset a program sends (`MAPSET('X')` in its source) that no transaction reaches (`screen:map:<X>`, named by its program's header comment, else its heading), and one per `ims_transaction` or `mq_listener` entry point (`screen:ims:<name>`, `screen:mq:<name>`); each carries multi-category `tags` (`CICS`, `BMS`, `IMS`, `MQ`) rendered as side-by-side badges and filter pills in `ui/30-screens.js`. A heading three screens share is replaced by each program's header comment. `behind`: the program (`screen`), its mapsets' BMS members (`part`), the programs it CALLs or LINKs to two deep (`server`; XCTL and dispatcher moves are not work behind it), and the store cards they read or change (`data`). `next`: the programs it moves to (XCTL, `NEXT`); `journey`: its flow in `more_flows` (or that of a program LINKing to it). `ui/30-screens.js` replaces floorplan's `ui/30-screens.js` (`page.UI_SKIP`): Screens (grouped by visible business area on the map, hiding non-BMS/hidden-bucket entries in Analyst mode, plays the journey, else shows what is behind) and Batch (every visible business job, played step by step) header menus, and on a screen program's details "Follow the journey", "See what is behind it" and "Screens it can go to next". |
| `saved.py` | What is kept beside the map and folded into each build: `custom-flows.json` (flows asked for on the served map; steps as `n:` / `f:` / `route:TRAN <id>`, stale steps dropped with a warning), `health-dismissed.json` (`health.dismissed`, and `health.summary` counting what is still open, floorplan's `dismissalFor` rule), `recent-work.json` (an agent's tasks -> `graph.recent`), `.cache/last-build.json` (sha256 per member: members new or changed since the last build become a "Changed since the last map" Recent work task, up to 200) and `.cache/described.json` (sha256 and text per described member: a member changed since its description is stale; the build warns and `describe` lists it once, with its description, then marks it reviewed). Bad files are warnings, never errors. |
| `query.py` | Port of floorplan's `graph-query.js`: `GraphQuery(graph)` `overview`, `find(words, kind, limit)` (every word, else the best partial matches; kind one of `KINDS`: module, file, endpoint, symbol, function = symbol, external = parts outside the codebase, any case, else `QueryError`, #392), `show(id)`, `path(from, to)` (BFS over links; a transaction starts or ends at its program); `norm_id` takes ids, paths, part ids or `TRAN <id>`. `ANSWER_SCHEMA` / `FLOW_SCHEMA` (floorplan's) and `ask_instructions` / `flow_instructions` worded for a mainframe map, taking the scan facts for the question (`_scan_rules`: the scan is the authority on who writes, reads, calls, copies or runs what; source reading only for what it lacks, said so; "not in the scan" rather than a guess; ids only as given). `ANSWER_SCHEMA` adds `facts` (`{subject, relation, object}`, relation one of `scan_facts.RELATIONS`). `lu floorplan query <map> overview|find|show|path|facts` prints its JSON (exit 1 with `{"error"}`); `facts NAME...` (`--db FILE`, default `<map>/.cache/scan.db`) prints `ScanFacts.about` per name with map ids (`add_ids`). The MCP `floorplan_map` tool calls `run` (no `facts`). |
| `scan_facts.py` | The Ask bar's read-only view of the `lu scan` database (opened `mode=ro`). `ScanFacts.about(name)`: the members called so, other names (`aliases`: a CSD-defined CICS file <-> its DSNAME), `used_by` and `uses` grouped by role (`ROLES`: writes, reads, calls, copies, runs, else uses; a CSD file definition is `defines`), one fact per member and name (first line kept), `reached_from` (entry points through `entry_point_members`); a name the scan lacks gets `found: false` and close names. Targets match as stored, in capitals, with GDG generations (`PROD.ORDERS(+1)` for `PROD.ORDERS`) by an index range. `names_in(question)`: the scan's names a question spells (common words skipped, names in capitals or with digits first, 6 at most). `prompt_block`: those names' facts as lines with `[[id]]`s (`map_ids`: member paths and `TRAN <id>`), cut at 9,000 characters; over 8 entry points only counted. `check(subject, relation, object)`: `found`, `linked` (a row joins them, saying something else) or `not_in_scan`. A database missing a column the lookups read is refused (`ScanError`); one without `entry_point_members` (schema 2) skips `reached_from`. `names()` (`Names`: every name, and those only met as `system` targets, which a lowercase word never matches: "sort the orders") is read once and can be passed back in, so serve reads it once per database mtime (`MapServer.open_scan`). |
| `answers.py` | What serve does to an answer before showing it (`review`): `fix_ids` maps ids to the map's (`r:CAUP` -> the transaction's `r:<n>`, a path, a member name met once) or drops them (cards, steps; inline `[[id]]` becomes code), listed in `droppedIds`; `check_facts` checks up to 30 `facts` against the scan (`checked`) and `check_note` ends the answer with "Checked against the scan: n of m facts found", naming linked and missing ones. `AnswerCache`: `<out>/.cache/answers/<key>.json`, the key a sha256 of the normalized question, mode, instructions (with their facts), schema, engine, model, turn cap and graph.json's sha256. |
| `serve.py` | `lu floorplan serve <repo> [--out] [--port 4378] [--engine auto|claude|copilot] [--model] [--claude PATH] [--copilot PATH] [--no-open] [--stop]`: port of floorplan's `serve.mjs` on `http.server`. Serves the map without `meta.exported` and with `window.FLOORPLAN_SERVER` (token, engine `claude` or `copilot`, version), on 127.0.0.1 (next free port up to 20 on), refusing other Host headers (DNS rebinding) and `/api/` calls without the token or from another origin (the token may ride the query string only on `/api/events`; tests cover each refusal). `/api/ask` runs the engine's CLI once per question through `agents.py`, in the repository, read-only, `--resume=<session>` for follow-ups (validated by `agents.validate_session`; an invalid session returns HTTP 400 `{"error": "invalid session"}`), with the scan facts of the names the question spells in its instructions (`--db FILE`, default `<out>/.cache/scan.db`); the answer goes through `answers.review` first, and a question that is not a follow-up is saved and answered from `AnswerCache` next time (progress "Using the saved answer to this question", `saved: true`; only answers with cards or steps, without their `session`, after they are sent, a failed write ignored; `fresh: true` in the body asks again; `--no-cache` turns saving off), streaming `start` / `progress` (tool calls in words) / `answer` or `failure` (`not_logged_in`, `rate_limited`, `cli_missing`, `cli_error`); `mode: flow` asks for a flow; blueprint changes are refused. Also `/api/events` (SSE; reload when graph.json's mtime changes), `/api/status`, `/api/health`, `/api/flows`, `/api/health/dismissed`, `/api/cancel` (stops only questions whose tab closed its request: each question's CLI is also stopped as soon as its connection closes), `/api/export` (a read-only copy with only the parts asked for; `datasets`, which hold source text, only when asked), `/api/mockdata` (records for a layout on the map: `datasets.generate`), `/api/mock/dependencies` and `/api/mock/generate` (a program's unit-test suite: `mocks.py`). `<out>/.cache/server.json` records the server (pid, port, token) for `--stop`, which signals it only once it answers `/api/status` as that pid; SIGTERM stops it like Ctrl-C. A body over an endpoint's limit is 413, a bad length 400; a refused request (Host, token, unknown route) also closes its connection, and every connection reads what the client still sends (at most `_LINGER` seconds, `_LINGER_BYTES`) before it is closed, so the client gets the answer rather than a reset (on Windows a socket closed with unread input discards it); stderr is drained as it comes. Codex is not supported. |
| `agents.py` | The Ask bar's engines. `validate_session(session)` enforces `_SESSION_RE` (must start with `[A-Za-z0-9_]` and contain only `[A-Za-z0-9._-]`, rejecting leading `-`, whitespace, control chars, and non-strings) before passing `--resume=<session>` to `ClaudeAgent` or `CopilotAgent`. `pick_engine(engine, claude, copilot)`: `auto` (the default) takes Claude Code when installed, else GitHub Copilot (a `--copilot PATH` without `--claude` picks Copilot) (`find_cli`: the given path, `$FLOORPLAN_CLAUDE` / `$FLOORPLAN_COPILOT`, the PATH, `~/.local/bin`). The PATH lookup (`find_program(name, repo)`, also behind `lucille_command` and `query_command`; it is `lucille.core.paths.find_executable(name, exclude=[repo])`) searches each absolute PATH entry on its own and skips empty, relative and current-folder entries and any folder inside the mapped repository (`serve` passes it), and stores the absolute path: on Windows `shutil.which` searches the current folder first unless `NoDefaultCurrentDirectoryInExePath` is set, so `lu floorplan serve .` took a `claude.cmd`, `copilot.cmd` or `lucille.cmd` planted at the repository's root and the Ask bar ran it (#439). The query command (the one command Claude Code may run without asking, `Bash(<it>:*)`, and the one the instructions name) keeps the bare `lucille` only when a `lucille` is on the PATH outside the repository and `path_reaches_repo(repo)` is false: no PATH entry is empty, relative (`.`, `tools`), padded or quoted (bash takes those literally) or resolves inside the repository. The agent's shell runs in the repository and bash / sh / zsh search empty and relative entries against it (PowerShell relative ones), so with such an entry a planted `lucille` / `lucille.cmd` ran (#477). Otherwise it names the absolute `lucille_command(repo)`, quoted for bash (`_shell_command`; on Windows with forward slashes, `C:/x/lucille.exe`, which needs no quoting, so PowerShell runs it too). `ClaudeAgent`: `claude -p --setting-sources user --output-format stream-json --json-schema ... --append-system-prompt ...`, the question on stdin, Read, Grep, Glob and Bash limited to `lu floorplan query [--db FILE] <map>`, `--max-turns` `MAX_TURNS` (30), no MCP servers, the map's `index.html` and `.cache/` unreadable, and the credential folders under the home folder (`SECRET_PATHS`: `.ssh`, `.aws`, `.azure`, `.gnupg`, `.kube`, `.docker`, `.config/gh`, `.config/gcloud`, `.netrc`, `.git-credentials`, `.npmrc`, `.pypirc`, and the engines' own `.claude/.credentials.json`, `.copilot`, `.config/github-copilot`; `secret_paths(claude_rule=True)` writes them as Claude rules, `Read(//home/...)`, a Windows drive as `//c/...`; not covered: `%APPDATA%` stores on Windows) unreadable whatever the repository's text asks. `CopilotAgent`: `copilot --prompt=... --output-format=json --stream=off`; no schema or system-prompt option exists, so the instructions and the answer's JSON schema lead the prompt and the JSON is read from the last `assistant.message` (`parse_answer`, which also takes fenced or plain text). Shell rules match by first word, so `prepare()` writes `<out>/.cache/floorplan-query` (a `.cmd` on Windows, `write_batch`: bytes in the OEM code page cmd reads, else UTF-8 with `chcp 65001` around the command and the old code page and exit code restored) that only queries this map (through `lucille_command(repo)`: `lu` on the PATH as an absolute path (never one in the repository, since cmd.exe runs a bare name from the current folder first), else `python -P -m lucille`), and `--allow-tool=shell(<it>:*)` is the one allow rule; `--deny-tool` write, url, memory and reads of `index.html` / `.cache/**` and of `SECRET_PATHS` (deny rules beat approvals saved in `~/.copilot`; saved shell approvals for the repository still apply), `--no-ask-user`, `--no-custom-instructions`, `--disable-builtin-mcps`, `--disallow-temp-dir`; a `-p` run refuses what no rule allows. Repository configuration (#497): the CLI runs in the repository, whose agent settings are untrusted input. Claude Code: `--setting-sources user` loads only the user's settings, so the repository's `.claude/settings.json` and `.claude/settings.local.json` (hooks that would run as shell commands with no prompt, `permissions.allow` rules that would add to the Ask bar's, `env`, `enabledPlugins`) are ignored; the user's own hooks and managed settings still apply (not `--bare`, which also skips OAuth and the keychain, and not `disableAllHooks`, which would turn off the user's own hook guards); repository skills and agents cannot run, since `--tools` offers no Skill or Task tool. Copilot: in prompt mode it loads repository hooks (`.github/hooks/*.json`, the `hooks` in `.github/copilot/settings*.json` and `.claude/settings*.json`), workspace MCP servers and extensions only when the folder is trusted, so `cli_env` drops `COPILOT_ALLOW_ALL` and `GITHUB_COPILOT_PROMPT_MODE_REPO_HOOKS` / `_WORKSPACE_MCP` / `_EXTENSIONS`, which would trust it anyway, and `--trust-folder` is never passed. Not covered: a repository inside a folder the person already trusted in Copilot (`trustedFolders` in `~/.copilot/config.json`) still runs its hooks, since Copilot CLI has no option that skips repository hooks (github/copilot-cli#3697); untested against a signed-in Copilot. Progress from `tool.execution_start` (`describe_copilot` maps bash/shell, view, grep, glob to the Claude wording); the answer's `session` is the `result` event's `sessionId`; a `result` with a non-zero `exitCode` fails with the last `session.error` (`authentication` -> `not_logged_in`, `quota` / `rate_limit` -> `rate_limited`) or stderr; output that ends with no `result` fails the same way (`Reader.finish`). Untested against a signed-in Copilot (the event names follow the CLI's JSON-lines output as other tools read it). `ui/60-copilot.js` renames Claude Code to GitHub Copilot in the Ask bar's engine tag, hints, failure line and the flow form (never in answers) when the engine is `copilot` (the vendored viewer knows only Claude Code and Codex). |
| `describe.py` | `lu floorplan describe`: per owning node with undescribed members, `<out>/.cache/worksheets/<node>.md` (kind and generated summary, line count, up to 10 header comment lines, what it calls/runs/copies/reads/writes, who calls/runs/copies it with the job step) and empty entries added to `<out>/descriptions/<node>.json` (existing entries kept). Prints what is left, or that everything is described. |
| `page.py` | Fills `assets/viewer.html`'s placeholders as floorplan's `build.mjs` does (ELK, fonts and logo inlined: the header logo and the tab icon are Lucille's, `BRAND` = `floorplan/brand/`, swapped in by `VIEWER_TEXT`; floorplan's white logo stays only on an exported map's "Made with Floorplan" credit, the one `.mark` still inverted on the light theme; `ui/*.js` extensions in order, the graph last through `script_json`), then adds the third-party notices as an HTML comment after the charset (`notices()`: floorplan's MIT license in full, elkjs' EPL-2.0 and the fonts' OFL-1.1 with their links; `ELK_NOTICE`, a `/*!` header, stays on the inlined elkjs, #338) and a Content-Security-Policy with every inline script's sha256. `UI_TEXT` swaps the viewer sentences written for web apps (the Health panel's intro) as the page is built; a test fails if floorplan's wording changes. `UI_SKIP` leaves out `ui/50-cloud.js` (floorplan's product waitlist). `VIEWER_TEXT` changes `viewer.html` itself as the page is built (`viewer_template()`, which raises when floorplan's code changed): `startFlow` plays a flow on a board of its own steps (the Ask answer board, `kind: 'Flow'`, `inPlace`), laid out once, instead of opening the part that holds each step; the Ask sheet's "Show answer board" puts the last answer back on the board first (under 0.15 s a step on 10,000 files, where a step into a 310-card part took 5 min). `render_page(graph, server)` injects `window.FLOORPLAN_SERVER` for the served map. lucille' own extensions (`floorplan/ui/*.js`, `LUCILLE_UI`, outside the vendored assets) follow floorplan's: `60-copilot.js` (Copilot named in the Ask bar), `70-datasets.js`, the Datasets view, `90-mock.js`, the "Unit test with mocks" section. For an analyst: `VIEWER_TEXT` also renames web words (`ZL_KIND`: a box's kind as Online / Batch / Programs ...; transactions, not endpoints; "Business areas", "Batch and shared code", "Data and outside programs"; the search box; no generated-names warning), lets search find screens by heading and the fields of each dataset's record layout (on the dataset's card), words the Ask progress (a member by name, no paths or commands) and announces each answer (`zl-answer`). `UI_TEXT` gives the tour step its `kicker` and `flow`; `GLOSSARY` replaces the glossary's web terms with mainframe ones (CICS, transaction, BMS map, dataset, VSAM, GDG, copybook, XCTL, LINK, ...). `ui/80-ask.js` (served map only): starter questions from the map above the empty Ask bar and on the overview, and every answer kept in the browser under "Your answers". |
| `datasets.py` + `ui/70-datasets.js` | The Datasets view (`graph.datasets`, `build_graph(..., datasets=True)`). Each dataset the scan's `COBOL_DATASET_READS` / `COBOL_DATASET_WRITES` and JCL `depends_on_dataset` / `creates_dataset` rows name (GDG generation dropped), with `readers` / `writers` and one layout per program FD bound to it (`cobol_file_name`, `dd_name`; a copybook's first, then the one with the most fields, so a thin FD that reads the record as one block is not shown first): the FD's 01 records from `lucille.cobol.api.parse_copybook_records` over the program, `COPY` expanded from the folders of the copybooks it copies (nested ones too, `dirs`); `source` the copybook an FD copies (text, `member`) or the FD's own lines (`fd_block`, `fd_copies` read fixed-format text); per record its `build_record_views` views (as declared, then one per REDEFINES) with fields placed (`n`, `q`, `lv`, `off`, `len`, `pic`, `use`, `cat`, `sub`, `filler`), a 5-row CSV `sample` and the `lu cobol generate data` `command`. Layouts with the same source and records are listed once; datasets with a layout first, 500 at most; at most 200 programs are parsed, 8 records per FD, 12 views per record (`moreViews`), 60,000 placed fields per map (each limit warned); a program or layout that fails to read is left out with a warning, never failing the build. Columns 1-6 are a sequence area whatever they hold. On the map: a Resources header menu (datasets tagged `Dataset` or `VSAM`, IMS segments tagged `IMS`, and DB2 tables tagged `DB2`, with tag filter pills), sections on a program, a copybook, the `ext.datasets` part and the overview, and a panel with the copybook, a byte bar and field table per view, and Mock data. `generate(root, MockRequest, dirs)` writes CSV, an EBCDIC/ASCII hex dump or the record file (base64), optionally through a REDEFINES `view` (`generate_from_record(view=)`); the served map calls it through `/api/mockdata` for layouts on the map only (any failure comes back as `{error}`), the file copy shows the command. |
| `mocks.py` + `ui/90-mock.js` | The "Unit test with mocks" section on a COBOL program's details, in Developer mode only (`ZL_MODE`, as `20-rules.js` does for Analyst) (`f:` items of programs: `programs(graph)` and the page read the scan's kind, which `graph._files` writes on each `files` entry as `kind`; a COBOL `program` gets the section). The served map's `/api/mock/dependencies` and `/api/mock/generate` (`MapServer.mock`, token-checked like every `/api/` call, bodies up to 5,000 / 20,000 bytes) run `lu mock dependencies --json` and `lu mock generate --json` as children in the repository (`_run`: through `lucille_command(repo)`, never a `lucille` inside the repository, one at a time under a lock, 120 s / 600 s), with `--extra-copybook-path` for each folder the program's import links point into (`copybook_dirs`). `dependencies` answers the child's document plus `realable` (the ids with no `real.reason`). `generate` checks the program is on the map and each picked id against a fresh dependency list (`realable`), turns them into `--real` / `--real-file` (`_generate_argv`), and answers `ok`, `command` (what ran), `cutFile`, `testCases`, `dataFiles`, `messages`, `problems`, the `lint` command and `exists` (Overwrite sends `force`). The child prints `cutFile` / `dataFiles` relative to its cwd (the repository) when `default_suite_path` keeps the suite beside the program, so `_relative` joins them with the repository (`agents.where`), never the server's cwd. The page lists each dependency with a Mock / Real switch (locked with the reason when it must stay mocked; files used together switch together), Keep all real / Mock all, a scenarios choice, the live command with Copy (built in the page, `generateArgv`, as the picks change; its `quote` is `shlex.quote`'s rule), and Generate, then the command that ran; a run that ends after the panel was redrawn paints the section on screen (`live`, by `data-mk`), not the detached one. The file copy shows the `dependencies` and `generate` commands with Copy. `window.FloorplanMocks` exposes its helpers. Design: the 2026-11-26 floorplan-mock-picker design note (removed). |
| `assets/` | floorplan v0.11.0 `skills/floorplan/assets/` (commit 94f81b4), MIT (`LICENSE-floorplan`), copied unchanged; `README.md` says how to update it. |

The shipped skill `ai/skills/lucille-floorplan/SKILL.md` (in the `cobol`
plugin) walks an agent through build, architecture.json, describe and
build; `tests/workspace/floorplan/test_floorplan_skill.py` checks its
commands, flags and example architecture.

Tests: `tests/workspace/floorplan/` (`test_floorplan_mock.py` for the mock section), and the `floorplan`, `floorplan build`
and `floorplan describe` e2e cases.

## docs

`src/lucille/workspace/docs/` writes documentation for a checkout from the
scan database: no source is parsed and no AI is asked (the header comment
of a member is read for its purpose, as the map does, `floorplan/purpose.py`).

```text
lu docs [--out DIR] [--db FILE] [--repo DIR] [--format text|json]
```

| Module | Role |
|---|---|
| `book.py` | `load(con)` -> `Book`: every `files` row as a `Member`, every `connections` row as a `Link` (with its `source_kind`) by source and by target file, and the stored rows a page quotes (`summaries`, `business_rules`, the `program_overview` view, `risk` reasons, `test_status`, `entry_points` with their programs and which of them reach each file through `entry_point_members`), in a few queries however large the checkout. `Book.steps` gives a job's steps in the order it runs them, by line: the scan stores the steps a PROC call expands to after the job's own, with the line of the call, and `pages._step_data` lists the DDs in that same order. `Book.runs` gives one `Run` per program a step runs: a launcher row (`DFSRRC00`, `IKJEFT01`) and the row of the program it starts (same step and line, `via` in its detail, no `proc`) are one, shown as "PROGRAM, through LAUNCHER" and drawn under the program's name. `scan_api.stale_files` gives the scan time and the files changed since. Programs and execs get a page under `programs/`, jobs under `jobs/` (PROCs, copybooks and definitions get none): the member name, with characters a file system refuses replaced by `_`; members sharing a name (case ignored, as Windows and macOS do) get `NAME--<directory>`, and a last clash a number. `Book.steps(file_id)`: a job's `executes` rows whose `source_kind` is `job` or `proc` (a job's in-stream DFHCSDUP `DEFINE TRANSACTION` rows are `transaction` rows of the same file, and no steps). `Book.dd_uses(job)`: `(step, DD)` -> `reads` / `writes` from the `COBOL_DATASET_*` rows of the programs its steps run (matched on `jcl_file`), plus `writes` for a DD of the job whose row carries `written_by` (a utility's output DD: SORTOUT, IEBGENER SYSUT2, IDCAMS `REPRO OUTFILE`), which says more than the DISP. |
| `markdown.py` | `MARKER` (the first line of every page), `table`, `cell`, `code`, `href` (percent-encoded relative link), `ref` (a link to a member's page, else code), `listed` ("+N more"), `nav` (the footer links), and how a connection type reads as data use (`DATA`, `data_use`, `STEP_DATA`; `LIBRARY_DDS` = STEPLIB, JOBLIB, SYSLIB, SYSLMOD, left out of diagrams and of `data.md`). `NAMED_DATA` / `is_step_data` take in the `names_dataset` rows (a dataset an IDCAMS step names only in its control cards); `command_use` reads such a row as written (define, REPRO target), read or deleted; `dataset_label` folds a name with `lucille.jcl.api.dataset_key`, so the generations of a GDG are one dataset on `data.md` and one node in a job's chart. A job page's DD column shows the command (`IDCAMS DELETE`) where there is no DD; a delete is on the job page only, in neither "Read by" nor "Written by" and not drawn. |
| `diagrams.py` | Mermaid `flowchart LR` blocks (`Chart`: nodes by key, each edge once, labels escaped with `#quot;` `#amp;` `#lt;` `#gt;`, nothing without an edge). `job_chart`: steps chained with `==>`, each labelled step and program (dashed when no scanned file stands behind it), datasets as cylinders with `-->` in for a read, out for a write, `<-->` for both; none over 25 steps or 40 datasets (a dataset a step only deletes is not drawn and not counted). `program_chart`: the program (thick border), what starts it first (CICS transactions and jobs, rounded) then its callers on the left, its callees on the right, its tables, datasets, CICS files and IMS segments (never its COBOL file names); 8 of each at most, the rest a "+N more" node. `overview_chart`: jobs to the programs they run and calls between programs, for at most 40 jobs and programs. |
| `xref.py` | `data_page` -> `data.md`: datasets, tables, views, CICS files and IMS segments, each with "Read by" and "Written by" (programs first, then jobs and other members marked with their kind; 15 named); temporary datasets, library DDs and COBOL file names left out. A dataset a CSD FILE is defined on (a `cics_file` row to a dataset) is read and written by the programs using that CICS file, not by the CSD member. A job is a reader or a writer by `Book.dd_uses` where it has an answer for the step and DD, else by the DISP, as on the job's own page. `copybooks_page` -> `copybooks.md`: every scanned copybook with its file and what includes it, then "Not in the scan" (copybooks included but unresolved). Neither is written when empty. |
| `pages.py` | `build(book)` -> `{path: markdown}`; it sets `book.extra_pages` first so pages link only to cross-references that exist. `program_page`: header (name, language and kind, path, the purpose, the stored summary without its leading name and without its "Not read whole" sentence, then the not-read-whole and changed-since-the-scan warnings), the chart, "What starts it" (CICS transactions that start it with the member defining them, the jobs whose steps run it, whether it is an entry point itself, the other entry points reaching it by kind, 12 listed), "Calls" and "Called by" with how (`CALL`, `CICS XCTL`, `CICS LINK`, "name in a variable") and lines, "Copybooks", "Data it reads and writes" (tables, views, datasets with the job, step and DD that bind them, COBOL and CICS files, IMS segments), "Business rules", "Measures". `job_page`: the chart, "Steps", "Datasets" (use from `Book.dd_uses`, else `depends_on_dataset` reads, `creates_dataset` writes; DD and DISP), "Procedures it uses", "CICS transactions it defines". `index_page`: counts and scan time with a pointer to "Needs attention", links to the cross-references, the overview chart, "Online transactions" (transaction, the program it starts, what that does), jobs, programs under a heading per directory (purpose, else the summary; lines; risk), "Other ways in" (CICS programs no definition starts, IMS transactions, MQ listeners, ENTRY points), and last "Needs attention": the files not read whole grouped by reason (20 named per reason) and the files changed since the scan. A target with a page is a relative link, anything else is code with `(system)`, `(IBM-supplied)` or `(not in the scan)`. Pages carry no date, only the first 12 characters of the source's hash, so a scan that changed nothing rewrites nothing but the index. |
| `cli.py` | The command. The database is opened by `scan_api.open_metrics_database`, as `lu metrics` does (the default one scanned when missing, brought up to date otherwise; a named one read as it is). `in_the_way`: a file at a page's path that does not open with `MARKER` stops the run before anything is written (exit 2). `write`: a page whose text is unchanged is not rewritten; a marked `programs/*.md` or `jobs/*.md` with no member any more is removed, as is a marked `data.md` or `copybooks.md` with nothing left to list. Prints the counts (`--format json`: `out`, `index`, `programs`, `jobs`, `pages`, `written`, `unchanged`, `removed`, `not_read_whole`, `changed_since_scan`). Default `--out` is `./lucille-docs`. |

`examples/docs/carddemo/` is the output for AWS CardDemo (its `README.md`
says how it was made; everything else there is generated), linked from the
repository README.

Not there yet: a data dictionary (the fields of each copybook from
`data_items` and `field_flows`), pages for PROCs, and text written by an agent.

Tests: `tests/workspace/docs/test_docs.py`, and the `docs` case of
`tests/cli/test_e2e_commands.py`.

## testdata

`src/lucille/workspace/testdata/` generates input files for a checkout's batch
programs, ready to upload to z/OS, from the scan database and the programs'
record layouts.

```text
lu testdata [--out DIR] [--rows N] [--seed N] [--db FILE] [--repo DIR] [--encoding ebcdic|ascii] [--format text|json]
```

`--encoding ascii` (2026-12-05) builds with `Charset.ASCII` (`build.ASCII`):
the records as a program compiled by GnuCOBOL reads them, for tests on this
machine. The README then says so and has no upload section. Every run also
writes `testdata.json` (`cli.MANIFEST`, `cli.manifest(rep)`): `version` 1,
`encoding`, `code_page`, `rows`, `seed` and per file `file`, `dataset`,
`records`, `record_length`, `key` (`[offset, length]` or null), `record`,
`program`, with no path of the machine; `code_page` is `IBM-037` for EBCDIC
and null for ASCII. `write` removes the old manifest first and writes the new
one last, so a run that stops leaves none. `lu mock screens` reads it for a
scenario's `TESTDATA` line (`lucille/mock/engine/screen_testdata.py`); the
file is the only link between the two packages. Tests:
`test_ascii_files_are_what_gnucobol_reads`,
`test_the_manifest_of_an_upload_folder_says_ebcdic`,
`test_a_run_that_stops_leaves_no_manifest`.

| Module | Role |
|---|---|
| `plan.py` | Thin re-export over `lucille.scan.api` (`src/lucille/scan/testdata/plan.py`): `load(con, root)` -> `Plan` (`layouts`, `links`, `skipped`), from stored rows only (shared with `lu mock app init`). A dataset is one a COBOL program reads through a job's DD (`COBOL_DATASET_READS`; GDG generation dropped, library members and symbolic names left out). Per program: `data_items` place the fields, `file_io_manifest` gives each file's organization and `RECORD KEY`, `field_flows` give the records under an FD (`READ` / `WRITE` rows naming the file by DD or external name), the record a file is `READ ... INTO`, the exact `MOVE`s and the redefined items. The record generated (`_Program.record_for`) is the INTO record when it is as long as the FD's own, else the FD's longest; of several reading programs the one whose record names the most fields. Only a file the program reads the dataset through counts (`_Program.reads`): one it writes the same dataset through in another job has the writer's record. `key` is the `RECORD KEY`'s `(offset, length)` from any program declaring the file INDEXED. `_Program.block`: a record more than half one named field is skipped when it is the FD's own record or that field is redefined (said in `skipped`). `writers` are the programs writing the dataset plus `job J (PGM)` for utility steps (`dataset_touches`, mode not `read`), the layout's own load job left out. `load_from` / `load_job`: an IDCAMS step's `REPRO INFILE(dd) OUTFILE(dd)` read from the JCL text (columns 1 to 72) with the DDs resolved through `dataset_touches`; a flat source some step of the checkout writes (mode `write`) is not an input; one a step only updates in place still is. A `Link` says a `Column` (dataset, offset, length) holds values of another: a MOVE, followed back through at most `MAX_HOPS` working-storage fields, from a field of a file's record (FD or INTO) into a field inside another file's key, same length; `why` names the program, the fields and the paragraph. A program run by several jobs links two datasets only where one job step binds both (`_Program.together`, from the `job` and `step` of the `COBOL_DATASET_*` rows; a binding with no recorded job is not ruled out), so one job's transactions are never matched to another job's master. A scan without `field_flows` gives no layouts. |
| `build.py` | Thin re-export over `lucille.scan.api` (`src/lucille/scan/testdata/build.py`; `floorplan/datasets.py` shares `MockDataError` from `lucille.scan.api`): `build(plan, rows, seed, *, mask_pii=False, charset=Charset.EBCDIC)` -> `Result` (`tables`, `links` applied, `notes`). `generate`: the record parsed by `program_records` (COPY from the layout's `dirs`), rows from `cobol_api.CopybookDataGenerator` with `for_record_image()` options, seed `seed + position`; variable-length records refused. A record that now generates fewer bytes than the scan's key span needs (the source changed since the scan) is put in `plan.skipped` ("scan again") before any record is kept per key. `link`: columns must each be one field of the same PICTURE, USAGE, category and size (else a note); linked columns are grouped (union-find); the giver is the first column that is the whole key of its file, else the first link target; another whole-key column gets the same set (its rows cut to it), every other column draws from it, except a field of its file's own key whose redraw could give two records one key (`match.keeps_keys_apart`): it keeps its values and a note says so. `CODE_PAGE` is `IBM-037`: the cobol encoder's `EBCDIC_CODEC` (`cp037`) is the only EBCDIC code page written or decoded, with no option. `INVARIANT` is the characters at the same byte in every Latin EBCDIC page; `Table.variant_characters` gives a table's other characters, reported per file (`variant_characters` in the JSON, a `code page:` line in the text, a paragraph in the README naming the files and characters, or saying there are none). `finish`: records encoded in the chosen `charset` (EBCDIC by default for `lu testdata`, ASCII for `lu mock app`), an indexed file sorted by key bytes with one record per key; run before linking (so a key gives as many values as records) and after. `link` ends with `match.match_keys`. |
| `match.py` | Thin re-export over `lucille.scan.api` (`src/lucille/scan/testdata/match.py`): `match_keys(tables, pairs, rows, seed, result)` makes a key of several fields agree as a whole, after the columns are shared one by one. For each keyed file with two or more linked key parts: parts fed by one file (`_copy`) make each record of that file take the parts of one record of the keyed file, together; parts fed by several files (`_rebuild`) rebuild the keyed file with every combination of what those files hold, each first cut (`_cut`) to `int((PRODUCT_ROWS * rows) ** (1 / files))` distinct values (`PRODUCT_ROWS` = 10), so the keyed file then holds more records than `--rows`. A feeding column is never rewritten when that could give two records of its own file one key (`keeps_keys_apart`): the whole key, or a field of the key unless the key's other fields, none drawn before, already tell every record apart; `_copy` leaves such a file alone, and in a rebuild with too many values the keyed file is left as it was and a note says so, and so is a feeding column matched as part of a whole key elsewhere (cutting it alone would break those pairs); so is one fed by so many files that two values from each already exceed `PRODUCT_ROWS * rows`. After a rebuild every other file feeding the key, one of a single part too, takes its values from the rebuilt file again (`_copy`), unless that column is matched as part of a whole key elsewhere (redrawing it alone would break those pairs; the misses are counted). A column drawn or cut for one keyed file is `settled`: a later `_copy` for another keyed file picks only combinations agreeing with it (looked up in an index built once per call), and a record with none keeps its values. A note also counts the records of a feeding file whose combination still has no record (for a single-part feed, only on a rebuilt file). |
| `cli.py` | The command; the database opened by `scan_api.open_metrics_database` as `lu docs` does. Writes each file under its `load_from` name when there is one, else the dataset's; `readable/<name>.csv`; `README.md` (opens with `MARKER`; the table of files with LRECL, key, record, where it goes; "Fields that agree across files"; "Left out"; the FTP `site recfm=fb lrecl=N` / `put` pairs). A folder whose `README.md` lacks the marker stops the run (exit 2); nothing to generate is exit 1 with nothing written. `--rows` 1 to 100,000 (default 100), `--seed` default 1 (same seed, same files), default `--out` `./lucille-testdata`. With the default database the programs are read under `--repo`, with `--db` under the root the scan recorded. |

The stored fields come from `lu scan`'s results, which find copybooks through
`lucille.toml` (`lu init` writes it): without it a record COPYed into working
storage is not in `data_items` and the file falls back to its FD record.
`lucille.cobol.cli._help.QUESTIONS` names the command, so `lu init` puts it in
the agent's instructions.

Not there: values aimed at a program's own rules (dates, limits), keys handed
to a called program, files only CICS programs read, DB2 and IMS data,
variable-length records, a file with several layouts, `lu ask` routing.
Nothing here has been loaded on z/OS.

Tests: `tests/workspace/testdata/test_testdata.py`, `test_match.py`, and the `testdata` case of
`tests/cli/test_e2e_commands.py`.

## bench

`src/lucille/workspace/bench/` implements `lu bench <repo>` (design:
the 2026-11-26 self-benchmark note (removed)), a zero-network, read-only
self-benchmark for enterprise checkouts using only Python stdlib and
`lucille.scan.api`, `lucille.core.source_io`, `lucille.workspace.agent`, and
`lucille.workspace.floorplan`. Scratch SQLite databases and temporary `FactsStore`
caches live in a temporary directory unless `--keep-db` or `--floorplan` writes
artifacts explicitly.

* `model.py`: `SCHEMA_VERSION` (1), `BenchOptions`, `BenchReport`, and typed
  metrics dataclasses (`ColdScanMetrics`, `IncrementalProbe`, `QueryProbe`,
  `InventorySummary`, `ResolutionSummary`, `MissingTarget`, `EstateSnapshot`).
* `metrics.py`: `PhaseTimer` wrapping `lucille.scan.api.ProgressLine`, single-pass
  line/byte/encoding measurement (`detect_encoding`, EBCDIC `decode_source`
  record framing, extensionless member counting), and stdlib `peak_rss_mb()`
  (`GetProcessMemoryInfo` on Windows; `resource.getrusage` on POSIX).
* `diagnose.py`: per-language parse health, coarse error categorization
  (`classify_error`), resolution summaries, top unresolved targets ranked by
  reference/file fan-out, architectural snapshot, and setup recommendations.
* `runner.py`: `run_benchmark(options)` running the four-stage pipeline:
  cold rebuild scan; non-destructive incremental probes (`noop`,
  `single_program`, and transitive `hot_copybook` invalidation inside the temp
  DB); query/map probes (`entry_points`, `call_tree`, plus `program_brief`,
  `impact_of_change`, and `floorplan_build` unless `--quick`); and final
  diagnosis.
* `redact.py`: `redact_report(report)` anonymizing repository paths, file paths,
  program/copybook/PROC/paragraph names, diagnostic samples, and artifact paths
  for safe sharing (`--redact`).
* `render.py` and `cli.py`: `text`, `markdown`, and `json` renderers and CLI
  flag parsing (`lucille.workspace.api.bench_main`).

Tests: `tests/workspace/bench/` (`test_bench_runner.py`, `test_bench_redact.py`,
`test_bench_cli.py`, `test_bench_metrics.py`), `tests/cli/test_controller.py`,
and the `bench` case in `tests/cli/test_e2e_commands.py`.
