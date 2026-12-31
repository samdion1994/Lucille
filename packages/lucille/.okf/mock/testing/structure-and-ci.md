---
type: Test Suite
title: Testing -- Structure, Conventions & CI
description: Test conventions, regression placement, engine stand-ins, Docker/native skip guard, CI workflow, cross-platform invariants, E2E improvements suite, and major unit-test clusters.
tags: [testing, ci, conventions, docker-guard, e2e]
timestamp: 2026-12-24T00:00:00Z
---

# Test Structure, Conventions & CI

## Writing tests & placement conventions

- **Parsing COBOL in unit tests:** Use `parse` from `tests/cobol/_builders.py`
  (defaults to `COLLECT_ALL`; pass `recovery=FAIL_FAST` for `parse_cobol`'s
  default), not raw `parse_cobol` or hand-built `CobolParser`. Exception:
  `tests/mock/unit/test_smoke.py` (verifies `parse_cobol` import/call) and tests
  reading sample files on disk.
- **Where regression tests go:** Put regression tests in the feature test file
  (`test_runner.py`, `test_dsl_parser.py`, `test_injector.py`,
  `terminators/test_*.py`, ...) with issue/audit provenance in a docstring or
  comment. Avoid creating new date- or issue-numbered files (`test_issue_N.py`,
  `test_bug_hunt_<date>.py`). Shared `generate --with-data` helpers live in
  `tests/mock/unit/_generate.py`.
- **Engine stand-ins (`tests/mock/argv_engine.py`):** Job steps, `lu mock app`,
  and `lu mock datasets` accept a `SuiteEngine` (`engine/suite_engine.py`).
  Tests with argv-based fake commands wrap them in `ArgvEngine(command)`, which
  maps requests back to argv, reads `report.json` beside the `.cut`, and maps
  `returnCode` to `TestResult.return_code`. Tests needing the real engine pass
  `engine.suite_engine.ENGINE`. `tests/mock/unit/test_test_report.py` patches
  `_run_step` / `_mutate_step` in-process.
- **IDCAMS testing:** `test_idcams_vsam.py` runs `Idcams` over `FakeCatalog`
  (dict stand-in); step-level DD handling (DUMMY, instream, concatenation,
  omitted DD, `LISTCAT`/`PRINT`/`VERIFY` condition codes) goes through
  `runner._StepCatalog` (`test_job_runner.py`) or `run_job_stream`.

## Standing contract tests

- `tests/mock/unit/test_layering.py`: enforces zero upward imports, empty
  `KNOWN_CYCLES`, and `test_report_modules_are_all_layered` (every `report`
  module listed in `.importlinter`).
- `tests/mock/unit/test_engine_requests.py`: verifies `RunSuiteRequest` and
  `GenerateSuiteRequest` fields and defaults match argparse flags 1:1.
- `tests/mock/unit/test_malformed_input.py`: parametrized fuzz/contract check
  ensuring malformed inputs to `dsl.parser.parse_cut` and
  `report.results.parse_stdout` never raise untyped exceptions.
- `tests/mock/unit/test_skill_commands.py`: parses every `lu` command inside
  `bash` code fences of `ai/skills/` and verifies subcommand paths and flags
  against real `--help` output.
- Retired & CLI friendliness contracts: `test_entry_point.py` pins
  `lu mock --help` to `api.command_help()` plus the `More:` line;
  `test_cli_friendliness.py` verifies hidden commands (`fixtures`, `debug`,
  `journal`, `runner`) still execute and every registered command appears in
  `tests/cli/golden_commands.tsv`; `tests/cli/test_retired_commands.py` checks
  `doctor` -> `setup --check` and `collect` -> `suites --cases`.
- `tests/mock/unit/test_mainframe_export.py`: pins that exported provenance
  headers cite no `design/mock/` path.
- `tests/mock/unit/test_mcp_server.py` & `tests/mcp/test_mock_server.py`
  (`tests/mcp/golden_tools_list.json`): pin all 18 MCP tools, flag-prefixed
  argument refusal, `./-x` safe root-file handling, scrubbed child env,
  `errors="replace"` decoding, read-only set, and `signs` enum.

## Docker / native toolchain skip guard

Integration tests under `tests/mock/integration/` decorate test functions with
`@requires_docker` from `tests/mock/integration/_docker.py`:

```python
# tests/mock/integration/_docker.py
@functools.lru_cache(maxsize=1)
def docker_available() -> bool:
    if selected() == "native":
        return gnucobol_home() is not None
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], ...).returncode == 0
```

- When native is selected (`auto` with a usable or downloadable GnuCOBOL + C
  compiler), integration tests run locally against `gnucobol_home()`
  (`_unavailable_reason()` distinguishes a missing native install from an
  unreachable Docker daemon). CI sets `LUCILLE_MOCK_TOOLCHAIN=docker`
  (`.github/workflows/ci.yml`) so coverage pins match the container's gcc.
- Without a toolchain, integration tests **skip** rather than fail — unless
  `LUCILLE_REQUIRE_TOOLCHAIN=1` (any truthy value; set in CI test jobs, not
  portability jobs), in which case `_require.py`'s `_guard` swaps the skip for
  `missing_toolchain` / `missing_coverage_toolchain` fixtures
  (`tests/mock/integration/conftest.py`) that fail loudly. Pinned by
  `tests/mock/unit/test_toolchain_guard.py`.
- First Docker run per machine builds `lucille-gnucobol` on demand (~1 min).

## Cross-platform, toolchain & trace-cap tests

- `tests/mock/unit/test_proc_interrupted.py` (POSIX): SIGINT/SIGTERM kills the
  entire child session (`_run` / `_run_capped`) and exits `128 + sig`; zombie or
  reaped `/proc/<pid>/stat` counts as gone (`_alive`).
- `tests/mock/unit/test_native_trace_cap.py` &
  `tests/mock/integration/test_native_trace_cap.py` (plus
  `tests/mock/integration/test_docker_trace_scratch.py`): FIFO head retention,
  drained tails, failed-reader fallback to `TRACE_DISK_LIMIT`, and cross-platform
  file-size watch.
- `tests/mock/unit/test_toolchain_cwd_lookup.py`: plants fake `cobc`/`gcov`/
  `gdb`/`gcc` in CWD with empty `PATH` to ensure Windows `shutil.which` CWD
  precedence never hijacks toolchain discovery.
- `tests/mock/unit/test_native_toolchain.py`: autouse fixture clears Windows
  installer env vars (`COB_CC`, `COB_CFLAGS`, `COB_LDFLAGS`, `COB_CONFIG_DIR`,
  `COB_COPY_DIR`, `COB_LIBRARY_PATH`) and pins `toolchain._c_compiler_on_path`
  so `auto` tests stay host-independent; verifies `COB_CC` quoting/splitting
  and `auto` fallback to Docker when no C compiler is present.
- `tests/mock/unit/test_gnucobol_download.py` & `test_install_guide.py`:
  pinned `gnucobol-3.2-1` Linux x64/arm64 and Windows `ASSETS` hashes
  (`asset() == ASSETS[key]`), `MAX_DOWNLOAD_BYTES` cap in `_fetch`, lazy
  `docker_toolchain._daemon_hint()`, and downloadable vs. fallback
  `setup_hint` / `download_hint` / `install_hint` / `doctor._fix_for`
  messages. Downloaded trees are smoke-tested by
  `scripts/mock/gnucobol/smoke-test.sh` in `gnucobol-trees.yml`.

## E2E Improvements Suite (`tests/mock/e2e_improvements/`)

Compiler- and Docker-free 4-tier opaque-box suite covering all 53 mock-subsystem
improvements (F01–F53) via real POSIX subprocesses, SQLite/VSAM/CICS/IMS/broker
instances, ephemeral HTTP servers, CLI entry points, and real
`python -m lucille mcp --tools none` JSON-RPC stdio:
- `conftest.py`: autouse binary-cache, alias-staging, and env isolation plus
  traced-run, CICS/IMS wire, HTTP, fake-toolchain, and MCP stdio helpers.
- Tier 1 (isolated F01–F53): `test_tier1_m1_runtime.py`,
  `test_tier1_m2_emulators.py`, `test_tier1_m3_pipeline_dsl.py`,
  `test_tier1_m4_arch_report_web_cli.py`, `test_tier1_m5_m6_jobstream_mcp.py`.
- Tier 2 (boundaries/malformed/concurrency): `test_tier2_m1_boundaries.py`,
  `test_tier2_full_boundaries.py`.
- Tier 3 (pairwise combinations): `test_tier3_combinations.py`.
- Tier 4 (end-to-end workflows): `test_tier4_workflows.py`.

## Major unit & regression test clusters

| Area | Key test files (`tests/mock/unit/` unless noted) |
|---|---|
| Core pipeline & DSL | `test_dsl_parser.py` / `_v2.py`, `test_dsl_generator.py`, `test_cut_emitter_roundtrip.py`, `test_mock_surface.py` / `_v2.py`, `test_orchestrator.py`, `test_injector.py`, `test_driver.py`, `test_reset.py`, `test_sqlca.py`, `test_source_map.py`, `test_naming.py`, `test_sandbox.py`, `refusal/`, `terminators/` |
| Shared paragraphs & flow probes | `test_shared_paragraph_names.py`, `test_ambiguous_paragraph.py`, `test_reachability_procedure_index.py`, `test_flow_probes.py` (+ `integration/test_flow_probes.py`) |
| Boilerplate fidelity guards | `test_boilerplate_fidelity.py`, `test_call_frame.py`, `test_reset.py` (call-frame `LOCAL-STORAGE` refusal & `IS INITIAL` warning, `LINKAGE` pointer rebinding & `LINKAGE_REBIND_REDIRECTED`, dynamic CICS `HANDLE`/`AID`, `01 FILLER` nested `OCCURS` loop reset `UT-RST-IDX` & snapshot refusal, wider `REDEFINES` order, `READ INTO` EOF guard, `HARNESS_NAME_COLLISION`, `COMPILER_DIRECTIVES_STRIPPED`, `MIXED_SORT_NOT_SORTED`, big-endian `COMP` `SQLCA`, `export` FD caveat) |
| Stateful emulators, broker, carve, cache | `test_phase1_truthful_data.py`, `test_phase2_broker_carve_cache.py`, `test_phase3_stateful_emulators.py`, `test_phase4_dialect_profiles_l4_schedulers.py`, `test_real_sql_review.py` (incl. `DECIMAL-POINT IS COMMA` & qualified host-var collision), `test_real_sql_decimal_and_defaults.py`, `test_real_sql_exact_arithmetic.py`, `test_db2_batch.py`, `test_ims_batch.py`, `test_emulators_review.py`, `test_checks_review.py` (incl. CTE & derived-table DDL contracts), `test_real_data_review.py` |
| CICS/IMS screens & `lu testdata` | `test_screens_command.py`, `test_cics_wire_task.py`, `test_cics_recovery.py`, `test_screen_script.py`, `test_screen_testdata.py`, `test_cics_fset_fields.py` (incl. cross-map `DATAONLY`+`ERASE`/`FRSET` MDT reset & `MAPONLY`), `test_cics_browse_from_end.py`, `test_mock_clock_agrees.py`, `test_ims_session.py`, `test_dli_store.py`, `test_ims_chain.py`, `test_ims_screen_script.py`, `test_dli_wire_splicer.py` (+ `integration/test_screens_*.py`, `test_link_commarea_length.py`, `test_ims_screens_example.py`) |
| Jobstream, utilities, GDG, app diff | `test_job_runner.py` (incl. VB/RDW diff, explicit `variable=False` vs `RECFM=VB`, `_StepCatalog.store` cleanup & carry metadata), `test_real_files_and_jobs.py` (incl. non-variable `INDEXED`/`RELATIVE` FDs + `integration/test_real_files_and_jobs.py`), `test_job_utilities.py`, `test_jobstream_db2_ims.py` (+ `integration/test_jobstream_db2_ims.py`), `test_m5_sort_tasks_and_gdg.py`, `test_app_reach.py`, `test_app_diff.py`, `test_app_run_fixes.py`, `test_signs_and_real_data.py`, `test_path_report.py`, `test_source_view.py`, `test_runner.py` (oracle pack containment) |
| Recording, stubs, CICS scaffold | `test_stub_expectations.py`, `test_record_rewrite.py`, `test_generated_suite_checks.py`, `test_generator_cics_sent.py`, `test_entry_copies.py`, `test_cics_return_ends_arm.py`, `test_key_mismatch_prefix.py`, `test_dependencies.py`, `test_dfhvalue_and_reporting.py` |
| Bug-hunt regressions | `test_bug_hunt_1207.py`, `test_bug_hunt_1208.py`, `test_bug_hunt_1209.py` (+ `_screens.py`, `_app_diff.py`, `integration/test_bug_hunt_1209.py`), `test_bug_hunt_1209b.py` (+ `_review.py`, `integration/test_bug_hunt_1209b.py`), `test_bug_hunt_1210_mock.py`, `test_bug_hunt_1212.py`, `test_bug_hunt_1213.py`, `test_bug_hunt_1214.py`, `test_pr162_review.py`, `test_bug_hunt_1217.py`, `test_mock_runner_regressions.py`, `test_wave4_mock_fixes.py` (newer regressions live directly in feature test files: `test_improve.py`, `test_mutation_operators.py`, `test_cli_shared_flags.py`, `test_splicer_linkage.py`, `test_sql_whenever.py`, `test_cics_fset_fields.py`, `test_job_runner.py`, `refusal/test_control_flow_and_lines.py`, and their `integration/` counterparts) |
