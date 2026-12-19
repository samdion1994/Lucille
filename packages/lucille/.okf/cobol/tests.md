---
type: Reference
title: Tests
description: Test suite layout (tests/ directories, corpora, conftest fixtures), pytest markers and their per-directory enforcement, the 90% coverage floor and why it is measured on pure Python, the CI jobs in .github/workflows/ci.yml (every push to main and pull request), and the conventions a new test must follow.
tags: [tests, pytest, coverage, fixtures, markers]
timestamp: 2026-12-05T16:00:00Z
---

# Tests

The suite lives under `tests/cobol/` and runs with plain pytest: **~17,580 tests
collected from 833 `test_*.py` files** (`python -m pytest tests/cobol
--collect-only -q --no-cov`, 2026-11-24). Configuration is `[tool.pytest.ini_options]` in
`pyproject.toml` (`testpaths = ["tests"]`, `--strict-markers`, coverage on by
default with a global **92% floor** and a 90% floor for cobol, branch coverage enabled). Four shared fixtures
(`parser`, `samples_dir`, `cobol_program`, `parse_source`) come from
`tests/cobol/conftest.py`; four markers
(`integration`, `slow`, `contract`, `io`), three of them applied structurally
by per-directory `conftest.py` files.

Getting started: `uv sync --all-packages` at the repository root, then, from
`packages/lucille`, `python -m pytest tests/cobol/unit/test_lexer.py --no-cov`
for a single file (`--no-cov`, because a subset always fails the floor), or
`python -m pytest -n auto` for the whole suite with coverage (`pytest-xdist`
is in the dev dependency group). The library is
pure Python, so coverage sees every line.

Where to put a new test: `tests/cobol/unit/` (one component; analyzers under
`unit/analysis/`, CLI under `unit/cli/`, record encoding/decoding under
`unit/generators/data/`), `tests/cobol/regression/` (a pinned bug fix, usually
named for the issue or finding), `tests/cobol/integration/` (end-to-end over a
corpus), `tests/cobol/contracts/` (public API shapes other repos depend on). Before
writing one, read [Writing tests](#writing-tests): fixed-format fixtures have
a column-72 trap, and several registries are pinned by self-maintaining tests.

`unit/cli/test_retired_verbs.py` pins the verbs `lu cobol` hides because another verb covers them (`verbs.RETIRED`, equal to the cobol part of `lucille.cli.RETIRED`) and the mode flags (`verbs.mode_argv`); `tests/cli/test_retired_commands.py` runs each old spelling against its replacement through `lu`.

## Contents

- [Directory Layout](#directory-layout)
- [pytest Markers](#pytest-markers) (incl. per-directory enforcement)
- [Shared Fixtures](#shared-fixtures-testscobolconftestpy)
- [Running Tests](#running-tests)
- [Example Corpora](#example-corpora)
- [Enterprise program-type corpus](#enterprise-program-type-corpus)
- [Writing tests](#writing-tests) -- conventions and traps
- [Where behaviour is pinned](#where-behaviour-is-pinned) -- notable test files by area
- [Coverage Requirement Detail](#coverage-requirement-detail)
- [CI/CD](#cicd)
- [Nested statement bodies guard](#nested-statement-bodies-guard)
- [OKF guards](#okf-guards)
- [See also](#see-also)

## Directory Layout

File counts are `test_*.py` files, recursive, as of 2026-10-17.

```
tests/
  conftest.py                  # shared fixtures: parser(), samples_dir(), cobol_program(), parse_source()
  _builders.py                 # program() / parse(): build and parse a test program (see Writing tests)
  test_builders.py             # program() / parse() themselves: header layout, verbatim fragments, parity with parse_cobol
  test_all_samples.py          # smoke-tests every tests/samples/*.cbl program
  test_okf_staleness_map.py    # OKF_MAP guard (see "OKF guards")
  test_okf_claims.py           # OKF content guard: the docs' claims vs the code
  test_readme_examples.py      # every README command / Python API example, run as written (slow)
  test_bug_hunt_1210_analysis.py  # 2026-12-10 COBOL analysis & generator bug-hunt regression tests
  unit/                        # 304 files: individual components (204 directly in unit/)
    test_scan_speed.py               # the speed changes keep results: lineage from a shared ProgramContext equals a bare one, each fact built once; the facts cache's held, reopened and batched connections (a failed batch commit rolls back); `store_reports` and `--store-only` failures (a scan with a failed lineage analyzer is stored for its other reports but not counted as held, so a re-run fails again), a damaged stored report computed again
    test_parser_fuzz.py              # seeded random procedure divisions: both error-recovery modes return, errors point at a line of the input (or just past its end), a COLLECT_ALL AST serializes to JSON
    test_copybook_data_generator.py  # copybook -> CSV: flattening, categories, value constraints, options, dataset surface, TestFloatValueClauses (#551)
    test_program_layout_index.py     # ProgramLayoutIndex: FD/record resolution, FD-vs-SD tagging, FileFacts, name resolution, qualified level-88 names (resolve/condition_values/gen-fixtures arms, #272), record_named(), multi-program units, from_file errors (see generators.md)
    program_fixtures/                # ProgramFixtureGenerator (test_bundles, test_expectations, test_callees_and_failure_paths, test_records; shared helpers in _helpers.py): bundle assembly, CALL-argument fixtures (IN/OUT/BIDIRECTIONAL notes), SQL fixtures, determinism, write_csv_dir (csv-dir <-> JSON round trip, one directory per scenario, distinct CSVs on a forced name collision); TestScenarioModes (witness pinning incl. compound SEARCH WHEN #348, empty-input, boundary min-max, scenario_coverage); TestTier1CallCountExpectations / TestTier2FieldEqualsExpectations; TestTargetedArmsAreVerified (#244); TestFailurePathExpectations (#318); TestCallCountFollowsControlFlow (#363); TestMultipleRecordsUnderOneFd (#364); TestArmsOnTwoRecordsOfOneFd; TestFillerOwningConditionName; TestCallFixtureSameNamedFields (#365); TestKeyedReadReturnsTheKeyAskedFor (#322); TestFloatFieldArms (#551); TestFieldEqualsAfterARunEndingArm (#591) (see generators.md)
    test_scenario_planner.py         # ScenarioPlanner: THEN/ELSE targeting, disjoint-field merging, unsatisfiable arms, fixed families (empty-input/error-status/boundary-values), exact coverage accounting, TestScenarioNamesAreUnique (#267) (see generators.md)
    test_extended_verb_parsers.py    # 2026-09-02 statement-coverage audit: every Report Writer / Communication / legacy / COBOL 2002 verb -> node, operands, no warnings; UNSUPPORTED_VERBS == {EXECUTE, GOTO, RECOVER}; every STATEMENT_KEYWORDS verb dispatches (see parser.md)
    test_function_id.py              # FUNCTION-ID units (IBM 6.4 user-defined functions): unit_kind/external_name, END FUNCTION, REPOSITORY entries, function_references, codebase `function` edges, FUNCTION call_example
    analysis/                  # 51 files: every analyzer
      test_reference_check.py  # ReferenceChecker: every rule (missing-copybook, undefined-name, call-interface, unresolved-call, jcl-error, missing-proc, unknown-program, missing-dd), system programs left out, new_since by line-free fingerprint
      test_call_interface.py   # CallInterfaceChecker / call-check: count, passing mode, length (short=error, long=info), usage, RETURNING, argument shapes, dynamic/ENTRY/nested targets, CLI exit codes (--fail-on after --min-severity)
      unit/analysis/boundary_inventory/  # BoundaryInventoryAnalyzer: per-category key/layout/direction, nested-body reachability, CALL argument-direction ladder, structure-qualified SQL host variables, ACCEPT filtering, IOLogger cross-check
      test_constraints_status_guards.py  # `_StatusGuards`: AND / OR / NOT over FILE STATUS and level-88 guards, EVALUATE WHEN
      test_constraints.py      # ConstraintExtractor: relational/level-88/figurative/class-sign forms, AND/OR/NOT via De Morgan, EVALUATE TRUE + 88s, WHEN OTHER, SEARCH WHEN (#348), PERFORM-UNTIL SequenceConstraint
      test_domains.py          # domains.solve(): numeric/text/enum domains, witness-satisfies-constraint property, Unsatisfiable never returns a value, level-88 pick re-checked against gt/ge/lt/le (#244), TestFloatDomain: COMP-1/COMP-2 signed fractional domain (#551), TestNumericClassOnAlphanumeric (NUMERIC over the whole width), TestOdoCounterDomain (ODO counter within its table's bounds)
      test_dclgen_check.py     # DclgenChecker: column <-> host-variable pairing, every violation kind/severity, both null-indicator syntaxes, what it declines to check, "DCLGEN's own output is always clean" table
      const_fold/              # ConstantFolder (4 files): MOVE/arithmetic/COMPUTE folding, GIVING, loop/branch poisoning, DIVIDE poison, PERFORM chaining, GO TO/STOP RUN, observation points; TestStorageAliasing (#245), TestValueAtObservationPoint (#246), TestWalkBudget, TestInspectAndExecWrites (#317), TestReadKeys (#322), run enders inside an arm (#591, TestControlFlowStops), EXEC CICS RETURN / XCTL / ABEND (TestCicsExits)
      test_value_reach_evidence.py  # value-reach evidence chains (start first, the definition that reaches the WRITE, a decision-controlled store), empty-answer explanations, origin mapping, job text, `reach` CLI citing files, `dataset=` starting in every job that reads a dataset (writers skipped)
      test_value_reach.py      # ValueReachAnalyzer / reach_across_jobs / `reach` CLI: VRT1, VRT2 and VRT3 (tests/samples/value_reach/) answers checked with GnuCOBOL runs (byte copies, partial fields, INITIALIZE — incl. REPLACING / TO VALUE category and VALUE-clause filtering on table leaves and REDEFINES not clearing FILLER — size error, loops, decisions, tables, known values, loop unrolling, SQL SELECT INTO, STRING), a level-88 test reading its conditional variable only (CMD-C2), EVALUATE WHEN pruning on a known subject (numeric, quoted literal; a literal longer than the item and an alphanumeric THRU range never pruned), decisions cited on disk (CMD-C3), file seeds, LINKAGE at exit, coarse names, job chaining with copies and reformats; the CLI parsing only the programs the flow reaches (a comment's PROGRAM-ID ignored, a duplicate of a program it reads still reported, a program found by file stem, every file parsed with no start), the datasets before the evidence in the text, JCL problems of members outside the answer counted
      test_io_sequence_perform_summaries.py  # IOSequenceAnalyzer PERFORM range summaries: linear-time fan-out (including inside PERFORM ... UNTIL writing loop flags) and replaying cached write_exits snapshots into active loops (including a priming PERFORM followed by CLOSE/OPEN and PERFORM ... UNTIL hitting the same state)
      test_invocation_counts.py  # count_invocations (#363): status-check exemption (success-arm evaluation, #590), unknown-count bodies, EXIT PARAGRAPH, literal TIMES, fall-through + PERFORM, GO TO following, EXEC CICS RETURN / XCTL / ABEND end the run (with RESP / NOHANDLE: unknown after), `failure_may_leave` / `has_implicit_error_jumps`
      test_pii.py              # PiiAnalyzer (qualified and unqualified ambiguity caveats, WRITE FROM, POSTAL/ZIP-CODE, qualified lint symbols), classify_field, pii-exposure lint rule, and `lu cobol analyze pii`
    cli/                       # 38 files: CLI subcommands
      test_decode_cli.py       # decode: CSV/JSON/hex, --view / --list-views, gen-data -> decode round trip, paging, trailing bytes, --strict, a Latin-1 copybook decodes (#496, #367); dclgen-check subcommand and lint rule
      test_gen_fixtures_cli.py # gen-fixtures: flags, --list-boundaries, --format json|csv-dir, --strict exit codes, a copybook / JCL member / empty file / directory / FIFO refused (#248), `_require_program` fallback and cause
    flowchart_generator/             # Mermaid/DOT flowcharts (test_mermaid, test_dot_and_branches, test_end_to_end, test_labels_and_ids): label fidelity, quoting, escaping (see generators.md)
    generators/                # 20 files (incl. bug-hunt r11, cross-record correlation, entry parameters, row witnesses, scenario verification, VSAM FILE STATUS scenarios, test_cut_emitter.py [incl. field_equals & file-I/O status quoting, WRITE record fields as EXPECT lines, empty-input READ mocked as end of file, a pinned failure status kept], test_schema_and_codecs.py [incl. COMP-5 & trailing-P bounds, sync_unmodelled refusal, Java javac with `java` component, Latin-1 text in ASCII codecs], test_convert_and_masking.py [incl. REDEFINES & FILLER redaction, record_errors, --strict records_written=0, same-path refusal, numeric cells that do not fit refused]; `gen-schema` and `convert` in `test_debugging_mode_lines.py` record-layout allowlist; + data/)
      data/                    # 11 files: compare, decoding, editing, encoding, layout, layout_offsets, program_layout_conditions, storage, values, variable_length, views
        test_generate_view.py  # generate_from_record(view=) and gen-data --view: the record through a REDEFINES overlay; options a view cannot honour and an overlay over a DEPENDING ON counter refused
        test_views.py          # build_record_views(): running offsets vs real encoded bytes, REDEFINES overlays (every occurrence inside OCCURS, FILLER padding, nested overlays #296), short-name lookup, ODO ambiguity, contiguity property
        test_decoding.py       # RecordDecoder: decode(encode(row)) == row for every storage class and both charsets, ODO under every RecordFormat, RDW framing, overlay switching, sign conventions read but never written, bad bytes reported per field, paging, hex pane
    io_statements/             # 7 files: IO parser unit tests (`io` marker)
  integration/                 # 32 files: end-to-end over corpora (`integration` marker)
    test_shamrice_examples.py  # all examples/cobol/shamrice/*.cbl parse error-free
    test_nist_cobol85_support.py  # all 459 NIST *.CBL parse error-free (strict-xfail KNOWN_ISSUES ratchet, empty); copybook validation; the only sweep over them (test_all_cobol_examples.py, which accepted any non-crashing parse, is gone)
    test_enterprise_program_types.py  # tests/samples/enterprise/ (see below)
    test_copybook_csv_generation.py   # sample + NIST *.CPY: gen-data never crashes; no-layout copybooks raise CopybookLayoutError; every cell fits its field
    test_data_item_layout_corpus.py   # compute_program_data_items() over fixtures and shamrice
    test_program_layout_corpus.py, test_boundary_inventory_corpus.py, test_gen_fixtures_corpus.py,
    test_constraint_extractor_corpus.py, test_scenario_planner_corpus.py, test_const_fold_corpus.py
                               # gen-fixtures phases 1-7 parametrised over shamrice: no raise, no unexpected unresolved, layout-valid values, exact coverage accounting
    io/                        # 1 file: IO coverage reporting integration (`io` too)
    io_statements/             # 2 files: IO statement parsing, VSAM (`io` too)
  contracts/                   # 29 files: API contract tests (`contract` marker); `test_core_api_contracts.py`'s memory contract is the recorded-error cap (no memory limit since 2.0.0); `test_move_diagnostics.py` / `test_perform_diagnostics.py` pin each malformed MOVE / PERFORM's exact diagnostic (a MOVE with no source #98, an inline PERFORM closed by a period and TIMES with UNTIL / VARYING / WITH TEST incl. a comma after TIMES, the end of the source before END-PERFORM, and a period in a nested inline body ending both PERFORMs but no paragraph, #99); `unit/test_perform_edge_cases.py` and `unit/test_data_division_branches.py` / `test_data_special_entry_branches.py` pin #108 (a malformed `WITH TEST` reported with the inline body kept, a bare PERFORM at the end of the source, a level-66 without RENAMES reported, also when the source ends after its name, `66 .` as a missing data-name, the bad TEST word's own line); `samples/call_with_periods.cbl` closes its inline PERFORM with END-PERFORM
    test_layer_dependencies.py  # imports point down the layers in index.md (`deps` sits with `batch`; `_facts_cache` is a leaf, read by `analysis` and `portfolio`); no package cycle, no module-level import loop; lazy_exports map targets (read by tools/lazy_exports_reader.py) count as lazy edges; KNOWN_UPWARD exceptions must still exist
    test_cross_language_imports.py  # lucille.cobol imports lucille.jcl / defs / pl1 / asm only in the ALLOWED modules (the JCL adapter, lineage_jcl, reference_check, dclgen_check, ims_psb_check, definition_members), each with its reason, by import (relative ones resolved) or by-name module path; a stale allowance fails (R11)
    test_local_imports.py  # no import inside a function under lucille/cobol/ except a module __getattr__, the LAZY_COMPONENTS (cli, portfolio.py, config, jcl: start-up cost; agent went to lucille.workspace in R11) and the ALLOWED functions, each with its reason; a stale allowance fails (the two `definitions` alias allowances went with that package in 2.0.0; `ProgramContext.dynamic_calls` keeps its import local: value_tracker -> xref -> context)
    test_claude_plugin.py       # .claude-plugin/ manifest and marketplace point at the skills (cobol-analysis, lucille-floorplan) and the uvx-run server, both running the plugin's own `packages/lucille` (never an unpinned git URL, #85; `tests/tools/test_plugin_pins.py` scans every plugin file; the hooks' uvx fallback is run with only a uvx shim reachable; `[tool.uv] cache-keys` cover every file in the wheel, so uvx rebuilds after a plugin update, #184); server.json and plugin versions match pyproject and release-please bumps them; hooks/hooks.json runs hooks/check-edit.sh, which blocks (exit 2) only on check findings, end to end through a lu cobol shim
    test_copilot_plugin.py      # .github/plugin/ marketplace and legacy manifest: source "./", no other root manifest to shadow it, the same skills as the two Claude plugins, the same uvx server with ${PLUGIN_ROOT}, versions match pyproject and release-please bumps them
    test_analyzer_protocol.py   # every class with analyze() is a ProgramAnalyzer or a named exception; context-aware ones agree on AST vs ProgramContext
    test_public_api_list.py     # docs/public-api.md's facade list == lucille.cobol.__all__
    test_lazy_import.py         # the lucille.cobol facade is lazy: modules a fresh interpreter loads for `import lucille.cobol` and the api suffixes (counted, not timed); _LAZY == __all__ (`CobolParseError` is a `module:attribute` entry); each name is its module's object; patch restores
    test_public_api_snapshot.py # lucille.cobol.api (`RESULTS_TABLE` for the scan's stored results, `graph_part_to_json` / `graph_part_from_json`, `start_names` / `may_start`, main, command_help, deps, SYSTEM_COPYBOOK_DIR, IMSSegmentAnalyzer, ProcedureIndex, the fixed-format column helpers, DeadCodeAnalyzer / UnusedVariableAnalyzer for the scan's metrics, and the lint helpers `lucille.scan.findings` stores lint with included) / lucille.cobol.ast (parse_exec_sql included) __all__ pinned (the surface other languages import; `cached_copybook_lookups`, `copybook_lookups_paused` and `shadows_namesakes` are `lu scan`'s, `keep_copybook_lookups` the facts store workers'); no cobol module imports them back (relative imports resolved, `import` statements included)
    test_fixture_bundle_contract.py  # FixtureBundle: exported names, bundle_version, generator signatures, to_dict() key sets, the optional fixture `origin` under copybook expansion (CMD-C7), reproducibility, scenario-mode contract (see docs/fixture-bundle-schema.md)
    io_statements/             # 1 file (`io` too)
  regression/                  # 164 files: pinned bug fixes named for the behavior (issue numbers go in test
                               #   names, T3), e.g.
                               #   test_open_findings_high_regressions.py / ..._medium_regressions.py:
                               #     audit findings H1-H8 / M-series
                               #   test_line_break_metamorphic_findings.py: parser-harness META-C1..C7,
                               #     a clause split over lines or sequence-numbered parses the same
                               #   test_oracle_layout_c1_c2.py: parser-harness ORACLE-C1/C2, a PICTURE
                               #     ending in `,`/`.` before the period, SYNCHRONIZED slack bytes
                               #   test_headerless_program_id.py: PROGRAM-ID / FUNCTION-ID with no
                               #     IDENTIFICATION DIVISION header opens a unit (corpus finding)
                               #   test_cobol_core_preprocess_bugs.py: division-header word boundary,
                               #     FD record-start guard, COMPUTE literal quoting, REPLACING ==...==
                               #     single `=`, REPLACE `.5` decimal and `EXEC` in pseudo-text
                               # The swallow sweep (one period-less snippet per registered statement parser
                               # x a DISPLAY 'MARKER'. sentinel; fails if a new parser is registered
                               # without a fixture, see parser.md) and the statement-coverage and
                               # silent-drop audits are in unit/statement_drops/
  eval/                        # the MCP benchmark's tasks next to the code (tests/eval/README.md)
    test_answer_keys.py        # `integration` in-file: every tasks.json task's tool answer states its key's facts, over the shop build_shop.py assembles (shop/ + samples + NIST); a task without a test fails
                               # + run_eval.py (a script, not collected: headless Claude Code with/without the MCP server, a judge, a report; writes .eval-runs/)
  performance/                 # test_large_program.py (per-analyzer time budgets on a generated program: 4,000 lines by default, 40,000 plus a x4-size scaling check under COBOLPARSER_PERF=1)
  samples/                     # shared COBOL fixtures: 48 *.cbl at top level
    copybook_programs/         # programs with COPY statements
    copybooks/                 # .CPY files
    definitions/               # ACCTUPD.cbl / CUSTUPD.cbl, the programs `dclgen-check --ddl` and `ims-dli --psb` are checked against the members in tests/defs/samples/ (test_defs_cli.py, README examples)
    enterprise/                # 22 programs, one per IBM Enterprise COBOL program type, + copybooks/
    io/positive/, io/negative/ # valid / invalid IO patterns
    jcl/                       # invupdt.jcl, payproc.jcl
    lineage/                   # WRITER/SUBPGM/READER/MISC .cbl + FEEJOB.jcl (field-lineage chain)
    value_reach/               # VRT1.cbl, VRT2.cbl, VRT3.cbl: value-reach fixtures whose expected answers were checked by cobc runs
```

## pytest Markers

Declared in `pyproject.toml` (`--strict-markers`, so an undeclared marker is
a collection error):

| Marker | Meaning |
|--------|---------|
| `integration` | Integration tests |
| `slow` | Slow-running tests (`tests/cobol/performance/test_large_program.py`) |
| `contract` | API contract tests |
| `io` | IO statement tests (OPEN, CLOSE, READ, WRITE, REWRITE, DELETE, START, ACCEPT, DISPLAY, UNLOCK) |

```bash
python -m pytest -m "integration"    # integration tests only
python -m pytest -m "slow"           # slow tests only
python -m pytest -m "contract"       # API contract tests only
python -m pytest -m "io"             # IO statement tests only
```

### Per-directory marker enforcement

The `contract`, `integration`, and `io` markers are applied **structurally**
by `conftest.py` files (a `pytest_collection_modifyitems` hook that adds the
marker to every item collected under a directory), so new test files can
never drift out of `-m` selection:

| conftest.py location | Marker applied |
|----------------------|----------------|
| `tests/cobol/contracts/` | `contract` |
| `tests/cobol/integration/` | `integration` |
| `tests/cobol/` | `io`, to every item under any `io/` or `io_statements/` directory (today `unit/io_statements/`, `integration/io_statements/`, `integration/io/`, `contracts/io_statements/`; the parent's `integration` / `contract` still applies) |

In-file `pytestmark = pytest.mark.<x>` lines in these directories are
harmless duplicates, not required. A file *outside* these directories can
still opt in explicitly (e.g. `tests/cobol/unit/ims_segment_analyzer/`,
`tests/cobol/unit/parser/` (`TestFixedNistFilesStayFixed`)).

## Shared Fixtures (`tests/cobol/conftest.py`)

| Fixture | Returns |
|---------|---------|
| `parser()` | Fresh `CobolParser` instance |
| `samples_dir()` | `Path` to `tests/cobol/samples/` |
| `cobol_program()` | `tests.cobol._builders.program` |
| `parse_source()` | `tests.cobol._builders.parse` |

## Running Tests

```bash
# All tests with coverage (92% min over lucille); -n auto (pytest-xdist) is optional
python -m pytest tests/ -v

# Single file / single test (--no-cov: a subset always misses the floor)
python -m pytest tests/unit/test_lexer.py -v --no-cov
python -m pytest tests/integration/test_call_comprehensive.py::TestCallComprehensive::test_call_with_periods -xvs --no-cov

# By directory (no dedicated marker needed)
python -m pytest tests/regression/ -v
python -m pytest tests/contracts/ -v
python -m pytest tests/performance/ -v
```

Running only a subset of tests with coverage on will trigger a coverage
failure -- that is expected.

## Example Corpora

| Path | Contents |
|------|----------|
| `tests/cobol/samples/` | 48 COBOL programs covering all statement types, smoke-tested by `test_all_samples.py` |
| `tests/cobol/samples/enterprise/` | 22 programs, one per IBM Enterprise COBOL program type (see next section) |
| `examples/cobol/cobol/` | NIST COBOL-85 test suite (459 .CBL files + 51 .CPY copybooks); **all 459** parse error-free, pinned by `test_nist_cobol85_support.py`. Its strict-xfail `KNOWN_ISSUES` ratchet is empty (a new entry must be a known, tracked failure); SM101A is parsed through copybook expansion (`REQUIRES_COPYBOOK_EXPANSION`) since its COPY members are statement fragments. Minimal repros for NIST edge cases live in `tests/cobol/unit/copybook_expansion/` / `tests/cobol/unit/parser/` / `tests/cobol/unit/test_arithmetic_size_error.py` |
| `examples/cobol/cobol/shamrice/` | 24 IBM COBOL programs from shamrice/COBOL-Examples; all parse cleanly under FAIL_FAST; the gen-fixtures corpus tests sweep it |
| `tools/cobol/corpus/` (fetched, not vendored) | open-source COBOL corpus for the AST completeness harness -- see next section |

## Open-source corpus (AST completeness)

`tools/cobol/corpus/manifest.toml` lists public COBOL sources (CardDemo, GenApp,
IBM DBB / zappbuild / Z Open Editor samples, the Open Mainframe COBOL course
and cobol-check, proleap's tests, the GnuCOBOL `run_*`/`data_*` autotests,
NIST from `examples/cobol/cobol`; since 2026-11-15 also real CICS/IMS/batch code
from IBM Bank-of-Z, CICS CBSA, zECS, NAV's DSF and the DGFiP tax programs,
the Che4z and cobol-rekt test programs, and free-format GnuCOBOL programs such
as CobolCraft) at pinned commits with their licences.
`fetch.py` clones them shallow into `.corpus/` (git-ignored; never vendored)
and unpacks GnuCOBOL `.at` files. `run.py` expands copybooks, parses each
program with COLLECT_ALL and diffs the AST (`ast_census.py`) against an
independent census of the same text (`census.py`: statements per verb,
paragraph/section names, data entries -- its own tokenizer, not the lexer).
Each file gets a status: crash, timeout, errors, dropped (a drop warning),
mismatch (silent loss: no diagnostic but the counts disagree), unchecked
(REPLACE / unexpanded COPY make the census unreliable), clean.
`baseline.json` records every non-clean file; `--check-baseline` (and
`tests/cobol/integration/test_open_source_corpus.py`, `slow`) fails when a file
gets worse, and runs the NIST part always, the fetched part only when
`.corpus/` (or `$COBOLPARSER_CORPUS`) exists. The census is pinned by
`tests/cobol/unit/test_corpus_census.py`; it opens a unit at a header-less
`PROGRAM-ID` / `FUNCTION-ID` as the parser does. Known census blind spots, kept in the
baseline: NIST comment-entry paragraphs holding fake code (OBNC1M) and NIST
`C`-column copybook lines (SM101A/SM201A).
`findings.json` (beside the baseline) names a finding for every baseline
entry as `"ID: reason"`; `test_every_baseline_entry_names_a_finding`
fails on an entry without one or a finding for a file no longer in the
baseline. `history.json` / `HISTORY.md` hold one row per release (baseline
size, files per finding), written by parser-harness's `harness history`.

## Enterprise program-type corpus

`tests/cobol/samples/enterprise/` holds one program per IBM Enterprise COBOL
program type (22 programs + `copybooks/`; the matrix with every
distinguishing construct is `design/cobol/enterprise-program-types.md`).
`tests/cobol/integration/test_enterprise_program_types.py` (`integration`
marker) asserts, per program: a FAIL_FAST parse with no errors and no
warnings other than the informational "Compilation unit contains N
program units"; a JSON round trip; every analyzer over every unit without
raising and `LintReport.failed_rules == []`; `gen-fixtures --scenarios
all` and `scan` accepting it; and per-type traits (the CICS commands,
DL/I function codes, MQ calls, OO unit tree, declarative sections, flow
edges, 6.x data attributes ... that make the program its kind).
`TestCorpusShape` fails when the directory and `PROGRAM_TYPES` disagree, so
a new type has to be added to both. The corpus is parsed with
`debug_lines=True` (COMPDIR declares `WITH DEBUGGING MODE`; it is the only
program with D lines), so COMPDIR's D-line DISPLAYs are in its AST and it
stays warning-free; `tests/cobol/unit/test_debugging_mode_lines.py` pins the
default (dropped + warning), the option on every surface (API, CLI,
lucille.toml, scan, tokenize, batch, the copybook expansion -- with a real
COPY, since a program without one passes through the expander untouched --
and every subcommand that parses COBOL) and `debug_line_numbers` (#334).
`tests/cobol/unit/test_fixed_format_columns.py` pins the column helpers
(`code_area`, `indicator`, `is_fixed_comment_line`, ...) on full and short
lines ([preprocessing.md](preprocessing.md#column-helpers)).
`test_all_samples.py` covers the corpus too, since it lives under
`tests/cobol/samples/`. `tests/mock/unit/test_enterprise_corpus.py` reads the
same directory in place (there is no second copy) and pins `lu mock
generate`'s outcome per program; adding a program here means adding its
outcome to that test's `EXPECTED` table.

`tests/cobol/unit/test_enterprise_syntax.py` pins each construct the corpus
surfaced in isolation: PROGRAM-ID attributes, OO units, DECLARATIVES,
`USE BEFORE REPORTING`, the 6.x data clauses, `OCCURS UNBOUNDED`, JSON
`CONVERTING`, `RETURNING`, `SET ADDRESS OF`, conditional compilation by
default, and REPLACE partial words. Tests elsewhere rely on three behaviours
the corpus required: a missing period after the `PROGRAM-ID` keyword is
tolerated (IBM), the mandatory-PROGRAM-ID message names CLASS-ID /
METHOD-ID too, and an unknown `>>` directive is blanked rather than passed
through.

## Writing tests

Conventions and traps that have each cost real debugging time:

* **Build and parse through `tests/cobol/_builders.py`.** `program(program_id=,
  environment=, file_section=, working_storage=, linkage=, procedure=, using=,
  fixed_format=)` writes the division and section headers (column 8, or
  column 1 with `fixed_format=False`) and inserts each fragment verbatim, so
  a fragment is written in the columns the test wants; a division or section
  appears only when its fragment is given. `parse(source, recovery=COLLECT_ALL,
  filename="<string>")` is `CobolParser(error_recovery=recovery).parse(source,
  filename)`, the same result `parse_cobol` gives for source text (pass
  `recovery=FAIL_FAST` for `parse_cobol`'s default). Use them instead of a
  new per-file `_parse` / `_program` helper. Refactor item T1 moved the
  per-file helpers and the one-call `parse_cobol(source)` /
  `CobolParser(...).parse(source)` sites in `tests/cobol` to them, except in
  the API-contract tests and files where a local name `parse` would shadow
  the builder. The directories refactor item T4 split out were migrated
  later. Inline parses T1 left (a `CobolParser` instance a test builds and
  reuses, source read from a sample file) move to `parse` when their file
  is next edited. A helper that does more than parse
  (asserts on the result, runs an analyzer) stays in its file and parses
  through `parse` (a helper that builds its source from a template passes
  the built text); a wrapper that only forwards to `parse` is deleted. In a
  migrated file every parse of source text goes through `parse`;
  `parse_cobol` stays only where its own behavior (a file path, `free_form`,
  copybook expansion, its warnings, or parity with another entry point) is
  what the test checks, or a test's name says it goes through `parse_cobol`. A `_program` helper whose
  skeleton `program()` cannot reproduce byte for byte (an empty
  WORKING-STORAGE header, `>>SOURCE FORMAT FREE`, text before the
  IDENTIFICATION DIVISION) or that reads better as a list of lines keeps
  its hand-written text. `tests/mock` uses the same module (`.okf/mock/testing.md`),
  so `_builders.py` imports only `lucille.cobol`'s public names. Don't name a
  local variable `parse` in a test that uses the builder: it shadows the
  function (ruff reports F823). A comment or docstring that says a test goes
  through `parse_cobol()` is reworded when its call moves to `parse` (it
  now names `CobolParser.parse` or "the parser").
* **Keep a test file under about 1,500 lines.** Past that, split it by
  behavior (a test class is usually the seam) into a directory named after
  the module under test, e.g. `unit/analysis/program_flow/`,
  `unit/analysis/dead_code/`, `unit/program_fixtures/` (refactor item T4).
  Helpers two files share go in that directory's `_helpers.py`, imported as
  `from tests.cobol.unit.<...>._helpers import ...`; shared fixtures go in
  its `conftest.py`. A helper one file uses stays in that file.
* **Pin the diagnostics, not just the AST.** `assert result.ast is not None`
  passes when the parser drops a clause with a warning. Parser tests check
  `tests/cobol/_parse_checks.py::parsed_cleanly(result, errors=..., warnings=...)`,
  which asserts the exact error messages and warnings (none by default).
  Malformed input the parser accepts silently is a strict xfail naming its
  issue (#98, #99, #108), never a clean pin.
* **Column 72 in fixed-format fixtures.** `normalize_fixed_format` drops
  columns 73+ exactly as a compiler does, silently. A test template that
  appends a clause to a deep-indented line (an FD's `RECORD` clause, an
  `OCCURS ... DEPENDING ON <var>`) loses it with no error; put the clause on
  its own line. `test_all_samples.py::TestSampleCorpus` fails any
  `tests/samples/*.cbl` with **non-whitespace** past column 72 (trailing
  spaces are allowed: dropping them changes nothing) and requires every
  sample to parse error-free except the two in `EXPECTED_PARSE_ERRORS`
  (`error_recovery_tests.cbl`, purpose-built malformed input;
  `special_names_config.cbl`, a non-ASCII `¥` currency symbol the lexer
  rejects). Sample programs feed thousands of other tests, so a truncated
  sample silently changes what they assert against.
* **Self-maintaining registries.** Registering a statement parser means
  adding a `FIXTURES` entry to `tests/cobol/unit/statement_drops/test_swallow_harness.py` and
  an `EXPECTED_ORDER` position plus a `DISPATCH_CASES` case to
  `tests/cobol/unit/test_procedure_registry_dispatch_order.py`; both fail when a
  parser has no fixture. A new enterprise program type goes in both the
  directory and `PROGRAM_TYPES`. A new `src/lucille/cobol/` file needs an
  `OKF_MAP` entry ([OKF guards](#okf-guards)).
* **Contract key sets and goldens.** An additive key on a public shape is
  pinned in the matching `tests/cobol/contracts/` key set (e.g.
  `test_copybook_data_generator_contract.py`'s `_FIELD_SPEC_KEYS`), and
  `tests/cobol/regression/test_fixturedemo_golden.py`'s golden bundle is
  regenerated when its serialized shape changes (check no generated value
  moved).
* **Record-image fixtures come from the encoder.** Decode / compare tests
  build their inputs with `encode_record`, not hand-built decode results, so
  a round trip is what is tested. Encoding values were checked against
  GnuCOBOL; a new expected byte string should be too.
* **Positive controls for negative assertions.** An "X is not reported"
  test should also declare something that *is* reported (an unused
  `WS-DEAD`), so a parser regression that drops the declarations cannot make
  it pass vacuously.
* **Process pools under coverage.** `field-impact` CLI tests pass
  `--workers 1`: scan's process pool under pytest-cov fails to pickle its
  work items. `lucille.jcl`, `lucille.pl1` and `lucille.asm` ship with lucille:
  tests import them directly, with no `importorskip` and no
  `sys.modules[...] = None` "missing parser" cases (removed 2026-11-19).
  `TestOtherSources` in `test_mcp_codebase.py` uses `.mac` members, which
  no parser reads, for the "in the workspace, not analyzed" path.
* **Patching file reads.** The expander opens files itself, so patching
  `Path.read_text` affects only helpers that use it (e.g. lint's column
  re-read) -- useful, but check which reader a test actually patches.
* **Windows.** The suite runs on Windows too. Reports name files with `/`
  on every OS, so assert `"src/X.cbl"`, not `os.path.join(...)`; parse
  `PATH:LINE:COL:` output with a regex (a drive letter has a colon); write
  paths into `lucille.toml` with `json.dumps` (a TOML basic string reads `\U`
  as an escape); set `USERPROFILE` beside `HOME` (Windows reads it for `~` and the home
  directory); compare against `Path("/").resolve()`, which is `C:\` there; run commands as an argv
  list, never `shell=True` (cmd.exe neither strips quotes nor expands
  globs); check an executable bit in git's index. `tests/_platform.py` holds
  `symlink()` (a junction for a directory, a skip when Windows refuses a
  file link without Developer Mode) and `needs_case_sensitive_fs` for a
  setup with two names that differ only in case.
* **Changing a pinned behaviour.** When a fix inverts what a test pinned,
  replace the old test (and name the new behaviour in it) rather than
  deleting it; the archive in [history](history/tests.md) records which
  tests changed meaning and why.

## Where behaviour is pinned

Kept-between-runs answers (2026-11-28): `unit/analysis/test_codebase_graph_cache.py`
(a cached graph equals the uncached one; which edits parse which files
again; a part kept with `keep()` under another spelling of the path is read
without a parse),
`unit/analysis/test_value_reach_lazy.py` (`reach` from kept rows: `may_start`
lets every found start through, lazy programs give the eager answer, the
command parses only the programs the flow gets to) and `unit/cli/test_data_items_record.py` (`data-items --record`).

Notable test files by area, beyond those in the layout above. Most
regression files are named for their issue (`test_issue_NNN_*.py`) or audit
(`test_audit_<date>*.py`, `test_bug_hunt_*.py`); grep
[history](history/tests.md) for a file name to find what it pins and why.

| Area | Test files |
|------|-----------|
| Preprocessing / COPY / REPLACE | `unit/test_path_resolver_gaps.py` (an excluded Tier-2 hit falls through to the next directory, #86), `regression/test_member_division_header_line_ends.py` (a `.cbl` member opening with IDENTIFICATION DIVISION is skipped for a later record member with LF, CRLF or CR-only records, PR 161), `unit/test_path_resolver_canonical_once.py` (#186: one `realpath` per member, exclusion by another spelling, symlink escape refused every time), `regression/test_replace_and_copy_pseudo_text.py` (REPLACE text words; an apostrophe in a `*>` comment, #78), `unit/test_continuation_cases.py` / `unit/test_preprocess_and_freeform.py` / `unit/copybook_expansion/` (record-only line splitting, EBCDIC NL, REPLACING text words), `test_copy_member_case_folding.py`, `unit/analysis/codebase/` / `unit/test_path_resolver_gaps.py` (codebase-graph / copybook-impact / MCP resolve COPY members as written; no self-suggestion), `test_copy_replacing_identifier_operand.py`, `test_copy_replacing_literal_operand.py`, `test_copy_replacing_across_lines.py` (#560, #561), `unit/test_sql_statements.py` / `unit/copybook_expansion/` (#116: an outer REPLACING reaching a nested member, in the AST too, a nested member alone left as written, a member name the clauses supply resolving (also beside the nested COPY's own REPLACING), an EXEC SQL INCLUDE, its member and a nested COPY's own REPLACING left as written (also under a LEADING clause), no pattern spanning two members, replaced names kept beside a growing nested member, clause order in the cache key, a second REPLACING in the chain warned also on a cache hit (none for a nested REPLACING alone), nested lines keeping their member and line, nested growth charged to the size limit and counted within it, two levels down, one parent under two tags), `test_copy_replacing_leading_trailing_once.py` (#513; written clause order), `test_comment_entry_copy_replace_scan.py`, `test_copy_inline_comment_in_statement.py` (#215: a `*>` comment inside a COPY statement is a separator), `test_replace_inline_comment_in_statement.py` (#246: the same inside a REPLACE statement), `test_replace_colon_separator.py` (#340: a colon is a REPLACE text word, `X(POS:LEN)`), `regression/test_issue_367_generator_source_encoding.py` (#367: cp1252 and binary EBCDIC copybooks and programs in `RecordDecoder`, `CopybookDataGenerator`, `gen-data` -> `decode` -> `compare`, `ProgramLayoutIndex.from_file` and `gen-fixtures --strict`), `test_copy_scan_prefilter.py` (#39: no lexer run without a word-bounded `COPY`, keywords tried only at candidates, same statements found), `test_ebcdic_fixed_records.py` (#153: binary RECFM=FB LRECL=80 EBCDIC program and copybook with no separators split into records, also through `lu cobol parse`; separated, ASCII and single-record text untouched; another record length warns), `test_location_column_coordinates.py` (#45: AST and parse-error columns are 7 left of the file on fixed-format lines, the file's own in free format, tabs expanded first, copybook lines per `fixed_format_column_offset`; a `>>SOURCE FORMAT FREE` inside a copybook pinned as a known one-column gap), `test_sql_include_scan_linear.py` (#40: thousands of `EXEC SQL INCLUDE`s scan in linear time; spans and non-matches as before), `test_replace_before_identification_division.py`, `test_tagged_sequence_area_detection.py`, `test_tab_after_sequence_numbers_issue_551.py` (#551: a tab after the sequence numbers is read as the reader expands it; free-form lines with tabs stay free), `test_numbered_blank_copybook_lines.py` (lines holding only a sequence number count as fixed format), `test_copybook_control_bytes_and_banners.py` (NUL / control bytes in VALUE literals warn instead of stopping expansion; a column-1 `*****` banner or a blank-filled sequence area on a comment line no longer makes a member or program free-form), `test_source_format_free_first_line.py` (#502; a column 1-6 opening directive decides free, a column-8 one keeps a later `>>SOURCE FIXED` section), `test_copybook_in_free_format_program.py` (#30; a free-form member under a free-form program keeps columns 1-7), `test_expansion_width_and_tags.py`, `test_version_tag_line_handling.py`, `test_free_format_star_comments.py` (#51; a column-1 `*` in free format is a comment, with one warning), `test_unknown_indicator_column_warning.py` (#44; an unknown column-7 character warns and stays code), `test_normalize_column_overflow_warning.py`, `test_fixed_format_word_boundary_overflow.py`, `test_conditional_compilation_literals.py`, `test_conditional_compilation_word_operators.py` (#512; incl. the undefined-symbol warning inside parentheses), `test_conditional_compilation_stacked_when.py` (#492), `test_define_as_variable.py` (#567; `AS A` and `AS (A)`), `test_define_boolean_literal_compare.py` (#398: `AS B'1'` / `B'0'` equals the literal and `TRUE` / `FALSE` in `>>IF` and `>>WHEN`, caller `{"X": "B'1'"}`, through `parse_cobol`), `test_expansion_source_map_and_comments.py` (incl. #581 CR-only / CRLF `--keep-comments`; `location_basis` beside a stamped `origin`) (incl. #355 text after a COPY's period); `unit/test_preprocess_init_coverage.py::TestValidateCopybookContent` (incl. a few NULs only warn); `unit/test_source_tabs.py` (a tab-indented line past column 72 starts in Area B, in normalization and copybook expansion); `unit/test_copybook_lookup_cache.py` (a parser worker that called `keep_copybook_lookups` lists the copybook folders once for many misses; inside `cached_copybook_lookups` each probe, listing and folder index is read once; outside it, in another thread, and in `lu scan`'s progress callback every lookup reads the disk) |
| Record data | `unit/copybook_expansion/test_fragment_layout.py` (#555: a copybook with no 01 laid out under the made-up `<STEM>-RECORD` alike in data-items, gen-data `--describe` / `--format hex` and MCP `record_layout` / `explain_symbol`, 05-only, 05/10 groups, REDEFINES / OCCURS / 88; 77s stay records; 05 items before the first 01 named in `--list-records`' warning and data-items' `unresolved`; a normal 01 copybook unchanged; the made-record caveat names SYNC slack) |
| Preprocessing / COPY / REPLACE | `unit/test_continuation_cases.py` / `unit/test_preprocess_and_freeform.py` / `unit/copybook_expansion/` (record-only line splitting, EBCDIC NL, REPLACING text words), `unit/copybook_expansion/` (#253: REPLACE and COPY REPLACING keep `X'FF'` / `N'AB'` / ... one text word, so `==X==` leaves the prefix alone, while `WS-X'..'` and `-'XYZ'` are no prefixed literals), `test_copy_member_case_folding.py`, `unit/analysis/codebase/` / `unit/test_path_resolver_gaps.py` (codebase-graph / copybook-impact / MCP resolve COPY members as written; no self-suggestion), `test_copy_replacing_identifier_operand.py`, `test_copy_replacing_literal_operand.py`, `test_copy_replacing_across_lines.py` (#560, #561), `unit/test_sql_statements.py` / `unit/copybook_expansion/` (#116: an outer REPLACING reaching a nested member, in the AST too, a nested member alone left as written, a member name the clauses supply resolving (also beside the nested COPY's own REPLACING), an EXEC SQL INCLUDE, its member and a nested COPY's own REPLACING left as written (also under a LEADING clause), no pattern spanning two members, replaced names kept beside a growing nested member, clause order in the cache key, a second REPLACING in the chain warned also on a cache hit, nested lines keeping their member and line, nested growth charged to the size limit), `test_copy_replacing_leading_trailing_once.py` (#513; written clause order), `test_comment_entry_copy_replace_scan.py`, `test_replace_before_identification_division.py`, `test_tagged_sequence_area_detection.py`, `test_numbered_blank_copybook_lines.py` (lines holding only a sequence number count as fixed format), `test_copybook_control_bytes_and_banners.py` (NUL / control bytes in VALUE literals warn instead of stopping expansion; a column-1 `*****` banner or a blank-filled sequence area on a comment line no longer makes a member or program free-form), `test_source_format_free_first_line.py` (#502; a column 1-6 opening directive decides free, a column-8 one keeps a later `>>SOURCE FIXED` section), `test_expansion_width_and_tags.py` (incl. short sequence-area markers `AT` / `TE1A /` blanked in a fixed-format file), `test_version_tag_line_handling.py`, `test_normalize_column_overflow_warning.py`, `test_fixed_format_word_boundary_overflow.py`, `test_conditional_compilation_literals.py`, `test_conditional_compilation_word_operators.py` (#512; incl. the undefined-symbol warning inside parentheses), `test_conditional_compilation_stacked_when.py` (#492), `test_define_as_variable.py` (#567; `AS A` and `AS (A)`), `test_expansion_source_map_and_comments.py` (incl. #581 CR-only / CRLF `--keep-comments`) (incl. #355 text after a COPY's period); `unit/test_preprocess_init_coverage.py::TestValidateCopybookContent` (incl. a few NULs only warn); `unit/test_source_tabs.py` (a tab-indented line past column 72 starts in Area B, in normalization and copybook expansion) |
| Lexer / literals | `regression/test_inline_comment_stripping.py`, `test_literal_concatenation.py`, `unit/generators/data/values/` / `unit/test_lexer.py` / `unit/generators/data/layout/` (`'AB' & X'0102'` joined, written and round-tripped in both charsets), `test_doubled_quote_literal_values.py`, `test_dead_keyword_removal.py`, `test_sql_name_chars.py` (`#` / `@` inside EXEC SQL names; a declared currency sign outside), `test_all_digit_procedure_names.py` (`1000-0` is one word outside EXEC), `test_stray_characters_never_fail_the_file.py` / `test_stray_sql_chars.py` (an unknown character outside EXEC is dropped with a warning, never a lexer error; `#` / `@` in a data name glued), `test_copybook_template_placeholders.py` (`(9999-)NAME` / `:PFX:-NAME` lex as one name, also inside a condition's parentheses; CardDemo `CSSETATY.cpy` standalone and through COPY REPLACING) |
| Parser statements | `unit/statement_drops/`, `test_keyword_line_breaks.py` (#385), `test_condition_expression_separators.py` (#386), `test_optional_keyword_forms.py` / `_402.py`, `test_evaluate_*` (stacked / figurative / word-operator WHEN), `test_arithmetic_qualifier_chain.py`, `test_move_qualifier_chain.py`, the arithmetic scope-terminator tests in `unit/statement_drops/`, `test_special_register_paragraph_boundary.py`, `regression/test_special_names_clause_boundaries.py` (SPECIAL-NAMES clauses end where the next starts; a mnemonic-name, STATUS condition or XML-SCHEMA word is never the next clause's keyword, a paragraph header or the next mnemonic entry), `test_go_depending_without_on.py`, `unit/test_procedure_name_qualifiers.py` (section qualifiers on computed GO TO targets, SORT / MERGE procedures and XML PARSE PROCESSING PROCEDURE), `unit/analysis/test_reference_check.py` / `unit/analysis/unused_variables/` / `unit/analysis/xref/test_regressions.py` / `unit/analysis/dead_code/test_regressions.py` / `unit/analysis/program_flow/`, `test_implicit_paragraph_trailing_period.py` (#503), `test_call_function_argument.py` (#579), `test_initialize_phrase_line_breaks.py` (#575), `test_separator_comma_operands.py` (#569), `test_inspect_tallying_multiple_phrases.py` (#332), `unit/test_language_env_analyzer.py` / `unit/test_initialize_inspect_parsers.py` (INSPECT keeps a `FUNCTION` operand whole; language-env scans EVALUATE / SEARCH WHEN and INSPECT operands, not a literal inside a WHEN condition, #506), `test_multiply_divide_receivers.py` (#534), `unit/analysis/test_business_rules.py` / `unit/analysis/program_flow/` / `unit/analysis/ast_diff/test_regressions.py` / `unit/analysis/xref/test_regressions.py` / `unit/analysis/const_fold/test_regressions.py` (MULTIPLY/DIVIDE GIVING `source_operands`, business-rules formula, statement text / diff INTO vs BY, #495), `test_rounded_per_receiver.py` (#517), `test_legacy_verb_data_names.py` (#525, incl. an undeclared verb ending a COMPUTE), `test_corpus_findings_c1_c4.py` (corpus CORPUS-C1..C4: DISPLAY signed literal, GOTO data name, ALLOCATE size expression, SET of a condition name spelled like a verb), `test_oracle_c3_vendor_usages.py` (ORACLE-C3: bare vendor usages read as the usage and flagged), `test_harness_split_lines_findings.py` (META-C8..C12: GOTO data name after a level-number break, END / PROGRAM over two lines before a PROCESS card, an Area B word after an open sentence in fixed format, SYNCHRONIZED / JUSTIFIED direction on the next line, a scope terminator is no header), `test_harness_generator_findings.py` (GEN-C1: a SELECT file name alone on the last line of a free-format OPEN / CLOSE / SORT sentence is an operand, not a paragraph), `test_corpus_findings_c7_c15.py` (larger corpus CORPUS-C7..C15, META-C13: COPY skips the program being expanded and other programs' files, DFHVALUE argument, contained program after `ID DIVISION`, `UNTIL EXIT`, DIVIDE `FUNCTION` operand, END-PERFORM closing an open EVALUATE, comment-entry with no blank after its period, separator commas in VARYING, EXHIBIT ending an IF condition, `TITLE` over two lines), `unit/test_error_recovery_coverage.py` (#368: no division -> empty UNKNOWN program, not None), `unit/test_error_recovery_coverage.py` / `unit/analysis/unused_variables/` / `unit/analysis/program_flow/` (#375: 3,000-term chains, nesting past the recursion limit), `unit/parser/` / `unit/analysis/ast_diff/test_regressions.py` (#479), `unit/test_unstring_gaps.py` / `unit/analysis/ast_diff/test_regressions.py` (#576), `unit/parser/` / `unit/analysis/xref/test_regressions.py` (#578); `unit/test_perform_until_newline.py`, `test_call_using_mode_without_by.py`, `test_compute_bare_size_error.py`, `test_report_section.py`, `test_xml_json_structured_clauses.py` (incl. `CONVERTING x [FROM or TO] JSON BOOLEAN` before ON EXCEPTION, #574), `test_extended_verb_parsers.py`, `test_display_parser.py` (screen phrases; a declared COLOR / POS / COL is an item, #821); `regression/test_header_period_on_next_line.py` (a paragraph header's period on the next line; `END-DISPLAY` / `.` is no header); `regression/test_xml_json_not_on_exception_alone.py` (a lone `NOT ON EXCEPTION` on XML/JSON PARSE and GENERATE); `regression/test_expression_tree_caveat.py` (a COMPUTE / PERFORM UNTIL whose tree cannot be built carries `expression_tree_unavailable`, no error or warning, #43) |
| EXEC SQL | `unit/test_exec_sql_fetch_orientation.py`, `_host_variable_lists.py`, `_literals_comments.py`, `_merge_cte.py` (incl. `INSERT ... WITH cte ... SELECT`, #88), `_qualified_tables.py`; `unit/test_sql_statements.py` / `unit/analysis/crud_matrix/` (`"PROD"."CUST"` delimited identifiers reach `tables` and the CRUD matrix, #597), `unit/analysis/test_dclgen_check.py` (dclgen-check null-indicator only on outputs, #530), `unit/analysis/test_dclgen_check.py` (HostVariableResolver links `:CUST-ID` to column `CUST_ID`, #572) |
| Batch / scan worker pools | `unit/test_file_limits.py` (`TestDeadWorker`: a worker killed with `os._exit` costs only its file in `parse_files` and `scan_files`; the deprecated `executor` warns and is ignored, even with a timeout), `unit/test_portfolio.py::TestDeprecatedExecutor`, `integration/test_batch_coverage_gaps.py::TestExecutorRemoved`; `integration/test_batch_coverage_gaps.py::TestParseExceptionKeepsReadWarnings` (#507: a parse that raises keeps the read warnings in `read_error`, on `_parse_one`, `_parse_one_reuse` and the copybook path, with and without profiling, and keeps `copybook_error`) |
| Dead code / program flow | `unit/analysis/dead_code/` (`TestTransitiveDeadCode`, `TestSectionExitGoTo`, `TestFallThroughReferences`, `TestFallThroughEdges`), `program_flow/`, `test_exit_section_and_alterable_goto.py`, `test_cics_terminators.py`, `test_sql_whenever_references.py`; `unit/analysis/program_flow/` (an IF/ELSE or EVALUATE ... WHEN OTHER whose every arm terminates ends the paragraph), `unit/analysis/test_recursion_risk.py` / `unit/analysis/program_flow/` (recursion-check linear per cycle on the GO TO restart idiom), `unit/analysis/program_flow/` (a SECTION THRU end includes its paragraphs in `range_members` and MCP `callers_of`, #577), `unit/analysis/program_flow/` / `unit/analysis/test_complexity.py` (no FALL_THROUGH out of a DECLARATIVES section; MCP `callers_of` MAIN empty, #533), `unit/analysis/test_recursion_risk.py` (a CALL to the program's own or a container's ENTRY name is self-recursive, #515); `unit/analysis/program_flow/` (a section entered through one paragraph frees none of its later members; PERFORM THRU stops at its end, #842) |
| Other analyzers | `unit/analysis/crud_matrix/` / `unit/analysis/test_io_logger.py` (the CRUD matrix, the I/O log and `program_brief` of an outer unit leave out its nested program's file and table, `include_contained=True` keeps them, #87), `unit/analysis/unused_variables/` (an undecomposed PERFORM UNTIL guard still references its fields: `unit/analysis/test_lint.py` / `unit/test_if_parser_comprehensive.py` / `unit/analysis/xref/test_regressions.py` / `unit/test_evaluate_variants.py` / `unit/analysis/boundary_inventory/`; SQL host structures / VARCHAR 49-levels used whole, #531, and WORKING-STORAGE DECLARE CURSOR host variables, #378: `unit/analysis/test_lint.py` / `unit/analysis/unused_variables/`; `PERFORM 1000-INIT` is no reference to data item `INIT`, #487: `unit/analysis/unused_variables/` / `unit/analysis/test_reference_check.py` / `unit/analysis/test_lint.py` / `unit/analysis/xref/test_regressions.py`), `test_io_sequence*.py` (and `unit/analysis/io_sequence/` / `unit/analysis/test_lint.py`: verbs vs OPEN mode, OPEN after CLOSE WITH LOCK, no WRITE-under-I-O judgment without a SELECT; `unit/analysis/io_sequence/`: the walk carries on past an `IF ok GO TO ..-EXIT` / abort-handler status check, error-exit CLOSEs are no DOUBLE_CLOSE / CLOSE_NOT_OPEN, `CALL 'CEE3ABD'` ends the path), `unit/analysis/move_type_checker/` (and `unit/analysis/move_type_checker/` / `unit/analysis/test_lint.py`: LENGTH OF / SORT-RETURN / WHEN-COMPILED / XML-CODE ... resolve, #520), `xref/` (incl. level-88s under a FILLER and level-66 RENAMES, #485; RENAMES in `data-items` / MCP `record_layout` (an unplaceable one caveated), #563: `unit/generators/data/layout/`; SPECIAL-NAMES declarations, #519: `unit/analysis/xref/test_regressions.py`, also pinned in `test_field_lineage.py` and the MCP `explain_symbol` tests), `test_business_rules.py`, `test_redundancy.py` (`TestKeywordDifferencesAreNotType2`: ACCEPT FROM source, CALL passing mode and SEARCH ALL are no rename, #823; cross-file clones: `unit/test_portfolio.py::TestCopybookExpansion`, a copybook paragraph or paragraph body is one source, #352 / #470), `unit/analysis/test_business_rules.py` / `unit/generators/data/layout/` / `unit/analysis/xref/test_regressions.py` (`OCCURS UNBOUNDED` unresolved note; `DIBSTAT` a special register, its tests still business rules; MQ CompCode stays business; the diff section-rename half is in `ast_diff/`), `test_technical_debt.py` (and `unit/analysis/test_redundancy.py` / `unit/analysis/test_technical_debt.py`: a clone offender is matched by qualified name, #555), `test_complexity.py` (and `unit/analysis/test_complexity.py`: an AT END / NOT AT END pair is one decision, SEARCH AT END none, #553), `test_complexity.py` (and `unit/analysis/test_complexity.py`: each PERFORM VARYING AFTER phrase is a decision and a nesting level, #514), `unit/analysis/codebase/` (also `unit/analysis/codebase/`: OO member units are not graph nodes; `unit/analysis/test_program_signature.py`: a BY VALUE parameter is `input` in program-signature, #490; `unit/analysis/codebase/`: DOT/Mermaid ids unique per diagram; `unit/analysis/codebase/`: CALL to an ENTRY name, graph + MCP; `unit/cli/` / `unit/copybook_expansion/`: scan / codebase-graph / copybook-impact exit 2 on a failed file, no phantom program for a missing path; `unit/cli/` / `unit/analysis/codebase/`: a cp1252 program is decoded by the CLI, batch, scan, codebase-graph and MCP, lossy decodes reported; `unit/cli/::test_non_utf8_file` now expects exit 2, and `unit/test_portfolio.py::test_scan_isolates_an_undecodable_file_under_strict_errors` names utf-8), `ast_diff/` (and `unit/analysis/ast_diff/test_regressions.py`: `data-item-moved`; `unit/analysis/ast_diff/test_regressions.py`: the unnamed leading paragraph), (`unit/analysis/ast_diff/test_regressions.py`: VALUE spellings), `test_sql_cics_lint.py` (and `unit/analysis/test_sql_cics_lint.py`: a SQLCODE check in the paragraph an unconditional GO TO reaches counts, #557), `test_ims_ssa_segment_resolution.py` (and `unit/test_ibm_enterprise.py` / `unit/test_exec_cics_ims_parser.py` / `unit/analysis/test_ims_psb_check.py`: one DL/I call-code list and one EXEC DLI command list that the parser and dialect EXEC nodes both read, function-code candidates never filtered by them, #481 / #595), `unit/test_ibm_enterprise.py` / `unit/test_language_env_analyzer.py` (the LE callable service list and categories pinned against a checked-in SA38-0683 list, #529), `test_linkage_checker.py`, `test_lint.py` (`TestFlowReportReuse`: one flow graph per unit), `test_line_length_comments.py` (`line-length` leaves a word cut at column 72 in comment lines, `*>` and IDENTIFICATION DIVISION comment-entries alone, reports their overflow past column 80 as a warning, and still checks code beside them), `unit/test_moved_module_aliases.py` (the `preprocess` aliases of moved modules; the moved parse helpers raise `ImportError` at their old paths since 2.0.0), `unit/analysis/test_unused_self_call.py` (`unused`: a self-call or a call from a contained program is no caller, #951), `unit/test_walk_and_vocabulary.py` (`models.walk` paragraph order / owners / own statements; the `_vocabulary` sets and the lexer's copy), `test_program_context.py` (`ProgramContext` builds xref / flow / procedure index once, analyzers return or reuse them, a bare AST and a context give the same reports; dead code and dynamic calls are built once and shared by lint and recursion risk), `test_procedure_ranges.py` (one program with `X1` in two sections: `PERFORM X1 OF S2` and `PERFORM A THRU B` give the same ranges in `ProcedureIndex`, program flow, the constant folder and business rules; a top-level namesake is not reached, R10), `test_bug_patterns.py` (the seven bug-pattern lint rules, the IF END-IF attributes, `CalleeResolver` and `lint --callee-path`; the skill's rule count in `unit/test_cobol_analysis_skill.py`), `test_code_patterns.py` (the eight code-pattern lint rules: each with its look-alike, the JCL PARM linkage shape #852 and COMP-5 pointers #853, incl. CardDemo's shared `WHEN X WHEN X` group and an ELSE IF chain under `nesting-depth`; past twenty the skill writes the rule count in digits; `loop-variable` resolves `PERFORM X1 OF S2` / a THRU end / an unqualified target through the qualifier or its own section when two sections share X1, #358), `test_compiler_checks.py` (the ten compiler-check lint rules, `omitted_copy_lines`, level-88 `value_kinds`, GO TO after PERFORM VARYING AFTER UNTIL); per-statement I/O facts (files, SQL tables, CICS files) the CRUD matrix and `lu scan` share: `unit/analysis/test_io_facts.py` (incl. `TestCrudMatrixOnTheFacts`: the write target is the parser's first table, a hyphenated one whole; a subquery `S.T` sharing the target's name is read; a nested FINAL TABLE table keeps its own verb), the facts also pinned in `contracts/test_public_api_snapshot.py`; CRUD matrix: `unit/analysis/crud_matrix/` (a WORKING-STORAGE `DECLARE CURSOR`, #518), `unit/analysis/crud_matrix/` (EXEC CICS file control, data-item FILE caveat, #538), `unit/analysis/test_field_lineage.py` / `unit/analysis/crud_matrix/` / `unit/parser/` / `unit/analysis/test_io_logger.py` / `unit/analysis/io_sequence/` / `unit/analysis/boundary_inventory/` (Report Writer INITIATE/GENERATE/TERMINATE in CRUD, IOLogger, io-sequence, boundaries, lineage, #499); `unit/analysis/test_io_logger.py` (IOLogger: REWRITE FROM logs the FROM item, READ without INTO the FD's records, #573); `unit/analysis/test_linkage_checker.py` / `unit/analysis/test_lint.py` / `unit/analysis/xref/test_regressions.py` (ALLOCATE gives a based LINKAGE item storage; xref ALLOCATE / FREE roles); `unit/analysis/test_linkage_checker.py` / `unit/analysis/test_lint.py` (a LINKAGE 01 REDEFINES group shares its USING reference); `unit/analysis/test_cics_terminators.py` / `unit/analysis/unused_variables/` / `unit/analysis/xref/test_regressions.py` / `unit/analysis/test_lint.py` (an EXEC CICS literal option references no same-named item); `unit/analysis/unused_variables/` / `unit/analysis/xref/test_regressions.py` (SELECT key / padding items referenced in xref and unused-variables); `unit/analysis/xref/test_regressions.py` (xref records REPORT SECTION SOURCE / SUM / CONTROLS operands; PAGE-COUNTER / LINE-COUNTER are special registers); `unit/analysis/xref/test_regressions.py` / `unit/analysis/unused_variables/` / `unit/analysis/test_business_rules.py` / `unit/analysis/move_type_checker/` (a `DFHRESP` / `DFHVALUE` argument is no data name: xref, unused-variables, business-rules, move-type-check); `unit/analysis/xref/test_regressions.py` / `unit/test_sections.py` / `unit/analysis/unused_variables/` (SCREEN SECTION USING / FROM / TO bindings, their subscripts, LINE / COLUMN / colour values, and screen names: parser metadata, unused-variables, lint, xref); `unit/ims_segment_analyzer/`, `test_value_tracker.py` (also dynamic CALL targets: LINKAGE / READ / SQL / CICS receivers, MOVE fixpoint, #564; `SET p TO ENTRY` targets, #593, whose call-graph edge is in `unit/analysis/codebase/`), `test_dynamic_program_tables.py` (EXEC CICS LINK / XCTL / LOAD `PROGRAM(data-name)` candidates, subscripted operands, REDEFINES-over-FILLER program tables), `unit/analysis/test_value_tracker_reaching_move.py` (`site_values`: the MOVE just before a site in its block, not across an IF / PERFORM / group write, nor from a MOVE to a same-named item of another group) |
| Field lineage | `unit/analysis/xref/test_regressions.py` / `unit/analysis/test_lineage_graph.py` (#541: `IN` qualifier and partial chains in field-impact and MCP explain_symbol), `unit/analysis/test_field_lineage.py` (incl. `WRITE flat-REC FROM group` reaching the file at each field's own bytes; a RENAMES item traced through its THRU range, and the caveat when it cannot be placed, #485; SQL host variables under an OCCURS give inexact edges, #507; the MCP `explain_symbol` tests pin its byte range too; `TestSummaryLimit`: `summary_limit` cap, caveat, 0 and None), `test_lineage_graph.py` (`TestOpaqueCallHub`: an opaque callee's join through one hub node, linear in the arguments, same hits both ways, no hop or depth for the hub), `test_lineage_overwrites.py` (an unconditional MOVE / SELECT INTO between a write and a read in one paragraph marks the hit, a guarded or cross-paragraph one or an ADD does not; MCP `may_be_overwritten` sorted last), `test_lineage_jcl.py`, `test_sql_flow.py` (`TestUntracedCorrelationNames`: a sub-select / table function / FINAL TABLE correlation name is no table, #782; `TestLateralXmltableUnnest`: LATERAL / XMLTABLE / JSON_TABLE / UNNEST are no tables, #787); `unit/cli/test_lineage_cli.py` (incl. `--summary-limit`); `unit/analysis/test_field_widening.py` + `unit/cli/test_widen_check_cli.py` (`widen-check`: capacities, truncation cut once along a path, pre-existing / decimal / derived grading, narrowing feeders, layout through overlays / REDEFINES / LRECL / datasets / CALL and LINKAGE, same-layout, reports without PICTUREs; `TestRegressions`: an edited receiver with no sign symbol #757, a literal-subscript receiver #759, an inner REDEFINES only when it covers the change #760, ENTRY linkage both ways #761, sign and decimal point into an alphanumeric item #822, a CALL argument beside the widened field is no layout change; samples in `tests/cobol/samples/widening/`); `unit/analysis/test_io_facts.py` / `unit/analysis/const_fold/test_regressions.py` / `unit/analysis/test_field_lineage.py` (SAME RECORD AREA aliasing, lineage + constant folding); `unit/analysis/test_lineage_graph.py` / `unit/analysis/test_field_lineage.py` (a declared field with no value flow is found, CLI exit 0, MCP `found: true`); `unit/analysis/test_lineage_graph.py` (a bare name matching several fields: each traced, ambiguity caveat, MCP `ambiguous-name`); `unit/analysis/test_field_lineage.py` (receivers of one ADD/SUBTRACT/MULTIPLY/DIVIDE/INSPECT/STRING/UNSTRING do not feed each other); `unit/analysis/test_lineage_graph.py` (impact text lists the port hits the JSON does); `unit/analysis/test_field_lineage.py` (a non-literal reference modifier reaches every field, inexact in MOVE and non-MOVE statements alike, with a caveat); `unit/analysis/test_field_widening.py` / `unit/analysis/test_lineage_graph.py` / `unit/analysis/test_field_lineage.py` (`check widen` judges a reference-modified use of the field by its window: `refmod` out of range / shifted digits, a non-literal start unchecked, the edge `source_window` / `target_window` JSON, #223); `unit/analysis/test_lineage_graph.py` (an I-O DD, a BY REFERENCE outside CALL and a LINKAGE parameter are impact hits; a join still hides the port); `tests/workspace/agent/mcp_tools/` (MCP lineage steps cite the program or copybook file a line is really in); lineage + constant folding), `unit/cli/` / `unit/analysis/test_lineage_jcl.py` / `unit/analysis/test_lineage_graph.py` (DFSORT JOINKEYS / `OUTFIL FILES=` steps, the unread-sort-step caveat); lineage + constant folding), `unit/analysis/test_lineage_jcl.py` / `unit/cli/` (SORT / IEBGENER control statements from a dataset: reformat + caveat); lineage + constant folding), `unit/analysis/test_lineage_jcl.py` / `unit/copybook_expansion/` (ICETOOL TOOLIN operators, dataset SYSTSIN / TOOLIN caveats, incl. a dataset SYSTSIN beside PARM programs, R1); lineage + constant folding), `unit/analysis/test_lineage_jcl.py` / `unit/cli/` (`*.INVOKE.PROCSTEP.DD` / in-PROC referbacks, unresolved-referback caveat); lineage + constant folding), `unit/analysis/test_lineage_jcl.py` / `unit/cli/` (every IKJEFT01 `RUN PROGRAM` bound); lineage + constant folding), `unit/analysis/test_lineage_jcl.py` (IDCAMS REPRO with a command-word DSN qualifier); lineage + constant folding), `unit/cli/` / `unit/parser/` (`jcl --bindings` -> `field-impact --bindings`, row validation, overrides listed once); samples in `tests/cobol/samples/lineage/` |
| Record data | `regression/test_large_repeat_factor_picture.py` (PERF-C1: `X(33554436)` sized from runs, under 5 MB peak), `unit/generators/data/layout/` (#524: FLOAT-/BINARY-* sizes, with or without the USAGE keyword; unknown USAGE words), `unit/test_if_parser_comprehensive.py` / `unit/generators/data/layout/` (#468: level-88 `THRU` with a figurative end), `unit/generators/data/test_encoding.py` (`TestHexLiteralBytes`, `TestFiller`, `TestDbcsCaveat`, a huge-exponent cell is a `RecordEncodingError`, #80), `test_editing.py`, `test_variable_length.py`, `test_layout_offsets.py`, `test_compare.py`, `test_views.py`, `test_decoding.py`; `unit/generators/data/values/` / `unit/generators/data/layout/` / `unit/cli/`, `unit/generators/data/values/` (an edited field's bytes must be exactly an edited form), `unit/generators/data/layout/` / `unit/generators/data/values/` (`PIC U(n)` is 4n bytes in data-items and record images), `unit/generators/data/layout/` / `unit/generators/data/values/` (a group VALUE sliced over its fields; a numeric slice read as digits at the field scale), `unit/generators/data/values/` / `unit/generators/data/layout/` (a declared currency sign in a record image, a multi-character string and a letter `PICTURE SYMBOL` sized and round-tripped, caveat for two symbols in one picture), `unit/copybook_expansion/` (`data-items` / MCP `record_layout` on a bare copybook; MCP caveats a wrapped copybook and never wraps a program file); gen-fixtures scenario planning: `unit/analysis/boundary_inventory/` (an unresolved SQL host variable / ACCEPT target counts its boundary unresolved; OCCURS arrays named unsupported), `unit/analysis/boundary_inventory/` (SORT/MERGE USING/GIVING files named in `unresolved`), `unit/analysis/const_fold/test_regressions.py` / `unit/analysis/boundary_inventory/` (cached/memoised folds equal fresh ones; the memo is never shared and is keyed on `success_skipped`; the bundle equals an uncached run; the cache does not keep a folded program alive), `unit/analysis/boundary_inventory/` / `unit/program_fixtures/test_bundles.py` / `unit/cli/` (an unmodeled SEARCH AT END is missed, `--strict` exits 2; a WHEN OTHER after not-boundary-fed WHENs is missed for their reason, `--strict` exits 0; a WHEN OTHER after a THRU range or arms on different fields is targeted), `unit/analysis/boundary_inventory/` / `unit/program_fixtures/test_bundles.py` (compound EVALUATE TRUE WHENs modeled and negated by later arms; WHEN OTHER after ranges; a loop-ending arm never merged; a branch below a STOP RUN arm keeps a staying arm), `regression/test_evaluate_figurative_when.py` (WHEN SPACES / 'SPACES' / OTHER all targeted), `regression/test_shared_paragraph_callers.py` (each arm of a PERFORM THRU range or SECTION reached from several guarded places is targeted once per caller, `verified`; one caller gets none; `unit/program_fixtures/test_bundles.py` keeps the base scenario's gap) |
| CLI | `unit/cli/test_check_cli.py` / `unit/cli/test_lint_ci.py` (a revision flag starting with `-` is a usage error, and the git helpers refuse one, #25), `unit/test_cobol_analysis_skill.py` (every subcommand and flag the `cobol-analysis` agent skill names exists; its lint rule list is `lint.RULES`), `unit/cli/test_output_identification.py`, `test_source_format_flag.py`, `test_profile_output_flags.py`, `test_analyzer_cli_gaps.py`, `test_new_subcommands.py`, `test_lint_subcommand.py`, `test_lint_ci.py` (the `line-length` rule, every line past column 80 once each in text and SARIF output, multi-file lint and its exit codes, `--changed-since` against a scratch git repo incl. nested copybooks, `--format github` (with `GITHUB_WORKSPACE` cleared where a test expects paths as given, since CI sets it), the pre-commit hook file), `test_lint_new_code.py` (`--new-code-since` / `--scope` against a scratch git repo: only new lines, a rule scoped `all`, `rule/KIND`, untracked and copybook changes, `lint.scope`, `--summary-file`, the diff parser; the README's `--new-code-since` example needs git like `--changed-since`), `test_check_cli.py` (`check` against a scratch git repo: folder discovery, the plan (copybook users, callers, jobs, PROC users), only new findings vs HEAD / `--since`, renames, `missing-dd`, `--hook` exit 2 and silence, `--format github`; and `unused` with and without `--jcl`), `tests/workspace/cli/test_agent_cli.py` (moved with the command to `lucille.workspace`, R11; `ask`: the checkout scan (PICTURE items only, read datasets), the route per kind of question and no guess for undeclared names, `--copybook-path` without a `lucille.toml` and a failed command reported (#955), `--hook` context, silence and never raising, the plugin's `ai/plugins/cobol/hooks/ask-prompt.sh` end to end, a dataset question answered with lu jcl lineage over a PROCLIB (`job_dirs`, `proc_base`); `init`: the marked block in AGENTS.md / CLAUDE.md, refresh in place, `--file .github/copilot-instructions.md` creating `.github/` (never a folder outside `--root`; a file in the way exits 1), a block a `cobol-parser init` or `zlens init` wrote replaced in place, `lucille.toml`, `--dry-run`; `contracts/test_cli_report_caveats.py` and `test_debugging_mode_lines.py` list both), `test_lint_policy_cli.py` (the default `--min-severity` per format, `--disable`, `--severity`, `--exclude`, `--baseline` / `--write-baseline`, inline suppression end to end, `--workers 1` and `2` giving the same report, `--max-file-bytes` (several files, and one file refused), `--timeout`, a bad `--timeout`, the isolated workers' warm-up (#58), the `DFHAID` stand-in, `--strict-copybooks`, the new `lint:` keys of `lucille.toml`; the lenient missing-copybook caveat in `unit/cli/` / `unit/test_ibm_enterprise.py` / `unit/copybook_expansion/`), `unit/analysis/test_lint_policy.py` (`parse_suppressions` / `apply_suppressions` incl. a directive in a copybook and one inside a literal, severity overrides, the baseline round trip without lines and its per-program counts, the 2026-11-06 noise cuts, FILE_LEFT_OPEN always placed, the system copybook stand-ins), `test_expand_source_map_cli.py` (a copybook the column pass cannot re-read through `read_program_source` gets no column), `test_gen_data_cli.py`, `test_compare_cli.py`, `test_record_layout_copy_expansion.py`, `tests/workspace/cli/test_jcl_cli.py` (+ `unit/cli/` / `unit/test_jcl_adapter.py` / `unit/parser/`: `jcl --program` under IKJEFT01 / DFSRRC00, and `effective_programs` following `lucille.jcl.api.launched_programs` (TSO `CALL`, PARM-borne `RUN PROGRAM`, DFSRRC02, R1); `unit/cli/`: `--dd-map --program` keeps only that program's steps' datasets for a ddname two `PGM=` steps share), `tests/workspace/cli/test_defs_cli.py` (`defs` per kind, `--kind`, `--strict`) and `test_definition_members_cli.py` (`dclgen-check --ddl`, `ims-dli --psb`; the library side in `unit/analysis/test_dclgen_check_ddl.py` and `test_ims_psb_check.py`), `tests/workspace/cli/test_question_commands.py` (`slice`, `brief`, `callers-of`, `where-from`, `find-statements`, `dataset-users`, `jobs-running`: each `--json` equals the MCP tool's own answer for the same arguments, the text form, cwd paths made relative to `--root`, `--root`'s `lucille.toml`, exit 1 / 2; `contracts/test_cli_report_caveats.py` and `test_debugging_mode_lines.py` list them as envelope printers without parse flags; cobol's tables naming them, the text renderer, a `commands` mapping missing a slot, and every command of the `--help` question table running under `lu`: `test_question_command_tables.py`; the removed lucille.cobol.agent alias: `tests/test_removed_module_aliases.py`), `test_codebase_cli.py` (xref, diff (incl. CMD-C6: `old_origin` / `new_origin` under copybook expansion), codebase-graph, copybook-impact), `test_redundancy_scan_subcommands.py` (incl. CMD-C5: `redundancy` and `scan --analyzer redundancy` mark copybook fields `from_copybook` as `unused-variables` does), `test_project_config_cli.py`; `test_project_config.py` (+ #550 `~`/`$VAR` expansion, missing directories reported); `regression/test_config_define_multi_file_commands.py` (#324; no `source_format` warning for the data commands), `unit/cli/test_missing_copybook_modes_cli.py` (`batch --copybook-path` / `--strict-copybooks` and `unexpanded_copybooks`; `expand` and `gen-fixtures` lenient on a missing member, `--strict-copybooks` exit 1), `unit/cli/test_lint_ci.py::TestAddLineLengthFindings` (each file of the source map resolved once), `integration/test_dot_graphviz.py` (program-flow and codebase-graph DOT rendered by a real `dot`; skipped without graphviz, which CI installs) |
| Program units / models | `unit/parser/` (`procedure_count` skips DATA DIVISION sections; `parser_version` is the package version; no `created_at`), `regression/test_nested_program_units.py`, `unit/parser/` / `unit/analysis/codebase/` / `unit/test_portfolio.py` (nesting vs stacking, CALL scope in codebase-graph / MCP / scan depth), `unit/analysis/xref/test_regressions.py` / `unit/analysis/test_field_lineage.py` / `unit/analysis/move_type_checker/` (GLOBAL items in contained programs: xref, MCP explain_symbol, lineage, move-type-check), `unit/test_models.py` (`TestNodeEquality`; the JSON-reader tests went with the reader on 2026-11-24, as did the `CobolProgram` query-helper tests in `unit/test_program_model_branches.py`, `unit/test_division_context.py` and `regression/test_program_model_helpers.py`) |
| Parser options (#69) | `unit/test_plugins_options.py`, `unit/test_plugins_options_additional.py` (`MemoryConfiguration` validation, `SerializationConfig`, `ParseStatistics`, the error classes; they ignore the `DeprecationWarning` the unenforced memory fields now raise, which `tests/test_frontend_contract.py` pins) |
| COMMAREA copies (2026-12-04) | `unit/generators/test_commarea.py` (the records a CICS program fills from DFHCOMMAREA and where; inexact, double, short, overlapping or oversized copies left out; a witness on a copied record reaches `entry_parameters` with `entry_copies` and a covering EIBCALEN; none when EIBCALEN is 0; EIBCALEN never negative, in the entry row or a CALL handed the EIB) |
| CICS exits end an arm (2026-12-05, #109) | `unit/generators/test_cics_return_ends_arm.py` (an IF arm ending with EXEC CICS RETURN / XCTL / ABEND, RESP or not, is in `ending_arms`; SEND is not) |
| Scenario path conditions | `unit/program_fixtures/test_bundles.py` (a paragraph PERFORMed from one guarded arm takes its guard; several guarded sites make the scenario unverified; a guarded `PERFORM` of a SECTION folds its guard, a section fallen into needs none, #310) |
| OCCURS expansion caps | `unit/generators/data/layout/` / `unit/generators/data/values/` (nested tables bounded at 100,000 FieldSpecs per table, weighted by the fields per occurrence inside another table, an outermost table expanding whole (`unit/analysis/test_corpus_analyzer_findings.py`), every cut table named in gen-data / views / gen-fixtures -- those two tests monkeypatch both caps small to stay fast, #376) |
| gen-data / decode round trip, same seed | `unit/cli/` / `unit/generators/data/values/` / `unit/program_fixtures/test_bundles.py` (an all-FILLER header 01 picked by neither gen-data `--format record` nor decode; `--list-views` `framing_length` / `lrecl` at the FD LRECL; `--max-occurs` / `--include-redefines` shift no other field between the CSV and the record image; accented VALUE text round-trips in an ASCII image; gen-fixtures `branches` scenarios share an unpinned READ fixture and keep unpinned fields at the happy path's values) |
| Named REDEFINES record | `unit/generators/data/values/` / `unit/analysis/boundary_inventory/` / `unit/generators/data/layout/` (#254: `gen-data --record R2` on `01 R2 REDEFINES R1` generates R2's fields and its record image decodes back through `--record R2`; the default pick still takes R1; a nested REDEFINES stays out; `READ F INTO WS-DTL` with `01 WS-DTL REDEFINES WS-HDR` gets a READ fixture and verified branch scenarios; the `--record` hint lists a redefining record) |
| Procedure copybooks, call-check holes, le-info | `unit/generators/data/layout/` / `unit/analysis/test_call_interface.py` / `unit/cli/` (a member of PROCEDURE DIVISION code is no record for gen-data / `wrap_copybook_fragment`, a DCLGEN or `COPY`-first member still is; call-check leaves a group around an unexpanded `COPY` unchecked, caller and callee side, and still flags a complete short argument; `le-info` answers known names beside an unknown one) |
| Sweep N1-N4 / O1-O6 | `unit/analysis/test_call_interface.py` / `unit/generators/data/values/` / `unit/analysis/io_sequence/` / `unit/analysis/test_lint.py` / `unit/program_fixtures/test_bundles.py` (call-check lines on disk, `origin_file` for a CALL in a copybook; a short argument to `X(32767)` is info; an ODO counter in another 01 stays in range; tag-only lines keep a procedure copybook fixed-format and refused; AT END arms forked in io-sequence; no lint finding for a GO TO loop with an exit; comment-only past column 80 only a warning; USING-only LINKAGE reworded as info; MCP budget trims caveats and cut records; FILE STATUS guards passed by scenarios below them; follow-up: an AT END / IF arm that closes and GOes TO a STOP RUN, and an AT END that closes and sets a PERFORM UNTIL flag, are no FILE_LEFT_OPEN, while the same shapes without the CLOSE still are). Also `unit/cli/test_lint_ci.py` (comment past 80 a warning) and `unit/analysis/test_lint_policy.py` (escapable GO TO loop not linted) |
| PERFORM THRU + GO TO (bug hunt after #903) | `unit/analysis/io_sequence/` (an AT END / IF that closes and GOes TO the exit of a `PERFORM ... THRU` range or SORT input procedure returns the file closed; the same without the CLOSE is still a DOUBLE_OPEN; a range replay does not leak its GO TOs into the main walk; a closed loop resumes at its own exit) |
| Root-cause table 2026-11-13 | `unit/generators/data/values/` / `unit/generators/data/layout/` / `unit/analysis/test_recursion_risk.py` / `unit/analysis/test_lint.py` / `unit/program_fixtures/test_bundles.py` (N3: a FILLER-only ODO table's counter stays in range in the CSV layout; N4: a member opening with `USING ...` / `END-IF` is procedure code; O2: a PERFORM of the next paragraph plus fall-through is no cycle, a real GO TO loop through the same hop still is; O3: text after a column-72 period is info, unless the period is inside an open literal (#908); O5: a budget above the bare answer is met, lists go before the cut record; O6: a guard on a flag set by a PERFORMed check is verified, a second write keeps it unverified with the field named in the gap) |
| Bug hunt 2026-11-14 (PSB, qualified stubs) | `unit/analysis/test_ims_psb_check.py` (`test_replace_and_delete_include_get`: a GU/GN under PROCOPT R or D is allowed, under I it is not; `test_an_inherited_procopt_is_named_on_the_pcb`), `unit/generators/test_entry_parameters.py` (a write to `LK-Y OF LK-OTHER` stubs neither a same-named field in another record nor, through a REDEFINES view, the field it overlays) |
| ims-dli --psb held calls | `unit/analysis/test_ims_psb_check.py` (`*_issue_553`: a REPL / DLET with no SSA is judged against every SENSEG of the PCB, nothing when all grant it (one SENSEG A under PCB G), a `procopt` finding when none does (one SENSEG G under PCB A; own PROCOPTs listed; all inheriting the PCB's names the PCB), a caveat when they disagree (the issue's PCB G with CUSTOMER A and ADDRESS inheriting G), worded by the reason (no SSA, or an SSA whose segment could not be resolved); a REPL / DLET / ISRT naming its segment is judged by that SENSEG as before, #553) |
| Issues #896-#898 | `unit/test_portfolio.py` / `unit/analysis/test_technical_debt.py` / `unit/copybook_expansion/` (a not-found member keeps the health grade with one caveat naming it, a failed expansion still withholds it, scan counts the file as degraded, the `health` subcommand), `unit/copybook_expansion/` (free-form members indented 0-6 spaces read free under either default, column 8 and sequence-numbered members stay fixed (incl. short unpadded numbers before EJECT / SKIP2 / COPY), the fields keep names and levels), `unit/test_jcl_adapter.py` (a step inside IF with COND= keeps `if_condition` and `cond`, IF-only / COND-only / neither, the MCP `jcl_job` rows and `run_order`) |
| gen-data `--unique` | `unit/generators/data/values/` (`TestBlankRateAndUniqueFields`), `unit/generators/data/layout/` / `unit/cli/` (narrow VALUE / level-88 text stays distinct, exhausted PICTURE and unknown name become caveats, #526) |
| VALUE vs JUSTIFIED / BWZ | `unit/generators/data/layout/` / `unit/generators/data/values/` (a VALUE-clause cell is written unjustified and unblanked, level-88 / generated cells are not, decode round-trip, #558) |
| Dialect tables | `unit/test_ibm_enterprise.py` (intrinsic, LE and DL/I tables), `unit/analysis/crud_matrix/` |
| gen-fixtures register branches | `unit/analysis/boundary_inventory/` (EVALUATE on a CALL's RETURN-CODE drives the CALL mock, #839; branches on SQLCODE drive the SQL fixture's status with realistic codes and verify, #840); `unit/generators/test_scenario_verification.py::TestCallReturnCode` (#831); `regression/test_issue_435_witness_status_call_counts.py` (a scenario whose SQLCODE witness, or EIBRESP pinned in the EIB, is not 0 keeps only the failing statement's `call_count` and no `field_equals`; the happy path keeps them all, #435); `regression/test_issue_435_failure_arm_without_exit.py` (a failure arm that cannot leave the path keeps the downstream counts but READs: EVALUATE SQLCODE keeps COMMIT, a FETCH loop keeps OPEN / CLOSE, an EIBRESP2 arm keeps everything; GOBACK / GO TO / CICS RETURN / CEE3ABD / a PERFORMed GOBACK / WHENEVER GO TO still drop them) |
| gen-fixtures shared CICS RESP | `regression/test_issue_525_shared_cics_resp_witness.py` (two commands sharing `WS-RESP`: each error arm's scenario fails only the command its decision reads, the other answers 0, verified; a command PERFORMed just before an EVALUATE answers it; a decision no command can be tied to keeps the witness on every command, unverified with a gap naming the field; `answered_by` / `response_sites` across the same paragraph, a THRU range, a MOVE / CALL argument in between, another arm, a looping PERFORM, an unknown target; `None` for a command the run may skip: after a GO TO x-EXIT or EXIT PARAGRAPH in a PERFORMed range, in an inline PERFORM body, a PERFORM inside one, after NEXT SENTENCE, whose error-arm scenario is unverified with every command failing; a guard GO TO in the decision's own paragraph, a GO TO after the command and a command after an inline PERFORM keep the answer; an untold success arm with witness 0 stays verified, #525); `regression/test_issue_527_nested_cics_resp_checks.py` (a WRITE and its check nested in the READ's success arm: the inner error arm is targeted and verified with READ 0 and WRITE failing, an inner EVALUATE too; tied conjuncts sit on `CICS@<line>.WS-RESP` with the shared field's picture, column and record; an untold inner check stays on `WS-RESP`, unverified; two commands' error arms are not merged; boundary values still give every command the extreme, #527); `regression/test_issue_529_browse_loop_resp.py` (a browse loop's READNEXT and its IF / EVALUATE check in one inline PERFORM body: the error arm fails only the READNEXT, STARTBR answers 0, verified; a READNEXT in a loop the check is not in (the check after the loop, a nested inner loop, a sibling loop) answers nothing; a loop testing `WS-RESP` before each pass (a retry loop, a check above the READNEXT, a VARYING) answers nothing and the retry error arm fails every READ, unverified, while WITH TEST AFTER still answers; so does a loop on a copy of `WS-RESP` (MOVE, COMPUTE, two MOVEs, a MOVE to its group, its level-88), while a field set from a literal still answers; so does a loop on a flag set from an earlier answer (in an IF arm, an EVALUATE arm, a paragraph PERFORMed or reached by GO TO from such an arm, a SET of its level-88, a MOVE of EIBRESP, an unconditional MOVE before the loop from a field set in the arm, with a reference modification or through a second field; also a field READ R0 reads into) and that IF flag's error arm fails every READ, unverified as on main, while a flag with only a VALUE clause, or reset before the loop by a MOVE of a literal, a SET TO TRUE or an INITIALIZE (plain or replacing with a literal), still answers, #529) |
| gen-fixtures loop entry | `regression/test_issue_534_loop_entry.py` (an arm in a loop whose first test the starting values meet, `VARYING ... UNTIL WS-I > WS-MAX` with `WS-MAX VALUE 0` or `PERFORM 0 TIMES`, reads unverified with "never runs"; a loop the starting values enter, `WITH TEST AFTER`, `3 TIMES`, a bound reset before the loop, a flag only the out-of-line body sets, a batch loop after a priming READ (MOVE or SET of a level-88 in AT END) stays verified; a flag set from an answer or the record before the loop gives a "PERFORM@" gap; an out-of-line retry loop and a loop on a second RESP field pin the earlier command's answer to enter, tied to that command; a counter with a VALUE drops out of the entry test and the browse answer is pinned; a browse loop with no priming read (`UNTIL WS-RESP = ENDFILE` / `NOT = NORMAL`), also with an ENDBR after the loop or in a paragraph PERFORMed later, a flag only a READ INTO in the body sets (inline or out of line, or written after the loop), a flag set from an earlier answer or the record get no entry and keep both arms as on main; a STARTBR before the loop answers its entry; a flag blanked by a group MOVE SPACES / INITIALIZE folds to "never runs" when tested `NOT = 'Q'` and adds nothing when tested `= 'Q'`; a flag in an FD record set by MOVE SPACES / INITIALIZE / a literal before a priming READ (inline or PERFORMed), in a second 01 of the FD, in an SD record a RETURN fills, in an EXTERNAL record or LINKAGE item a CALL may change, or in a working-storage record any item of which (or of a record redefining it) an ADDRESS OF names in a SET or CALL, or GLOBAL, is never folded and keeps both arms as on main, #534) |
| gen-fixtures comparison by category | `regression/test_issue_383_verification_alphanumeric.py` (an alphanumeric field compares characters, #383), `regression/test_issue_441_numeric_field_quoted_literal.py` (a numeric field against a quoted literal compares its zero-padded digits with the space-padded literal: `= '5'` on `PIC 9(3)` unsatisfiable, `= '005'` solved and verified, signed fields and other-width orderings reported, #441) |
| gen-fixtures CALL arguments | `regression/test_call_function_argument.py` (#579), `unit/program_fixtures/test_bundles.py` / `unit/analysis/boundary_inventory/` (literal / figurative / OMITTED / LENGTH OF / ADDRESS OF arguments are no resolution gap, #582; a subscripted / reference-modified one says why it gets no value) |
| gen-fixtures CICS options | `unit/analysis/boundary_inventory/test_cics_literal_options.py` (a quoted `FILE('CUSTFIL')` is no record even when a working-storage item has that name, and `generate fixtures` keeps it out of the READ's layout, columns and rows; unquoted `FILE(CUSTFIL)` still names the item, #521) |
| gen-fixtures csv-dir | `unit/program_fixtures/test_bundles.py` (`write_csv_dir`, MANIFEST shape), `unit/generators/data/layout/` (the empty-input scenario's READ gets a header-only CSV, #568) |
| OCCURS KEY / INDEXED BY order | `unit/data_items/` / `unit/analysis/xref/test_regressions.py` / `unit/analysis/ast_diff/test_regressions.py` (#542: OCCURS KEY/INDEXED BY in either order) |
| AWS CardDemo gaps | `unit/test_carddemo_gaps.py` (`ADD n TO ZERO GIVING x` parses and a literal without GIVING still errors; `project.proc_path` resolution and missing folders; `load_jobs` over several PROC folders, first wins; the MCP server expands a suffix-less cataloged PROC member only from `proc_path` folders inside its root, with a caveat otherwise, and a `.prc` member without any; an IDCAMS `SYSIN` dataset is named in a note) |
| SARIF | `unit/analysis/test_sarif.py` (levels, rules/`ruleIndex`, `%SRCROOT%`-relative vs absolute URIs, no line -> no location, `origin` over `location`, notifications; `lint` / `scan` (file-level lint, copybook findings in the copybook, failed file) / `call-check --format sarif` through the CLI) |
| Facts cache | `unit/test_facts_cache.py` (`FactsCache` stamps, settings/namespace separation, corrupt entries; `scan --cache-dir`: a hit, then a miss for an edited program, copybook, new member in a copybook dir, an edited wrapper copybook that only COPYs another (#763), other options; the cache key follows the build fingerprint, #61); `unit/analysis/codebase/` (the edge index: linear growth, follows appended, replaced and same-length in-place changes, not pickled) |
| MCP server | `tests/workspace/agent/mcp_tools/` (no SDK: guard, cache incl. a copybook added after a miss, caveats incl. one missing member among several, `lucille.toml` re-read on edit, `TestConfigCannotWidenTheGuard` (#544: `copybook_path: [/]` reads nothing outside, a parent-dir `lucille.toml` ignored, an outside copybook dir serves `FOO.cpy` / an extensionless member but not `secret.txt` or dotfiles, `..` and symlinks out refused, home / its ancestors / root ancestors / hidden / system dirs refused, `--config` under the same rules, the refused-directory caveat), each tool, copybook fields linted as info like the CLI, special registers, `TestReadSource` incl. a window larger than the cap keeping the cited line, #537), `program_brief` / `callers_of` / `record_layout` (every cited line checked against the file; PERFORM THRU, FILLER, a failing analyzer, reachability agreeing with dead-code after a PERFORMed paragraph or THRU range, #486), `test_mcp_codebase.py` (`TestOtherSources`: without the PL/I and assembler parsers, a CALL into assembler under the root is `in_workspace_not_analyzed`, not missing; lineage paths shared with `from_hit` rebuild the `full_paths` ones, exact hits first, `trail_ends`; the root-wide indexes: what counts as a program, built once and kept out of the parse cache, rebuilt on an added or edited program; symlinks out of the root skipped, progress while indexing;
program-level `callers_of` incl. dynamic CALLs, a dynamic CICS LINK and a duplicate PROGRAM-ID; copybook impact with COPY lines; field lineage across a CALL and a JCL job, with and without lu jcl, and through an expanded copybook; `codebase_overview` incl. clones across programs, and a copybook paragraph body under each program's own header is none, #470), `test_mcp_v3_tools.py` (`business_rules` cited lines, kind / procedure filters, technical rules opt-in; `diff_programs` each side cited in its own file, category filter; `decode_record` EBCDIC round trip from `gen-data`'s encoder, `lucille.toml` charset default, paging with `skip`, a REDEFINES view, trailing bytes, the 16 MiB read cap (fixed records paged past it by seeking; a separator framing stops there with no `next`); `gen_fixtures` determinism, seed from `lucille.toml`, arm coverage, callee dirs outside the root skipped, a callee symlinked from outside the root not read; a raising analyzer as `analyzer-failed`; every prompt naming real tools), `tests/workspace/agent/mcp_jcl_tools/` (skipped without `lucille.jcl`: `jcl_job` cards cited in the job file or the cataloged procedure member, overrides told apart by the card text, in-stream data capped, filters, errors; `jobs_running` SELECTs bound to DDs, launcher steps, an IBM-supplied procedure (`EXEC DLIBATCH,MBR=`) not under the root expanded from lucille jcl's template under its own caveat (#744; the adapter side in `unit/test_jcl_adapter.py`, which also checks that a JOB card inside in-stream or JES3 `//*DATASET` data does not split the deck), `dds_not_coded` skipping OPTIONAL / SD / ASSIGN USING files, source found by PROGRAM-ID; `dataset_users` GDG base / exact / wildcard matching, `TestAccessFromTheProgram` (DISP=SHR opened OUTPUT is a write, with `access_because` citing the OPEN; IDCAMS REPRO, SORT OUTFIL, ICETOOL FROM/TO roles; an unknown program falls back to DISP), job-level DDs, temporaries; `TestReviewFixes`: a `.cbl` never shadows a `.prc` member, concatenation members after an override cited card by card, an unparseable source keeps the steps, a utility parses no program; z/OS filter wildcards; `TestProcedureLibraries`: a `JCLLIB ORDER=` folder, an ORDER list continued over cards, a missing JCLLIB library as a caveat, a suffix-less `proc_path` member, a `.jcl` member of a `SYS1.PROCLIB` folder expanded and not read as a job; the `jcl` index rebuilt on an added file, a failing file named, every tool naming the install command without the extra; the in-memory session is in `tests/mcp/test_cobol_session.py`), `test_mcp_languages.py` (an assembler statement that raises, through a `lucille.asm.api.MacroLibrary` stand-in, keeps the file's other calls with a `partial-parse` caveat, #74; skipped without `lucille.pl1` / `lucille.asm`; over `tests/cobol/samples/mixed/`, a PL/I driver, a COBOL subprogram and an assembler routine run by one JCL job: PL/I aliased calls kept as the real program, assembler ENTRY names / `EPLOC=` / EXEC CICS LINK and XCTL, the index re-reading only changed files; one call graph across languages incl. a cycle and a COBOL CALL to an assembler ENTRY name, program-level `callers_of`, `check_claims` `calls` / `copies`, `included_by_other_languages`; the PL/I and assembler `program_brief`, COBOL-only tools refusing such a file; `jobs_running` / `jcl_job` naming the source, the PL/I brief's `run_by`, an included member's `member_files`, `coverage` by language; without the parsers the install commands; a parse that raises named; the suffix copies equal the packages' and importing `languages` loads neither parser; a PL/I lexer problem as a caveat), `tests/workspace/agent/mcp_tools/` / `test_mcp_facts.py` / `test_mcp_languages.py` (the round 5 benchmark fixes: a restart loads no heavy facts until `where_from`, a missing heavy column recomputed, the core rows without heavy fields; unresolved dynamic calls and JCL gaps elsewhere counted, those naming the program spelled out; `coverage` and REXX `sources_not_analyzed`; a `.mlc` twin, `jobs_running` `sources`, `follow_calls` reaching assembler at depth 2; overview `language` / `path` filters incl. a glob and an unknown language; `run_by`; the languages index from cache; `warm_indexes`)`tests/workspace/agent/mcp_tools/` / `tests/workspace/agent/mcp_jcl_tools/` (round 6: a `path` filter scopes every overview section, three clone members with one truncation entry, a glob keeps its members; `program_brief(follow_calls=True)` with each callee's files and tables, `at`, `also_called_by`; `jobs_running`'s `jobs` flow: reads / writes by open mode, `fed_by`, in-stream and member SYSIN cards from the nearest folder), `tests/workspace/agent/mcp_tools/` / `test_mcp_navigation.py` / `tests/workspace/agent/mcp_jcl_tools/` (round 7: `unreachable_reasons` for a paragraph nothing names, one named only from dead code and one after a PERFORMed paragraph; `copied_at` on a caller in a copybook; `explain_condition()` for COND codes, EVEN, ONLY and a compound; IDCAMS DELETE / DEFINE / REPRO in SYSIN as `dataset_users` rows and job-flow writes, with `condition_means`), `tests/workspace/agent/mcp_jcl_tools/` / `test_mcp_navigation.py` (round 8: `parse_sort_control()` / `map_sort()` keys, OUTREC, literals, partial fields, INCLUDE before INREC, an edit mask not mapped, `read_back()`; `jcl_job`'s `sort_layout` from a READ INTO in another job and `output_read_as` through a REPRO into a KSDS, `run_order`, a REPRO OUTFILE as a write and an IEFBR14 delete; the job flow's `sort_layout`, none for a utility query; COPY vs EXEC SQL INCLUDE and `brought_in_by`; `program_brief(follow_calls=True)` `implementations` of a callee with a VSAM and a DB2 source, the step whose DDs pick the VSAM one, an OPTIONAL DD not needed, no step coding them, one source and no comparison), `tests/workspace/agent/mcp_tools/` / `test_mcp_navigation.py` (round 10: `call_type` for a CALL literal, a CALL identifier, a PL/I FETCHABLE and a plain EXTERNAL ENTRY; `runs_as` from EXEC CICS, DFHCOMMAREA, a JCL step and a subroutine's callers, absent when nothing says, on `call_tree` rows; `commented_out` for a COPY on a comment line), `tests/workspace/agent/mcp_tools/` / `tests/workspace/agent/mcp_jcl_tools/` (round 12: `not_affected` folder neighbours, absent when every one copies the member; the job flow's `step_count` and `run_order`; `access_because` in `tests/workspace/agent/mcp_jcl_tools/`; round 14: `programs_by_role`, `jobs_by_effect` (IDCAMS DELETE and an IEBGENER write from its SYSUT1 vs a read-only job, `copied_to`), `member_files_to_change` for a copybook and a PL/I include of one member)), `tests/workspace/agent/mcp_tools/` (the CardDemo benchmark: an XCTL site listed only under the program its MOVE sets, untraced dynamic sites only counted for a name no literal holds, `jobs_running` DD access from the OPEN mode, `dataset_users` `cics_programs` through a CSD and its caveat without one, `_trail_caveats()`), `tests/workspace/agent/mcp_jcl_tools/` / `tests/workspace/agent/mcp_tools/` / `test_mcp_navigation.py` (link-edit decks: a dangling `.lnk` symlink, an edit in place, a symlink out of the root, #84; held-out round 1: `control_flow_notes` for falling off the end, the fall-through chain, an FD never OPENed and one never CLOSEd, none for a program that PERFORMs and ends, an SD never said unopened; `also_declared_in` for a comment-only twin and `compare_sources()`; EXEC SQL tables as `find_statements` operands qualified and bare, a cursor OPEN as a read, `dataset_users`' `sql_programs`; a DSNTIAD member and an in-stream DSNTIAUL unload as `db2 sql` rows with `copied_to`, `_sql_tables()`; `parse_deck()`, `link_edited_into` on `callers_of` and `link_edit` on the brief; `other_forms` both ways between EXEC DLI and CALL 'CBLTDLI'; the search checklist in `INSTRUCTIONS`); `unit/test_sql_statements.py` (#770: `#@$` in DB2 table names), `tests/workspace/agent/mcp_jcl_tools/` (#252: a JOINKEYS application's keys, OUTREC and read-back name no SORTJNF1 field, through `jcl_job` too; SUM FIELDS=NONE and totalled fields reported, through INREC and with no reformat, a SUM in a copy or with an unread field not mapped whole; a JOIN inside an operand, an unbalanced join statement, OUTREC read back through INREC, SORTJNF2 coded first), `test_mcp_argument_handling.py` (`lint` rules / severity in any case; `where_from` / `impact_of_change` limited by `program` without `file`, unknown one an error; a name only another unit of the file declares named in `declared_in_program_units`; `define: [X=]` empty like the CLI; lint columns on an EBCDIC program are on-disk columns), `test_mcp_navigation.py` (`read_procedure` lines equal the file, ends before the next header, a COPY segment in the member, sections; `find_statements` by verb / prefix / operand + role / literal / paragraph, a copybook statement found and a comment not, the index rebuilt on an added program), `test_mcp_claims.py` (every kind confirmed and contradicted on the enterprise and lineage samples, a flow through a SELECT INTO overwrite not checkable, dataset access with lu jcl, unknown kind / missing field / cap / no claims), `test_mcp_claims_storage_and_names.py` (`flows_to` by whole names, not substrings, #776; `writes_field` / `sets_only_in` through a parent group, INITIALIZE and REDEFINES, partial overlap and REPLACING not checkable, #778; `TestFileRecordWrites`: sibling FD / SD records share storage, READ / RETURN a possible write, WRITE / RELEASE FROM a write of the record, #788), `test_mcp_site_abend_programs.py` (#900: `lint` honours `project.abend_programs`, a `lucille.toml` edit followed, nothing leaking out of the call, the facts key changing, the scoped list per thread), `test_mcp_value_reach.py` (skipped without `lucille.jcl`: `value_reach` across a two-step job, by file, a field nothing writes, unknown names, evidence cited on disk, `why_nothing_reached`, `dataset=`; the index holds each program's start names, a question parses only the programs that may declare the start and answers as it does with every program read), `test_mcp_edit_tools.py` (`check_changes` new findings only vs HEAD, `report_all`, a copybook edit checking its readers, `limit`, a file outside the root refused; `unused_code` unused copybooks, caveats and `limit`, JCL folders passed, a path that is no folder; `ask` routed to change-scope, a question naming nothing, an empty one; a failing / non-JSON / timed-out child; the `edit` group over a session and in `auto`), `test_mcp_change_scope.py` (`change_scope` / `change-scope`: a COPY REPLACING member's spelling finds every program and record, a program's spelling only that program's references but every recompile, a continuation-line operand on its own line, a comment and a look-alike name not counted, nested copybooks with `OF` / `IN` qualification, a field in the program itself, a REDEFINES note, `program`, not found exits 1, an unexpanded COPY not taken for a declaration (CMD-C1), a level-88 condition name (CMD-C4), every line of one statement naming the field (reference-modified operands down an IF, EXEC CICS `RIDFLD` plus `KEYLENGTH (LENGTH OF X)`) and a field on line 42 of a long condition cited there, `copybook` keeping one of two members declaring the same record and the `ambiguous-name` caveat without it, the question block opening `--help`), `test_mcp_slice.py` (backward data + control rows of a total, cited on disk, inexact REDEFINES skipped unless `aliases`; forward decisions and the arms they control, a level-88 test; unknown field suggestions, bad direction, `limit`; the hint across the boundary; the BATCHSEQ total's loop-deciding SET / MOVE rows), the #790-#796 agent tests (#790 delimited SQL names, in `unit/analysis/test_sql_flow.py`; #793 unreadable VALUEs and REDEFINES as incomplete, in `tests/workspace/agent/mcp_tools/`; #794 one link deck per NAME and #795 quoted / field-to-field INCLUDE tests and OUTFIL not mapped, in `tests/workspace/agent/mcp_jcl_tools/`; #796 slice over literal / SET writes, tested fields, controlled writes and an edgeless field, in `tests/workspace/agent/test_mcp_slice.py`), `test_mcp_hints_budget.py` (`fit_budget` halving the longest list and keeping a `limit` cut's total; `next` hints per tool, only offered tools, never failing; both over a session), `tests/workspace/agent/mcp_tools/` (#102: the edit-time tools' child runs never search a refused copybook directory, follow the server's `--no-config`, get the effective config before the subcommand and outside the root, and drop callee / PROC dirs outside the root with a caveat; an unwritable config value, a question after `--` that looks like a config flag, the shown command's flags), `unit/config/test_config_to_toml.py` (`config_to_toml` round trip from another directory), `test_mcp_facts.py` (a pool failure is never written to the cache, an analysis exception is, a dead worker's file retried once on its own so only the culprit stays failed, not retried again until it changes, one that passes its retry kept, a worker that could not set up failing each file transiently, workers that cannot start leaving transient failures, #56, #58 (through an in-process stand-in for `iter_isolated`); one parse per file across every index; only a changed file parsed again, a removed one dropped; a restart answers from the disk cache without a parse, the default directory being the per-user layout's `cache/facts` (#66), a config change starts afresh, a bad cache file is no cache; an edited wrapper copybook re-parsed, #763; a pool answers like one process with no parse in the server, a dead worker costs its file, a cancelled request stops the pool early and saves nothing, drops an unretried pool failure, interrupts a wait on the warm-up and is never a caveat, #59; warm-up in process and pooled), `test_mcp_facts.py` (#42: an oversize program skipped with its reason while the rest are indexed, a tool call on it refused, picked up once it shrinks, the cap reaching pool workers; a real pooled parse past `timeout_seconds` stopped and failed, not transient or retried; the timeout and cap passed to `iter_isolated`; bad timeouts refused; both limits in the cache key), `test_mcp_facts.py` (#57: each path stat-ed once per check, an unchanged tree not resolved again while a new or removed file is seen and a fresh directory not kept, one SQLite row per file rewritten only on its edit and dropped when the file goes, rows without heavy fields, a restart from rows, another config replacing every row, the old pickle cache removed, an unwritable cache counted; another server's lock a quick save failure and never a deleted cache, a corrupt database removed with its journal, the key check inside `BEGIN IMMEDIATE`, heavy fields in one connection, a warm-up after a config change recomputing everything, a removed directory's listing dropped; #66: the default directory in the per-user layout moving the old one, a save evicting other roots' caches but never its own, a chosen `--cache-dir` never evicted, the root's own extras kept, an unmovable old directory removed, opening a cache touching it), `tests/mcp/test_cobol_server.py` (in-memory client session incl. `change_scope`, the v3 and JCL tools and the prompts, `--tools` selection (`auto` adds the JCL tools only with JCL under the root) and `compact_schema`, a slow tool not blocking the loop, a cancelled call stopping and freeing the lock and one cancelled while queued never running (#59), the `lucille://status` resource, a failed cache write logged and `--log-level` / `--log-file` (#65), progress notifications, `lu mcp` incl. a bad `--root` with `--tools none` (#103), `--workers` / `--cache-dir` / `--no-disk-cache` / `--no-warm-up`, `--max-file-bytes` / `--file-timeout` defaults, `0`, `lucille.toml` limits and bad values (#42), and the refused-directory stderr warning), `tests/mcp/test_surface_golden.py` (#63: the MCP tools list equals `golden_tools_list.json`, whose hash is recorded for the current `MCP_SURFACE_VERSION`; `tools/mcp_surface.py --update` refuses a changed surface under the same version), `tests/mcp/test_server_wiring.py` (instructions, answer budget and hints over a session, the edit tools, `serverInfo.version`, progress, `lu mcp --help`), `tests/mcp/test_cobol_session.py` (the A11 answer budget measured on what is sent, and the JCL tools over one session), `tests/mcp/test_mock_server.py` (the mock runners alone, beside the COBOL tools, and `--cobol-tools none`; #244: a cancel, a timeout or a cancelled MCP request kills the child run and its grandchild, with real processes), `tests/mcp/test_stdio_drain.py` (CMD-C8: end of input waits for the answers still owed, notifications and cancelled requests owe none, a piped initialize then tools/list answered both times). Also `unit/generators/data/layout/` (`record_layout` / `explain_symbol` flag SYNCHRONIZED slack like `data-items`; a partial level-88 caveat leaves offsets exact). The directory is not `unit/mcp/`: a test package named `mcp` shadows the SDK |

## Coverage Requirement Detail

From `pyproject.toml`:

```toml
addopts = [
    "--import-mode=importlib",
    "--strict-markers",
    "--cov=lucille",
    "--cov-report=term-missing:skip-covered",
    "--cov-fail-under=92",
]
```

That floor is global, over all of `lucille`; cobol's own floor is 90%
(`[tool.lucille.coverage-floors]`, checked by `tools/coverage_floors.py`
after a full run). Branch coverage is also enabled (`[tool.coverage.run] branch = true`). No coverage baselines are stored in the repo
(there is no `baselines/` directory); the floor above is the only gate.

`tests/core/test_profiling.py` tests `lucille.core.profiling` once (it
patches `lucille.core.profiling.cProfile` in `_fake_cprofile`);
`tests/cobol/unit/test_profiling.py` only checks that `lucille.cobol.profiling`
re-exports core's objects, and `tests/jcl/unit/test_profiling.py` the jcl
`ProfilerContext`'s `reset_peak=True` default.

**The large-program lane** (`tests/cobol/performance/test_large_program.py`,
skipped under a tracer the same way). `generate_program(lines)` writes a
fixed-format program of ten-line paragraphs (IF / COMPUTE / MOVE /
EVALUATE, then PERFORM or every fifth a GO TO of the next), every line
within column 72. `BUDGETS` holds seconds per analyzer at 40,000 lines
(about three times the 2026-10-28 measurement); the default lane runs
4,000 lines against the budgets scaled down (floor 1 s), about 3 s in all.
Times are process CPU seconds (`time.process_time`), best of up to
`ATTEMPTS` (3) runs, stopping at the first within budget: one wall-clock
sample failed `redundancy` under xdist load while it passed alone.
`COBOLPARSER_PERF=1` runs 40,000 lines against the full budgets, plus
`test_scales_linearly`: each analyzer at 10,000 and 40,000 lines, ratio
under `MAX_SCALING_RATIO` 8 (linear is 4, quadratic 16); about 80 s. A new
analyzer needs a budget (`test_every_analyzer_has_a_budget`). Its first run
found the dead-code worklist quadratic (see
[analysis/flow.md](analysis/flow.md)).

## CI/CD

`.github/workflows/ci.yml` runs its `lint` job (ruff, the mypy ratchet,
import contracts, OKF content) on every push to `main` and pull request.
The `tests` matrix (one job per area, `cobol-unit` and
`cobol-integration` split with `--shard`) and the `coverage` job (combined
coverage, the floors, `tools/ci_test_count.py`) run with it; the workflow
can also be started by hand: Actions > CI > Run workflow, or
`gh workflow run ci.yml --ref <branch>`. To check before pushing, run the
lint, the mypy ratchet and the full suite (`pytest -n auto` from
`packages/lucille`, which enforces the global coverage floor; then
`python tools/coverage_floors.py` for the cobol floor of 90%) locally. The old cobol-parser CI ran only on manual dispatch, and its
release workflow published to PyPI; both are history (`log.md`).
release-please runs at the repository root for the one `lucille`
distribution; merging its release PR publishes to PyPI.

## Nested statement bodies guard

`tests/cobol/unit/test_statement_bodies.py` pins the one clause-body list in
`models/statements/base.py`: every statement-list attribute a node class
annotates or the sample corpus fills is named there; a probe statement put
into each body attribute of every `CobolStatement` subclass is reached by
`iter_clause_bodies` and `walk_statements`; `ClauseAttr` names exactly
`NESTED_BODY_ATTRS`; and no module outside `cobol/models/` and
`cobol/parsers/` spells a clause attribute name as a string literal (R4,
2026-11-24).

## OKF guards

`tests/cobol/test_okf_staleness_map.py` pins `tools/okf_maps/cobol.py`'s
`OKF_MAP`: every tracked `.py` under `src/lucille/cobol/` must map to at
least one OKF file, every mapped OKF file must exist, and every prefix that
names a directory must end with `/`. (`tests/cobol/` itself maps to this file.)

A file missing from that map is a file whose documentation can rot
silently, because the pre-commit hook never asks for an update when it
changes. The directory-slash assertion matters both ways: a prefix such as
`src/lucille/cobol/parsers/` never matches `src/lucille/cobol/parser.py` (so that file
needs its own entry), and dropping the slash would make
`src/lucille/cobol/parsers` swallow `src/lucille/cobol/parser.py` instead.

`tests/cobol/test_okf_claims.py` runs `tools/okf_check.py` over every cobol OKF file
and CLAUDE.md, one test per file (every other bundle's pages get only the
paths and links checks, `test_other_bundles_paths_and_links_hold`): imports written in the docs must run,
backticked names/paths must exist, links and anchors must resolve, the CLI
table in `cli.md` must match argparse, and every `<!-- okf:gen NAME -->`
span must equal its generator's output. A failure after a code change is
either a doc that needs a real edit or a generated span to refresh with
`python tools/okf_check.py --write`. Its `TestCheckerCatchesDrift` class
pins that each check still flags the drift it exists for.

`tests/cobol/test_readme_examples.py` (`integration`, `slow`, ~15 s) builds the
project the README's examples assume (`src/`, `copybooks/`, `jcl/`,
`proclib/`, `old/`, `defs/`, `lucille.toml`) from `tests/cobol/eval/shop/`,
`tests/cobol/samples/enterprise/`, `tests/cobol/samples/definitions/` and `tests/defs/samples/`, then runs every
`lu cobol ...` line of the `bash` blocks and every `python` block between
"Every command, with an example" and "Language coverage", in order. JCL
examples skip without `lucille.jcl`, `--changed-since` without `git`. A new
README example needs no test change unless it names a sample file
`_build_project()` does not copy.

## Report caveats contracts

`tests/cobol/contracts/test_report_caveats.py` checks every analyzer listed in `test_analyzer_protocol.py` (loaded by path) for a `caveats` list, quiet on a clean program and carrying each gap of `GAPS_SOURCE`; `tests/cobol/contracts/test_cli_report_caveats.py` runs every report subcommand and fails on a subcommand that is neither run nor listed in `NOT_REPORTS`. `tests/cobol/contracts/test_cli_output_format.py` pins `--format` / `--json` on every subcommand, `caveats` in the non-report JSON documents, the generic text layout, and that every report's `--format text` ends with the same caveats as its JSON.


## Bug hunt regression tests (2026-12-07)

`tests/cobol/unit/test_bug_hunt_1207.py` (parser and analyzers) and
`tests/cobol/unit/generators/test_bug_hunt_1207.py` (convert, masking,
decoding) hold one test per finding of that hunt;
`tests/cobol/unit/cli/test_codebase_cli.py` pins the several-directory
`codebase-graph` walk. The review round adds long P-scaled values,
`JUSTIFIED RIGHT` padding, masked `9(12)P` card numbers, `USING` of another
program in the file and overlapping folders listed once; the second round
the character named after `JUSTIFIED RIGHT` padding and 16-digit masked
text card numbers.

## See also

* [cli.md](cli.md) -- `tests/cobol/unit/cli/` covers CLI subcommands
* [generators.md](generators.md) -- flowchart, copybook -> CSV, record
  encoding/decoding, program layout index, and fixture bundle tests
* [analysis.md](analysis.md) -- `tests/cobol/unit/analysis/` covers analyzers
* [parser.md](parser.md) -- `tests/cobol/integration/` covers end-to-end parsing
* [lexer.md](lexer.md) -- tokenizer behaviour the lexer tests pin
* `tests/unit/cli/test_gen_data_cli.py::TestRecordImageFormats` -- the
  `gen-data --format record|hex` flags, that CSV output is unchanged by any
  of them, and (counting `encode_record` calls) that `--output` encodes the
  dataset exactly once. `::TestRecordFormatFlag` covers `--record-format`
  alongside it
* `tests/cobol/unit/cli/test_record_layout_copy_expansion.py` (#592) -- a COPY
  nested in a copybook or under an FD is expanded by `gen-data` / `decode` /
  `compare` from `--copybook-path` or `lucille.toml`, and one left unexpanded
  is a stderr warning and a caveat, never a silently short record
* `tests/cobol/unit/cli/test_api_main.py` -- `lucille.cobol.api.main`: every
  cobol row of `tests/cli/golden_commands.tsv` gives the same exit code and
  usage prog, the verb table maps to the old command lines (`parse` of many
  files / `--jobs` is `batch`, `analyze --tree` is `scan`), group help and
  `command_help()`, `sys.argv` and `PROG_NAMES` untouched, usage errors
  returned, `deps` (JSON, missing file exits 2, `api.deps`)
* `tests/cobol/unit/cli/test_cli_help_overview.py` -- every registered subcommand
  sits in exactly one `--help` group (`cli/_help.py`), the bare-invocation
  overview, command typo suggestions (while a file-like or existing word is
  still parsed as a file), and the directory / missing `--copybook-path` /
  unexpanded-COPY messages
* `tests/cobol/unit/cli/test_cli_coverage_gaps.py` -- `preprocess` (#271) and
  `expand` (#583) evaluate `>>IF` / `>>DEFINE` with or without `--define`:
  one arm survives, in the program and in an inlined copybook
* `tests/cobol/unit/generators/data/test_variable_length.py` -- fixed vs variable
  record length: ODO layout linking, per-row trimming, counter bounds, RDW
  framing, and the length reporting built on them.
  `TestFdRangeWithoutDependingOn` (#320) pins that an FD range with no
  DEPENDING ON writes every record at its own 01's full length, never cut
* [history](history/tests.md) -- the archived dated change log: per test
  file, what it pins and why

## AST JSON schema (#63)

`tests/cobol/contracts/test_public_api_snapshot.py` lists `AST_JSON_SCHEMA` and `AST_SCHEMA_VERSION` (#63), `widening_text`, `mask_rows`, `PlacedField`, `decode_field`, `classify_fields`, `classify_view_fields`, and `mask_record_dicts`; `unit/analysis/test_field_widening.py::TestImpactSummary` covers the widen report's `impact` summary and its folded text; the corpus check against them is `tests/test_ast_schemas.py`.

## Bug hunt regression files

`unit/generators/test_bug_hunt_1208.py` pins the convert, masking and PII
fixes (duplicate and ambiguous columns, numeric-edited, leading P, NATIONAL,
JSON decimals, partial records, EBCDIC newline, the same mask for the same
key); `unit/test_bug_hunt_1208_discovery.py` pins discovery keeping programs
beside a stray copybook (and checking them when they change), programs whose
header comes from a COPY, `++INCLUDE` / `-INC` (CRLF too), COPY in an
inactive `>>IF`, and the copybook order in the facts cache key. `test_exec_cics_sql_gaps.py`
and `regression/test_sql_name_chars.py` expect the source's space before a
`:host` variable. The API snapshot lists `set_mask_key`.

The third review round of PR 138 added float-mantissa and decimal-comma convert cases, commented headers, check discovery of a COPY-headed program, nearest-order fallback and listing-stamp cases to these two files.

`tests/cobol/unit/generators/test_bug_hunt_1208.py` pins float mantissa digits past 28; `test_bug_hunt_1208_discovery.py` pins that `COPY "tmp1.tmp"`, `"R.db"` or `"R.db-journal"` in a nearer folder changes the stamps.

`test_bug_hunt_1208_discovery.py` also pins nearest-order COPY edges in the codebase graph.

`test_bug_hunt_1208_discovery.py` also pins two programs sharing an outer copybook whose nested COPY resolves differently under nearest order.

2026-12-09: `tests/cobol/unit/test_bug_hunt_1209_parser.py` (END-EXEC in an SQL comment, REPLACE ALSO / LAST OFF, STOP literal, verb-shaped data names, OS/VS ON, floating comment after a period); `tests/cobol/unit/cli/test_check_cli.py::test_hook_rerun_line_quotes_a_path_with_a_space`; `tests/cobol/unit/test_bug_hunt_1209_install.py` for change-scope `--to`, the first-commit hooks, lint copybook folders and the coverage module.

CodeRabbit on PR 140 (2026-12-09): Regression tests for the CodeRabbit review of PR 140 are in tests/cobol/regression/test_copybook_case_fallback.py and tests/cobol/unit/test_bug_hunt_1209_{install,parser}.py.

CodeRabbit on PR 140, second review (2026-12-09): Second-review regression tests are in tests/cobol/unit/test_bug_hunt_1209_{install,parser}.py (GLOBAL names in contained programs, quoted THRU never exhaustive, per-file lint copybook order).

CodeRabbit on PR 140, third review (2026-12-09): Third-review regression tests are in tests/cobol/unit/test_bug_hunt_1209_{install,parser}.py.

CodeRabbit on PR 140, fourth review (2026-12-09): Fourth-review regression tests are in tests/cobol/unit/test_bug_hunt_1209_{install,parser}.py.

Second 2026-12-09 bug hunt: tests/cobol/unit/test_bug_hunt_1209b_conditions.py (88 THRU ranges, moved from the testdata
tests to keep tests on public imports) and test_bug_hunt_1209b_widening.py.

Second 2026-12-09 bug hunt follow-up: test_facts_cache and the public API snapshot follow content stamps (`facts_stamp_holds`); an mtime-only touch is a hit.

CodeRabbit on PR 142 (2026-12-09): `tests/cobol/unit/test_bug_hunt_1209b_review.py` covers the review points on SQL comments, option cards, wide decimal ranges, FIFO stamps, function calls, headerless members, kept bytes, JSON numbers and masking.

CodeRabbit round 3 on PR 142 (2026-12-10): tests/cobol/unit/test_bug_hunt_1209b_review.py adds the round-3 cases (hex selector, range bounds, special stamps, VARIABLE_BARE splice).

CodeRabbit round 4 on PR 142 (2026-12-10): test_bug_hunt_1209b_review adds the rounded-low-end case.

2026-12-12 (bug hunt 1212): `unit/test_bug_hunt_1212.py` (a field named for a card is PAYMENT_CARD; `check edits` counts assembler and PL/I member names as programs, dot-folders skipped).

2026-12-13: `tests/cobol/unit/test_bug_hunt_1212.py` also covers `check edits`' program members and ASCII digits in masking (PR 152 review).

2026-12-13 (PR 152 review, third round): `tests/cobol/unit/test_bug_hunt_1212.py` covers PL/I comments and form feeds in `check edits` and a HAVING inside a literal.

2026-12-13 (PR 152 review, fourth round): `test_bug_hunt_1212` covers a phone with a country code.

2026-12-13 (bug hunt 1213): issue 526's test now expects a narrow 88-valued field under `--unique` to keep its 88 values (with the caveat); the scan-side tests of the hunt are `tests/scan/test_bug_hunt_1213_*.py`.

CodeRabbit on PR 154 (2026-12-13): `tests/cobol/unit/test_bug_hunt_1208_discovery.py` checks that a suffix-less program member changed alone is planned for `lu check edits`.

CodeRabbit round 2 on PR 154 (2026-12-13): `test_bug_hunt_1208_discovery.py` covers a deleted suffix-less member's callers; `test_bug_hunt_1212.py` non-ASCII digit dates.

CodeRabbit round 3 on PR 154 (2026-12-13): `tests/cobol/unit/cli/test_check_cli.py` deletes a suffix-less program from a copybook folder against a git baseline and checks its caller is checked.

CodeRabbit round 4 on PR 154 (2026-12-13): `tests/cobol/unit/cli/test_check_cli.py` deletes a copybook whose only PROGRAM-ID is in a comment and checks the program COPYing it is checked.

CodeRabbit round 4 on PR 154 (2026-12-13): the suffix-less deletion test in `tests/cobol/unit/cli/test_check_cli.py` also asserts the broken `CALL 'T1'` stays a new finding against the baseline.

CodeRabbit round 5 on PR 154 (2026-12-13): `test_a_form_feed_does_not_split_a_comment_record` in `tests/cobol/unit/cli/test_check_cli.py`.

CodeRabbit round 6 on PR 154 (2026-12-13): `test_check_cli.py` covers a PROGRAM-ID inside a literal, a job beside discovered copybooks, and an edit that drops a suffix-less program's PROGRAM-ID (plan and hook).

2026-12-13 (PR 155, CodeRabbit's last review of PR 152): `test_bug_hunt_1212` covers a quoted comment opener and a phone in an X and a 9 field.

- 2026-12-13 (PR 155 review): tests/cobol/unit/test_bug_hunt_1212.py: a PROCEDURE in a PL/I string, phone stand-ins of two widths.

- 2026-12-14 (issue #158): `tests/cobol/unit/test_facts_cache.py` (`test_postgres_url_facts_cache`) covers `is_database` on PostgreSQL URLs, graceful misses without `psycopg`, and put/get round-trips against `file_results`. `tests/cobol/contracts/test_local_imports.py` allows `_facts_cache.py::_connect_db`'s lazy `psycopg` import (the optional extra).

- 2026-12-14 (PR 162 review): tests/cobol/unit/test_pr162_review.py: the scenario value cache equals one fresh factory per boundary (two CALL sites of one callee), and nearest order keeps bundled stand-ins last.

- 2026-12-14 (PR 162 review, round 2): tests/cobol/unit/test_pr162_review.py: a real case-variant member (`cmqmdv.cpy`) beats an exact-name bundled stand-in.

- 2026-12-14 (PR 162 review, round 3): tests/cobol/unit/test_pr162_review.py: the real-folder probe before a bundled stand-in computes no fuzzy suggestions.

- 2026-12-14 (CodeRabbit): tests/cobol/regression/test_member_division_header_line_ends.py: a CRLF member's header past 4 KiB of bytes but within 4,096 characters is found, and COPY skips that member for a later copybook.

2026-12-14: `tests/cobol/unit/generators/test_bug_hunt_1214.py` covers the bug hunt's masking, value generator, encoding and convert fixes; `test_bug_hunt_1207` expects a masked text card left-aligned.

CodeRabbit on PR 192 (2026-12-15): `tests/cobol/unit/generators/test_bug_hunt_1214.py` gained a section for the review's fixes (fixed-point CSV, same-charset bytes, split SSN parts, expiry group, nearest date/time group).

CodeRabbit on PR 192, follow-up (2026-12-15): `test_bug_hunt_1214.py` covers one-digit parts and a REDEFINES view of a split SSN.

2026-12-15: `test_an_ssn_named_part_in_a_redefines_view_keeps_distinct_ssns_distinct` (test_bug_hunt_1214.py) converts through a REDEFINES view whose `SSN-AREA` overlays a split `CUST-SSN`.

2026-12-15 (PR 192 review, round 3): test_bug_hunt_1214.py adds a text SSN part over a number; the split-part tests compare two values differing in one part only.

2026-12-15 (PR 192 review, round 4): test_field_lineage.py checks that a plain INITIALIZE leaves a FILLER leaf out of `in_place` and WITH FILLER puts it in.

2026-12-15 (#197): test_issue_197_stacked_programs.py checks that programs stacked with no END PROGRAM have no enclosing program, a closed nested one keeps it, a stacked program calling the first is no container CALL risk, and `sniff_member` files a templated JOB / PROC member (`//@jobname@ JOB`) as JCL; also a fail-fast stop returns the units unnested, OO methods keep their object, a `//0001* JOB` comment line leaves a program a program, and a file's facts stamp follows its nested config's preprocessor; a `//0001 PROC.` paragraph leaves a program a program, explicit-encoding copybooks are preprocessed, and the copybook content cache follows a hook edit.

2026-12-17 (bug hunt 1217): `tests/cobol/unit/test_bug_hunt_1217.py` covers split-group PII classification (`classify_in_group`), free-format column-1 `*` lint suppressions (and fixed-format column-1 `*` non-comments), COMP-1/COMP-2 float validation and binary overflow refusal in `convert`/`encoding` (also pinned in `tests/cobol/unit/generators/data/test_encoding.py`), `digits_only` keyed stand-in agreement across text/numeric `REDEFINES` overlays, and unsigned `COMP-5` native-bound SQL/Avro/Protobuf schema types.
