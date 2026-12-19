---
type: Test Suite
title: Testing
description: Unit vs. integration split, the Docker-availability skip guard, the fixtures/ corpus, and the worked GnuCOBOL examples (INVUPDT, ORDRPROC, CUSTINQ, RATERTE, CUSTPROG, CLAIMSEG, FLOWMOCK, TAXFILE, STATELKUP, REGNAVG, CPYPROC, plus the real-world/ and nist-cobol85/ example sets covered by their own READMEs).
tags: [testing, ci, examples, fixtures]
timestamp: 2026-12-06T00:30:00Z
---
# Overview

Two-tier split under `tests/mock/`:

| Tier | Path | What it exercises | Docker required? |
|------|------|--------------------|-------------------|
| Unit | `tests/mock/unit/` | DSL parser/generator, splicer, orchestrator, naming, refusal rules, SQLCA, sandbox, source maps, reporting -- all in-process, no compiler | No |
| Integration | `tests/mock/integration/` | Full pipeline: parse -> splice -> compile with real GnuCOBOL (in Docker) -> run -> assert exit code | Yes (skipped otherwise) |

`tests/mock/unit/test_proc_interrupted.py` (no compiler, POSIX): SIGINT
and SIGTERM to a process running `_run` or `_run_capped` kill the child it
started in its own session, and the process exits 128 + the signal (the process puts Python's Ctrl+C
handler back first: under pytest-xdist it inherits an ignored SIGINT). A child that is a zombie, or already reaped when its `/proc/<pid>/stat` is read (missing file or ESRCH), counts as gone (`_alive`).

`tests/mock/unit/test_app_reach.py` (no compiler): which jobs a change
reaches (a program, a copybook, a job, a change no job names, a change
to the run itself, whole-word names, PROGRAM-ID as a name, every writer
of a shared dataset, a library read whole), `map_application(only_jobs=)`
and `light=True` (no program parsed), `sharing_jobs`,
and `app diff` running only those jobs with `run_application` stubbed
(with and without an `app.toml`, `--all-jobs`, a given order kept, a
change nothing reaches running nothing), the answer-first text and the
hook's cut lists, both runs reading the inputs the recording generated.
`test_app_diff.py` adds the hook out of time naming the command to run.

Unit tests (`tests/mock/unit/`, 255 `test_*.py` files counting `refusal/` and
`terminators/`, against `tests/mock/integration/`'s 84; 4232 tests on 2026-11-24, no Docker) include `test_dsl_parser.py` / `test_dsl_parser_v2.py`,
`test_dsl_generator.py`, `test_injector.py`, `test_mock_surface.py` / `_v2.py`,
`test_orchestrator.py`, `refusal/` / `test_refusal_v2.py`, `test_dynamic_call.py`,
`test_dependencies.py` (`lu mock dependencies` and `generate --real-file`,
including that every example program's real-able files are exactly what
`--real-file` accepts), `test_dfhvalue_and_reporting.py` (`DFHVALUE(...)` CVDA expansion including
`VALUE` initializers and U+2028 literal preservation, and DETAIL-group
`USE BEFORE REPORTING` declaratives including omitted-`TYPE` implicit `DETAIL`
groups and section-direct `GENERATE`),
`test_cut_emitter_roundtrip.py` (`gen-fixtures --emit-test` `.cut` round-trip
and `OF`-qualified/subscripted `ROWS` + `DYNCALL` parsing via `dsl.parser.parse_cut`),
`test_phase1_truthful_data.py` (field-level semantic diffs for `COMP-3`/`COMP`/zoned/`LINE SEQUENTIAL`,
layout-aware EBCDIC/`COMP-3` conversion, PII warnings/masking (link bytes kept only between two real files), fail-honest `REDEFINES`/decode
refusals, key-preserving subsetting, auto mainframe-sign detection, scan-backed key-linked
`app init` inputs, `app.toml` `view` round-trip, and clock/date empty-output diagnostics; then
the review fixes: a text file of lines kept or masked line by line, the record key kept out of
the mask, `init --force` reading `view` and masking what an earlier init copied, native-signed
files rewritten when `mainframe` is auto-selected, subsetting through two parents and a chain,
no linked inputs against a real parent, `diff_specs` refusing variable layouts, and `DATE`
inside a text constant; and a second round: no unmasked copy without a layout, key-link
bytes kept by the mask, signs of masked and `REDEFINES`-view files, subsetting by lines and
around files it does not cut, a refused masked re-import, a view set after generated records,
and appended records of another layout; and a third round: the whole chain a file
the subset does not cut depends on, `init --force` keeping `signs = "mainframe"`, the mask
covering a field another `REDEFINES` view names as PII, and field specs restored on a step
rollback and dropped when IDCAMS stores a dataset; and a fourth: the digest init
records for each file it writes, a hand-changed file left alone by `init --force`,
an unmasked copy removed when its source is gone, kept files rewritten on a later
switch to mainframe signs, files of a set written all or none, and personal-data
values hidden in field diffs),
`test_phase2_broker_carve_cache.py` (COBOL<->Python runtime broker wire framing, routing,
recording/replay, live subprocess IPC + timeout, splicer broker codegen + hybrid precedence,
route-minimized `lu mock carve` `.cut` round-trip + `FROM CSV` spilling + `CHARACTERIZATION`
labels, compiled-binary cache LRU/eviction/`compile_source`/`clean --cache`, and
`affected --watch`),
`test_cli_clean.py` (journals kept unless `--all`, dry runs, every suite of a program, and the checkout root's own `.lucille/` files left alone),
`test_sqlca.py`, `test_sandbox.py`, `test_source_map.py`, `test_stub_writer.py`,
`test_naming.py`, `test_reset.py`, `test_report.py`, `test_driver.py`,
`test_docker_toolchain.py`, `test_cli_docker.py`, `test_smoke.py`,
`test_stub_expectations.py` (2026-08-04: the `*> STUB EXPECT` raw-text
scanner), `test_record_rewrite.py` (2026-08-04: matching a scan against a
recorded run, value rendering, `.cut` rewriting -- see
the 2026-08-04 record-expectations design note (removed); since 2026-12-16
also LOW-VALUES recorded only in a text field),
`test_generated_suite_checks.py` (2026-12-16: a generated RECEIVE MAP
mock fills only the fields the program reads; a recording run failing only
on demoted reach checks exits OK, unless its SUMMARY line is missing or a
FAIL belongs to no case),
`test_malformed_input.py` (2026-08-13: a standing, parametrized
"garbage input never surfaces an untyped exception" contract check for
`dsl.parser.parse_cut`/`report.results.parse_stdout`, distinct from the
many shape-specific tests already covering each parser elsewhere -- see
[log.md](log.md)'s 2026-08-13 entry), and
`test_mock_runner_regressions.py` (negative-zero `display_numeric_value`,
CSV `DECIMAL-POINT IS COMMA`, `_prepared` extra-sources reserved-word flags,
mixed `X`/`9` picture resets in `captures`/`reset`, `sqlca` splice-end delta,
and long `behaviour` event wrapping). The `_v2` files
track a second generation of the DSL/mock-surface grammar living alongside the
original -- both are still exercised, implying the surface is mid-migration
rather than the v1 files being dead weight.

**Parsing a COBOL program in a unit test.** Use `parse` from
`tests/cobol/_builders.py` (shared with the cobol tests; `.okf/cobol/tests.md`
"Writing tests"), not `parse_cobol` or a hand-built `CobolParser`. It
defaults to `COLLECT_ALL`; pass `recovery=FAIL_FAST` for what `parse_cobol`
did by default. Every unit and integration file follows this for source
text written in the test. The exception is `test_smoke.py`, which checks
that `parse_cobol` itself imports and runs. Source read from a sample file
may still go through `parse_cobol`.

**IDCAMS tests.** `test_idcams_vsam.py` runs `Idcams` over `FakeCatalog`, a
dict standing in for `idcams.Catalog` (a DD maps to one dataset name). What
depends on how a step codes its DDs (DUMMY, instream, a concatenation, a DD
the step does not code) goes through the real `runner._StepCatalog`, built
with `test_job_runner.py`'s `_job` and `_dd_2`; a whole job goes through
`run_job_stream`. The LISTCAT / PRINT / VERIFY condition codes (#438) are
covered all three ways, the `IF LASTCC NE 0 THEN DEFINE` idiom included.

`--trace` (2026-11-29): `test_job_runner.py` checks the flags a COBOL step's
`lu mock run` gets and `path.json` with a fake command (no compiler);
`integration/test_app.py` runs appflow with `trace_dir` on a real compiler
and reads the trace and coverage files back. `test_path_report.py` covers
the readable `path.md` (routes, a called program's paragraphs, a missing
trace file) and `test_source_view.py` the source pages (line states,
escaping, the index, a source that is gone) on hand-written traces.

Mainframe signs and real data (2026-11-29): `test_signs_and_real_data.py`
covers the sign rewrite on stand-in specs, a ZD key in both forms, the EBCDIC
conversion, `app init --data` on a one-job module, `[app] signs`, the
reader's record length (`records_of`) and REPRO asking for the target
cluster's length through a noting catalog. On a real compiler,
`integration/test_real_files_and_jobs.py` runs a job with `--signs mainframe`
over amounts written the mainframe's way and reads the output bytes back.

Whole-app fixes (2026-11-30): `test_app_run_fixes.py` covers, with no
compiler, the folders given to `app init`, the control member nearest the
root, the return code in a step's log, the PARM MOVEs and their place in the
step suite, alternate-index paths (IDCAMS, `base_of`, the carry file, the app
map's uses), INCLUDE / OMIT, symbol constants and edited OUTREC fields,
scenario records in mainframe signs (a fake `generate`), an EBCDIC file with
binary fields, whole statements and called-program pages in the source view,
and a called program's trace entries. On a real compiler,
`integration/test_real_files_and_jobs.py` runs a job whose program takes the
step's PARM, reads a KSDS through an alternate-index path and ends with
return code 4.

**Where a regression test goes.** A regression test lives in the test file
of the feature it exercises (`test_runner.py`, `test_dsl_parser.py`,
`test_injector.py`, `terminators/test_*.py`, ...), with its provenance -- the
issue number, or the bug hunt / audit date -- in a comment above the block
or in the test's docstring (`# Regression: bug hunt round 11.`). Don't
create date- or round-named test files (`test_bug_hunt_<date>.py`,
`test_nightly_<date>.py`, `test_<audit>_<date>.py`): nobody looking for a
feature's tests finds them, and the same goes for `test_issue_<number>_*.py`
files: the issue number goes in the test's name (`..._issue_258`) or its
docstring, not the file name. On 2026-11-24 (refactor T3) the 74 issue-numbered
and sweep files were folded into the feature files (new: `test_job_runner.py`,
`test_job_utilities.py`, `test_sql_whenever.py`, `test_chain_early_exit.py`,
`test_debugging_mode_lines.py`, `test_malformed_input.py`), and the PAYMAIN /
PAYCALC fixtures moved to `fixtures/payroll_load_module/`. On 2026-11-07 (tech-debt audit item 10,
the 2026-11-06 tech-debt-audit note (removed)) the 18 date/round-named unit files were
regrouped this way, and `generate --with-data`'s shared test helper moved to
`tests/mock/unit/_generate.py`. On 2026-11-09 the 12 date-named integration
files were renamed by feature the same way (whole files, since each covers
one feature; the provenance stays in each docstring).

`test_runner.py` drives the oracle runner with a fake lu mock (a small
script written to `tmp_path` that writes the files its flags name), so it
needs no toolchain. Its pack-containment cases (`test_suite_paths_and_commands_are_checked`,
`test_a_suite_entry_that_is_not_a_plain_name_is_refused`,
`test_a_job_name_that_is_not_a_plain_name_is_refused`, #443) check both the
reported `error` and that nothing was written outside the pack.

# Docker-availability skip pattern

Integration tests need a real GnuCOBOL compiler, which lu mock only ships
via a Docker image (`lucille-gnucobol`) -- there is deliberately no
GnuCOBOL install step in the old mocky-mock CI (the toolchain was
Docker-only there; `LUCILLE_MOCK_TOOLCHAIN=native` now runs a local GnuCOBOL).
Gating lives in one shared module:

```python
# tests/mock/integration/_docker.py
@functools.lru_cache(maxsize=1)
def docker_available() -> bool:
    if selected() == "native":       # auto's choice where GnuCOBOL works
        return gnucobol_home() is not None
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], ...).returncode == 0

requires_docker = pytest.mark.skipif(not docker_available(), reason="Docker daemon not reachable")
```

Every integration test file decorates its test functions with
`@requires_docker` (imported from `tests.integration._docker`). The check is
memoized per test process (`lru_cache(maxsize=1)`) so the `docker info`
subprocess only runs once no matter how many integration tests are collected.
This means:

- With native selected (`auto` on a machine with a GnuCOBOL), the tier runs
  against the GnuCOBOL `gnucobol_home()` finds, and skips without one. CI
  sets `LUCILLE_MOCK_TOOLCHAIN=docker` (`.github/workflows/ci.yml`) so the
  tier keeps running in the container, whose gcc the exact coverage pins
  are taken from.
- With Docker selected and no daemon, the entire integration tier
  reports as **skipped**, not failed -- a green run does not by itself prove
  the compile-and-run path works.
- `LUCILLE_REQUIRE_TOOLCHAIN=1` (anything but "", 0, false, no; ci.yml's test jobs set it, portability.yml does not)
  turns both guards into failures: `_docker._guard` returns
  `pytest.mark.usefixtures("missing_toolchain")` (the switch and `_guard` live in `_require.py`, which probes nothing on import) (or
  `missing_coverage_toolchain`) instead of the skip, and those fixtures in
  `tests/mock/integration/conftest.py` fail the test with what to install.
  `tests/mock/unit/test_toolchain_guard.py` pins the switch.
- On first use per machine, the `lucille-gnucobol` image is built
  on-demand (~1 min), which is why CI comments call out the extra latency on
  a cold cache.

# fixtures/ corpus

`tests/mock/integration/fixtures/` holds `.cbl`/`.cut` pairs used directly by the
integration tests (not the polished `examples/mock/` programs -- these are
narrower, purpose-built regression fixtures):

| Fixture | Exercises | Test file |
|---------|-----------|-----------|
| `dynamic_call.cbl` / `.cut` | Dynamic `CALL WS-PGM-NAME` (identifier-valued program name) matched by one bare-key `MOCK CALL` whose body branches on the runtime value -- previously blanket-refused as `DYNAMIC_CALL` | `test_dynamic_call_example.py` |
| `nested_boundaries.cbl` / `.cut` | Mock boundaries nested inside other control structures | `test_nested_boundaries.py` |
| `thru_boundaries.cbl` / `.cut` | `PERFORM ... THRU` range expansion in reachability analysis | `test_thru_boundaries.py` |
| `walking_skeleton.cbl` (no `.cut`) | Minimal smoke-test program for the CLI end to end | `test_walking_skeleton.py` |
| `copybook_example/` (`MAINPGM.cbl`, `MAINPGM.cut`, `copybooks/`) | `COPY` expansion feeding the mock surface / splicer | `test_copybook_expansion.py` |
| `record_expectations_example.cbl` / `.cut` | `run --record-expectations`: a `*> STUB EXPECT` comment becomes a real `EXPECT` after a real run, idempotent on a second pass (the golden re-run drift test), and a case excluded by `--case` is left untouched | `test_record_expectations.py` |

`test_cli.py` covers CLI argument handling generically (not tied to one fixture).

`tests/mock/fixtures/**/*.cut` (the unit-level fixtures) also feed
`tests/mock/unit/test_dsl_parse_error_golden.py` (2026-11-24, R5): each file
is parsed with every line deleted, duplicated, swapped with the next, or given
a trailing period, and the outcome (`ok` or the `CutParseError` message with
its line) must match `tests/mock/unit/dsl_parse_errors.golden`. It pins the
DSL parser's messages and line numbers across refactors; after an intended
change regenerate it with `LUCILLE_UPDATE_GOLDEN=1 pytest <that file>`.

Each fixture pair follows the same shape as the worked examples: a `.cbl`
program plus a `.cut` (lucille mock's own DSL file) that both declares `MOCK`
bodies for boundary statements and asserts outcomes with `EXPECT` / `VERIFY`.
The dynamic-call test additionally shows the pattern used to assert
*failure* modes: it round-trips the fixture's own `.cut` text, mutates one
literal (`EXPECT WS-TOTAL TO BE 5` -> `... 6`, or `WAS CALLED 3 TIMES` -> `...
2 TIMES`), writes it to `tmp_path`, and asserts `exit_code == 1` -- proving
the harness actually fails closed on a wrong expectation/verify count, not
just that the happy path returns 0.

# Worked examples (examples/)

Documented, runnable programs under `examples/mock/` -- these are polished
end-to-end demos (with READMEs), distinct from the terser
`tests/mock/integration/fixtures/` corpus, and are also driven by their own
integration tests. Beyond the eight hand-written ones below (INVUPDT,
ORDRPROC, CUSTINQ, RATERTE, CUSTPROG, CLAIMSEG, REGNAVG, FIXTUREDEMO),
`examples/mock/real-world/` (17 programs as of 2026-09-15:
ACCTMNT, ACCTPRG, ACHPROC, CHKCLR, CTRRPT, DEPTBMP, DEPTIMSM, DEPTMQC,
DEPTMQP, DORMACCT, EODPROC, FNDTXFR, GLRECON, INTCALC, LNRECOV, LOANPMT,
STMTGEN -- with its own README) and
`examples/mock/nist-cobol85/` (IC101A, IC116M, IC117M, OBIC1A) hold additional
examples driven from real corpora -- see their own READMEs for provenance
and what each demonstrates. As of 2026-10-05 all 17 real-world suites
pass (241 cases, 0 failing, GnuCOBOL 3.2): issue #150 refreshed the stale
`.cut` files -- DORMACCT/LOANPMT SQL keys rewritten to the program's own
quoted literals, ACCTMNT/INTCALC driven `PERFORM ... THRU` their exit
paragraph like the real call sites (a bare PERFORM reached `3000-FINALIZE`
through the GO TO), and CHKCLR's `FUNCTION CURRENT-DATE` business date
asserted as `NOT TO BE SPACES` rather than a fixed literal. Nothing in CI
runs these suites; re-check them by hand after a reachability or key
change. `examples/mock/flowmock/`, `examples/mock/taxfile/`,
`examples/mock/statelkup/` (flow-target mocks, `BEFORE-EACH`/`FILE-STATUS IS`,
`PROVIDER`), and `examples/mock/cpyproc/` (a PROCEDURE DIVISION copybook -- a
whole paragraph, not just data -- invoked via `PERFORM` and, in a second
test case, stubbed via `MOCK PARAGRAPH`) are documented by their own
READMEs only -- this concept's per-example write-up section below was
never extended to them; a pre-existing gap, not introduced here.

## INVUPDT (`examples/mock/invupdt/`)

Inventory updater touching **every** boundary category lu mock supports in
one program:

| Boundary | COBOL statement | Mock directive |
|----------|-----------------|-----------------|
| File open (2 files, 1 OPEN) | `OPEN INPUT INV-FILE OUTPUT RPT-FILE` | `MOCK OPEN INV-FILE` |
| Sequential read loop | `READ INV-FILE AT END ...` | `MOCK READ INV-FILE` (tally-driven EOF) |
| Report write | `WRITE RPT-REC` | `MOCK WRITE RPT-REC` |
| File close | `CLOSE INV-FILE RPT-FILE` | `MOCK CLOSE INV-FILE` |
| DB2 update | `EXEC SQL UPDATE INVENTORY ... END-EXEC` | `MOCK SQL "UPDATE INVENTORY"` |
| MQ notification | `CALL "MQPUT" USING MQ-COMPCODE` | `MOCK MQ "MQPUT"` |
| Operator input | `ACCEPT WS-CONFIRM` | `MOCK ACCEPT WS-CONFIRM` |

Notable design points the README calls out explicitly:

- **Tally-driven EOF**: the `READ` mock keeps its own tally field
  (`UT-READ-INV-FILE-TALLY`) to return two records, then signal end-of-file
  on the third call -- no real `INV.DAT` needed in the sandbox.
- **FD record areas without OPEN**: the `READ` mock `MOVE`s into `INV-QTY`
  (a FILE SECTION field) even though `INV-FILE` is never actually opened.
- **Static reachability still requires a mock for unreached code**: test
  case 2 hits EOF on the first read and so never executes the `WRITE`, but
  because `WRITE` is *statically* reachable it still needs a `MOCK WRITE` --
  verified via `VERIFY WRITE RPT-REC WAS PERFORMED NEVER`. This is a direct
  worked demonstration of reachability-driven refusal (see
  [analysis](analysis.md)): lu mock reasons about what a real GnuCOBOL
  compile could execute, not just what one test run happens to hit.
- **Error-path testing**: test case 2 forces `SQLCODE = -911` and asserts
  the program's failure branch actually runs.
- Also demonstrates `EXEC SQL INCLUDE SQLCA END-EXEC` replaced with a
  generated SQLCA so mock bodies can set `SQLCODE` directly (see
  [runtime](runtime.md) for the generated-SQLCA mechanism).

Run: `lu mock run examples/invupdt/INVUPDT.cbl --cut examples/invupdt/INVUPDT.cut`

## ORDRPROC (`examples/mock/ordrproc/`)

Minimal program calling an external `DISCRATE` subprogram for a discount
rate, then computing a net amount. Demonstrates static `CALL` mocking
plus `CAPTURE ARG <n> INTO <target>` — capturing the `ORD-AMOUNT` value
the program passes into `DISCRATE` and asserting it with an ordinary `EXPECT`.
The README frames it as the smallest possible teaching example: flip
`EXPECT WS-CAPTURED-AMOUNT TO BE 100.00` to a wrong value to see a FAIL, or run
`lu mock generate ORDRPROC.cbl` to see what auto-scaffolding produces from
a bare `.cbl` with no `.cut` at all.

Run: `lu mock run ORDRPROC.cbl --cut ORDRPROC.cut`

## CUSTINQ (`examples/mock/custinq/`)

The first `EXEC CICS` worked example -- closes the real-world-readiness
audit's Finding 5 row that CICS was "classified but never proven, no
example, absent from corpus".
A CICS customer-inquiry transaction: `EXEC CICS READ` looks up a customer,
a plain-COBOL paragraph flags a low balance, `EXEC CICS RETURN` ends the
transaction.

| Boundary | COBOL statement | Mock directive |
|----------|-----------------|-----------------|
| CICS file read | `EXEC CICS READ DATASET("CUSTFILE") ... END-EXEC` | `MOCK CICS "READ"` |
| CICS transaction return | `EXEC CICS RETURN END-EXEC` | `MOCK CICS "RETURN"` |

Notable design points the README calls out explicitly:

- **No CICS translator or runtime needed.** `EXEC CICS` blocks are spliced
  out entirely before compilation -- mocked ones become the test case's
  mock body, unmocked-but-reachable ones become a trap stub (same
  mechanism as `EXEC SQL`/`EXEC DLI`, see [splicer](splicer.md)). GnuCOBOL
  never sees a raw `EXEC CICS` block, so this compiles and runs in the
  plain `lucille-cobc` container.
- The last test case drives `0000-MAIN`, the program's real entry point,
  through its full `PERFORM` chain to `GOBACK` -- the terminator-
  neutralization feature (the 2026-07-08 goback-stop-run-support design note (removed))
  applied to a CICS program.

Run: `lu mock run examples/custinq/CUSTINQ.cbl --cut examples/custinq/CUSTINQ.cut`

## RATERTE (`examples/mock/raterte/`)

A business-flavored counterpart to the bare `tests/mock/integration/fixtures/dynamic_call.cbl`
regression fixture: an account-tier code drives which of three interest-rate
subprograms (`STDRATE`/`PRMRATE`/`VIPRATE`) gets called *dynamically*
(through an identifier, not a literal program name) -- the classic COBOL
dispatch-table pattern.

| Boundary | COBOL statement | Mock directive |
|----------|-----------------|-----------------|
| Dynamic subprogram call | `CALL WS-PGM-NAME USING WS-BALANCE WS-RATE` | `MOCK CALL WS-PGM-NAME` |

One bare-identifier `MOCK CALL WS-PGM-NAME` directive covers all three
routing targets; the mock body branches on `WS-PGM-NAME`'s own runtime
value to return a different rate per target, and the whole `CALL`
statement is spliced out so `STDRATE`/`PRMRATE`/`VIPRATE` never need to
exist as real subprograms. A fourth test case exercises the `EVALUATE`'s
`WHEN OTHER` fallback.

Run: `lu mock run examples/raterte/RATERTE.cbl --cut examples/raterte/RATERTE.cut`

## CUSTPROG (`examples/mock/custprog/`)

Elevates `tests/mock/integration/fixtures/sql_cursor_example/` (unchanged
COBOL/`.cut`, plus a README) into a documented example -- the two DSL
features it proves had no polished example before this: `MOCK SQL "..."
ROWS (...)` cursor-fetch sugar (a `FETCH`-loop's rows expressed as data,
with `SQLCODE` auto-set to 0 per row and 100 once exhausted) and a
DCLGEN-style `EXEC SQL INCLUDE <member>` (non-`SQLCA`) resolved via
`--copybook-path` into real WORKING-STORAGE host variables.

Run: `lu mock run examples/custprog/CUSTPROG.cbl --cut examples/custprog/CUSTPROG.cut --copybook-path examples/custprog/copybooks`

## CLAIMSEG (`examples/mock/claimseg/`)

The `MOCK DLI` counterpart to `examples/mock/custinq`'s CICS proof: a raw
`EXEC DLI GU`/`EXEC DLI ISRT` claim-retrieval-and-payment-insert program
(as opposed to `examples/mock/real-world/ACCTPRG`'s/`DEPTIMSM`'s `CALL
'CBLTDLI'` IMS idiom). `MockCategory.DLI` was classified since the v2
all-boundaries design but, before this example, proven only by unit tests
-- the same "classified but never proven" gap CICS had before CUSTINQ
closed it. Also repeats INVUPDT's static-reachability-driven-refusal
lesson: a test case that skips the `ISRT` branch at runtime still must
mock it, because it's statically reachable from the `PERFORM` target.

Run: `lu mock run examples/claimseg/CLAIMSEG.cbl --cut examples/claimseg/CLAIMSEG.cut`

## REGNAVG (`examples/mock/regnavg/`)

Proves four features that, before this example, were checked only by
unit/integration tests, never by a worked `examples/mock/` program: subscripted
`.cut` `MOVE`/`EXPECT` targets (`WS-MONTH-AMT(1, 1)` on a 2-D `OCCURS`
table, all three subscript forms `_SUBSCRIPTED_NAME` accepts), `REDEFINES`
data items (`WS-REGION-AVG-DISPLAY`/`WS-REGION-AVG-NUMERIC`, two siblings
aliasing one `PIC 9(5)V99` field -- the same shape as `test_reset.py`'s
regression fixture), `DIVIDE ... GIVING ... ROUNDED` (a real rounding case,
`151.10 / 3 = 50.3666...` must read back `50.37`, not the truncated
`50.36`), and `run --trace` (its README embeds a real captured trace).
Its three test cases double as a reset-correctness proof, deliberately
made load-bearing: the program is split into two paragraphs (one per
region) specifically so each case's own `PERFORM` target never touches
the *other* region's `WS-REGION-AVG` slot -- so when a case reads that
untouched slot back as zero, it's proof `WS-REGION-AVG-TABLE`'s single
`INITIALIZE` (a group with no `VALUE` clause, containing an
`OCCURS`-of-`REDEFINES-group`) actually reset it between cases, not an
artifact of that run's own arithmetic recomputing it to zero anyway. An
earlier single-paragraph draft (one loop over both regions) had exactly
that flaw -- caught in review, not by a failing test, since the flawed
version still passed -- and was restructured before committing. The
`DIVIDE` targets an *unsubscripted* scratch field, then `MOVE`s it into
the table cell, and `CALL "LOGALERT"` never takes the average as an
argument -- both are workarounds for lucille.cobol gaps confirmed against
the exact pinned commit (a subscripted `GIVING`/`CALL ... USING` operand
outside a `PERFORM VARYING` body), not stylistic choices. See
[log.md](log.md)'s 2026-07-21 entry for the full account, including a
stale-`lucille.cobol`-install detour and a second, easy-to-miss gotcha it
surfaced: the sibling checkout's `HEAD` had already raced two commits
past the pin, so an initial "fixed the environment, now it's clean" was
still verified against the wrong commit.

Run: `lu mock run examples/regnavg/REGNAVG.cbl --cut examples/regnavg/REGNAVG.cut`

## FIXTUREDEMO (`examples/mock/fixtures/`)

The odd one out among these eight: not hand-written, and not owned solely
by this repo. `FIXTUREDEMO.cbl` and `FIXTUREDEMO.bundle.json` (a
`FixtureBundle` JSON at a fixed seed, 42) are copied verbatim from the
sibling `Landparty/cobol-parser` repo's own `examples/mock/fixtures/` -- the
`gen-fixtures` program-scoped test-data initiative's Phase 9 worked
example, the cross-repo golden anchor proving the whole pipeline (program
-> bundle -> `.cut` -> green run) end to end with one small program that
touches all four boundary categories the initiative supports (`ACCEPT`,
`OPEN`/`READ`/`CLOSE`, `SQL`, `CALL`) with zero unresolved gaps -- unlike
`examples/mock/custprog/` above, which deliberately keeps one.

`FIXTUREDEMO.cut` is *generated* here, from that exact bundle
(`lu mock generate ... --fixtures FIXTUREDEMO.bundle.json`, deliberately
not `--with-data`, so this golden is pinned against a fixed JSON rather
than whatever lu cobol commit `pyproject.toml` happens to have pinned
at the moment a contributor re-runs the regeneration command), then
checked in as this repo's own golden. Three regression checks in
[`tests/mock/integration/test_fixturedemo_golden.py`](../../tests/mock/integration/test_fixturedemo_golden.py)
run Docker-free on every CI lane: the generated `.cut` is byte-identical
to the checked-in one, regeneration is deterministic (two independent
calls agree), and the checked-in `.cut` still passes `lu mock lint`. A
fourth, `@requires_docker`, proves the real run stays green.

If lucille cobol's own copy of `FIXTUREDEMO.cbl`/`FIXTUREDEMO.bundle.json`
changes, both files must be re-copied here and `FIXTUREDEMO.cut`
regenerated in the same change -- see either repo's own
`examples/mock/fixtures/README.md`.

Run: `lu mock run examples/fixtures/FIXTUREDEMO.cbl --cut examples/fixtures/FIXTUREDEMO.cut`

# Shipped skills

`tests/mock/unit/test_skill_commands.py` reads every `lu` line in a `bash`
block of every skill under `ai/skills/` and checks it against the real
command: the command path has to be a command of its own (its `--help` names
it; a word after a group such as `cobol analyze` has to be one of the
group's subcommands) and every flag on the line has to be in that help. It
exists because `cobol-test` told the assistant to run `lu cobol analyze
lint`, which is not a command (`lu cobol lint` is). Prose mentions and
tables are not covered; `tests/cobol/unit/test_cobol_analysis_skill.py`
covers the `cobol-analysis` question table.

# Gotchas

**A globally `uv tool install`-ed `lucille` on `PATH` goes stale silently.**
It is a separate, non-editable install (its own isolated venv) that does
**not** track local checkout changes -- unlike the workspace venv, where
`lucille` is an editable install. A worked example that fails against the
`PATH` binary but passes in-process from the checkout
(`from lucille.mock.cli.main import main; main([...])`) is a stale global
install, not a regression. Reinstall with
`uv tool install --from ./packages/lucille lu --force` (from the
repository root) before trusting a "some examples fail" result from that
binary. The VS Code extension resolves `lucille` from `PATH` by default, so
the same staleness breaks its Test Explorer results too.

lucille.cobol ships in the same distribution, so the old pin and sibling
checkout landmines (a stale `site-packages/cobolparser/` shadowing an
editable install, a pinned commit racing behind `HEAD`) are gone: the
checkout you run is the parser you test against. The history is in
[log.md](log.md).

**Two lucille.cobol parser landmines, found 2026-08-10 hunting for a
replacement `UNREACHED_INVOKE_CBL` fixture (audit finding F-0b, once
`INVOKE` itself stopped producing a `PARSE_WARNING` — see
[analysis](analysis.md)'s `PARSE_WARNING` row) — both flagged to
lu cobol separately, not fixed here, but worth knowing before picking
a stand-in "unsupported verb" line for a lu mock fixture:**
- A bare-identifier operand after several unsupported verbs (`EXHIBIT
  NAMED WS-X.`, `PURGE WS-X.`, and others tried) gets misparsed into a
  *spurious paragraph* named after that identifier, reparenting every
  statement after it — the same failure shape as the DIVIDE/`ROUNDED`
  entry above, different trigger. A quoted-literal operand (`TRANSFORM
  "x".`) avoids it; a bare identifier operand does not.
- A bare `RESUME.` (no operand) hangs lucille.cobol's parse indefinitely —
  confirmed via `timeout 8`. Never use it, even transiently, without a
  wrapping timeout.

# CI

`.github/workflows/ci.yml` runs its lint job, the test shards (the `mock`
job sets `LUCILLE_MOCK_TOOLCHAIN=docker`) and the coverage job on every push
to `main` and pull request; it can also be started by hand: Actions > CI >
Run workflow, or `gh workflow run ci.yml --ref <branch>`. Before pushing, run from `packages/lucille`: `ruff check . && ruff format --check .`,
`python tools/mypy_ratchet.py` and `pytest -n auto` (which includes
`tests/mock/integration`, the Docker or native GnuCOBOL tier; it skips
without a toolchain, so run it where one exists before merging splicer,
runtime or toolchain changes).

`tests/mock/unit` must pass on Windows and macOS too. The old mocky-mock CI
switched its cross-platform jobs off from 2026-08-15 to 2026-11-07, and four
Windows-only failures built up in that time (process-tree kill on timeout, a
CRLF-sensitive assertion, a socket error surfacing in place of an HTTP
status, a path separator in a generated `USE REAL FILE ... FROM`). Windows
cannot run the integration tier through Docker: its Docker Engine runs
Windows containers and cannot build the Linux image.

`tests/mock/unit/test_native_trace_cap.py` (#559) runs stub binaries that
write their trace as fast as they can: through the FIFO (POSIX only) the
head is kept, the writer is never cut off and keeps its exit status, a
short trace is kept whole, a looping one times out with its head, a head
that cannot be written (or closed) is named and the rest drained, a reader
that fails closes the pipe rather than block the binary, and the plain file
a binary writes once a failed reader removed the FIFO is stopped at
`TRACE_DISK_LIMIT` (patched small) and removed; the file-size watch (every
platform) stops the writer at its limit, lets a short file through and
still times out; without a FIFO (`_TRACE_FIFO` off, or `mkfifo` failing)
run_binary lets a long trace run to the end, cuts it back after a run or
a timeout, and stops the binary only at `TRACE_DISK_LIMIT` (patched small).
`tests/mock/integration/test_native_trace_cap.py` runs the same with a real
GnuCOBOL under the native toolchain (Linux; samuel has no cobc), as
`test_docker_trace_scratch.py` does for the container.

`tests/mock/unit/test_toolchain_cwd_lookup.py` plants `cobc`, `gcov`, `gdb` and
`gcc` (`.cmd` and `.exe` on Windows, scripts elsewhere) in the current folder
with `PATH` naming only an empty one, and checks that no toolchain lookup finds
them and the job log's `cobc --version` never runs them. Its premise only
bites on Windows, where `shutil.which` searches the current folder first.

`tests/mock/unit/test_native_toolchain.py` must pass on a machine with a
GnuCOBOL installed: the Windows installers set `COB_CC`, `COB_CFLAGS`,
`COB_LDFLAGS`, `COB_CONFIG_DIR`, `COB_COPY_DIR` (and some `COB_LIBRARY_PATH`)
for the whole user, and `_env` lets a variable already set win, so its
autouse fixture clears each one. The `COB_CC` cases (an unquoted path with a
space, the same with flags, a quoted one) call `_check_c_compiler` directly
and run on every platform; the fake-cobc ones are POSIX only.

# Enterprise program-type corpus (2026-09-15)

The corpus is lucille cobol's `tests/cobol/samples/enterprise/` (`*.cbl` +
`copybooks/`), read in place: the old copy under
tests/mock/fixtures/enterprise/ was removed (2026-11-24) and the other mock
tests that used it (`test_flow_probes`, `test_cics_eib` (#245),
`test_cli_generate_with_data`, `test_generator_mq_success_reply`) point there
too. `tests/mock/unit/test_enterprise_corpus.py` runs `lucille
mock generate` (in-process `cli.main.main`, no Docker) over every program and
asserts the outcome table `EXPECTED`: a scaffold with test cases, a
scaffold with none (no mockable boundary), or a refusal under exactly one
code. Adding a program type means adding it to the corpus and to that
table; the matrix is `design/cobol/enterprise-program-types.md`.

That corpus exercises what lucille cobol's 2026-09-15 release added (OO
units, DECLARATIVES modelling, the 6.x data clauses); every release the
>= 4.0.0 floor allows has it, so the module runs unconditionally.

# See Also

- [analysis](analysis.md) -- static reachability analysis that determines
  which boundary statements *must* be mocked (the INVUPDT `WRITE` case above
  is a direct consequence of this).
- [splicer](splicer.md) -- how `MOCK` bodies from the `.cut` DSL get spliced
  into the `.cbl` source before it's handed to GnuCOBOL.
- [runtime](runtime.md) -- generated SQLCA, tally fields, and other
  runtime-support scaffolding that mock bodies (like INVUPDT's `READ` tally
  and `SQLCODE` sets) depend on.

## IMS screens (`examples/mock/ims-screens/`, 2026-12-07)

Three IMS MPPs (ACCTINQ, ACCTDEP, ACCTUPD), MFS, PSBs, a DBD, a stage 1
`ACCTGEN.gen` and `accounts.screens` / `update.screens` (17 turns).
`tests/mock/integration/test_ims_screens_example.py` runs both compiled and a
wrong EXPECT. Unit tests with no compiler: `test_ims_session.py` (a stand-in
program over `ImsTask`: MID input, MOD output, switch, SPA, backout, PA1,
a failed call that commits nothing, a DB PCB with no SENSEG),
`test_dli_store.py` (DL/I calls and SSAs, PROCOPT, L by level, a DLET
through another PCB), `test_ims_chain.py` (`prepare_ims_session` problems
on a copy of the example; an EXEC CICS in an IMS program refused),
`test_ims_screen_script.py`, `test_dli_wire_splicer.py`; in defs,
`tests/defs/unit/test_mfs_messages.py` and `test_ims_gen.py`.

## Screens (`examples/mock/screens/`)

Two CICS programs (BANKSGN, BANKMENU), one mapset and `signon.screens`, the
scenario for `lu mock screens`. `tests/mock/integration/test_screens_example.py`
runs it compiled (passes; a wrong EXPECT fails and prints the screen; a
command the session does not emulate fails the scenario).
`tests/mock/unit/test_screens_command.py` runs the same engine with no
compiler: a stand-in toolchain whose `run_binary` sends the session what the
compiled programs would, so `ProgramBuilder`, `TaskExecutor` and `check_turns`
are covered wherever GnuCOBOL is missing, plus the command's exit codes and
text report. `tests/mock/unit/test_cics_wire_task.py` drives `CicsTask`
request by request (each emulated command, the journal's problems, operands
in pieces), `tests/mock/integration/test_screens_operands.py` (also: a short LENGTH of a
40,000-byte buffer passes, the whole buffer fails; `test_cics_wire_task.py` covers
the rollback count (a write, a file DELETE, a TD read and an ABEND's backout included), a COMMAREA never taken by a
program that issues no command, and the reply length cap) compiles a
program with a zero-padded numeric RIDFLD, a data name starting with a digit,
a DATESEP data item (dated the binaries' own day, 2026-01-15) and an ABEND under HANDLE ABEND, and `tests/mock/unit/test_screen_script.py` the `.screens` parser
and its error lines. Found running CardDemo (2026-12-05):
`test_cics_fset_fields.py` (RECEIVE MAP returns FSET fields and fields whose
attribute byte the program set), `test_mock_clock_agrees.py` (CICS, DB2 and
the binaries read one clock) and `test_cics_browse_from_end.py` (STARTBR with
HIGH-VALUES, then READPREV, reads the last record). The first also checks that
a dark field is blank on the rendered screen, that a map not on the screen
returns no INITIAL, that typed values are kept until the program sends the
field again (under the field that owns the key), that another mapset is
another screen and that CLEAR forgets the screen; the second that HIGH-VALUES
on an empty file is NOTFND. `test_screens_operands.py` pins the default clock.

## CICS exits in generated cases (#109)

`tests/mock/unit/test_cics_return_ends_arm.py`: `generate --scenarios branches`
on a program that returns early when EIBCALEN is 0 writes that arm as a case
of its own and one case per later branch (RETURN, RETURN with RESP, XCTL,
ABEND). `tests/mock/integration/test_cics_return_ends_arm.py` runs the
generated suite: 10 cases pass.

## Key mismatch warning and prefix keys (#110)

`tests/mock/unit/test_key_mismatch_prefix.py`: `generate --with-data` on a
program with a short and a long form of one CICS command prints no "boundary
key mismatch" warning; a longer bundle key a MOCK key prefixes is matched; a
key nothing answers (`FETCH C10` against `FETCH C1`, another command, a CALL)
still warns; a covered key whose fixture carries records, or a status the
covering MOCK does not return (SQLCODE 100 under a MOCK returning 0, or 0
under one returning 100), gets the "records or a status that are not used"
warning, compared scenario by scenario; the same status as the covering MOCK
gets none.

## Screens on `lu testdata` files

`tests/mock/unit/test_screen_testdata.py` (no compiler; also a self-linked
file is a problem, not a crash, and the folder's dataset and file names reach
the report as one plain line): a hand-written
`testdata.json`, a CSD and `build_session`: the file the CSD names is staged
and found by key, a FILE line keeps its own data, and each thing that makes
the folder a problem (EBCDIC, another version, no key, a file outside the
folder, bytes that are not whole records, two records with one key,
`--signs mainframe`, nothing served), and a FILE line keeping its dataset
for a second CICS file over the same DSNAME. Paths (2026-12-06): a path is
read from its base by the alternate key (`record_key` too), a path over a
file the folder lacks is not served, a key past the record is a problem, a
malformed `paths` entry is left out; `save_files` writes what a WRITE left
and updates the count, leaves the folder alone, refuses the folder itself and
a foreign folder; `--save-data` with no TESTDATA line and the command's
`_save_data` report lines. CodeRabbit on PR 120: a path and its base browse
apart, a DELETE through a path goes by the alternate key (DUPKEY for a
non-unique one), a saved folder with another file or a link is refused, a
linked file is saved under its manifest name, files the manifest does not
name are left out, a save cut short leaves no manifest, and an `OSError`
while saving keeps the report. Round 2: a manifest name with a folder part
is a problem, a save takes out a `.lu-save-` leftover, two datasets on one
linked file are staged apart, a keyless DELETE takes what its own CICS file
read, and an ABEND after a DELETE that said DUPKEY backs it out (recoverable file)
(`test_cics_wire_task.py`). Round 3: a folder holding only a README.md is
refused and kept, a finished save leaves no `.lu-saving` mark, a cut-short
one does. Round 4: two clusters from one file staged apart (and their
diverged save refused), reserved manifest names, an unserved nested name, a
save stopped before any file finished later, a keyless DELETE never taking a
record another CICS file deleted. Round 5: `files` not a list, reserved
names in another case, two layouts of one file saved with their own counts,
a failed scenario not saved. `tests/mock/integration/test_screens_testdata.py` runs `lu testdata
--encoding ascii` on a small checkout, then a compiled CICS program that
browses the file through the CSD's DSNAME and shows a zoned key, a packed
amount, a binary count and a signed zoned field: the screen holds the values
of the CSV beside the file.

`tests/mock/integration/test_screens_calls.py` (2026-12-06): a CICS program
CALLs a subprogram under PROGRAMS that CALLs CEEDAYS; the screen holds the
Lilian day of 2024-02-29 (161210) and message 2508 for 2023-02-29, and with
the subprogram's source gone the program is refused with the `MOCK CALL` fix.
`test_screens_command.py` covers `_unmocked_calls` / `_suite_text`;
`test_ambiguous_paragraph.py` a duplicated name whose bodies are only
EXIT / CONTINUE (not ambiguous) beside one that is, an inert name a GO TO, PERFORM or THRU names, or that opens a section a jump names (still ambiguous) and a case PERFORMing an inert duplicated name (refused); `test_screens_command.py` a callee linked from outside PROGRAMS (not copied) and one linked inside it (copied from the resolved target); `test_screens_calls.py` a CEEDAYS picture with MMM (2518, not 2520).

Shared paragraph names and same-line arms (2026-12-16):
`unit/test_shared_paragraph_names.py` pins `qualify_shared_paragraphs` (each
shared paragraph `X OF S`; PERFORM / THRU / GO TO / ALTER references resolved
by the COBOL rule; an ambiguous reference left bare) and the `.cut` spelling
(`PERFORM X IN S THRU Y OF S`, `MOCK` / `VERIFY PARAGRAPH X OF S`, a qualifier
refused on any other category). `test_ambiguous_paragraph.py` now checks each
section's body on its own (S2's AUDITLOG demanded only through S2) and keeps
the refusal for a name defined twice in one section;
`test_reachability_procedure_index.py` walks the cobol keys once normalized.
Review fixes (stacked on PR 208): `test_shared_paragraph_names.py` also pins a
second definition in one section staying a duplicate, computed GO TO / SORT /
MERGE / XML PARSE procedures resolved by their qualifiers, `section_name_hint`,
and the MOCK SECTION refusal for `X OF S` in the program or a case's PERFORM;
`test_flow_probes.py` pins the reach check keyed by the branch's own paragraph.
`unit/test_flow_probes.py` plans a split for an arm sharing its line with
its ELSE / WHEN / IF (`split_column`), refuses one behind a MOVE on that line,
and checks `_Splice._apply_splits` output (nested `ELSE IF` split right to
left, idempotent). Under GnuCOBOL `integration/test_flow_probes.py` runs
`fixtures/shared_paragraph.cut` (PERFORM, MOCK PARAGRAPH, VERIFY PARAGRAPH by
section, a branch key in one shared paragraph) and `fixtures/same_line_arms.cut`
(ELSE / THEN / WHEN arms counted from their shared lines, each taken and not).

LINK and backout (2026-12-06): `tests/mock/integration/test_screens_link.py`
compiles a caller that WRITEs a record to a `RECOVERY(BACKOUTONLY)` file and
LINKs to a program that changes the COMMAREA and rolls back (the screen shows
the changed text and NOTFND), or abends (the turn expects the abend, PROGRAMS
lists both). `unit/test_cics_wire_task.py` drives LINK with a fake runner
(COMMAREA cut to what was passed, nothing sent back, RETURN TRANSID /
COMMAREA INVREQ, PGMIDERR, a linked abend raising `TaskAbended` and backing
out, XCTL at a linked level) and backout through the CSD (file, TD read, TS
model prefix, a path over a recoverable base, RECOVERY(NONE) kept, RETURN
commits); `unit/test_cics_recovery.py` the CSD reading, the alternate index
order a backout restores, and queue copies.

## Retired command names

`doctor` and `collect` still run but `lu mock --help` lists neither (`lucille.cli.RETIRED` names `setup --check` and `suites --cases`): `unit/test_entry_point.py` expects the help to describe exactly `api.command_help()` (the six main commands) with the rest on its "More:" line, `unit/test_cli_friendliness.py` that the tool commands (fixtures, debug, journal, runner) are hidden yet still run and that every registered command has a line in `tests/cli/golden_commands.tsv` (the golden `--write` only finds the listed ones), `tests/cli/test_retired_commands.py` accepts a "More:" command as a replacement, `unit/test_cli_doctor.py` and `unit/test_cli_init.py` expect the `lu mock setup --check` wording, and `tests/cli/test_retired_commands.py` compares each old spelling with its replacement.

`tests/mock/unit/test_mainframe_export.py` pins that the export header names no `design/mock/` path.

`tests/mock/unit/test_phase3_stateful_emulators.py` covers `runtime/db2_sqlite.py`,
`USE REAL SQL` DSL/lint/splicer integration, `runtime/cics_session.py` (BMS/CSD
and multi-turn `CicsChainRunner`), `runtime/vsam_store.py` (KSDS + duplicate-key
AIX), and `jobstream/idcams.py` AIX/`BLDINDEX` validation without requiring Docker.

`tests/mock/unit/test_phase4_dialect_profiles_l4_schedulers.py` covers
`[mock.dialect]` flags and `dialect_risk` clearance, `USE PROFILE` expansion
and refusals, static CALL/SQL contract lint, assertion-quality summaries,
fail-closed utility emulation (`--allow-degraded`), offline L4 mainframe oracle
promotion, and pluggable scheduler importers (Control-M XML, CA-7, TWS/IWS)
without requiring Docker.

Three files hold the regressions from the fourth review of PR 86, none
needing a compiler: `tests/mock/unit/test_real_sql_review.py` (the DB2
emulator, the broker's limits, the by-name splice),
`test_real_sql_decimal_and_defaults.py` (fixed-point columns kept to scale
and precision, wide columns with large amounts (and the one-step-under-a-cent case binary64 cannot tell apart), a column named ROWID, 16-digit and 1e23 whole floats read back as written, quoted DDL defaults),
`test_real_sql_exact_arithmetic.py` (issue 102: arithmetic computed exactly in
SET clauses, predicates, cursors, `SUM` and `AVG`, random amounts on
`DECIMAL(15,2)`, the functions of `runtime/db2_exact.py`, and what
`rewrite_arithmetic` rewrites and leaves alone, deep nesting, integer text up to
the 64-bit range and numbers in text past a float's range and
aggregates at the edge of a float included; an underflowed zero stays a
decimal, and an exponent past `decimal`'s own limit is read), `test_emulators_review.py`
(CICS, VSAM browse position, IDCAMS paths, scheduler importers) and
`test_checks_review.py` (mock contracts, profile order, carve, binary cache,
L4 oracle, linked-record keys, overlay masking). `test_real_data_review.py` covers
what `app init` records about the files it writes (digests, sign-only rewrites,
views), masking again without `--data`, case variants, the all-or-nothing linked
set, a failed scan under `--subset`, CRLF text and the byte fallback of the field
diff.

`tests/mock/unit/test_generator_cics_sent.py` (what a generated online case
names: map fields, text, COMMAREA, next transaction, a count line per CICS
mock; the literal cap) and `tests/mock/integration/test_record_cics_screen.py`
(`init` on an online program records the checks and the suite passes on a
second run) cover the 2026-12-04 screen checks (and a count comment
between two PERFORMs, a long UNSTRING value); count comments are in
`test_stub_expectations.py` and `test_record_rewrite.py`.

`tests/mock/unit/test_entry_copies.py` (a generated online case sets the
field the program reads from its COMMAREA, EIBCALEN first, then copies the
record to DFHCOMMAREA; no copy when no COMMAREA is passed; an older bundle;
a copy that is not plain names and numbers) and
`tests/mock/integration/test_commarea_reaches_branch.py` (`init` keeps the
reach checks of the branches behind the COMMAREA) cover the 2026-12-04
COMMAREA fill. `test_exact_counts.py` has the case of a loop-end count on a
key called from several sites (CardDemo COCRDLIC).

CodeRabbit on PR 125 (round 1): a later CSD definition takes recovery
away, the most specific TSMODEL decides, trailing `+` of a prefix does not
count (`test_cics_recovery.py`); a TS queue a backout removes is read from
its start again, the caller keeps its channel after LINK, a linked program
ending without RETURN is a problem (`test_cics_wire_task.py`); a linked
RETURN sends no more than EIBCALEN (`test_cics_wire_splicer.py`).
Round 2 and 3: XPREFIX (upper-cased) and a redefined TSMODEL (`test_cics_recovery.py`); a
rollback puts a queue's read position back, an inner RETURN does not answer
for the program that LINKed (`test_cics_wire_task.py`). Round 4: an XPREFIX
character `upper` would double stays (`test_cics_recovery.py`); a backout
ends the browses of a file it puts back (`test_cics_wire_task.py`). Round 5:
a queue named with ß backs out, a refused write keeps no copy, a linked
program runs in its caller's task, a rollback puts back a read position set
before the first change (`test_cics_wire_task.py`); a linked RETURN is bounded
with no EIB too (`test_cics_wire_splicer.py`).

## Bug hunt regression tests (2026-12-07)

`tests/mock/unit/test_bug_hunt_1207.py` covers the CICS file options (GTEQ,
GENERIC, READ UPDATE, LENGERR, READPREV after READNEXT), MAPFAIL, commands
after RETURN, VARCHAR host variables, the empty `INSERT ... SELECT` and
`--record-expectations` on bytes it cannot record. `test_cics_wire_task.py`
now starts a new task after a RETURN or ABEND and reads with UPDATE before
a REWRITE. The review round adds a keyless DELETE of the held record after
a plain READ, qualified VARCHAR host variables, the closing `|` that keeps a
last VARCHAR's trailing blanks, LOW-VALUES leaving a stub to record, and
RIDFLD after a LENGERR on a browse. The second round adds holds on a record
another file deleted, a failed plain READ, DUPKEY with LENGTH, the received
VARCHAR length and packed bytes with control bytes; the third the cap on an
absent VARCHAR, KEYLENGTH(0) GTEQ and HIGH-VALUES in a text field (the
stale-hold test runs DELETE and REWRITE apart, each meeting the hold). None of this was run under GnuCOBOL in
the cloud.

## Bug hunt regression file

`tests/mock/unit/test_bug_hunt_1208.py` pins the DB2 emulator (durations,
-304, truncation indicator, functions, SYSDUMMY1, SET) and CICS (PGMIDERR,
LENGERR, skip-sequential READNEXT, DELETE GENERIC) fixes without GnuCOBOL,
and the review's cases (DECIMAL -406, infinity, qualified DIGITS, spaced
function durations, 88 children, DELETE GENERIC keeping a browse).

`tests/mock/unit/test_bug_hunt_1208.py` also pins qualified VARCHAR rooms (layout, splice and engine) from the third review of PR 138.

2026-12-09: the bug hunt 1209 repros are in `tests/mock/fixtures/bug_hunt_1209/` (batch findings 01-11 and the screens scenarios); unit tests in `tests/mock/unit/test_bug_hunt_1209.py` and `test_bug_hunt_1209_screens.py`, GnuCOBOL runs in `tests/mock/integration/test_bug_hunt_1209.py`. The dsl parse-error golden grew with the new fixtures.

2026-12-09 (bug hunt 1209): `tests/mock/unit/test_bug_hunt_1209.py::test_docker_compile_passes_the_mock_dialect` checks the container cobc command carries the `[mock.dialect]` flags (the DL/SQ2 integration repros failed in CI's Docker run without them).

CodeRabbit on PR 140 (2026-12-09): Regression tests for the CodeRabbit review of PR 140: tests/mock/unit/test_bug_hunt_1209{,_app_diff,_screens}.py; the integration repro now asserts exit codes (hunt.screens exits 1 by design: unknown map) and runs the generated INVALID KEY suite.

CodeRabbit on PR 140, second review (2026-12-09): Second-review regression tests are in tests/mock/unit/test_bug_hunt_1209{,_app_diff,_screens}.py.

CodeRabbit on PR 140, third review (2026-12-09): Third-review regression tests are in tests/mock/unit/test_bug_hunt_1209.py.

## Second 2026-12-09 bug hunt regressions

`tests/mock/unit/test_bug_hunt_1209b.py` (no compiler: LIKE, blank padding,
EBCDIC expressions, INSERT host structures, VB record helpers, state stubs,
GNP end reply, wrapper argument order) and
`tests/mock/integration/test_bug_hunt_1209b.py` (the hunt's repros from
`tests/mock/fixtures/bug_hunt_1209b/`, compiled: real SQL, real SORT, VB
files, generated DL/I and wrapper suites, GDG `(0)` after `(+1)`). Cases
whose expectation was itself wrong (an UPPER tie in ORDER BY, two EBCDIC
counts) were left out of the fixtures.

`tests/mock/fixtures/bug_hunt_1209b/screens/` holds the hunt's CICS
scenarios (MDT after DATAONLY, channels, RESP2, no-ERASE, READ SET,
JUSTIFY), run by `test_screens_repro_passes`; the turns about name case
were left out (not confirmed on real CICS).

Second 2026-12-09 install/CLI bug hunt: tests/mock/unit/test_bug_hunt_1209b.py also covers app diff and control-member ties.

CodeRabbit on PR 142 (2026-12-09): `tests/mock/unit/test_bug_hunt_1209b_review.py` covers the mock review points; the S4 padded LIKE case now expects 0, as Db2 answers (golden regenerated).

CodeRabbit round 3 on PR 142 (2026-12-10): test_bug_hunt_1207 finds the request DISPLAY by name (the overflow message is a DISPLAY too); test_bug_hunt_1209b_review adds the round-3 cases.

2026-12-10 (bug hunt 1210): `tests/mock/unit/test_bug_hunt_1210_mock.py` adds 25 unit regression tests covering the 18 fixes across `runtime/` (`db2_sqlite`, `db2_functions`, `dli_store`, `cics_session`), `splicer/` (`cics_wire`, `sqlca`, `captures`, `driver`, `headers`, `insertion`, `real_files`), `analysis/` (`cics_resp`, `mock_contracts`), `dsl/` (`fixture_bundle`, `screen_script`), and `report/` (`record_rewrite`).

2026-12-12 (bug hunt 1212): `tests/mock/unit/test_bug_hunt_1212.py` covers the nine findings; older tests now expect CHAR columns back blank-padded.

2026-12-12 (bug hunt 1212): `lu cobol` now finds an `.inc` copybook itself, so the copybook-alias tests that need a member it cannot find use `.txt`.

2026-12-13: `tests/mock/unit/test_bug_hunt_1212.py` also holds the PR 152 review regressions (VSAM raw and generic keys, AVG, USA times, seeds, SQLSTATEs, DL/I binary keys and L, EXIT PARAGRAPH ranges, HAVING/OVER).

2026-12-13 (PR 152 review, third round): `tests/mock/unit/test_bug_hunt_1212.py` adds SQLSTATE 22003/22001 through the broker, DL/I raw identity and AIX unload order.

2026-12-13 (PR 152 review, fourth round): `test_bug_hunt_1212` covers raw generic prefixes, AIX staging order, JSON null/object seeds, value-free seed errors and AVG through aliases.

2026-12-13 (bug hunt 1213): `tests/mock/unit/test_bug_hunt_1213.py` covers the findings; the exact-arithmetic tests expect divide by zero to be an error (-802), not NULL.

CodeRabbit on PR 154 (2026-12-13): `tests/mock/integration/test_link_commarea_length.py` (LINK LENGTH(3) keeps the caller's bytes past 3, under GnuCOBOL); a unit test that a rollback ends a REQID browse; CAST(TRUNCATE(...)) and binary-key order cases in `tests/mock/unit/test_bug_hunt_1213.py`.

CodeRabbit round 2 on PR 154 (2026-12-13): `tests/mock/unit/test_bug_hunt_1213.py` covers 25 nested CASTs.

CodeRabbit round 3 on PR 154 (2026-12-13): `tests/mock/integration/test_link_commarea_length.py` also runs LINK into a reference-modified COMMAREA.

CodeRabbit round 5 on PR 154 (2026-12-13): `test_link_commarea_length.py` also links into a 40,000-byte reference-modified COMMAREA.

2026-12-13 (PR 155, CodeRabbit's last review of PR 152): `test_bug_hunt_1212` covers AVG across two schemas and DL/I siblings tied in EBCDIC order.

2026-12-14 (CardDemo exercise): added unit regressions in `test_call_frame.py` and `test_mock_audit_fixes.py` (`mark_recursive` rewriting `IS INITIAL` to `IS RECURSIVE` and `comment_out_redundant_periods`), `test_assertion_labels.py` (inline trailing `*> INTENT:` / `*> CHARACTERIZATION:` labels and precedence), `test_branch_coverage.py` (`UT-ORIGINAL-ENTRY` hit attribution), `test_system_copybooks.py` (six IBM MQ stand-in copybooks), and `test_generator_at_end_lifting.py` (`FILE STATUS`-only `READ` EOF placeholder).

2026-12-14 (PR 162 review): `tests/mock/unit/test_pr162_review.py` covers INITIAL inside a program name (hyphenated or quoted), a `*>` in a literal before a period, a random keyed READ's placeholder, recording before an inline-labelled assertion, and the MQ stand-ins' named groups.

2026-12-14 (PR 162 review, round 2): `test_pr162_review.py` also covers a REPLACE/COPY directive before a standalone period. Round 3: a quoted PROGRAM-ID name holding `*>` (`"A*>B" IS INITIAL`).

2026-12-14 (CodeRabbit): `test_pr162_review.py` covers a standalone period kept while a REPLACE rule is in effect, and removed again after `REPLACE OFF`.

## E2E Improvements Suite (`tests/mock/e2e_improvements/`)

Opaque-box 4-tier E2E test suite covering all 53 mock-subsystem improvements (F01–F53) without requiring a local `cobc` binary or Docker daemon (driving real POSIX `sh -c`, real Python subprocesses, SQLite/VSAM/CICS/IMS/broker instances, ephemeral `ThreadingHTTPServer` ports, CLI entry points, and real `python -m lucille mcp --tools none` JSON-RPC stdio):

- Shared fixtures & helpers: `tests/mock/e2e_improvements/conftest.py` (autouse binary-cache, alias-staging, and env isolation; COBOL/CUT, POSIX traced-run, CICS/IMS wire, HTTP server, fake-toolchain, and MCP stdio helpers).
- Tier 1 (isolated feature coverage across F01–F53): `tests/mock/e2e_improvements/test_tier1_m1_runtime.py`, `tests/mock/e2e_improvements/test_tier1_m2_emulators.py`, `tests/mock/e2e_improvements/test_tier1_m3_pipeline_dsl.py`, `tests/mock/e2e_improvements/test_tier1_m4_arch_report_web_cli.py`, and `tests/mock/e2e_improvements/test_tier1_m5_m6_jobstream_mcp.py`.
- Tier 2 (boundary, malformed-input, concurrency, and error cases): `tests/mock/e2e_improvements/test_tier2_m1_boundaries.py` and `tests/mock/e2e_improvements/test_tier2_full_boundaries.py`.
- Tier 3 (cross-feature pairwise combinations): `tests/mock/e2e_improvements/test_tier3_combinations.py`.
- Tier 4 (multi-feature real-world end-to-end workflows): `tests/mock/e2e_improvements/test_tier4_workflows.py`.


## Engine stand-ins and request defaults (2026-12-15)

Job steps, `lu mock app` and `lu mock datasets` take a `SuiteEngine`
(`engine/suite_engine.py`) instead of the command line. Tests written
against the old interface, a callable taking an argv (`["generate", ...]`,
`["run", ..., "--json-report", PATH]`) that fakes what a run writes, hand
`tests/mock/argv_engine.py`'s `ArgvEngine(command)`: it turns each request
back into that argv, reads the run's report from `report.json` beside the
`.cut` (where a step's report always was, so a fake's `out/` files land in
the step folder), and makes each case's `returnCode` its
`TestResult.return_code`. A test that wants the real thing passes
`engine.suite_engine.ENGINE`.

`report.test_report` runs `--execute` / `--mutate` through `_run_step`
and `_mutate_step` (in process); `tests/mock/unit/test_test_report.py`
patches those two, not a command-line runner, to prove a saved result is
reused or a `--rerun` runs again.

`tests/mock/unit/test_engine_requests.py` holds `RunSuiteRequest` and
`GenerateSuiteRequest` to the `run` and `generate` parsers: every flag has a
field of the same name and default. `tests/mock/unit/test_layering.py`'s
`KNOWN_CYCLES` is empty, and `test_report_modules_are_all_layered` checks
that `.importlinter` names every `report` module.

## Utility statements and GDG generations (2026-12-15)

`tests/mock/unit/test_m5_sort_tasks_and_gdg.py` covers the DFSORT key
formats, SUM FIELDS=NONE, INREC, OUTFIL, JOINKEYS, IEBGENER `RECORD FIELD=`
and `jobstream.gdg` directly, gaps included. Tests that used a now-emulated
statement as their example of a gap moved to one that still is: `INCLUDE
COND=(1,1,AQ,...)` (not PD), IEBGENER `LABELS` (not `GENERATE`). Tests that
build a `JobRun` with `object.__new__` set `gdg` and `gdg_previous_unsplit`
too.
The same file covers the carve: an event tagged with its loop pass goes to
that pass's route alone (and is not reported as shared), and `entry_thru`
finds a paragraph that only a copybook defines when given copybook paths.

## MCP tools and agent hardening (2026-12-15)

`tests/mock/unit/test_mcp_server.py::TestMoreTools` pins the argv of the
eleven tools added beside the first seven and of the new runner flags,
the refusal of `-`-prefixed values before any child starts, a root file
named like a flag going as `./-x`, and the child's scrubbed environment and
`errors="replace"` decoding. `tests/mcp/test_mock_server.py` checks the
read-only set and the `signs` enum over an in-memory session;
`tests/mcp/golden_tools_list.json` now pins the mock tools too.

The e2e spec `tests/mock/e2e_improvements/` passes in full (120) as of
2026-12-15. Its `test_f36` expectation was wrong, not the store: in code
page 037 `B` (X'C2') sorts before `0` (X'F0'), so `AB0001` reads before
`A00001`. The mock coverage floor is 88 (90.6% measured on `tests/mock`
alone without GnuCOBOL).
`test_exact_line_map_starts_a_span_right_after_another_replacement` (same
file) pins the exact coverage line map for two replaced statements back to
back and a rewritten `UNTIL`.
`test_sql_contract_reads_no_column_out_of_a_function_or_format` pins the
SQL column-reference fix (`COUNT(*)`, `SUM(BAL)`, `CHAR(..., ISO)`).

2026-12-14: `tests/mock/unit/test_bug_hunt_1214.py` covers the bug hunt's mock fixes; `test_bug_hunt_1208` expects DECIMAL results with their scale (`5.00`).

CodeRabbit on PR 192 (2026-12-15): `tests/mock/unit/test_bug_hunt_1214.py` gained a section for the review's real SQL and sandbox fixes.

CodeRabbit on PR 192, follow-up (2026-12-15): `test_real_sql_implicitly_renamed_derived_column_stays_exact` covers a derived-table column renamed without AS.

2026-12-15: tests/mock/unit/test_bug_hunt_1214.py covers a second literal after `=` and a derived column named like a DATE column (CodeRabbit on PR 192).

2026-12-15 (PR 192 review, round 3): test_bug_hunt_1214.py fetches DECIMAL items through an ordered cursor (2.00 then 10.00) and through a WHERE on a literal holding DISTINCT.

2026-12-15 (PR 192 review, round 4): test_bug_hunt_1214.py covers a plain `SELECT D` in a derived table and a nested CTE column list.

2026-12-15 (PR 195 review): test_bug_hunt_1214.py covers a CTE that keeps the physical D.

2026-12-15 (PR 195 review 2): test_bug_hunt_1214.py covers CTEs with delimited names holding commas, blanks and dots.

2026-12-15 (PR 195 review 3): test_bug_hunt_1214.py covers a CTE renaming C to D with a predicate on T.D inside its body and on R.D outside.

2026-12-15 (PR 195 review 4): test_bug_hunt_1214.py covers a CTE select item qualified by a delimited name "FROM".

2026-12-15 (PR 195 review 5): `test_real_sql_cte_scopes_keep_each_columns_own_type` covers two CTEs naming D, a nested CTE and a delimited "D.D".

2026-12-15 (PR 195 review 6): the CTE scope test adds a sibling body reading a renamed D and an outer body reading T.D beside a nested CTE.

2026-12-15 (PR 195 review 7): the CTE scope test adds a select-list comma naming a CTE (C), which is not a read of it.

## GnuCOBOL download tests (2026-12-16)

`tests/mock/unit/test_gnucobol_download.py` pins that Linux x64, Linux
arm64 and every Windows map to an `ASSETS` entry
(`test_linux_and_windows_machines_each_have_a_tree`).
`tests/mock/unit/test_install_guide.py` checks that a machine with a
downloadable tree is told `run lu mock setup` (`gnucobol_download.setup_hint`
/ `download_hint`) in the missing-compiler error, with gcc named on Linux
only, while `install_guide.install_hint(<platform>)` keeps the per-platform
text. The trees themselves are checked by
`scripts/mock/gnucobol/smoke-test.sh` in `gnucobol-trees.yml`, not by pytest.
`test_fetch_refuses_a_body_over_the_limit` and
`test_fetch_refuses_a_long_content_length_before_reading` pin `_fetch`'s
size cap (`MAX_DOWNLOAD_BYTES`). In `test_native_toolchain.py`,
`test_auto_keeps_docker_when_the_tree_could_not_compile` pins that `auto`
stays on Docker when the tree has no C compiler on PATH, and
`test_c_compiler_on_path_reads_cob_cc` that `COB_CC` names the compiler
(Windows always counts: its tree carries gcc). The module's autouse fixture
sets `toolchain._c_compiler_on_path` to True, so other `auto` tests do not
depend on the machine's gcc.

2026-12-17 (bug hunt 1217): `tests/mock/unit/test_bug_hunt_1217.py` covers VSAM `READ PREVIOUS` before the first record (`AT END` / status `10`), CICS `RECEIVE MAP` unknown map/mapset `INVREQ` (`UNKNOWN MAP`, exact explicit `MAPSET` lookup, wire journal problem), DB2 scalar datetime SQLCODE `-181` / SQLSTATE `22007` on invalid ISO dates, comment-aware `_strip_sql_comments` preserving double-quoted identifiers, `DIGITS` precision/scale for decimal literals (up to 31 digits), `CAST`, `DECIMAL`, and nested calls, and CRLF line-sequential framing/splitting (`utilities` and `real_data`).

## Boilerplate fidelity tests (2026-12-19)

`tests/mock/unit/test_boilerplate_fidelity.py` covers every boilerplate
semantics guard: call-frame `LOCAL-STORAGE` refusal and `IS INITIAL` warning,
widened `LINKAGE` pointer rebinding + `LINKAGE_REBIND_REDIRECTED` warnings,
dynamic CICS `HANDLE CONDITION` / `HANDLE AID` fail-closed refusals,
`01 FILLER` nested `OCCURS` loop reset (`UT-RST-IDX`) and `BEFORE-ALL`
snapshot refusal, wider top-level `REDEFINES` reset/snapshot ordering,
`READ ... INTO` EOF guarding via `UT-MOCK-STATUS`, `HARNESS_NAME_COLLISION`,
`COMPILER_DIRECTIVES_STRIPPED`, `MIXED_SORT_NOT_SORTED`, big-endian `COMP`
`SQLCA` fields, and the `export` `FD` reset caveat. `test_reset.py` also pins
the `01 FILLER` nested `OCCURS` loop reset and snapshot refusal.

