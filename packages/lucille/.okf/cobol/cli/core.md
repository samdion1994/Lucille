---
type: Module
title: CLI — Core, Config, Output Format & Shared Flags
description: Entry points (parse.py, entry.py, verbs.py, deps.py), exit codes, output format & identification (_format.py, _render.py, _common.py), lucille.toml project config (config/), and shared parse/profiling flags.
tags: [cli, config, output-format, exit-codes, shared-flags, profiling]
timestamp: 2026-12-19T00:00:00Z
---

# CLI Core, Config, Output Format & Shared Flags

Covers `src/lucille/cobol/cli/parse.py`, `cli/entry.py`, `cli/verbs.py`,
`cli/_common.py`, `cli/_format.py`, `cli/_render.py`, `cli/_help.py`,
`cli/_project_config.py`, `cli/commands/project.py`, `cli/commands/deps.py`,
`src/lucille/cobol/deps.py`, `src/lucille/cobol/__main__.py`, and
`src/lucille/cobol/config/`.

## Contents

* [Entry points and `main()`](#entry-points-and-main)
* [Exit codes](#exit-codes)
* [Output format](#output-format)
* [Output identification](#output-identification)
* [Project config file (`lucille.toml`)](#project-config-file-lucilletoml)
* [Shared flags](#shared-flags)
* [See also](#see-also)

## Entry points and `main()`

All entry points reach `lucille.cobol.cli.parse.main`: the console script
(`lucille.cobol.cli:main`), `python -m lucille.cobol` (`__main__.py`), and
`python -m lucille.cobol.cli.parse`. `parse.main` runs under
`lucille.core.interrupt.guard` (Ctrl+C -> 130, SIGTERM -> 143).
`python -m lucille.cobol.cli.coverage` is a separate program (see
[parsing-and-data.md](parsing-and-data.md)).

* **`lucille.cobol.api.main(argv, prog="lu cobol") -> int`** (`cli/entry.py`):
  in-process entry reading shared verb words (`cli/verbs.py`: `VERBS`,
  `ANALYZE`, `CHECK`, `RETIRED`, `MODES`, plus `lucille`-level `config`, `ask`,
  `init`, `defs`, hidden `jcl`) matched longest-first. Converts `SystemExit` to
  int without mutating `sys.argv` or `PROG_NAMES`, and runs inside
  `_facts_cache.reusing_connections()`. `command_argv()` and `mode_argv()`
  (also run by `cli/parse.py::run`) rewrite special forms (`unused --inside` ->
  `redundancy`, `reach --all-paths` -> `field-impact`, `language-env --lookup`
  -> `le-info`, multi-file/dir/`--jobs` `parse` -> `batch`,
  `preprocess --expand` -> `expand`, `analyze [NAME] --tree` -> `scan`).
  Prefix-only words (`check`, `generate`: `_group()`) print their verb group
  (exit 2 alone, 0 with `--help`). `command_help()` returns `{verb: help}`.
  `deps` (`commands/deps.py`, `lucille.cobol.deps.deps(paths)`) is a verb of
  `lucille.cobol.api.main` only (prints static `calls` including user-defined
  `FUNCTION-ID` calls via `unit.user_function_calls()`, `dynamic_calls`,
  active-branch `copybooks` via `extract_copy_statements(active_only=True)`,
  and `parsed`; `--indent` default 2; missing file exits 2).
* **Command modules** (`cli/commands/`): `source.py`, `format.py`, `data.py`,
  `analyze.py`, `chunks.py`, `lint.py`, `rename.py`, `lineage.py`,
  `codebase.py`, `check.py`, `definition_members.py`, `project.py`, `deps.py`.
  Command modules import from `cli/_common.py`, never from sibling command
  modules. Adding a single-file analyzer: add an
  `AnalyzerCommand(help=..., examples=..., profiling=...)` to `ANALYZERS` in
  `cli/commands/analyze.py` and `_add_analyzer(subparsers, "name")` in
  `_build_parser()` (using `analyzer=("module", "Class", "method")` for simple
  analyzers or `handler=_cmd_<name>` calling `_emit_report(..., ast=ast)`).
* **Help rendering** (`cli/_help.py`): `TopLevelParser.format_help()` groups
  subcommands via `COMMAND_GROUPS` / `grouped_command_names()` (every subcommand
  must belong to exactly one group;
  `tests/cobol/unit/cli/test_cli_help_overview.py`); `SubcommandParser` appends
  `SUBCOMMAND_CONFIG_NOTE`. `python -m lucille.cobol --help` prints `QUESTIONS`
  first (`lu` spellings, naming `lu metrics NAME`, `lu testdata`, and
  `lu jcl analyze JOB.jcl --explode --proc-path proclib/`; verified by
  `test_question_command_tables.py`). `cli/entry.py` prints
  `_help.ANALYZE_COMMON_QUESTIONS` atop `lu cobol --help` and
  `lu cobol analyze --help`. `lu mcp` lives in `lucille.mcp.api` ([../mcp.md](../mcp.md)).
* **`main()` guards**:
  * `--version` prints `lu cobol <version>`; `--config FILE`/`--no-config` work
    on either side of the subcommand (`--no-config` runs inside
    `lucille.core.preprocessors.suppressed()`).
  * Legacy spelling: if first non-flag arg is not in `_SUBCOMMANDS`, prepends
    `parse` — after `_reject_mistyped_command` rejects close command typos
    (exit 2). Empty argv prints grouped help, exit 2.
  * Directory passed as `FILE` -> `error: X is a directory` (exit 2).
  * Missing `--copybook-path`/`--callee-path`/`--proc-path` ->
    `_warn_missing_search_dirs` warning. Unexpanded COPYs without
    `--copybook-path` -> `_hint_unexpanded_copybooks`; unresolved non-SQLCA/SQLDA
    `EXEC SQL INCLUDE` -> `_hint_unexpanded_sql_includes`.
  * Closed stdout (`| head`) exits **141** quietly via
    `lucille.core.closed_stdout.guard`. CLI errors go through `_fail()`
    (stderr `error: ...`, exit `lucille.core.exit_codes.USAGE` = 2).
  * Shared flag helpers in `_common.py`: `_add_compact_arg`,
    `_add_source_format_args` (`lucille.core.cli_flags.add_exclusive_option`),
    `_add_debug_lines_arg`, `_add_dialect_arg`
    (`ibm-enterprise`, `ansi-cobol`, `micro-focus`, `gnu-cobol`),
    `_add_error_recovery_arg`, `_add_copybook_args`, `_add_program_arg`,
    `_add_define_args`, `_add_output_arg`
    (`lucille.core.cli_flags.add_output_file`, adding `--no-clobber`),
    `_add_profiling_args`, `_add_record_file_args`,
    `_add_min_clone_statements_arg`, `_add_direction_args`.
  * `_cache_dir` / `_keeps_results` recognize PostgreSQL URLs
    (`postgresql://` / `postgres://`) via `--cache-dir`, `LUCILLE_DB_URL`, or
    `[scan] db` alongside local SQLite scan DBs.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Ran to completion; findings alone never change it. Analyzer subcommands exit 0 on partial parses too with a stderr warning (`_parse_result_or_fail`). |
| `1` | A gate tripped: `--fail-on` (`lint`, `call-check`, `widen-check`, `check`; uses `FAIL_ON_CHOICES` / `exit_for`), `diff --expect*` scope violations, `format --check` changes needed, `jcl --strict`, `defs --strict`, `compare` files differ, or question/impact subcommands matched nothing. |
| `2` | CLI/tool failure (`_fail()`): unreadable file, `ast is None`, unwritable output, `lucille.toml` error, invalid option, copybook failure, argparse error, `parse` with recovered errors (`_exit_if_partial_parse`), `batch`/`scan`/`lint`/graph/call-check file failures (`_exit_on_graph_errors`), `gen-fixtures --strict` unresolved items, `rename` refusal, or `format` parse error. |
| `141` | stdout closed (128 + SIGPIPE). |

## Output format

`cli/_format.py` and `cli/_render.py` (pinned by
`tests/cobol/contracts/test_cli_output_format.py`):

* `install_format_flags()` gives every subcommand except `NO_FORMAT`
  (`preprocess`, `format`, `ask`, `init`) `--format`, `--json`, and
  `--caveat-envelope`.
  Commands with custom formats keep their choices/dest (`args.format` for
  `program-flow`/`gen-fixtures`, `args.output_format` for others) with `text`
  appended unless in `NO_TEXT` (`parse`, `batch`, `tokenize`, `expand`,
  `gen-data`, `decode`, `gen-fixtures`, `chunks`, `rename`). Defaults: `text`
  for `TEXT_DEFAULT` (`compare`, `config`, question subcommands), else
  command's own.
* `--json` resolves to `--format json` in `resolve_format()` (after
  `lucille.toml` merge); contradicts any non-`json` `--format` (exit 2).
  `resolve_format()` returns `(error, FormatTokens)` and `cli/parse.py::run`
  always restores both `GENERIC_TEXT` and `CAVEAT_ENVELOPE` via
  `reset_format()` in a `try ... finally` block so neither ContextVar leaks
  across in-process invocations or exits.
* **`--caveat-envelope`**: opt-in flag (`CAVEAT_ENVELOPE` ContextVar in
  `_format.py`, read by `_emit_report`, `_with_parse_caveats`, `_json_out` via
  `_attach_caveat_envelopes` for both single-file dicts and multi-file list /
  `files`/`results`/`programs` payloads such as multi-file `lint` and `parse`,
  and `chunks --format jsonl`) that attaches a structured `"caveat_envelope"`
  object via `with_caveat_envelope()` alongside unchanged `"caveats": list[str]`
  in JSON/JSONL output (100% backwards-compatible when omitted; skipped for
  generic text).
* **Generic text**: `--format text` on commands without `_native_text` arms
  `GENERIC_TEXT`, routing `_json_out` (which uses `lucille.core.output.render`)
  through `_render.render_report_text` (`<cmd> -- <program_id> (<file>)`,
  locations formatted as `file:line` using `origin_file`/`origin_line`, then
  caveats).
* **Caveats block**: every text output ends with
  `analysis.caveats.caveats_text()` (`Caveats (what could not be checked):`,
  wrapped at 100 cols; omitted if empty). CLI adds parse caveats to
  `report.caveats` before rendering so text and JSON match.

## Output identification

`_identification()` in `cli/_common.py` (pinned by
`tests/cobol/unit/cli/test_output_identification.py`):

* JSON documents lead with `"source_file"`, plus `"program_id"` (or `null`) on
  parsing commands and `"program_units"` ONLY on multi-unit files.
* Every analyzer JSON report (and non-report JSON docs: `parse`/`batch` via
  `_document_caveats`, `tokenize`, `expand`, `jcl` via `_jcl_caveats`,
  `le-info`, `config --json`) carries top-level `"caveats"` (see
  [../analysis.md#calling-conventions](../analysis.md#calling-conventions);
  pinned by `tests/cobol/contracts/test_cli_report_caveats.py`). `_emit_report`
  appends `args._parse_caveats` (from `parse_caveats`); commands not using
  `_emit_report` (`lineage` `_with_parse_caveats`, `diff`, `field-impact`,
  `widen-check`, `scan`, `analyze`, `data-items`, `program-signature`) attach
  theirs directly. Exempt: `gen-fixtures`, SARIF, `gen-data`/`decode` records.
* Text: Mermaid starts with `%% Program: <name>`; DOT names the digraph;
  `preprocess` and `format` are intentionally unidentified.

## Project config file (`lucille.toml`)

User-facing reference: `design/cobol/project-config.md`. Tests:
`tests/cobol/unit/test_project_config.py`, `tests/cobol/unit/cli/test_project_config_cli.py`.
Shared file discovery, `ConfigError`, `CONFIG_FILE`/`LEGACY_FILES`, `dump_toml`,
and `resolve` come from `lucille.core.config` (see [../../core/config.md](../../core/config.md));
`lucille.cobol.config` keeps the schema (`load_project_config`,
`find_config_file`, `build_config`, `config_to_toml`, `CONFIG_FILE_NAMES = ("lucille.toml",)`,
`SCHEMA_VERSION = 1`).

| Section | Keys -> `ProjectConfig` field |
|---|---|
| top level (`[cobol]`) | `version`, `project`, `data`, `lint`, `limits`, `analyzer` (unknown keys error) |
| `[cobol.project]` | `copybook_path`, `callee_path`, `proc_path` (lists resolved against config dir via `_path_list` with `expanduser`/`expandvars`), `source_format`, `debug_lines`, `dialect` (`ibm-enterprise`, `ansi-cobol`, `micro-focus`, `gnu-cobol`), `error_recovery`, `seed`, `extensions`, `define` (`SYMBOL=VALUE`), `abend_programs` |
| `[cobol.data]` -> `DataDefaults` | `charset`, `endian`, `record_format`, `record_separator`, `rows` |
| `[cobol.lint]` -> `LintDefaults` | `rules`, `min_severity`, `fail_on`, `disable`, `severity`, `exclude`, `baseline`, `scope` |
| `[cobol.limits]` -> `LimitDefaults` | `timeout_seconds`, `max_file_bytes` (also fills `lu mcp` limits) |
| `[cobol.analyzer]` | validated as mapping on `ProjectConfig.tools`; `tool_section("analyzer")` |

* **Discovery & precedence**: `cli/parse.py::run` delegates config loading to
  `_resolve_project_config()` (walks cwd up <= 32 levels for `lucille.toml` or
  `pyproject.toml` `[tool.lucille]`; if none found, retries from `_config_anchor`
  across `file`, `files`, `old`, `new`) and delegates merging/warnings to
  `_apply_and_warn_project_config()`. Precedence: explicit CLI
  flag > config file > built-in default (`_project_config.apply_project_config`).
  `provided_dests()` re-parses argv against sentinel defaults (recorded on
  `args._provided_dests`) to distinguish user-typed flags from defaults.
* **`--config` / `--no-config`**: stripped by `extract_config_flags()` before
  argparse (stops at `--`); ambiguous prefixes (`--no-conf`, `--no`, `--co`)
  raise `ConfigError`. Fail-closed on malformed config (`_config_fail()` exits
  2 under `compare`, 1 elsewhere).
* **Bound dests & warnings**: `extensions`/`rules` bind argparse dests (not
  flag names). `--free-form` suppresses config `source_format`.
  `unapplied_parse_settings()` warns on stderr when config sets
  `define`/`source_format`/`debug_lines` that a subcommand lacks (exempt:
  `_SOURCE_FORMAT_NOT_WARNED` for `source_format`).
* **`config` subcommand**: prints effective `lucille.toml` settings (omitting
  unset keys; messages say `lucille.toml`, not `lucille.toml/lucille.toml`),
  marking `ProjectConfig.missing_directories()`.

## Shared flags

* **`--dialect`**: `ibm-enterprise` (default), `ansi-cobol`, `micro-focus`, or
  `gnu-cobol` (`_DIALECT_MAP` in `_common.py`, backed by `lucille.cobol.dialects`).
* **`--error-recovery`**: default `collect-all` (`_add_error_recovery_arg` /
  `_get_error_recovery`).
* **`--copybook-path` / `--define`**: `_do_parse()` uses
  `parse_cobol_with_expansion(process_conditionals=True, defined_symbols=...)`
  over `with_system_copybooks()` (lenient `skip_missing_copybooks=True` unless
  `--strict-copybooks`). Without copybook paths, `--define` runs
  `preprocess_conditional_compilation()` on raw source (keeping `>>SOURCE FORMAT`)
  and prints directive warnings to stderr. `scan` and `field-impact` forward
  `ScanOptions.defined_symbols`.
* **`--source-format {auto,fixed,free}` & `--debug-lines`**: `auto` detects via
  `detect_fixed_format`; `fixed` forces column 1-6 stripping; `free` disables
  normalization. Legacy `--free-form` is a weaker hint that auto-detection may
  override. `--debug-lines`/`--no-debug-lines` (`BooleanOptionalAction`,
  forwarded via `_source_format_kwargs()`) compiles col-7 `D` lines; record-only
  subcommands lack it (`test_only_record_layout_subcommands_lack_debug_lines`).
* **`--program NAME`**: selects one unit via `CobolProgram.find_program_unit`
  (unknown name fails listing units). `lint` and `program-signature` cover all
  units by default; `scan` covers all units; `diff` has no `--program`.
* **Origin stamping**: `_parse_result_or_fail` stores
  `ParseResult.expansion_source_map` on `args._expansion_source_map`;
  `_emit_report` runs `analysis.lint.stamp_report_origins` adding sibling
  `"origin": {"file", "line"}` (plus `_ORIGIN_KEYS`: `definition_origin`,
  `exit_statement_origin`) without altering `location`. `lint` always stamps;
  `gen-fixtures` is not stamped.
* **Profiling**: `--profile` / `--profile-top-n` / `--profile-output` wrap
  parsing in `ProfilerContext` (non-default `--profile-top-n` or
  `--profile-output` implies `--profile`; `--profile-output` must be a file for
  single-file commands and a directory for `batch`). Nested profilers skip
  cProfile (`function_profile_available: false`, caveat added) while keeping
  wall-clock/CPU/memory metrics and never stopping an outer `tracemalloc`.

## See also

* [../cli.md](../cli.md) — subcommand reference table and routing
* [parsing-and-data.md](parsing-and-data.md) — source, data, fixtures, and coverage commands
* [lint-and-check.md](lint-and-check.md) — `lint` and `check`
* [analysis-commands.md](analysis-commands.md) — analyzer, codebase, lineage, and workspace commands
