---
type: Reference
title: Test Suite Layout, Markers, Fixtures & Writing Conventions
description: Directory layout of tests/cobol/, pytest markers and structural conftest.py enforcement, shared fixtures, running commands, and test-authoring conventions and traps.
tags: [tests, pytest, markers, fixtures, conventions, windows]
timestamp: 2026-12-19T00:00:00Z
---

# Test Suite Layout, Markers, Fixtures & Writing Conventions

Covers how `tests/cobol/` is organized, how to run subsets, and the conventions
every new test must follow. See [../tests.md](../tests.md) for the routing page.

## Directory layout

```text
tests/cobol/
  conftest.py                   # shared fixtures: parser, samples_dir, cobol_program, parse_source
  _builders.py                  # program() / parse(): build and parse a test program
  _parse_checks.py              # parsed_cleanly(result, errors=..., warnings=...)
  test_builders.py              # tests program() / parse() parity with parse_cobol
  test_all_samples.py           # smoke-tests every tests/cobol/samples/*.cbl (incl. col-72 check)
  test_okf_staleness_map.py     # OKF_MAP guard
  test_okf_claims.py            # OKF content guard (tools/okf_check.py)
  test_readme_examples.py       # runs every README CLI & Python example (slow)
  test_bug_hunt_1210_analysis.py
  unit/                         # component unit tests
    analysis/                   # per-analyzer tests (+ boundary_inventory/, const_fold/, crud_matrix/, dead_code/, io_sequence/, move_type_checker/, program_flow/, unused_variables/, xref/, ast_diff/, codebase/)
    cli/                        # CLI subcommand tests
    copybook_expansion/         # preprocessing / copybook expansion unit tests
    data_items/                 # data item & clause unit tests
    flowchart_generator/        # Mermaid/DOT flowchart tests
    generators/                 # fixtures, scenarios, commarea, schema/codecs, convert/masking + data/
    io_statements/              # IO parser unit tests (`io` marker)
    parser/                     # parser & division unit tests
    program_fixtures/           # ProgramFixtureGenerator tests (+ _helpers.py)
    statement_drops/            # swallow sweep, statement-coverage, silent-drop audits
  integration/                  # end-to-end corpus suites (`integration` marker) + io/, io_statements/
  contracts/                    # API/layer/import/plugin/caveats contracts (`contract` marker) + io_statements/
  regression/                   # pinned bug fixes named for the behavior
  eval/                         # MCP benchmark tasks (test_answer_keys.py + run_eval.py script)
  performance/                  # test_large_program.py (`slow` marker)
  samples/                      # shared fixtures: *.cbl, copybook_programs/, copybooks/, definitions/,
                                #   enterprise/, io/{positive,negative}/, jcl/, lineage/, value_reach/, widening/
```

Key contract tests in `tests/cobol/contracts/`:

* `test_layer_dependencies.py` — enforces layer direction in
  [../index.md](../index.md) (no package/module cycles; reads `lazy_exports`
  targets via `tools/lazy_exports_reader.py`; stale `KNOWN_UPWARD` fails).
* `test_cross_language_imports.py` — restricts `lucille.cobol` imports of
  `jcl`/`defs`/`pl1`/`asm` to `ALLOWED` modules (stale allowance fails).
* `test_local_imports.py` — forbids function-local imports in `lucille/cobol/`
  outside `__getattr__`, `LAZY_COMPONENTS`, and `ALLOWED` (stale allowance fails).
* `test_claude_plugin.py` / `test_copilot_plugin.py` — pin plugin manifests,
  skills, `uvx` local-path pins (`tests/tools/test_plugin_pins.py`),
  `[tool.uv] cache-keys`, versions, and `hooks/check-edit.sh`.
* `test_analyzer_protocol.py` — every class with `analyze()` implements
  `ProgramAnalyzer` (or named exception) and agrees on AST vs `ProgramContext`.
* `test_public_api_list.py` / `test_lazy_import.py` /
  `test_public_api_snapshot.py` — pin `lucille.cobol.__all__` against
  `design/cobol/public-api.md`, lazy import count, and `lucille.cobol.api` /
  `lucille.cobol.ast` `__all__` (no cobol module imports them back).
* `test_fixture_bundle_contract.py` — pins `FixtureBundle` exports,
  `bundle_version`, key sets, optional `origin`, reproducibility, scenarios.
* `test_core_api_contracts.py` — recorded-error cap contract.
* `test_move_diagnostics.py` / `test_perform_diagnostics.py` — exact malformed
  MOVE/PERFORM diagnostics.

## pytest markers & fixtures

Declared in `pyproject.toml` (`--strict-markers` makes undeclared markers a
collection error):

| Marker | Meaning | Structural enforcement (`conftest.py`) |
|--------|---------|----------------------------------------|
| `integration` | End-to-end corpus tests | Auto-applied under `tests/cobol/integration/` |
| `contract` | API/layer/plugin contracts | Auto-applied under `tests/cobol/contracts/` |
| `io` | IO statement tests (OPEN/CLOSE/READ/WRITE/…) | Auto-applied under any `io/` or `io_statements/` dir via `tests/cobol/conftest.py` (stacks with `integration`/`contract`) |
| `slow` | Slow / process-starting / perf tests | Explicit per file/test (e.g. `performance/test_large_program.py`, `test_readme_examples.py`, `test_file_limits.py`) |

Shared fixtures from `tests/cobol/conftest.py`: `parser()` (fresh `CobolParser`),
`samples_dir()` (`Path` to `tests/cobol/samples/`), `cobol_program()`
(`tests.cobol._builders.program`), `parse_source()`
(`tests.cobol._builders.parse`).

## Running tests

```bash
# Full suite with coverage (92% global floor; -n auto optional)
python -m pytest tests/ -v

# Single file or test (--no-cov avoids failing global floor on a subset)
python -m pytest tests/cobol/unit/test_lexer.py -v --no-cov
python -m pytest tests/cobol/integration/test_call_comprehensive.py::TestCallComprehensive::test_call_with_periods -xvs --no-cov

# By marker or directory
python -m pytest -m "contract" --no-cov
python -m pytest tests/cobol/regression/ -v --no-cov
```

## Writing tests: conventions & traps

* **Build & parse through `tests/cobol/_builders.py`:** use `program(...)`
  (writes division/section headers at col 8, or col 1 with `fixed_format=False`,
  inserting fragments verbatim) and `parse(source, recovery=COLLECT_ALL,
  filename="<string>")` instead of per-file `_parse`/`_program` wrappers.
  Keep direct `parse_cobol(...)` calls only when testing `parse_cobol`'s own
  behavior (file path, `free_form`, expansion, warnings, parity). `_builders.py`
  imports only public `lucille.cobol` names (shared with `tests/mock`). Never
  name a local variable `parse` in a test using the builder (ruff F823).
* **Keep test files under ~1,500 lines:** past that, split by behavior into a
  package named after the module under test (e.g. `unit/analysis/program_flow/`,
  `unit/program_fixtures/`), putting shared helpers in `_helpers.py` and shared
  fixtures in `conftest.py`.
* **Pin diagnostics, not just `result.ast is not None`:** use
  `tests/cobol/_parse_checks.py::parsed_cleanly(result, errors=..., warnings=...)`.
  Malformed input currently accepted silently should be a strict `xfail` naming
  its issue, never a clean pin.
* **Column-72 trap in fixed-format fixtures:** `normalize_fixed_format` drops
  columns 73+ silently. Put long clauses (`RECORD`, `OCCURS ... DEPENDING ON`)
  on their own line. `test_all_samples.py::TestSampleCorpus` fails any
  `tests/cobol/samples/*.cbl` with non-whitespace past col 72 and requires
  error-free parses except `EXPECTED_PARSE_ERRORS` (`error_recovery_tests.cbl`,
  `special_names_config.cbl`).
* **Self-maintaining registries:**
  * New statement parser -> add `FIXTURES` entry in
    `tests/cobol/unit/statement_drops/test_swallow_harness.py` AND
    `EXPECTED_ORDER` + `DISPATCH_CASES` in
    `tests/cobol/unit/test_procedure_registry_dispatch_order.py`.
  * New enterprise program type -> add to `tests/cobol/samples/enterprise/`,
    `PROGRAM_TYPES` in `test_enterprise_program_types.py`, and `EXPECTED` in
    `tests/mock/unit/test_enterprise_corpus.py`.
  * New analyzer -> add budget in `tests/cobol/performance/test_large_program.py`.
  * New `src/lucille/cobol/` module -> add `OKF_MAP` entry in
    `tools/okf_maps/cobol.py`.
* **Contract key sets & goldens:** additive keys on public dicts must update
  the matching `tests/cobol/contracts/` key set (e.g. `_FIELD_SPEC_KEYS` in
  `test_copybook_data_generator_contract.py`), and
  `tests/cobol/regression/test_fixturedemo_golden.py` when fixture bundle shape
  changes.
* **Encoder-built record fixtures:** decode/compare tests build binary inputs
  via `encode_record` (not hand-built decode outputs) so real round trips are
  verified; expected bytes are validated against GnuCOBOL.
* **Positive controls for negative assertions:** an "X is not reported" test
  should also include an item that *is* reported (e.g. unused `WS-DEAD`) so a
  parser regression dropping declarations cannot pass vacuously.
* **Process pools & sibling packages:** `field-impact` CLI tests pass
  `--workers 1` under pytest-cov (pickling under coverage). `lucille.jcl`,
  `lucille.pl1`, and `lucille.asm` ship in-tree — import them directly (no
  `importorskip`). Use `.mac` files for "in workspace, not analyzed" tests.
* **Patching file reads:** the copybook expander opens files directly, so
  patching `Path.read_text` affects only helpers that call it.
* **Windows portability:** assert forward-slash paths (`"src/X.cbl"`, not
  `os.path.join`); parse `PATH:LINE:COL:` with regex (drive colons); write
  paths into `lucille.toml` with `json.dumps`; set `USERPROFILE` alongside
  `HOME`; compare against `Path("/").resolve()`; run subprocesses as argv lists
  (never `shell=True`); use `tests/_platform.py` (`symlink()`,
  `needs_case_sensitive_fs`).
* **Changing pinned behavior:** replace and rename the old test to describe the
  new behavior rather than silently deleting it.

## See also

* [../tests.md](../tests.md) — routing page
* [corpora-and-guards.md](corpora-and-guards.md) — corpora, coverage, CI, guards
* [behavior-pins.md](behavior-pins.md) — where specific behaviors are pinned
