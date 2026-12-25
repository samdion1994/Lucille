---
type: Module
title: CLI generate, fixtures, and run
description: Reference for lu mock generate, lu mock fixtures, and lu mock run -- scenario/per-paragraph scaffolding, --fill, --real/--real-file, fixture bundles, directory mode, crash reruns, coverage/trace/baseline/recording flags, profiles, and the 18-step run pipeline.
tags: [cli, generate, fixtures, run, coverage, trace, baseline]
timestamp: 2026-12-19T00:00:00Z
---

# CLI `generate`, `fixtures`, and `run`

The three core test-authoring and execution subcommands: scaffolding `.cut` suites
(`generate`), exporting raw fixture bundles (`fixtures`), and compiling/running suites
(`run`). See [../cli.md](../cli.md) for the routing table and [core.md](core.md) for
config, discovery, and `--json` mode.

## Contents

- [`generate`](#generate)
- [`fixtures`](#fixtures)
- [`run`](#run)
- [The `run` pipeline (strict order)](#the-run-pipeline-strict-order)
- [Gotchas](#gotchas)

## `generate`

```
lu mock generate <program> [-o/--output PATH] [--name NAME] [--force] [--fill CUT_FILE]
  [--copybook-path DIR ...] [--extra-copybook-path DIR ...]
  [--with-data | --per-paragraph] [--fixtures PATH] [--seed N]
  [--scenarios happy|branches|all] [--rows N] [--placeholder CATEGORY:KEY ...]
  [--real SUBPROGRAM.cbl ...] [--real-files | --real-file FILE ...] [--format text|json]
```

`cli/commands/generate.py` builds a `GenerateSuiteRequest` and calls
`src/lucille/mock/engine/generate_suite.py::generate_suite` (Docker-free: pure parse and
analysis). Defaults mirror the parser (`tests/mock/unit/test_engine_requests.py`).

### Modes and key flags

- **Default scenario mode vs `--per-paragraph`:** with neither `--with-data` nor
  `--per-paragraph`, `generate` runs the data-driven scenario path (one `TESTCASE` per
  scenario through the entry point). Implicit mode falls back to `--per-paragraph` (with a
  notice) on generator exceptions (other than missing copybooks), zero-scenario bundles, or
  empty scaffolds; explicit `--with-data` makes those fatal (exit `1`). `--per-paragraph`
  is incompatible with `--with-data` and `--fixtures` (exit `1`) and refuses to write a
  zero-case suite (exit `1`).
- **Overwrite guard (`--force`):** refuses an existing output `.cut` (default via
  `discovery.default_suite_path` or explicit `-o`) without `--force`, checked after `--fill`
  dispatch and before parsing.
- **`--fill CUT_FILE`:** separate in-place mode (mutually exclusive with `-o`, `--with-data`,
  `--fixtures`). Runs `engine.checks.run_static_checks`, plans missing `MOCK ... END-MOCK`
  blocks from `unmocked_reasons` (one header per case, keyed by case index), and inserts
  them before each case's own `PERFORM` line (`dsl.parser._PERFORM_RE`, skipping `PERFORM`s
  inside `MOCK` bodies) via `lucille.core.atomic_write`, preserving CRLF, BOM, indentation
  (`_reindent_snippet`), and all existing directives/comments byte-for-byte. Prints any
  unfixable problem (including `BEFORE-EACH`/`BEFORE-ALL` hook `UNMOCKED_*` refusals) and
  exits `1` so exit `0` guarantees `lint` exits `0`.
- **`--real SUBPROGRAM.cbl` (repeatable):** load-module suite (`dsl/module_suite.py`).
  Converts `MOCK CALL` of real callees into `USE REAL CALL ... FROM` in `BEFORE-EACH`
  (preserving `CAPTURE` targets) and scaffolds placeholder `MOCK`s for the callees'
  boundaries. Supported by `run`/`lint`; refused (`REAL_CALL_UNSUPPORTED`) by `debug`,
  `export`, and `mutate`.
- **`--real-files` and `--real-file FILE` (repeatable):** `--real-files` enables real
  sequential file fixtures (incompatible with `--per-paragraph` and `--real-file`).
  `--real-file` enables named files only, validated immediately after parsing against
  `analysis.dependencies.real_file_refusal` on `group_dependencies` (same rules as
  `lu mock dependencies`: unknown, unused, non-realable, or missing `OPEN`/`CLOSE` partner
  is exit `2`).
- **`--fixtures PATH` / `--rows N` / `--placeholder CATEGORY:KEY`:** `--fixtures` loads a
  pre-generated bundle JSON (`bundle_version` 1 or 2; incompatible with `--rows`, exit `1`).
  `--placeholder` uppercases `CATEGORY` and preserves `KEY` case; downgrades matching mock
  bodies to placeholders and warns on stderr if any pair matches no fixture (still exits `0`).
- **Entry parameters and CALL arguments:** `dsl/entry_parameters.py` enables
  `ProgramFixtureGenerator(entry_parameters=True)` when supported and supplements stubs for
  `LINKAGE` fields written only through level-88s and per-occurrence stubs under `OCCURS`.
  CICS `DFHCOMMAREA` and branch-tested `EIB` fields are kept (non-printable bytes rendered
  as hex literals like `X'F3'`). `dsl/call_arguments.py::fill_call_arguments()` resolves
  sub-01 groups, single-subscript table elements (`WS-CODE(WS-I)`), and all-`FILLER` opaque
  groups (`_opaque_group_spec`; binary/packed `FILLER` notes why no character image exists).

### Generation flow (`engine/generate_suite.py`)

1. `_check_input_files` on `program`; dispatch `--fill` if set; enforce `--force` check.
2. Validate `--placeholder` (`CATEGORY:KEY`), `--rows` vs `--fixtures`, and `--real-files`
   vs `--real-file`.
3. Read `program` (`read_utf8_source`), expand copybooks (`expand_copybooks` wrapped for
   `CircularReferenceError`/`NestingDepthError`/`TotalExpansionSizeExceededError`/
   `EncodingError`; `check_expansion_warnings`), activate `DEBUGGING MODE` column-7 `D`
   lines (`debugging_lines.activate_debugging_lines`), and pre-expand `DFHVALUE(...)` /
   `DFHRESP(...)`.
4. `parse_cobol` -> `check_whole_program` (`PARSE_WARNING` refuses) ->
   `check_unresolved_copybooks`. Validate `--real-file` selections against `group_dependencies`.
5. Resolve fixture bundle (`load_fixture_bundle_file` or `ProgramFixtureGenerator` with
   `DataGeneratorOptions(rows=args.rows)` when `args.rows is not None`, honoring `--rows 0`),
   apply `add_entry_parameters` and `fill_call_arguments`, and warn on unmatched `--placeholder`.
6. `analyze(result.ast)` -> `mock_surface`, `normalize_fixed_format`, then
   **`annotate_nested_sites` + `collect_scope_map`** before `scaffold_cut` (load-bearing so
   scaffolds match `run` spliceability). Pass `MockConfig.ims_call_names` and `dli_orders`
   to `ProgramContext`.
7. Write scaffold to output path, print case count + seed + `_report_unsupported_boundaries`
   (sites with `category is None` or `nested and span is None`, relabeled to original lines),
   and warn on cases asserting nothing (distinguishing pending `*> STUB EXPECT` cases via
   `_note_pending_stubs`).
8. For bundle-driven scaffolds, `_refuse_unusable_scaffold` runs `run_static_checks` on the
   written file: any non-`UNMOCKED_*` refusal (or an `UNMOCKED_*` with no `suggested_fix`)
   exits `1` while leaving the written `.cut` on disk.

## `fixtures`

`lu mock fixtures <program> [--scenarios happy|branches|all] [--seed N] [--rows N] [--copybook-path DIR ...]`
(`cli/commands/fixtures.py`, hidden `TOOL_COMMANDS`):

Exports a `lucille.cobol.api.ProgramFixtureGenerator` bundle as **version-1 JSON on stdout**
(`bundle.to_json(bundle_version=1)`, inline fixtures per scenario for VS Code). **Strict
stdout contract:** every diagnostic (missing file, copybook error, parse error, generator
error) goes to stderr with exit `1`, so callers can always `json.loads(stdout)` on exit `0`.
Expands copybooks (`_expand_fixtures_copybooks`), activates `DEBUGGING MODE` lines, and gates
on `parse_cobol` (`_print_fixtures_refusals`) before calling `generate_with_scenarios_from_file`
(preventing placeholder ASTs from silently returning empty bundles).

## `run`

```
lu mock run [program] [--cut PATH] [--junit-xml PATH] [--json-report PATH]
  [--case NAME ...] [--tag TAG ...] [--copybook-path DIR ...] [--extra-copybook-path DIR ...]
  [--keep-sandbox] [-v/--verbose] [--timeout S] [--signs native|mainframe]
  [--coverage] [--coverage-out PATH] [--coverage-json PATH] [--coverage-fail-under PCT]
  [--branch-coverage FILE] [--boundary-coverage FILE] [--boundary-coverage-fail-under PCT]
  [--trace] [--trace-json PATH] [--record-expectations]
  [--record-baseline FILE] [--baseline FILE] [--baseline-json FILE] [--format text|json]
```

`cli/commands/run.py` handles `.cut`-as-positional and directory/multi-suite dispatch
(`_run_directory`), delegating each suite to `src/lucille/mock/engine/run_suite.py::run_suite`
(`RunSuiteRequest` -> `RunSuiteResult`).

### Directory mode and crash-isolation reruns

- **Directory mode (`_run_directory`):** calls `_run_one` per discovered `(program, .cut)`
  with per-suite options built by `_build_directory_sub_args` (shallow `copy.copy(args)`) and
  summarizes totals via `_print_directory_summary`. Every output flag in
  `_RUN_OUTPUT_PATH_FLAGS` (`junit_xml`, `json_report`, `coverage_json`, `coverage_out`,
  `trace_json`, `branch_coverage`, `boundary_coverage`) receives a per-suite name via
  `_per_pair_report_path` relative to `_report_tag_root` (the test root if all suites are
  inside it, else their common parent). With `--case`/`--tag`, `_directory_selections` parses
  every `.cut` first so suites without matching cases are skipped cleanly, each matched suite
  receives only its own selectors, and only globally unmatched selectors exit `1`. Skipped
  unresolved suites write synthetic failure reports (`_write_skipped_suite_reports`).
- **Crash-isolation reruns (`_run_with_reruns`):** when a binary crashes or times out mid-suite,
  remaining cases (`not_run_after_crash`, tracked via `case_positions`) are rebuilt and re-run
  in isolation and merged back (`_merge_rerun_reports`), so one crashing case only fails itself.
- **Compile failure diagnosis (`_compile_failure_diagnosis`):** detects OOM-killed compilers
  (exit `137` or gcc `Killed signal terminated program cc1`) before probing; native toolchain
  messages never mention Docker memory caps.

### Key `run` flags and features

- **Reports (`--junit-xml`, `--json-report`):** written via `_write_report_file` (creates
  missing parent directories). Refusals and compile failures write synthetic failure entries
  (`_write_failure_reports`, populating `cutFile`, `programFile`, `suite.line`, and listing
  cases `not_run`). Console output prints the assertion-quality summary line
  (`format_assertion_quality_line`) and embeds `summary.assertionQuality` in `--json-report`.
  Whole-suite runs also save fresh results under `.lucille/` for `lu mock report`.
- **Timeout (`--timeout S`, default 30):** rejects values `< 1` (`_timeout_seconds`, exit `2`;
  `run_binary` also clamps to >= 1 so coreutils `timeout 0` never leaves orphaned loops).
- **Coverage:** `--coverage` reports original `.cbl` line percentage first, then the
  instrumented sandbox percentage; `--coverage-json` (implies `--coverage`) writes
  `map_coverage_to_original` JSON; `--coverage-fail-under PCT` (implies `--coverage`) gates
  exit code on original coverage (a failed `gcov` pass fails the gate). `--branch-coverage FILE`
  writes paragraph/branch/statement coverage (main + `USE REAL CALL` programs) from GnuCOBOL
  trace; `--boundary-coverage FILE` / `--boundary-coverage-fail-under PCT` track and gate
  reached boundaries and `VERIFY` pinning. See [../coverage.md](../coverage.md).
- **Trace (`--trace` / `--trace-json FILE`):** `--trace-json` implies `--trace`. **Refuses
  before static checks/toolchain unless exactly one `--case` and no `--tag` is given** (the
  trace file has no per-case markers). Remaps `USE REAL CALL` entries via `_called_line_maps`
  so called-program lines carry `file`, `line`, and `program`.
- **Recording (`--record-expectations`):** captures values for `*> STUB EXPECT <name>`
  (skipping unsubscripted table items via `skip_unsubscripted_table_stubs` and `P`-scaled
  items) and call counts for `*> VERIFY <mock> WAS CALLED <count not exact ...>` comments,
  rendering numeric items PICTURE-aware (`dsl.pictures.field_pictures`/`numeric_scale` so
  `-std=mvs` signs and implied decimals round-trip), and rewrites `.cut` in place preserving
  CRLF/BOM (`rewrite_cut_text`). Never edits existing `EXPECT`s, never writes if nothing
  recorded, and never changes the exit code.
- **Baselines (`--record-baseline FILE`, `--baseline FILE`, `--baseline-json FILE`):** enables
  behaviour instrumentation (compiling the hexdump helper as an extra source); unreadable
  `--baseline` exits `2` before compiling; any behavioural diff exits `1`.
- **Profiles, dialect, real files, and real SQL:**
  - `USE PROFILE "<name>"` expands `[mock.profiles.<name>]` in `engine/profiles.py::apply_profiles`
    during static checks (rebasing relative `FROM CSV` / `USE REAL CALL` / `USE REAL FILE` /
    `USE REAL SQL` paths from the profile's folder to the suite's folder; case-level `MOCK`s
    override profile defaults; active profiles are surfaced in notes).
  - `[mock.dialect]` is forwarded to `compile_source` on both native and Docker toolchains.
  - `--signs native|mainframe` compiles with `mainframe_signs=True` for z/OS overpunched
    DISPLAY signs.
  - `USE REAL FILE`: stages fixed and VB (`RECORD VARYING`, via `_stage_fixture`) files,
    matches `SELECT OPTIONAL` against whole COBOL names in declaring `USE REAL CALL` programs,
    and prints `_key_order_note` on indexed files when ASCII key order differs from KSDS EBCDIC.
  - `USE REAL SQL`: attaches a per-case SQLite broker (`_real_sql_broker`,
    `RealSqlCaseRouter`) and closes it after the run. Internal batch callers
    (`jobstream`) may pass `RunSuiteRequest.real_ims`, `broker_handler`, or
    `prepare_broker(checked)` (with `RealSqlCaseRouter(..., shared_engine=)` or
    `build_shared_sql_handler`); caller-owned brokers are not closed by
    `run_suite` and disable crash reruns.
- **Sandbox retention:** `--keep-sandbox` always preserves the sandbox and prints its path.
  `-v`/`--verbose` preserves the sandbox on compile failure so the printed instrumented path
  remains readable, but removes it in a `try/finally` around execution/gcov once compilation
  succeeds.

## The `run` pipeline (strict order)

Every step's ordering in `engine/run_suite.py` (`_SuiteRun`: `stage` -> `build` -> `execute`
-> `report`) is load-bearing:

1. **Input & flag gates:** `_check_input_files`, `--trace` single-case gate, readable
   `--baseline` check (exit `2` if unreadable) — all before touching the toolchain.
2. **Static checks (`engine/checks.py::run_static_checks`, before `ensure_toolchain`):**
   - Read source (`read_utf8_source`), expand copybooks (`preserve_source_locations=True`,
     `check_expansion_warnings`, relabeling errors via `source_line_relabeler` to `.cbl` /
     copybook lines), activate `DEBUGGING MODE` column-7 `D` lines.
   - `parse_cobol` -> `check_whole_program_scoped` & `check_unresolved_copybooks_scoped`
     (paragraph-confined warnings/COPYs held back until suite reachability is known).
   - `parse_cut` (`CutParseError` -> clean message, exit `1`), expand `USE PROFILE`, filter
     by `--case`/`--tag`, resolve held-back paragraph-scoped refusals via
     `union_executed_paragraphs` (waived COPYs commented out with transparency notes).
   - `analyze(ast)` -> `surface`, normalize to `lines`, **`annotate_nested_sites`**,
     `check_nested_exec`.
   - **Pre-check `transform_data_division_exec(lines)` and discard the transformed lines**
     (checks `SQLCA` refusals without shifting AST line spans before splicing).
   - `analyze_file_status_fields(ast)`, `check_cut_data_names`, `real_sql` validation, and
     cumulative `check_test_case` across all selected cases. Any refusal writes failure
     reports and exits `1`.
3. **Toolchain:** `toolchain.ensure_toolchain()` (`ToolchainNotAvailableError` -> exit `1`).
4. **Stage & build (`engine/build.py::build_instrumented` with `BuildOptions`):**
   - Stage real files (`_stage_real_files`), run `splice_program`, then run
     `transform_data_division_exec(lines)` for real.
   - Build driver (`reset_move_lines`, `build_driver` with `record_targets`/`count_targets`),
     insert via `splicer/insertion.py::insert_driver` (using `splicer/headers.py` to handle
     multi-line headers; inserts `UT-ORIGINAL-ENTRY.` before an unnamed main line, matching
     `analysis/flow_targets.name_unnamed_main_line`).
   - Write `<stem>.cbl` (forced LF) into a fresh sandbox under `WORK_ROOT`.
5. **Compile & execute:** `compile_source(...)` (failure writes failure reports and exits `1`),
   then `run_binary(..., timeout_seconds=args.timeout)` (with `_real_sql_broker` if needed).
6. **Parse, report, and exit:** `parse_stdout(executed.stdout)` -> `suite_result`, map exit
   codes to `crash_detail` (`124` timeout, nonzero exit, or `CLEAN_EXIT_CRASH_DETAIL` for
   exit `0` with crashed case), print console + `binary stderr:` + coverage/trace/baseline,
   write JUnit/JSON/recording rewrites. Exit `0` iff `suite_result.all_passed`,
   `executed.exit_code == 0`, `tests_run > 0` (missing `SUMMARY` prints an error and exits `1`),
   coverage/boundary gates pass, and `--baseline` has no diffs.

## Gotchas

- **Double `transform_data_division_exec` call:** the first call during static checks
  intentionally discards its output; running it for real before `splice_program` would shift
  AST spans and silently corrupt splice targets.
- **`annotate_nested_sites` must precede refusal checks and splicing:** unannotated nested
  sites look unspliceable and cause false refusals in both `generate` and `run`.
- **Cumulative within a gate, fail-fast between gates:** `check_test_case` reports every
  case's refusals in one pass, but an earlier gate firing stops later gates from running.
- **Multi-line division headers (`splicer/headers.py`):** `insert_driver` places the driver
  after the `PROCEDURE DIVISION` header's terminating period (handling wrapped `USING` or
  split `PROCEDURE` / `DIVISION` / `.` lines).
