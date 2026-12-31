---
type: Topic
title: Workspace CLI (ask, init, questions, defs, jcl programs)
description: lucille.workspace.cli -- cobol_commands() slot wiring, `lu ask` and `lu init` routing/hooks/warm-up, question subcommands, `lu defs`, and `lu jcl analyze programs`.
tags: [workspace, cli, ask, init, questions, hooks, defs, jcl]
timestamp: 2026-12-19T00:00:00Z
---

# Workspace CLI (`src/lucille/workspace/cli/`)

## Wiring into `lu cobol`

`questions`, `jcl`, `defs`, `ask`, and `init` are subcommands of `lu cobol`'s parser, which reads `lucille.toml`, `--config` / `--no-config`, `--format` / `--json`, and shared output flags for them.

* `lucille.workspace.api.cobol_commands()` returns `{slot: builder}` for cobol's `COMMAND_SLOTS` (`questions`, `jcl`, `defs`, `ask`, `init`).
* `lucille.cli._cobol_main` passes `cobol_commands()` and `stored_graph_parts` to `lucille.cobol.api.main` and `command_help`.
* Workspace CLI modules reach COBOL only through `lucille.cobol.api` (`add_compact_arg`, `add_output_arg`, `json_out`, `text_out`, `cli_fail`, `read_cli_source`, `Subparsers`, `render_envelope_text`, `QUESTIONS_HELP`, `Layout`, `discover_layout`) and `lucille.workspace.agent` (documented in [../cobol/mcp.md](../cobol/mcp.md)).
* `ask` invokes commands as `python -P -m lucille.cobol ...` children (cobol loads workspace commands via `_default_commands` in `DYNAMIC_IMPORT_ALLOWED`; `-P` prevents importing planted `.py` files in the checkout root, #150).

## `lu ask` and `lu init` (`cli/ask.py`, `cli/init_hooks.py`, `cli/init_languages.py`)

Every file written is UTF-8 via `lucille.core.atomic_write`; every source member read is decoded via `lucille.core.source_io.read_source` and split via `lucille.core.lines.split_source_lines` (preserving form feeds in comments). Both start from `discover_layout(root)` and `Checkout.scan()`, which indexes:

* Data items declared with a `PICTURE` (columns 8-72 for fixed-format via `code_area`, whole lines otherwise) and group items.
* Datasets in JCL/PROC `DSN=` (read set: `DISP=SHR`/`OLD`/`MOD` or omitted DISP; `DISP=(MOD,DELETE)` is excluded as a cleanup idiom while `DISP=(OLD|SHR,DELETE)` stays in `read_datasets`; GDG generations fold to base names; JCL continuations joined via `_jcl_statements`).
* Qualified DB2 tables (including 2- and 3-part names from `FROM` lists / `JOIN`s, walking past unqualified tables, plus `.ctl`/`.sql`/`.ddl` via `Checkout.data_files`), DBD segments (`parse_dbd`), and CSD CICS file datasets (`Checkout.csd_datasets()`, regular files up to `_CSD_LIMIT` bytes, read on demand).
* JCL `&SYM.` symbol expansion (`Checkout.symbols`, `Checkout.proc_defaults`, `Checkout.bindings`, `Checkout.dataset_names`, `Checkout._entries`): scoped strictly per job/PROC invocation (`SET` values in force where coded; PROC defaults applied where an `EXEC` leaves a symbol unset; in-stream PROCs keyed by `(member, name)` and resolved in the starting job; capped at 256 entries per PROC; never emits wildcard pattern names like `HLQ=*`).

### `lu ask` planning and routing

* From a subfolder, `_checkout_of` resolves the checkout via `CLAUDE_PROJECT_DIR`, else the nearest `lucille.toml`.
* `plan(question, checkout)` matches only declared names (never guesses):
  * Program + "offset"/"byte"/"length" -> `data-items` (adding `--record` for a named record); "never run"/"dead"/"unreachable" -> `unused` / `lu metrics --unreachable`.
  * Ranking questions -> `lu metrics` (`--by complexity` or `--by tokens`); "which transactions reach P" -> `lu metrics P`.
  * "steps of job X" / "what does job X do" -> `lu jcl analyze X --explode` (with PROC folders; only treated as a job for "what does X do" when "job" is stated or no program is named X).
  * "where does F come from" -> `where-from`; "record layout of COPYBOOK" -> `data-items` on the copybook; "in PROG" -> named program file.
  * Declared field -> `reach FIELD <program dirs> --jcl <jcl dirs> --dataset DSN` (when read datasets named), else `change-scope FIELD --root .` (adding `--to PIC` when a new size is stated and all declarations agree on an unedited PICTURE).
  * Unmatched field questions fall back to datasets (`dataset-users` — including bare qualifiers with a data verb up to 3 datasets, preferring VSAM past 3), programs (`callers-of`, `jobs-running`, or `brief`; "called by X" gets `brief`), copybooks (`copybook-impact`), or jobs (lineage over every job folder, producers at any depth + direct consumers).
* Copybook order: sets `LUCILLE_COPYBOOK_ORDER=nearest` for one command when auto-discovered folders are passed (`_copybook_order`), unless `lucille.toml` sets `copybook_path`.
* `_scan_db_pin` pins a configured SQLite or PostgreSQL database with `--db` when read-only or when its last scan root is outside the checkout; `ask.shown` masks database URLs in displayed commands.
* `ask --hook`: reads `{prompt, cwd}` and outputs `HOOK_PREAMBLE` + `additionalContext`; exits 0 on any error so prompts are never blocked. Trusts names by shape (`_spelled_as_source`: plain letters uppercase only; dotted names uppercase with 2+ trailing qualifiers; hyphenated/alphanumeric in any case; qualifier word matched via `_QUALIFIER_WORD`). Enforces `HOOK_MAX_CHARS` and `ASK_HOOK_BUDGET` (60 s default; `LUCILLE_HOOK_BUDGET`, `lucille.core.hook_budget`), reporting timed-out commands via `_unfinished`. Interactive `lu ask` has no hook budget, only `COMMAND_TIMEOUT` (300 s) per command.

### `lu init`

* Writes `QUESTIONS_HELP` (`lucille.cobol.api`) between `MARK_START` / `MARK_END` into `AGENTS.md` / `CLAUDE.md` via `_merge()` (handles legacy markers and reversed/stray markers safely; `_refuse_outside` verifies both target and parent `os.path.realpath` stay inside the checkout for all `--file` and default targets including `AGENTS.md`, `CLAUDE.md`, `lucille.toml`, and `.claude/settings.json` — blocking symlink and dangling-symlink escapes before writing; quotes folders with spaces via `shlex`). Both `ask` and `init` are in `NO_FORMAT` (no `--format`/`--json` flags).
* Counts suffix-less PDS members with `PROGRAM-ID` as COBOL programs, writes `lucille.toml` only when `_has_root_config` finds neither `lucille.toml` nor a root `pyproject.toml` containing `[tool.lucille]` (including `dcl/` DCLGEN folders on `copybook_path`), and adds JCL `lineage` / `--explode` lines with `Checkout.proc_bases`.
* When no suffixed/extensionless COBOL programs exist, falls back to `cli/init_languages.py` (`found_languages` via local `lucille.scan.api.discover`): writes `languages_block()` if JCL, PL/I, HLASM, or defs exist; exits 2 (`USAGE`) with `LOOKED_FOR` if nothing is found.
* Adds four Claude Code project hooks to `.claude/settings.json` (`cli/init_hooks.py`, skipped with `--no-hooks`): `UserPromptSubmit` (`lu ask --hook`, `lu mock app diff --hook`) and `PostToolUse` (`lu cobol check edits --hook`, `lu mock affected --hook`). Each respects its env switch (`COBOL_ASK_HOOK`, `COBOL_CHECK_HOOK`, `LUCILLE_MOCK_AFFECTED_HOOK`, `LUCILLE_MOCK_APP_DIFF_HOOK`) and no-ops when `lu` is absent from PATH. Reads UTF-8 (with BOM support); exits 1 on invalid JSON before writing. Plugin hooks stand down automatically when `.claude/settings.json` defines the command.
* Warm-up (`ask._warm`, skipped with `--no-warm`/`--dry-run`): runs `change-scope` once to populate the facts cache and prints `state.nearly_full()` warning when cache usage >= 80%.

## Question subcommands (`cli/questions.py`)

`QUESTION_COMMANDS` maps `slice`, `brief`, `callers-of`, `where-from`, `find-statements`, `change-scope`, `dataset-users`, and `jobs-running` to `CobolTools` methods over `lucille.workspace.agent.Workspace` + `FactsStore` (sharing the disk cache with `lu mcp`, guarded by `Workspace.lock`).

* `where-from FIELD FILE --statements [--aliases]` calls `CobolTools.slice`.
* `change-scope FIELD --to PIC` delegates to `lu cobol check widen` via `lucille.cobol.api.main`, auto-passing discovered copybook/JCL/PROC folders, appending `impact.tests` via `lucille.scan.api.find_suites`, and rendering JSON or `lucille.cobol.api.widening_text`. Only a typed `--proc-path` (`questions._typed_proc_path`) triggers `--to`-only validation, not `lucille.toml`'s `proc_path`.
* Config & copybooks: uses CLI `lucille.toml` else `--root`'s config; when neither config nor `--copybook-path` sets copybooks, `_discover_copybook_dirs` scans conventional copybook dirs (`copy/`, `cpy/`, `copybook/`, `copybooks/`, `copylib/`, `cpylib/`) plus copybook-only dirs from `discover_layout`. Listed in cobol's `_project_config.WORKSPACE_COMMANDS`.
* Change-scope caveats (`agent/tools/scope.py`): aggregates repeated `unresolved-copybook` caveats by member name (tagging IBM-supplied members + `SQLCA`/`SQLDA`).
* Output: `--json` / `--format json` emits the raw envelope (`answer`, `caveats`, `truncated`, `program`, no `fit_budget`/`next`); text uses `render_envelope_text`.
* Exit codes: `ToolError` or `found: false` -> 1 (`jobs-running` / `dataset-users` with empty results exit 0); `partial-parse` caveat -> 2.

## Tests

* `tests/workspace/cli/`: `test_question_commands.py`, `test_agent_cli.py`, `test_ask_budget.py`, `test_ask_planted_python.py`, `test_init_hooks.py`, `test_init_languages.py`, `test_defs_cli.py`, `test_jcl_cli.py`, `test_bug_hunt_1209.py`, `test_bug_hunt_1209b.py`.
* `tests/workspace/test_workspace_audit_fixes.py`, `tests/workspace/test_bug_hunt_1210_workspace.py`, `tests/workspace/test_bug_hunt_1214_workspace.py`, `tests/workspace/test_bug_hunt_1223_workspace.py`, `tests/workspace/test_postgres_db_urls.py`.
* `tests/cobol/unit/cli/test_question_command_tables.py` pins cobol's tables against `QUESTION_COMMANDS`.
