---
okf_version: "0.1"
---

# lu mock OKF Bundle

Knowledge bundle for **lu mock** — mocks a COBOL program's external boundaries
(subprogram `CALL`s including MQ, file I/O, `EXEC SQL`/`CICS`/`DLI`, console
`ACCEPT`), compiles the instrumented copy with GnuCOBOL (natively on the host by
default, or in the `lucille-cobc-<tag>` container with `LUCILLE_MOCK_TOOLCHAIN=docker`), runs
it, and reports pass/fail. It ships inside the one `lucille` distribution, with its
one version (`src/lucille/__init__.py`, re-exported here); releases publish to PyPI via `.github/workflows/release-please.yml`.
Author: Samuel Dion.

## Layering

Imports only point down; `tests/mock/unit/test_layering.py` fails on one that
points up, and on any import cycle (`KNOWN_CYCLES` is empty and may only stay
so: the CLI's own cycle went when `init` and `job` stopped re-entering the
command line, below).

| Layer | Packages | Holds |
|---|---|---|
| interface | `cli`, `web`, `debug`, `agent` | flags, console output, the DAP and HTTP protocols, the MCP tools as plain methods (`agent` runs each in a child it can kill whole through `runtime._proc.kill_tree`, #244, with `runtime._proc.scrubbed_env()` and values that look like flags refused; 18 tools since 2026-12-15) |
| features | `mutation`, `jobstream`, `report.test_report`, `report.html_report` | tools built on the engine |
| engine | `engine`, `project`, `api` | `engine.checks` (the static checks every command starts with; since R5 its pipeline is `_StaticChecks`, one `stage_*` method per short-circuiting step 1-7, then `_CaseGate` for step 8's per-case gate and `_check_suite_layout`, passing `decimal_comma=decimal_point_is_comma(ast)` into `resolve_csv_rows`; `expand_real_files` builds `FileLayout` via `_file_layout`, whose field specs for `splicer.semantic_diff` come from `splicer.real_files.diff_specs`: one 01 record, one view, fixed offsets, else none), `engine.build` (one instrumented program from a checked suite: run, debug, export and mutate all build through it), `engine.csv_rows` (`FROM CSV` rows typed by PICTURE, or by COMP-1 / COMP-2 usage for a field with none, localizing numeric and float literals via `localize_numeric` for `DECIMAL-POINT IS COMMA` programs; [dsl.md](dsl.md)), the two services below, `project` (config, discovery, assistant mode), `api` (the public Python API; `command_help()` is the six commands `lu mock --help` describes, `more_commands()` the ones it names on one line) |
| core | `dsl`, `analysis`, `splicer`, the rest of `report` | the pipeline's transforms |
| infra | `runtime`, `runner` | GnuCOBOL toolchains, child processes (`runtime._proc`), the oracle worker |

Inside it, `.importlinter`'s `mock-layers` contract (run by `lint-imports`,
no ignores) orders the subpackages themselves, highest first:

    cli > web > report.test_report : report.html_report
        > mutation | debug | jobstream > engine > project | runner
        > report.<the other fifteen modules> > dsl > splicer > analysis
        > model | runtime | copybooks
        > _console | _decimal | _lines | _literals | _qualified | _source_edits | _state | debugging_lines

It agrees with the table: the report's core sits below the engine and its
two feature modules above it, `jobstream` above the engine. import-linter
cannot nest a layer inside another, so the core layer names each `report`
module (`report` itself is in `exhaustive_ignores`), and
`test_report_modules_are_all_layered` fails when a new report module is not
listed.

### The engine services

`lu mock run` and `lu mock generate` are two in-process services; every
caller uses them directly, never the command line:

* `engine.run_suite.run_suite(RunSuiteRequest, out=None) -> RunSuiteResult`:
  one suite spliced, compiled and run, crash reruns of the left-over cases
  included (`_run_with_reruns`). The result holds the exit code, the
  `--json-report` document (`report`, reruns merged) and every case's parsed
  `TestResult` (`cases`). `RunSuiteRequest.return_codes` (not a flag) makes
  each case print its RETURN-CODE (`BuildOptions.return_codes` ->
  `build_driver(emit_return_code=True)`, an `RC` marker): what a job step
  reads instead of a dummy `EXPECT RETURN-CODE TO BE 0`. Under
  `record_expectations` the exit is OK when the only failures were
  generated reach checks the recording demoted and every other
  `all_passed` gate holds (`_only_demoted_failures`,
  see [dsl](dsl.md)).
* `engine.generate_suite.generate_suite(GenerateSuiteRequest, out=None) ->
  GenerateSuiteResult`: the scaffold (or `--fill`), with the `.cut` written.
* `lu mock report --execute` calls `run_suite` too (`report.test_report.
  _run_step`), with the request's `coverage_json` set; `run_suite`'s
  coverage maps take the splicer's exact line origins
  (`_SuiteRun.line_origins`, see [coverage](coverage.md)).
* `engine.suite_engine.SuiteEngine` (a Protocol with `generate` and `run`)
  and `ENGINE`, the real one: what `jobstream` (`JobOptions.engine`,
  `map_application(engine=)`, `program_files`, `app_diff`) is handed;
  `None` there runs no COBOL (`app --no-mocks`).

Each request's fields are its subcommand's argparse destinations with the
same defaults (`RunSuiteRequest.from_namespace(args)` is all the CLI does);
`tests/mock/unit/test_engine_requests.py` fails when a flag is added
without its field. The engine prints through `lucille.mock._console.echo`;
`out` routes that (stdout and stderr lines) to a stream for the current
context only (a `ContextVar`, not `redirect_stdout`), which is how a job
step keeps its log. The helpers the services share with the commands
(`_apply_config_to_args`, `_write_report_file`, ...) are
`engine/common.py`; `cli/_common.py` re-exports them.

A lower subpackage never imports a higher one, directly, lazily or through a
chain (`api`, `agent` and `__main__` sit outside). What keeps it so:

* The suite model (`MockTestSuite`, `MockTestCase`, `MockDirective`, ...) is
  `lucille.mock.model`, below everything; it was `dsl/model.py`. Constants both
  `analysis` and `splicer` read live there too (`REAL_ORGANIZATIONS`, the
  file organizations a test can keep real).
* Modules that only read source or the AST live in `analysis` even when the
  splicer is their main user: `analysis/source_map.py` (statement spans,
  scope maps), `analysis/io_copy.py` (data layout, the implicit INTO/FROM
  MOVE), `analysis/cics_resp.py` + `analysis/_cics_cvda.py` (DFHRESP and
  DFHVALUE expansion, including `expand_dfhvalue_source` before parsing so
  `VALUE DFHVALUE(...)` initializers parse cleanly, invoked from
  `engine/checks.py` and `real_programs.py`).
* Modules that read a `.cut` file live in `dsl`: `dsl/cut_names.py`,
  `dsl/stub_expectations.py`, and `dsl/pictures.py` (how a recorded value is
  rendered, and the PICTURE facts behind it; split out of
  `report/record_rewrite.py`, which keeps the rewrite itself).
* Leaf helpers with no lu mock imports sit at the bottom:
  `_source_edits.py` (column-preserving edits, was `splicer/stub_writer.py`),
  `_literals.py` (long-literal splitting, was `splicer/literals.py`).
* The skills/plugin copy-out logic is `project/skills.py` (was
  `cli/skills_cmd.py`), so `web` does not reach into `cli`.
* `analysis` never imports `dsl` (the refusal gate receives the fix
  renderer as `suggest_fix`).

## The `.cut` DSL and Codegen Pipeline

* [DSL](dsl.md) — `.cut` test-file grammar, `MockTestSuite`/`MockTestCase`/`MockDirective` model, parser, and the `generate` scaffolder
* [Analysis](analysis.md) — `mock_surface` boundary-site detection (CALL/file-I-O/EXEC SQL·CICS·DLI/ACCEPT) + the `refusal/` package's fail-closed reachability gate; `assertion_labels` (INTENT/CHARACTERIZATION labels on EXPECT/VERIFY) and `dialect_risk` (GnuCOBOL-vs-IBM divergence hotspots) for `lu mock report`
* [Splicer](splicer.md) — turns boundary sites + a parsed `.cut` into spliced COBOL: dispatch blocks, tally fields, WORKING-STORAGE reset, synthesized `UT-CAP-` capture targets, generated SQLCA
* [Runtime](runtime.md) — GnuCOBOL toolchain: native on the host (default: `LUCILLE_MOCK_GNUCOBOL_HOME`, else a GnuCOBOL 3.2+ `cobc` on PATH, else the pinned tree `lu mock setup` downloads, none pinned yet) or the `lucille-cobc` container (`LUCILLE_MOCK_TOOLCHAIN=docker`), compile/run, sandbox model
* [Report](report.md) — `__LUCILLE__` stdout protocol, `TestResult`/`TestSuiteResult` model, console + JUnit XML + JSON formatters, execution trace; the `lu mock report` builder/HTML renderer and the assistant step journal

## Entry Point

* [CLI](cli.md) — the 26 subcommands (`setup` / `init` / `generate` / `fixtures` / `run` / `debug` / `lint` / `mutate` / `suites` / `affected` / `collect` / `dependencies` / `explain` / `dashboard` / `doctor` / `export` / `skills` / `report` / `journal` / `clean` / `runner` / `job` / `app` / `carve` / `datasets` / `screens`), how argument resolution and the project config file work, and how each subcommand orchestrates the modules above. Also the home of the `debug` DAP adapter (`src/lucille/mock/debug/`), `mutate` (`src/lucille/mock/mutation/`), and `export` (`engine/mainframe_export.py`) write-ups. `_state.binaries_cache_dir()` locates the compiled GnuCOBOL binary cache (`<state>/cache/binaries`). `python -m lucille.mock` runs under `lucille.core.interrupt.guard`: Ctrl+C exits 130 with `lu mock: interrupted`, SIGTERM 143.
* [Dashboard](dashboard.md) — `lu mock dashboard` (loopback static page) and `lu mock setup --check` (terminal-native), plus the read-only `runtime.status` Docker health probe both sit on

## Integration & Testing

* [Integration Contract](integration.md) — the lucille.cobol AST surface lu mock depends on (distills the repo-root [interface-contract.md](../../design/mock/interface-contract.md))
* [Testing](testing.md) — unit/integration split, the Docker-availability skip gate, `tests/mock/integration/fixtures/` corpus, the enterprise program-type corpus, the worked examples, the check of every command the shipped skills name, and **which CI jobs are currently switched off**
* [Coverage](coverage.md) — `lu mock run --coverage`: GnuCOBOL/gcov-based per-line coverage reporting

## Publishing

* [Publishing](publishing.md) — lu mock ships inside the one `lucille` distribution (not on PyPI, one release-please version); there is no standalone binary

## Change History

* [log.md](log.md) — Dated update log, **newest entry first**; closed on 2026-11-25 (add no entries)
* [docs/index.md](../../design/mock/index.md) — every design record and audit in `design/mock/` with its current status (implemented / partial / superseded), checked against the code; the two open gaps the designs still name

`engine/mainframe_export.py`'s provenance header (written into exported source) cites no file of this repository.

Phase 3 stateful boundary emulators live under `src/lucille/mock/runtime/`
(`db2_sqlite.py`, `cics_session.py`, `vsam_store.py`) and `src/lucille/mock/engine/real_sql.py`,
documented in [runtime.md](runtime.md), [dsl.md](dsl.md), [analysis.md](analysis.md),
and [splicer.md](splicer.md).

`engine/screen_testdata.py` (2026-12-05) is a scenario's `TESTDATA "<folder>"`
line: `served_files(raw, line, base, file_to_dsname, declared, *,
mainframe_signs)` reads the folder's `testdata.json` (what `lu testdata`
writes; `lucille.mock` does not import `lucille.workspace`, the file is the
contract: `version` 1, `encoding`, and per file `file`, `dataset`,
`record_length`, `key` as `[offset, length]`) and returns a `ServedFile` per
CICS file whose CSD DSNAME is a dataset (or flat file name) of the folder and
whose dataset no FILE line gives (two CICS files over one DSNAME share the
FILE line's records), plus the problems. Each file is read through the
resolved path it was checked on (a path that cannot resolve is a problem),
and its names reach the report with control characters shown as `?`
(`_plain`). `screen_chain._stage_testdata`
defines and stages them in the session's `VsamStore` as FIXED records; a
`stage_records` error (two records with one key) is a problem of the line.
Alternate index paths (2026-12-06): a DSNAME that is a path the manifest's
`paths` lists (`dataset`, `base`, `key` `[offset, length]`, `unique`;
`_paths`, a malformed entry left out) is served from the base's file
(`_served_path`; `ServedFile.alternate`, a key past the record is a
problem). `_stage_testdata` stages each base file once (`_store_names`: under
the DSNAME of a CICS file reading it by its own key, else the dataset;
`_stage_base`: the spec carries a `VsamKeySpec` per path, `duplicates` unless
UNIQUEKEY), points every CICS file over it at that store file, sets
`session.file_key_names[cics] = PATH` for a path file and
`session.data_sources[store file] = its name in the manifest`
(`ServedFile.file`; `path` is where it resolves, an in-folder link followed).
`save_files(folder, out, store, sources)` is `lu mock screens --save-data
DIR`: copies the manifest's files and README.md (`_copied_names`: each a plain
file in the folder, read from the resolved path checked; nothing else),
writes each served file back under its manifest name from `unload_records`
(key order) and its count into `testdata.json`; refuses `out` == folder and an
`out` holding a link or any file the save would not write (`_foreign`, with or
without a manifest). The manifest goes first and comes back last, and every
file is written beside its place and renamed over it (`_write_atomic`: a link
is replaced, never followed), so a save cut short leaves no manifest: no
scenario reads it, and the next save writes it again (CodeRabbit on PR 120).
Temporary files start `.lu-save-` (`_TEMPORARY`): `_foreign` accepts them and
the save takes them out after the manifest. A manifest `file` that is not a
plain name (`_plain_name`: no folder part, no backslash, not `.`/`..`) is a
problem of the line, since the save writes under it. Base files are staged
and grouped by manifest name, not resolved path, so two datasets on one host
file through a link stay two store files (round 2). A non-empty `out` takes
the save only when it is an earlier save: it holds `testdata.json` or the
`.lu-saving` mark (`_SAVING`), written before the manifest goes and taken out
after it comes back, so a folder whose README.md merely shares a name is
refused and a save cut short can still be finished (round 3). Round 4: base
clusters are grouped by `_base_id` (manifest file, base dataset), so two
clusters loaded from one flat file stay apart; `_unloaded` refuses a save when
they left that file different. The mark is made in place (`_mark`, no temp
file, no link followed). `_manifest` refuses any `files` name that is not
plain, served or not, and `_plain_name` also keeps `testdata.json` and every
`.lu-sav*` name (`_RESERVED`) for the save itself. Round 5: reserved names are
compared case-blind; a `files` that is no list is a problem; `_unloaded`
compares the bytes each cluster left (two layouts of one unchanged file save
fine) and each manifest entry counts the file by its own record length; the
CLI's `_save_data` writes nothing when the scenario failed (a data line says
so), so a run CICS would have backed out never replaces a snapshot.
The record path is resolved once, and that resolved path is both checked
(inside the folder) and read.

An IMS scenario (2026-12-07: MFS, PSB or DBD lines) runs through
`engine/ims_chain.py` instead: `prepare_ims_session` and `run_ims_screens`
over `runtime/ims_session.py`, `ims_wire.py` and `dli_store.py`, with the
CALL 'CBLTDLI' sites that `engine/real_cics.py` (`SESSION_CALLS`) marks
spliced by `splicer/dli_wire.py`; `screen_chain.ims_entry_using` gives the
PCB names and `_only_entry` skips a paragraph holding only ENTRY.
`MockTestCase.real_ims` (set by `run_static_checks(real_ims=)` from
`ProgramBuilder.ims`) is what lets `expand_real_cics` add those CALL
directives, and keeps it from adding EXEC CICS ones (an IMS session answers
none, so such a program is refused before it runs); `ImsExecutor` calls `ImsTask.ended()` once the binary ends (a late journal problem still marks the run failed); `ims_chain._unknown_fields` refuses a TYPE the screen cannot send.

`lu mock screens` (2026-12-05) runs compiled CICS programs as the tasks of one
`CicsSession`, turn by turn: `dsl/screen_script.py` (the `.screens` file,
[dsl.md](dsl.md)), `engine/screen_chain.py` and `engine/real_cics.py` (build
each program with `run_static_checks(real_cics=True)`, run the turns, check
the EXPECT lines; [cli.md](cli.md)), `splicer/cics_wire.py`
([splicer.md](splicer.md)) and `runtime/cics_wire.py` ([runtime.md](runtime.md)).
`model.py` carries the internal `real_cics` flag on `MockTestCase` and
`MockDirective`; `engine/real_sql.reachable_sites` is shared by both
expansions; `StaticCheckResult.uses_cics_session` makes `engine/build.py` pass
`cics_session` to the driver. A static CALL in a scenario program links the
callee's source (under PROGRAMS) or Lucille's COBOL for a Language
Environment service (`runtime/le/`, `screen_chain.LE_SERVICES`: CEEDAYS) as
a USE REAL CALL (2026-12-06, cli.md; a source that resolves outside PROGRAMS is not copied, one inside is read from its resolved path). A scenario fails closed: an abend no `EXPECT ABEND`
line names, a command not emulated, a file with no `FILE` line and
a missing `PROGRAMS`, `COPYBOOKS` or `MAPS` path all fail it; `TaskExecutor`
calls `CicsTask.ended()` after each program for a COMMAREA it never took.

Phase 4 adds shop dialect parity (`runtime/dialect.py`), opt-in mock profiles
(`engine/profiles.py`, `MockTestSuite.profiles`), static mock-vs-callee/DDL
contract checks (`analysis/mock_contracts.py`, wired in `engine/checks.py`),
fail-closed utility degradation (`--allow-degraded`), offline L4 mainframe
oracle (`report/l4_oracle.py`), and pluggable scheduler importers
(`jobstream/schedulers.py`).

Order in `engine/checks.stage_surface`: profiles are expanded first
(`_expand_profiles`), so clock promotion, `expand_real_sql` and the contracts
all see a profile's mocks; `_check_contracts` runs last. In
`engine/profiles.py` a static `MOCK CALL` key keeps its case when profiles are
merged and overridden (`_slot`), and a profile file that is not UTF-8 is an
`INVALID_MOCK_PROFILE` problem. `engine/real_sql.py` also checks the hook steps
for reachability, refuses a schema the emulator cannot hold
(`REAL_SQL_DDL_UNSUPPORTED`) and provides `RealSqlCaseRouter`.

`engine/build.py`'s `BuildOptions.count_targets` (2026-12-04) carries the
mocks whose call counts `run --record-expectations` records to the driver
(see [splicer](splicer.md), [report](report.md)).

2026-12-09 (bug hunt 1209): profile paths (ROWS FROM CSV, USE REAL FILE FROM) are relative to the profile `.cut` (`engine.profiles`, `model` base folder), its CSV rows are read after the profile is applied (`checks`, `csv_rows`), and its BEFORE-EACH USE REAL FILE / SQL reach the cases; a case's own USE REAL FILE wins over a BEFORE-EACH / BEFORE-ALL / profile MOCK of the file (`checks._drop_shared_mocks`).

CodeRabbit on PR 140 (2026-12-09): A BEFORE-EACH/BEFORE-ALL MOCK that a case's USE REAL FILE overrides is recorded in `MockTestSuite.overridden_defaults` and not refused as unmatched for that. A profile's USE REAL FILE / USE REAL SQL paths carry `anchor` (the profile folder) and are checked against it, not the suite folder.

CodeRabbit on PR 140, second review (2026-12-09): `_drop_shared_mocks` also drops shared case mocks named by the case's USE REAL FILE (`names`), so every overridden default is recorded.

CodeRabbit on PR 140, third review (2026-12-09): `_drop_shared_mocks` drops extra defaults by name only for file operations (`FILE_OP_CATEGORIES`): a `CALL "IN-FILE"` default stays.

## Real files: SORT work files and VB files (2026-12-09)

`engine.checks.expand_real_files` accepts an SD as a real file (the SORT,
RELEASE and RETURN run as written; see [analysis](analysis.md)), and marks
a sequential file declared `RECORD VARYING` / `RECORD CONTAINS m TO n`
(m below n, not LINE SEQUENTIAL) `FileLayout.variable` (`_is_variable`), so
its FROM data and snapshots go through GnuCOBOL's record headers
([splicer](splicer.md)).

2026-12-14 (CardDemo exercise): `src/lucille/mock/copybooks/system/` now also ships regenerated ASCII stand-ins for IBM MQ (`CMQV.cpy`, `CMQODV.cpy`, `CMQMDV.cpy`, `CMQGMOV.cpy`, `CMQPMOV.cpy`, `CMQTML.cpy`), generated from `lucille.cobol`'s `preprocess/system_copybooks/` via `python -m lucille.mock.project.system_copybooks`.

`engine.checks` (`_rebind_address_of`) passes `cics_sets=out.uses_cics_session`
to `rebindable_sites`, so a pointer an EXEC CICS `SET(...)` fills can be
re-addressed through ([analysis](analysis.md)).

CodeRabbit on PR 142 (2026-12-09): A real SORT's SD is blocked only by file-operation mocks of its name (`_SORT_FILE_CATEGORIES`); `MOCK CALL "SORT-FILE"` does not.

CodeRabbit round 3 on PR 142 (2026-12-10): An SD two SORTs share is made real only when every SORT of it can be.

2026-12-10 (bug hunt 1210): `engine/csv_rows.py` checks level-88 condition-name membership via `qualified_member` (matching `pictures.condition_names`, `splicer/driver.py`, and `report/record_rewrite.py`) so a level-88 sharing its leaf name with a non-88 data item resolves by qualification.

2026-12-12 (bug hunt 1212): a USE REAL SQL SEED row the DDL refuses is refused at check time (`REAL_SQL_SEED_REFUSED`) with the row, the table and Db2's SQLCODE, not a traceback.

2026-12-14 (PR 162 review): the MQ stand-ins `CMQGMOV`, `CMQMDV`, `CMQODV` and `CMQPMOV` now declare their named level-10 group over level-15 fields, as IBM's members do; regenerated here.

2026-12-14: `mock.agent` starts child commands through `core.selfexec.module_command` (works in the standalone binary).

2026-12-15 (M3b engine & mutation improvements): `engine/checks.py` adds `unsupported_real_features(checked, command)` gating `real_programs`, `uses_broker`, `uses_cics_session`, and `USE REAL FILE` (preserving `REAL_CALL_UNSUPPORTED` when only `real_programs` is set), threads `copybook_paths` into `check_call_contracts`, deduplicates shared `BEFORE-EACH`/`BEFORE-ALL` directive checks via `_CaseGate.checked_shared`, reuses a single `normalize_fixed_format`/`CobolLexer.tokenize()`/`cut_text` read, and caches splice plans (`boundaries`, `goto_exit_plans`, `terminator_plans`, `flow_mock_plans`, `flow_probe_plans`, `missing_branch_probes`) on `StaticCheckResult`. `engine/build.py` reuses cached `StaticCheckResult` plans via `_resolve_plans` (falling back when `None`) and threads exact line provenance via `splice_program_with_origins` / `transform_data_division_exec_with_origins`, exposing `InstrumentedProgram.source_with_line_origins()` and `source_location_map`. `engine/mainframe_export.py` delegates inline `*>` splitting to `lucille.mock._lines.split_inline_comment`. `mutation/runner.py` gates unsupported `USE REAL *` suites through `unsupported_real_features(checked, "mutate")` and reuses the baseline `StaticCheckResult` across fallback plain runs, `_equivalent_mutants`, and `_attach_zero_baseline_hints`.

2026-12-19 (Boilerplate fidelity guards): `engine/checks.py` refuses program symbols colliding with harness-injected `UT-*` names (`_check_harness_name_collisions` / `_harness_data_names` / `_harness_proc_names` -> `HARNESS_NAME_COLLISION`, including `UT-TESTSUITE-*`, `UT-RST-IDX`, `UT-TALLY-EDITED`, and `UT-ORDER-EDITED-1/2`), and warns when `PROCESS`/`CBL` compiler directives are stripped (`_warn_stripped_directives` -> `COMPILER_DIRECTIVES_STRIPPED`), when a call-frame driver rewrites `PROGRAM-ID ... IS INITIAL` to `IS RECURSIVE` (`PROGRAM_INITIAL_REWRITTEN_TO_RECURSIVE`), when a reachable `SET ADDRESS OF` on a folded `LINKAGE` item is redirected (`LINKAGE_REBIND_REDIRECTED`), and when a reachable mocked (non-`USE REAL FILE`, `_site_is_mocked`) mixed-form `SORT`/`MERGE` runs its procedure via plain `PERFORM` without sorting (`_mixed_sort_warnings` -> `MIXED_SORT_NOT_SORTED`). `engine/mainframe_export.py`'s `build_provenance_header` accepts `has_fd_records: bool = False` to document the z/OS unopened-FD `INITIALIZE` caveat in exported source.

