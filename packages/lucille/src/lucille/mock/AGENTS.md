# AGENTS.md — `lucille.mock`

Orientation for coding agents working in `packages/lucille/src/lucille/mock/`.
For repository-wide rules (import layers, ratchets, CI, CLI contracts, release
process), read the root [`AGENTS.md`](../../../../../AGENTS.md).

## OKF Knowledge Bundle

**Load [`.okf/mock/index.md`](../../../.okf/mock/index.md) before any non-trivial
change** — it routes to the topic page for each stage:

| Area | Load |
|------|------|
| `.cut` DSL, `.screens` format, suite model, `generate` scaffolder | `.okf/mock/dsl.md` |
| `mock_surface` boundary sites, refusal gate, assertion labels, dialect risk | `.okf/mock/analysis.md` |
| Splicer pipeline, dispatch, linkage/terminators, driver, real files, wire | `.okf/mock/splicer.md` |
| GnuCOBOL native/Docker toolchains, sandbox, runner, Db2/CICS/IMS emulators | `.okf/mock/runtime.md` |
| `__LUCILLE__` protocol, console/JUnit/JSON/HTML reports, trace, journal | `.okf/mock/report.md` |
| CLI subcommands, config, `debug` DAP adapter, `mutate`, `export`, `jobstream`, `screens`, MCP | `.okf/mock/cli.md` |
| Dashboard and `runtime.status` Docker probe | `.okf/mock/dashboard.md` |
| `lucille.cobol` AST contract (`design/mock/interface-contract.md`) | `.okf/mock/integration.md` |
| Unit vs integration tests, Docker/GnuCOBOL skip gate, fixtures | `.okf/mock/testing.md` |
| `lu mock run --coverage` (gcov line coverage) | `.okf/mock/coverage.md` |
| Packaging and release notes | `.okf/mock/publishing.md` |

`.okf/mock/log.md` is a closed archive — never add entries to it. Most
non-trivial features also have a design doc in `design/mock/` (indexed by
[`design/mock/index.md`](../../../design/mock/index.md)); read
[`design/mock/interface-contract.md`](../../../design/mock/interface-contract.md)
before changing how `lucille.mock` consumes `lucille.cobol`.

## Architecture & Layering

### Pipeline

```text
parse (lucille.cobol)
  -> analyze (mock_surface: CALL / file I/O / EXEC SQL·CICS·DLI / ACCEPT + refusal gate)
  -> splice (dsl.parser's parsed .cut + boundary sites -> instrumented COBOL)
  -> runtime (native GnuCOBOL 3.2+ or Docker lucille-cobc compile/run + emulators)
  -> report (__LUCILLE__ stdout protocol -> console / JUnit / JSON / HTML)
```

`src/lucille/mock/cli/main.py` is the single argparse entry point; `engine/run_suite.py`
and `engine/generate_suite.py` are in-process services called by both the CLI
and higher features (`jobstream`, `report.test_report`, `mutation`).

### Layer Contracts

- **Cross-package** (`.importlinter`): `cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core`.
  `lucille.mock` is **independent of `lucille.workspace`** (never import it; e.g.
  `screen_testdata.py` reads `testdata.json` as a file contract). Outside
  `lucille.mock`, callers reach it only through `lucille.mock`, `lucille.mock.api`,
  and `lucille.mock.agent`. Must never import the MCP SDK (`mcp-sdk` contract).
- **Internal layering** (`.importlinter` `mock-layers` + `tests/mock/unit/test_layering.py`, zero cycles):

```text
cli > web > report.test_report : report.html_report
  > mutation | debug | jobstream > engine > project | runner
  > report.<core modules> > dsl > splicer > analysis
  > model | runtime | copybooks
  > _console | _decimal | _lines | _literals | _qualified | _source_edits | _state | debugging_lines
```

When adding a new module under `src/lucille/mock/report/`, list it in `.importlinter`
(`test_report_modules_are_all_layered` enforces this).

## Load-Bearing Gotchas

Read the matching `.okf/mock/` page before modifying code touched by these:

- **Lazy CLI imports**: `build_parser()` must not import anything a `_cmd_*`
  body needs — `lu mock --version` / `--help` must stay fast and Docker-free
  (`.okf/mock/cli.md`).
- **Double DATA DIVISION transform**: `transform_data_division_exec` is
  deliberately called twice in `_cmd_run` (`.okf/mock/cli.md`).
- **Refusal gate semantics**: refusal checks are cumulative within one gate,
  fail-fast between gates (`engine/checks.py`, `.okf/mock/cli.md`).
- **`annotate_nested_sites` ordering**: load-bearing in both `generate` and `run`
  (`.okf/mock/cli.md`, `.okf/mock/splicer.md`).
- **`lu mock lint` isolation**: never imports `docker_toolchain` (structurally
  tested; `.okf/mock/cli.md`).
- **Request/flag parity**: `tests/mock/unit/test_engine_requests.py` fails if a
  CLI flag is added without its field on `RunSuiteRequest` / `GenerateSuiteRequest`.
- **Two test tiers**: `tests/mock/unit/` never touches Docker or GnuCOBOL;
  `tests/mock/integration/` auto-skips without GnuCOBOL 3.2 or Docker unless
  `LUCILLE_REQUIRE_TOOLCHAIN=1` (`.okf/mock/testing.md`).

## Commands

Run from `packages/lucille/` with the workspace venv (`.venv`):

```bash
pytest tests/mock/unit -n auto --no-cov                       # fast, toolchain-free unit suite
LUCILLE_REQUIRE_TOOLCHAIN=1 pytest tests/mock/integration --no-cov  # fail (don't skip) without GnuCOBOL/Docker
lint-imports --no-cache                                       # verifies mock-layers + mock-public contracts
python tools/okf_check.py                                     # verify OKF claims, paths, and links
```

- **Coverage floor**: 88% branch coverage for `lucille.mock` (`tools/coverage_floors.py`).
