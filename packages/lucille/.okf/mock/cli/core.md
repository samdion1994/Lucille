---
type: Module
title: CLI core, config, discovery, and utility subcommands
description: Entry point architecture, help groups, lucille.toml project config, multi-suite discovery, copybook aliasing, JSON output mode, and setup/doctor/init/lint/suites/affected/collect/dependencies/explain/clean subcommands.
tags: [cli, config, discovery, lint, affected, json]
timestamp: 2026-12-24T00:00:00Z
---

# CLI core, config, discovery, and utility subcommands

Core CLI infrastructure in `src/lucille/mock/cli/` and `src/lucille/mock/project/`, plus
the environment, discovery, linting, dependency, and cleanup subcommands. See
[../cli.md](../cli.md) for the routing table and shared exit codes.

## Contents

- [Module layout and help polish](#module-layout-and-help-polish)
- [Project config (`lucille.toml`)](#project-config-lucilletoml)
- [Argument resolution, discovery, and copybook search](#argument-resolution-discovery-and-copybook-search)
- [JSON output mode (`lint` / `generate` / `run --json`)](#json-output-mode-lint--generate--run---json)
- [`setup` and `doctor`](#setup-and-doctor)
- [`init`](#init)
- [`lint`](#lint)
- [`suites`, `collect`, and `explain`](#suites-collect-and-explain)
- [`affected`](#affected)
- [`dependencies`](#dependencies)
- [`clean`](#clean)
- [Sibling `lu cobol` commands](#sibling-lu-cobol-commands)
- [Gotchas](#gotchas)

## Module layout and help polish

`cli/main.py` keeps only `main()`, `run_command_line()`, `_run_parsed()`, `_dispatch()`,
argument-error helpers (`_subcommand_names`, `_reject_unknown_command`,
`_parse_command_line`), and backwards-compatible re-exports for tests. On `KeyboardInterrupt`
with `prepare_process=True`, it calls `lucille.mock.runtime._proc.kill_active_children()`
so worker-spawned compilers and test binaries do not outlive `lu mock`.

- `src/lucille/mock/cli/parser.py` — `build_parser()`, `_TopLevelParser`, `_polish_help`,
  `_tidy_metavar`, `_add_config_flags`, `_COMMAND_EXAMPLES`, and command groups:
  - `MAIN_COMMANDS` (6, described in `--help`): `setup`, `init`, `run`, `report`, `app`, `screens`.
  - `MORE_COMMANDS` (15, listed on one wrapped `More:` line): `generate`, `lint`, `suites`,
    `affected`, `mutate`, `improve`, `job`, `datasets`, `carve`, `dependencies`, `explain`,
    `export`, `clean`, `skills`, `dashboard`.
  - `TOOL_COMMANDS` (4, hidden from help; called by editors/assistants/backends): `fixtures`,
    `debug`, `journal`, `runner`.
  - `RETIRED_COMMANDS` (2, hidden from help, still routed): `doctor` (replaced by
    `setup --check`), `collect` (replaced by `suites --cases`; kept for editor `--boundaries`).
  - `_GROUPED_COMMANDS` unions all four groups; `tests/mock/unit/test_cli_friendliness.py`
    pins it against registered subcommands. `command_help()` (re-exported via
    `lucille.mock.api.command_help`) returns `MAIN_COMMANDS`; `more_commands()` returns `MORE_COMMANDS`.
- `src/lucille/mock/cli/_args.py` — shared argparse `type=` validators (`_timeout_seconds`,
  `_percent`, `_positive_seconds`, `_suite_name`) and shared builders (`add_format`,
  `add_copybook_path`).
- `src/lucille/mock/cli/_common.py` — re-exports shared helpers from `src/lucille/mock/engine/common.py`
  (`_resolve_program_and_cut`, `_apply_config_to_args`, `_with_copybook_aliases`,
  `_check_input_files`, `_layout`, `_check_rows_non_negative`, `_write_report_file`,
  `_save_result`, `_default_output`, `_several_suites`, `_report_broken_claims`, and
  console note helpers) plus mock-only exit codes `INCOMPLETE = 3` and `HOOK_FEEDBACK = 2`.
- `src/lucille/mock/cli/commands/<name>.py` — one module per subcommand or family, holding
  both `register_<name>(subparsers)` and `_cmd_<name>(args)`. Command modules import from
  `_common`, `_args`, `engine/`, `project/`, and each other — never from `main` or `parser`
  (no CLI import cycle). Non-CLI logic lives down a layer: static checks in `engine/checks.py`,
  export rewrites in `engine/mainframe_export.py`, instrumented builds in `engine/build.py`
  (`build_instrumented` with `BuildOptions`), project config/discovery/aliases/skills in
  `project/`, and driver insertion in `splicer/insertion.py`.

First-run CLI ergonomics in `main.py`:
- Unknown first word prints `lu mock: unknown command '<word>' (did you mean '<match>'?)`
  on stderr (checking all 27 names, including hidden ones) and exits `2`.
- Stray `.cut` positional (`lu mock run PROG.cbl PROG.cut`) appends
  `(to name the test file, use --cut PROG.cut)` to the subcommand usage error.
- Uncaught `ToolchainNotAvailableError` prints one `lu mock <command>: ...` line and exits `1`.
- Uncaught `SourceEncodingError` formats through `_print_command_error` (JSON for `collect --json`,
  stderr otherwise) and exits `1`.

## Project config (`lucille.toml`)

`src/lucille/mock/project/config.py` (`load_config()`) reads the nearest `lucille.toml`
(or `[tool.lucille]` in `pyproject.toml`) upward from cwd via `lucille.core.config`:

- `[cobol.project]` supplies shared keys (`copybook_path`, `seed`).
- `[mock]` supplies mock-specific keys (`test_root`, `source_root`, `ai_mode`,
  `copybook_path`, `seed`, `copybook_aliases`, `copybook_extensions`, `ims_call_names`,
  `dialect` / `[mock.dialect]` -> `DialectConfig`, `profiles` / `[mock.profiles.<name>]` ->
  `MockProfile`) and overrides `[cobol.project]` key by key.
- `[wrappers.<NAME>]` entries with `wraps = "dli"` (including the no-SSA 1/2/3 layout)
  also feed `ims_call_names` and `MockConfig.dli_orders` (`_dli_orders`).
- `MockConfig.sources` lists contributing files; `.source` is the active file where
  `skills mode --set` writes. Relative paths (`test_root`, `source_root`, `copybook_path`,
  `copybook_aliases`) expand `~` and `$VAR`/`${VAR}` and resolve relative to the declaring
  config file.
- Validation (`_validated_values`, via `_check_key_types`, `_resolve_config_root`, and
  `_normalize_ai_mode`) raises `ConfigError` on unknown keys (e.g. `timeout`, deliberately not
  config-overridable), `seed = true` (bool is an int subclass), or invalid `ai_mode`.
- Before dispatch, `_run_parsed()` loads the config into `args._config`. A `ConfigError`
  fails with exit `1` only for commands that consume config (those declaring `copybook_path`
  or `seed`, plus `_READS_CONFIG = frozenset({"suites", "clean", "journal"})`), formatted
  as JSON for `collect --json` and `lint`/`generate`/`run --json`, on stderr for `fixtures`,
  and on stdout otherwise. `doctor` reloads the config itself to report malformed files as a
  `DOWN` (`[FAIL]`) check; `setup`/`dashboard`/`explain`/`skills` proceed with `args._config = None`.
- Context-var selection: `selected_config(path, disabled=...)` honours `--config`/`--no-config`;
  `selected_config(None)` inherits outer selection for in-process calls, and `config_argv()`
  forwards an absolute `--config` path (or `--no-config`) to child processes.

## Argument resolution, discovery, and copybook search

`src/lucille/mock/project/discovery.py` pairs `.cbl` programs and `.cut` suites using
`ProjectLayout` (`project_layout(config)`: `root` = config folder or cwd, `tests_dir` =
`test_root` or `<root>/tests`, `source_root` = config `source_root` or `<root>/src` if
present else `root`):

- **`.cut` -> program (`resolve_program` / `resolve_program_path`):**
  1. Explicit `PROGRAM "<path>"` line relative to the `.cut` (never falls through if missing).
  2. Sibling `<stem>.cbl`/`.cob` (trying full `.cut` stem before `<base>` up to first dot,
     so `PAY.V2.cut` matches `PAY.V2.cbl` before `PAY.cbl`, and `PROG.errors.cut` matches `PROG.cbl`).
  3. Mirrored relative path from `tests_dir` to `source_root`.
  4. Unique `<stem>`/`<base>` match under `source_root` (two matches raise `DiscoveryError`).
- **Program -> `.cut` (`find_suites` / `resolve_cut_path`):** scans `project_cut_files`
  (root, plus `tests_dir` when outside root, plus program's folder when outside root).
  `run`/`debug`/`lint`/`mutate`/`export` accept a `.cut` in the `program` positional slot.
  When a program has multiple suites, `run`/`lint PROG.cbl` dispatch to directory mode
  (`_several_suites`), while single-suite commands error naming the suites.
- **Directory discovery (`discover_cut_files`):** walks `test_root` (default `.`), applying
  exclusions only *below* the root. Skipped `.cut` files whose program cannot be resolved
  are listed; the run exits `1` if nothing ran or if any skipped `.cut` had an explicit
  `PROGRAM "..."` claim (`_report_broken_claims`).
- **Default new suite path (`default_suite_path`):** `<tests>/<folder>/PROG[.<name>].cut`,
  or beside the program if a sibling `PROG.cut` already exists or the program is outside
  `source_root`. `--name` is validated by `_suite_name` (`[A-Za-z0-9_-]+`, exit `2` otherwise).
- **Copybook resolution (`_apply_config_to_args`):**
  1. Explicit `--copybook-path` (overrides config) or config `copybook_path`, plus
     `--extra-copybook-path` (additive).
  2. `discovery.effective_copybook_paths(program)` appends existing conventional folders
     (`copybooks`, `copybook`, `copylib`, `copy`, `cpy`) under the program's directory and
     beside it — never the program's own directory or its parent.
  3. `_with_copybook_aliases` (`src/lucille/mock/project/copybook_aliases.py`'s
     `stage_copybook_aliases`) appends a cached staging directory under
     `$TMPDIR/mockymock-copybook-aliases/<digest>` containing hard-linked/copied (never
     symlinked) `MEMBER.cpy` aliases for extensions in `copybook_extensions` (default
     `.cpy .cbl .cob .copy .cblcpy .dcl .dclgen .inc .txt` and extensionless) plus explicit
     `copybook_aliases` entries, with a UTF-8 `<digest>.sources` manifest for `clean`.
  4. Unresolved `COPY` errors append `discovery.copybook_not_found_hint()`.

## JSON output mode (`lint` / `generate` / `run --json`)

Triggered in `main.py` when `_wants_json_output(args)` is true (`lint`, `generate`, or `run`
with `--json` / `--format json`). `src/lucille/mock/cli/json_output.py`'s
`run_with_json_output` redirects `sys.stdout`/`sys.stderr` to an in-memory buffer and points
FD 1 at FD 2 so child processes never corrupt stdout, emitting exactly one JSON document on
both success and failure (full schema in `cli/json_output.py` and
[options-reference.md](../../../design/mock/options-reference.md)).

- Handlers optionally populate `args._json_payload` (shared across `copy.copy(args)` in
  directory mode): `lint` writes structured problems directly from `StaticCheckResult.problems`
  (`_record_json_suite`), `generate` adds `_json_fields`.
- `problem_entries` parses refusal lines into `{code, message, detail, fix}`. For `run`,
  `_RunReports` routes `--json-report` to a scratch directory, collects all `report*.json`
  files (copying back to the user's `--json-report` if specified), and `_setup_failure_problems`
  surfaces synthetic `"lu mock run"` (`line: null`) setup/compile failures as problems without
  duplicating already-listed refusals.
- Malformed config files emit `config_error_document`. Older `--json` shapes on `collect`,
  `suites`, `doctor`, and `skills mode` keep their own schemas for VS Code compatibility.

## `setup` and `doctor`

`lu mock setup [--rebuild] [--check [--json]]` (`cli/commands/environment.py`,
`src/lucille/mock/cli/doctor.py`):

- `--check` delegates immediately to `_cmd_doctor` (read-only; `lu mock doctor` is its
  retired alias).
- Without `--check`: under the native backend downloads the pinned `gnucobol-3.2-1` tree
  (`gnucobol_download`, Linux x64/arm64 and Windows) when no GnuCOBOL 3.2+ is present
  (else checks what is installed, or on macOS/other platforms prints
  `install_guide.install_hint()`); under `LUCILLE_MOCK_TOOLCHAIN=docker`, calls
  `docker_toolchain.ensure_toolchain(force_rebuild=args.rebuild)`, prints `cobc_version()`,
  and lists `other_containers()` with `docker rm -f` commands without deleting them.
  `--rebuild` forces a fresh native download or Docker image build and recreates the
  container (`environment.py` and `parser.py` help document both). Missing daemon/toolchain
  prints a hint via `gnucobol_download.setup_hint()` and exits `1`.
- `doctor` (`gather_full_status()` -> `format_doctor_text()` / `format_doctor_json()`) runs
  `runtime.status.probe()` checks (`daemon`/`image`/`container`/`cobc` for Docker,
  `home`/`cc`/`cobc` for native, plus the `selection` "Toolchain" check displayed as `[ USE]`),
  plus `cobol_parser` (always `OK`), project config file (`DOWN`/`[FAIL]` when malformed),
  and `ai_mode` (always `OK`, reporting provenance). Exits `0` iff no check is `DOWN`
  (`WARN` still exits `0`). See [../dashboard.md](../dashboard.md).

## `init`

`lu mock init <program> [-o/--output PATH] [--name NAME] [--seed N] [--scenarios happy|branches|all] [--copybook-path DIR ...] [--force]`
(`cli/commands/init.py`):

1. Validates `program` (`_check_input_files`) and refuses an existing output `.cut` unless `--force`.
2. Runs `engine.generate_suite` in process with `GenerateSuiteRequest(with_data=True, ...)`
   (no CLI re-entry). Prints the branch-verification caveat for `--scenarios branches|all`.
   Stops with `generate`'s exit code on failure.
3. Calls read-only `doctor.gather_full_status()` (importing toolchain status `OK` as `STATUS_OK`):
   if the Docker daemon is down (when using Docker), prints the exact follow-up
   `lu mock run --cut ... --record-expectations` command and exits `0`; missing image/container
   proceeds so `run`'s `ensure_toolchain()` builds it.
4. Runs `engine.run_suite` with `RunSuiteRequest(cut=<output>, record_expectations=True, ...)`,
   exiting `1` if recording leaves no case asserting anything.

## `lint`

`lu mock lint [program] [--cut PATH] [--copybook-path DIR ...] [--extra-copybook-path DIR ...] [--json]`
(`cli/commands/lint.py`, collecting warnings via `_collect_lint_warnings`):

Runs `engine/checks.py::run_static_checks` only — structurally guaranteed never to import
`lucille.mock.runtime.docker_toolchain` (`tests/mock/unit/test_checks.py`). Supports single-pair,
`.cut`-as-positional, multi-suite, and directory modes. Prints `lu mock lint: <problem>` lines
plus `N problem(s) found.` (exit `1`) or `lu mock lint: no problems found.` (exit `0`).

Key checks and warnings surfaced by `lint` (and `run`):
- **Refusals:** empty suite (no `TESTCASE`), parse errors/warnings, unresolved copybooks,
  nested/unspliceable boundaries, `UNKNOWN_DATA_NAME` (checking setup/hook `MOVE`s, `EXPECT`s,
  non-`UT-CAP-` `CAPTURE` targets, `ROWS`/`TERMINAL`, and single-line `MOCK` body `MOVE`s
  against transformed source + AST `data_item_levels` + declared harness/EIB/DIB/register
  names), `CONDITION_NAME_MISMATCH` (level-88 vs value mismatches and `FALSE` without
  `WHEN SET TO FALSE`), `AMBIGUOUS_DATA_NAME` (`data_item_paths` qualification check; skipped
  for multi-`PROGRAM-ID` files and non-data qualifiers like FD names), and `USE REAL SQL`
  validation (`engine/real_sql.py`: `UNTRANSLATABLE_SQL`, `REAL_SQL_DDL_NOT_FOUND`,
  `REAL_SQL_SEED_NOT_FOUND`, `REAL_SQL_PATH_OUTSIDE_ROOT`).
- **Warnings (never change exit code):**
  - `NO_ASSERTION` (`checks.no_assertion_warnings(suite, cut_text)`): printed even if an
    earlier refusal stopped `run_static_checks`; cases holding `*> STUB EXPECT` point to
    `lu mock run --record-expectations`.
  - `OMITTED_ARGUMENT_UNTESTABLE` (`analysis.linkage.omitted_argument_tests`): `ADDRESS OF
    <folded LINKAGE item>` compared with `NULL`/`NULLS` or `NUMBER-OF-CALL-PARAMETERS` in
    reachable paragraphs (BASED items skipped).
  - `UNDECLARED_NAME` (`dsl.cut_names.undeclared_program_names`): procedure/data names used
    in `PROCEDURE DIVISION` and undeclared (suppressed when an unexpanded `COPY` exists above
    `PROCEDURE DIVISION`).

## `suites`, `collect`, and `explain`

- **`lu mock suites [PROGRAM] [--name NAME] [--cases] [--json]`** (`cli/commands/suites.py`):
  Docker-free, parse-free pairing display showing each suite, its program, and matched rule
  (or `newSuitePath` for a single program). `--cases` lists each suite's cases (name, line,
  tags; `null` in JSON if the `.cut` fails to parse).
- **`lu mock collect [program] --cut PATH [--json] [--boundaries] [--copybook-path DIR ...]`**
  (`cli/commands/collect.py`, retired from `--help`; `_cmd_collect` delegates to
  `_validate_collect_inputs`, `_parse_collect_cut`, and `_emit_collect_output`): parses only
  `.cut` (no Docker) to list suite and case names/lines/tags. `--json` emits
  `{"version": 1, "cutFile", "suite", "cases"}` or `{"version": 1, "error": "..."}` on any
  failure (including missing files). `--boundaries` (requires `--json` and `program`) parses
  `program` with full copybook resolution and appends whole-program
  `boundaries: [{category, key, keys, directive, label, paragraph, line, matchText}]` from
  `analysis.mock_surface.analyze(ast)` and `dsl.generator.directive_snippet`.
- **`lu mock explain [CODE] [--list] [--json]`** (`cli/commands/collect.py`): Docker-free,
  parse-free lookup into `lucille.mock.analysis.refusal.REFUSAL_EXPLANATIONS`
  (`src/lucille/mock/analysis/refusal/_explanations.py`). Bidirectional CI check in
  `tests/mock/unit/test_refusal_explanations.py` guarantees every constructed refusal code
  is catalogued and no stale code remains. Unknown codes print a `not catalogued` message
  listing all valid codes.

## `affected`

`lu mock affected [FILE ...] [--since REF] [--hook] [--list] [--run] [--watch [--interval SEC]] [--no-baseline] [--max-suites N] [--timeout S] [--copybook-path DIR ...] [--json]`
(`cli/commands/affected.py`, `src/lucille/mock/project/affected.py`):

- **Dependency graph (Docker-free):** each suite's `SuiteDeps` includes its `.cut`, resolved
  program, copybooks from `expand_copybooks(..., skip_missing_copybooks=True).included_copybooks`,
  and `USE REAL CALL ... FROM` callees with their copybooks. Unresolved copybook names stay
  in `SuiteDeps.missing_members` so deleted/renamed copybooks match by stem. Also reports
  changed programs (`PROCEDURE DIVISION` present) covered by no suite.
- **Change detection:** `git_changed_files` runs `git diff --name-only --no-renames REF` plus
  untracked files filtered by `WATCHED_EXTENSIONS` (rejecting `REF` starting with `-` via
  `lucille.core.cli_flags.git_revision`, exit `2`). `--watch [--interval SEC]` (`watch_affected`)
  polls watched files (including deletions) and re-runs affected suites on edit.
- **Execution & baseline comparison:** `_execute_affected_suites` validates toolchain once,
  runs up to `--max-suites` (default 8) child suites via `lucille.core.selfexec.module_command`
  (`python -P -m lucille.mock run ... --json`), stopping children cleanly on interrupt
  (`runtime._proc.stop_child`). Any failing suite is re-run in a scratch `baseline_tree`
  populated from `git show REF:<path>` (default `HEAD`), with `_add_revision_copybooks`
  (via `_materialize_missing_members`) iteratively fetching copybooks required at `REF` and
  `_baseline_config` rebasing project-relative paths into the scratch tree. Identical
  failures on both sides are classified pre-existing and not reported as new failures.
- **Claude Code hook (`--hook`):** reads `PostToolUse` `tool_input.file_path` (or git diff for
  Bash events via `hook_event_is_shell`), deduplicating identical change fingerprints in
  `$(git rev-parse --git-path lucille-mock-affected.state)`. Exits `0` with `additionalContext`
  when clean, `2` (`HOOK_FEEDBACK`) on stderr on new failures, `1` on internal/toolchain errors
  (never blocking on hook bugs). Wired in repo-root `ai/plugins/cobol-testing/hooks/hooks.json`
  (disabled by `LUCILLE_MOCK_AFFECTED_HOOK=off`).

## `dependencies`

`lu mock dependencies <program> [--copybook-path DIR ...] [--extra-copybook-path DIR ...] [--json]`
(`cli/commands/dependencies.py`):

Parses and surfaces `program`, groups sites via `analysis.dependencies.group_dependencies`,
and resolves whether each dependency can run real: static `CALL`s (excluding DL/I interfaces
from `dsl.generator.dli_interfaces` and self-calls) resolve via `project.discovery.sibling_source`
or `source_root`; sequential files are realable with `--real-file` (listing shared `OPEN`/`CLOSE`
partners). Text output ends with the exact `generate` command keeping all realable dependencies
real. `--json` (`dependencies_document`) emits `{version, program, programId, dependencies,
unsupported, command, problems}` (exits `1` on unresolved `COPY` or parse failure). Consumed
by the floorplan server (`lucille.workspace.floorplan.mocks`).

## `clean`

`lu mock clean [PROGRAM.cbl | PROGRAM.cut | DIR] [--all] [--cache] [--dry-run]`
(`cli/commands/clean.py`, `src/lucille/mock/report/artifacts.py`):

Removes per-suite artifacts in `.lucille/` matching `report.artifacts.KINDS` (`report.html`,
`report.json`, `run.json`, `coverage.json`, `mutation.json`, `journal.jsonl`, `inputs.json`)
— never touching non-artifact files or directories in `.lucille/` (such as workspace scan DBs,
floorplan, docs, or testdata). Journals are preserved unless `--all`; empty `.lucille/`
folders are removed. Also removes matching copybook-alias staging directories under
`$TMPDIR/mockymock-copybook-aliases/` (skipping `.building-*` directories; removing any
manifest-less or non-UTF-8 directory). `--cache` (implied by `--all`) clears compiled-binary
cache slots via `lucille.mock.runtime.binary_cache.clear_binary_cache`, naming any unremovable
slots and exiting `1`.

## Sibling `lu cobol` commands

Static COBOL analysis and copybook data generation live on the sibling `lu cobol` top-level
command group (see `packages/lucille/.okf/cobol/cli.md`) rather than under `lu mock`. In
particular, the VS Code extension's "Generate Data from Copybook" action invokes
`lu cobol gen-data <file> --rows 10` (supporting `--format hex` for editor-safe annotated
bytes of `COMP-3`/`COMP-5`/`COMP-1` fields and `--format record --charset ebcdic` for z/OS
binary images).

## Gotchas

- **Zero heavy imports in `build_parser()`:** parser construction runs on every `--help` and
  `--version`; importing `web.server`, `runtime.*`, or `project.ai_mode` there breaks lazy
  startup (pinned in subprocess tests in `tests/mock/unit/test_cli_dashboard.py` and
  `tests/mock/unit/test_cli_skills.py`).
- **UTF-8 only (`_lines.read_utf8_source`):** never use `Path.read_text()` on `.cbl`/`.cut`
  files; non-UTF-8 bytes must fail cleanly with `SourceEncodingError`, and in-place rewriters
  must pass `keep_newlines=True` and write with `newline=""` so CRLF and leading BOMs round-trip.
- **Monkeypatching in tests:** command modules call `engine/` directly without going through
  `main`; patch the calling module (e.g. `lucille.mock.engine.run_suite._run_single_suite`),
  not `lucille.mock.cli.main`.
