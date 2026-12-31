---
okf_version: "0.1"
---

# lu mock OKF Bundle

Knowledge bundle for **lu mock** — mocks a COBOL program's external boundaries
(subprogram `CALL`s including MQ, file I/O, `EXEC SQL`/`CICS`/`DLI`, console
`ACCEPT`), compiles the instrumented copy with GnuCOBOL (natively on the host
by default, or in the `lucille-cobc-<tag>` container with
`LUCILLE_MOCK_TOOLCHAIN=docker`), runs it, and reports pass/fail. Ships inside
the single `lucille` distribution (`src/lucille/__init__.py` `__version__`),
published to PyPI via `.github/workflows/release-please.yml`. Author: Samuel
Dion.

## Layering

Imports only point down; `tests/mock/unit/test_layering.py` fails on any upward
import or import cycle (`KNOWN_CYCLES` is empty).

| Layer | Packages | Holds |
|---|---|---|
| interface | `cli`, `web`, `debug`, `agent` | CLI flags & console output, DAP & HTTP protocols, 18 SDK-free MCP tools (`agent.py` spawns each via `core.selfexec.module_command` with `runtime._proc.scrubbed_env()`, refuses flag-like args, and kills whole trees via `runtime._proc.kill_tree`) |
| features | `mutation`, `jobstream`, `report.test_report`, `report.html_report` | Tools built on the engine (`mutation/runner.py` gates unsupported `USE REAL *` via `unsupported_real_features` and reuses the baseline `StaticCheckResult`) |
| engine | `engine`, `project`, `api` | `engine.checks` (static checks pipeline), `engine.build` (spliced program builder), `engine.csv_rows` (`FROM CSV` typing & `DECIMAL-POINT IS COMMA` localization), `engine.run_suite` / `generate_suite` / `suite_engine`, `engine.profiles`, `engine.real_sql` / `real_cics`, `engine.screen_chain` / `screen_testdata` / `ims_chain`, `engine.mainframe_export`, `project` (config, discovery, skills, assistant mode, system copybooks), `api` (`command_help()` = 6 main commands, `more_commands()` = one-line summary) |
| core | `dsl`, `analysis`, `splicer`, the rest of `report` | Pipeline transforms |
| infra | `runtime`, `runner` | GnuCOBOL toolchains, child processes (`runtime._proc`), emulators, oracle worker |

`.importlinter`'s `mock-layers` contract (zero ignores) enforces subpackage order:

```text
cli > web > report.test_report : report.html_report
    > mutation | debug | jobstream > engine > project | runner
    > report.<the other fifteen modules> > dsl > splicer > analysis
    > model | runtime | copybooks
    > _console | _decimal | _lines | _literals | _qualified | _source_edits | _state | debugging_lines
```

`test_report_modules_are_all_layered` fails when a new `report` module is not
listed in `.importlinter`.

### Key layering placements
- `lucille.mock.model` sits below everything (`MockTestSuite`, `MockTestCase`,
  `MockDirective`, `REAL_ORGANIZATIONS`, internal `real_cics` / `real_ims`).
- Source/AST-only readers live in `analysis` (`source_map.py`, `io_copy.py`,
  `cics_resp.py` + `_cics_cvda.py`); `analysis` never imports `dsl` (refusal
  gates receive `suggest_fix` from `engine/checks.py`, which also accepts
  `source_origin` and `cut_origin` so temp copies resolve relative `FROM CSV` /
  `USE PROFILE` paths against the original suite directory).
- `.cut` readers live in `dsl` (`cut_names.py`, `stub_expectations.py`,
  `pictures.py`).
- Zero-import leaf helpers sit at the bottom (`_source_edits.py`,
  `_literals.py`, `_lines.py`, `_decimal.py`, `_qualified.py`, `_state.py`,
  `_console.py`, `debugging_lines.py`).
- Skill copy-out lives in `project/skills.py` so `web` never imports `cli`.
- `src/lucille/mock/copybooks/system/` ships ASCII stand-ins for IBM MQ
  (`CMQV.cpy`, `CMQODV.cpy`, `CMQMDV.cpy`, `CMQGMOV.cpy`, `CMQPMOV.cpy`,
  `CMQTML.cpy`, with IBM-matching named level-10 groups over level-15 fields),
  generated via `python -m lucille.mock.project.system_copybooks`.

### Engine services & static checks (`src/lucille/mock/engine/`)

- **`engine.run_suite.run_suite(RunSuiteRequest, out=None) -> RunSuiteResult`:**
  in-process splice/compile/run with crash reruns (`_run_with_reruns`), exact
  line origins (`_SuiteRun.line_origins`), optional `return_codes` (`RC` marker
  for job steps), `_only_demoted_failures` exit-OK handling under
  `record_expectations`, and non-CLI batch broker hooks (`real_ims`,
  `broker_handler`, `prepare_broker`, which receive `StaticCheckResult`, leave
  caller-owned brokers unclosed, and disable crash reruns).
- **`engine.generate_suite.generate_suite(GenerateSuiteRequest, out=None) -> GenerateSuiteResult`:**
  in-process scaffold / `--fill`.
- **`engine.suite_engine.SuiteEngine` (`ENGINE`):** protocol (`generate`,
  `run`) passed to `jobstream` and `report.test_report._run_step`. Request
  fields match CLI argparse flags 1:1 (`tests/mock/unit/test_engine_requests.py`).
  Engine output routes through `lucille.mock._console.echo` (`ContextVar`
  stream). Shared helpers live in `engine/common.py`.
- **`engine.checks` (`_StaticChecks` stages 1–7, `_CaseGate` step 8):**
  - Reuses a single `normalize_fixed_format` / `CobolLexer.tokenize()` /
    `cut_text` read, invokes `expand_dfhvalue_source` before parsing, caches
    splice plans on `StaticCheckResult` (reused by `engine.build._resolve_plans`
    with exact line origins via `splice_program_with_origins` /
    `transform_data_division_exec_with_origins` ->
    `InstrumentedProgram.source_with_line_origins()` & `source_location_map`),
    and deduplicates shared `BEFORE-EACH`/`BEFORE-ALL` checks via
    `_CaseGate.checked_shared`.
  - `stage_surface` order: `_expand_profiles` first (profile paths anchor to
    the profile folder; static `MOCK CALL` preserves case; non-UTF-8 profile ->
    `INVALID_MOCK_PROFILE`; case `USE REAL FILE` overrides shared/profile file
    mocks via `_drop_shared_mocks` restricted to `FILE_OP_CATEGORIES` and
    records `overridden_defaults`), then clock promotion, `expand_real_sql`
    (validates hooks, supports bare `USE REAL SQL`, refuses
    `REAL_SQL_DDL_UNSUPPORTED` / `REAL_SQL_SEED_REFUSED`, provides
    `RealSqlCaseRouter(..., shared_engine=)` and `build_shared_sql_handler`),
    and finally `_check_contracts` (threading `copybook_paths`).
  - `expand_real_files` (via `_check_file_checks_are_real`,
    `_collect_unit_selects`, `_validate_real_file_layouts`, and
    `_attach_real_file_directives`) accepts SD work files for real SORTs
    (blocked only by `_SORT_FILE_CATEGORIES` mocks, and only when every SORT
    sharing an SD is real), sets `FileLayout.variable` (`_is_variable`) for VB
    sequential files, and attaches `splicer.real_files.diff_specs` for
    fixed-offset single-view 01 records.
  - `engine.csv_rows` types `FROM CSV` rows by PICTURE or `COMP-1`/`COMP-2`
    (`cobol_value` via `_alpha_cobol_value` / `_numeric_cobol_value`;
    `_edited_shape` honors `decimal_comma` so `,` is the decimal point and `.`
    the thousands separator under `DECIMAL-POINT IS COMMA`; `read_csv_rows` via
    `_parse_csv_records` / `_validate_csv_header` accepts valid digit-prefixed
    COBOL data-names containing a letter), localizes numeric literals via
    `localize_numeric` for `DECIMAL-POINT IS COMMA`, and checks level-88
    membership via `qualified_member`.
  - `unsupported_real_features(checked, command)` gates `real_programs`,
    `uses_broker`, `uses_cics_session`, and `USE REAL FILE` (preserving
    `REAL_CALL_UNSUPPORTED` when only `real_programs` is set).
  - `_rebind_address_of` passes `cics_sets=out.uses_cics_session` to
    `rebindable_sites`.
  - **Boilerplate fidelity guards:** refuses program symbols colliding with
    harness `UT-*` names (`_check_harness_name_collisions` ->
    `HARNESS_NAME_COLLISION`), and warns on stripped `PROCESS`/`CBL`
    directives (`COMPILER_DIRECTIVES_STRIPPED`), call-frame `IS INITIAL` ->
    `IS RECURSIVE` rewrite (`PROGRAM_INITIAL_REWRITTEN_TO_RECURSIVE`),
    reachable redirected `SET ADDRESS OF` (`LINKAGE_REBIND_REDIRECTED`), and
    mocked mixed-form `SORT`/`MERGE` (`MIXED_SORT_NOT_SORTED`).
- **`engine.build`:** `BuildOptions.count_targets` passes `--record-expectations`
  count targets; `uses_cics_session` passes `cics_session` to the driver;
  `decimal_point_is_comma(result.ast)` is threaded to
  `splice_program_with_origins`, `splicer.linkage.extra_reset_lines`, and
  `broker_working_storage_lines` (in `engine.checks.extra_working_storage`).
- **`engine.mainframe_export`:** provenance header cites no repo file,
  delegates inline `*>` splitting to `_lines.split_inline_comment`, wraps long
  `DISPLAY` lines via `_wrap_single_display_line` / `_peel_display_tail`, and
  accepts `has_fd_records` to document the z/OS unopened-FD `INITIALIZE` caveat.
- **`engine.screen_chain`, `engine.ims_chain`, `engine.real_cics`, `engine.screen_testdata`:**
  drive `lu mock screens` for CICS (`CicsSession`, `LE_SERVICES` e.g. `CEEDAYS`,
  fail-closed `CicsTask.ended()`) and IMS (`ImsSession`, `SESSION_CALLS`,
  `MockTestCase.real_ims`, `ImsTask.ended()`, `_unknown_fields`, re-exported
  `ims_entry_using`; `expand_real_cics` coexists with `expand_real_sql` and
  honors suite-level `MOCK CALL` overrides for batch IMS), plus
  `TESTDATA "<folder>"` staging (`testdata.json` v1 contract with `lu testdata`,
  AIX `paths` grouped by `_base_id`, and atomic `--save-data` via `save_files`
  using `.lu-saving` / `.lu-save-*` guards and skipping failed runs).

## Topic Pages

### `.cut` DSL and Codegen Pipeline
* [DSL](dsl.md) — routing page -> [dsl/](dsl/) (`syntax`, `model-and-parser`, `generator`, `bundle-scaffold`, `real-and-screens`)
* [Analysis](analysis.md) — routing page -> [analysis/](analysis/) (`surface-and-helpers`, `refusal-and-reachability`, `contracts-and-quality`)
* [Splicer](splicer.md) — routing page -> [splicer/](splicer/) (`pipeline`, `dispatch-and-clauses`, `control-and-linkage`, `driver-and-recording`, `real-files-and-wire`)
* [Runtime](runtime.md) — routing page -> [runtime/](runtime/) (`toolchain`, `sandbox-and-runner`, `db2-emulator`, `cics-and-ims`)
* [Report](report.md) — routing page -> [report/](report/) (`results-and-formatters`, `trace-and-recording`, `test-report-and-oracle`)

### Entry Point & UI
* [CLI](cli.md) — routing page -> [cli/](cli/) (`core`, `generate-and-run`, `debug-mutate-export`, `reporting-and-skills`, `jobstream`, `app-and-data`, `screens-and-mcp`); 26 subcommands, config, DAP debugger, mutation testing, mainframe export, jobstream/app, screens, and MCP server (`python -m lucille.mock` runs under `lucille.core.interrupt.guard`: Ctrl+C 130, SIGTERM 143; `_state.binaries_cache_dir()` locates `<state>/cache/binaries`)
* [Dashboard](dashboard.md) — `lu mock dashboard` (loopback static page), `lu mock setup --check`, and `runtime.status` health probe

### Integration, Testing & Publishing
* [Integration Contract](integration.md) — the `lucille.cobol` AST surface `lu mock` depends on (distills [interface-contract.md](../../design/mock/interface-contract.md))
* [Testing](testing.md) — routing page -> [testing/](testing/) (`structure-and-ci`, `examples-and-fixtures`)
* [Coverage](coverage.md) — `lu mock run --coverage` (GnuCOBOL/gcov per-line coverage)
* [Publishing](publishing.md) — single `lucille` PyPI distribution and release-please versioning

### Archives & Design Index
* [log.md](log.md) — dated update log (**closed archive** as of 2026-11-25; do not edit)
* [design/mock/index.md](../../design/mock/index.md) — design records and audits with current status
