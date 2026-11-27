# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## OKF hooks

The repository's pre-commit dispatcher (`git config core.hooksPath .githooks`, once per clone) blocks a commit that changes OKF-covered source without its `.okf/cobol/` page. The Claude Code `PostToolUse` hook in the root `.claude/settings.json` prints the same reminder inline. Bypass with `git commit --no-verify` when you intentionally skip the OKF.

## Open Knowledge Format (OKF)

This repo uses a structured knowledge base at `.okf/cobol/`. **Load `.okf/cobol/index.md` at the start of every session** — it tells you which sub-file to load for your task:

| Task type | Load |
|-----------|------|
| Tokenization, `TokenType`, literal helpers | `.okf/cobol/lexer.md` |
| Parser, `DivisionParserFactory`, statement parsers | `.okf/cobol/parser.md` (routing page for `.okf/cobol/parser/`) |
| `normalize_fixed_format`, copybook expansion | `.okf/cobol/preprocessing.md` |
| `ASTNode` hierarchy, `CobolProgram`, `to_dict()` | `.okf/cobol/ast-models.md` |
| Static analysis (`DeadCodeAnalyzer`, `ProgramFlowAnalyzer`, `LintAnalyzer`, `XrefAnalyzer`, `ProgramSignatureExtractor`, `CodebaseGraphBuilder`, `SqlCicsAnalyzer`, `ProgramDiffer`, `FieldWideningAnalyzer`, etc.) | `.okf/cobol/analysis.md` (routing page for `.okf/cobol/analysis/`) |
| Dialects, EXEC SQL/CICS/IMS nodes, LE/intrinsic signature lookups | `.okf/cobol/dialects.md` |
| Flowcharts, copybook → CSV/record-image data (`CopybookDataGenerator`), decode/compare, `gen-fixtures` bundles and scenarios | `.okf/cobol/generators.md` (routing page for `.okf/cobol/generators/`) |
| `parse_files`, `parse_files_with_copybooks`, `scan_files`, batch fault isolation | `.okf/cobol/batch.md` |
| z/OS JCL: jobs/steps, DD → dataset bindings (read by lucille jcl) | `.okf/cobol/jcl.md` |
| CICS CSD and BMS maps, DB2 DDL, IMS DBD/PSB (`lucille.defs`, its own package) | `.okf/defs/index.md` |
| CLI subcommands and flags, the `lucille.toml` project config | `.okf/cobol/cli.md` |
| The MCP server for AI agents (`lucille mcp`), its tools, envelope and caveats | `.okf/cobol/mcp.md` |
| Test layout, markers, coverage floor | `.okf/cobol/tests.md` |
| Backend adapter dict shape (summary of `design/cobol/interface-contract.md`) | `.okf/cobol/integration.md` |

The OKF is more specific and more current than this file for the above topics. When they conflict, trust the OKF. Point-in-time history lives in `.okf/cobol/history/` and `.okf/cobol/log.md` and is not loaded by default. The pre-commit hook also runs `tools/okf_check.py`, which tests what the OKF files claim against the code, and the same for this file, `src/lucille/cobol/README.md`, `design/cobol/interface-contract.md` and the user guides in `design/cobol/` (its `EXTRA_FILES`); `python tools/okf_check.py --write` refreshes its generated `<!-- okf:gen -->` spans.

This file is the short orientation. Module-by-module detail, report shapes and caveats live in the OKF topic files above; the full CLI reference is the generated subcommand table in `.okf/cobol/cli.md`.

## Project Overview

**lucille.cobol** is a COBOL parser for Python with an IBM Enterprise COBOL focus. It turns COBOL source into a traversable AST with JSON export and error recovery, and builds static analyzers, test-data generators and an MCP server on top. See `pyproject.toml` for the current version (release-please keeps it current); authored by Samuel Dion. License is AGPL-3.0-or-later (see `LICENSE`).

## Consumers

- **backend** still vendors the old `cobol-parser` code until the backend phase moves it onto lucille, so a change here does not reach it yet.
- **lucille.mock** reads this package's generators (`ProgramFixtureGenerator`) in the same distribution.
- **Interface contract:** [`design/cobol/interface-contract.md`](../../../design/cobol/interface-contract.md) documents what the backend adapter and `lucille.mock`'s generators surface (`ProgramFixtureGenerator`, gated on `FixtureBundle`'s `bundle_version`) call. Read it before changing a public API shape; a breaking change to either surface bumps the relevant version field.

## Commands

```bash
# From packages/lucille, with the workspace venv (`uv sync --all-packages` at the repo root)
pytest tests/cobol -n auto --no-cov            # this language (the coverage floors need a full run)
pytest tests/cobol/path/test_x.py::TestY::test_z --no-cov
pytest -n auto                                # everything, with the global coverage floor
python tools/coverage_floors.py               # per-language floors, after a full run
ruff check . && ruff format .                 # one ruff config for the whole package
python tools/mypy_ratchet.py                  # strict mypy against mypy-baseline.txt
COBOLPARSER_PERF=1 pytest tests/cobol/performance/test_large_program.py --no-cov   # 40k-line lane
python tools/okf_check.py [--write]           # cobol OKF claims vs. code

# CLI: one verb per analyzer or generator. Examples:
lucille cobol parse prog.cbl --copybook-path ./copybooks -o out.json
lucille cobol lint prog.cbl --format sarif
lucille cobol analyze --tree src/*.cbl --analyzer health --cache-dir .cache
lucille cobol check widen CUST-ID src/ --to '9(9)'
lucille cobol generate fixtures prog.cbl --scenarios all -o bundle.json
lucille mcp --root .                         # MCP server for AI agents ([mcp] extra)
```

Every subcommand, its positionals and its flags: `.okf/cobol/cli.md` (generated from the argparse tree by `tools/okf_check.py --write`). Every subcommand takes `--config FILE` / `--no-config` for the `lucille.toml` project config ([`design/cobol/project-config.md`](../../../design/cobol/project-config.md)); precedence is CLI flag > config file > built-in default. Parsing subcommands take `--error-recovery fail-fast|collect-all` (the CLI defaults to collect-all, the library to fail-fast).

## Architecture

A multi-stage pipeline: **preprocess -> lex -> parse -> AST**, with analyzers and generators reading the AST.

```
COBOL source (.cbl/.cob)
  -> preprocess/   normalize_fixed_format, copybook expansion + source map, REPLACE, >>IF/>>DEFINE
  -> lexer.py      CobolLexer -> List[Token]
  -> parser.py     CobolParser -> ParseResult(ast, errors, warnings, statistics, expansion_source_map)
  -> models/       ASTNode classes with to_dict()/to_json()
  -> layout/       record layout (field specs, offsets)
  -> analysis/, generators/, portfolio.py, mcp/
```

| Package | What it holds | OKF |
|---|---|---|
| `src/lucille/cobol/preprocess/` | fixed-format normalization, `expand_copybooks`, source map, conditional compilation, REPLACE, secure path resolution | `.okf/cobol/preprocessing.md` |
| `src/lucille/cobol/lexer.py` | `CobolLexer`, `TokenType` (<!-- okf:gen tokentype-count -->220<!-- /okf:gen --> members) | `.okf/cobol/lexer.md` |
| `src/lucille/cobol/parser.py`, `frontend/`, `parsers/` | `CobolParser`, `TokenStream`, `DivisionParserFactory`, <!-- okf:gen statement-parser-file-count -->33<!-- /okf:gen --> statement parser files | `.okf/cobol/parser.md` |
| `src/lucille/cobol/models/` | `CobolProgram` and every AST node | `.okf/cobol/ast-models.md` |
| `src/lucille/cobol/dialects/` | IBM Enterprise dialect, EXEC SQL/CICS/IMS, LE and intrinsic signatures | `.okf/cobol/dialects.md` |
| `src/lucille/cobol/layout/` | record layout: field specs, byte offsets, `ProgramLayoutIndex`, copybook record parsing (read by analysis and generators) | `.okf/cobol/generators/record-data.md` |
| `src/lucille/cobol/analysis/` | <!-- okf:gen analysis-module-count -->49<!-- /okf:gen --> analyzer modules plus `program_flow/` | `.okf/cobol/analysis.md` |
| `src/lucille/cobol/generators/` | flowcharts, copybook data and record images, decode/compare, `gen-fixtures` bundles and scenarios | `.okf/cobol/generators.md` |
| `src/lucille/cobol/batch.py`, `portfolio.py`, `_facts_cache.py` | parallel parsing, multi-file analysis with per-file fault isolation, the on-disk cache | `.okf/cobol/batch.md` |
| `src/lucille/cobol/jcl/` | JCL jobs, steps, DD bindings (through `lucille.jcl`) | `.okf/cobol/jcl.md` |
| `src/lucille/cobol/cli/`, `config/` | the CLI and the `lucille.toml` reader | `.okf/cobol/cli.md` |
| `src/lucille/workspace/agent/` (`lucille.workspace`, outside this package) | the MCP server's tools ([`design/cobol/mcp-server.md`](../../../design/cobol/mcp-server.md)) | `.okf/cobol/mcp.md` |

Dependencies flow one way down the layers listed in `.okf/cobol/index.md` ("Layers"), enforced by `tests/cobol/contracts/test_layer_dependencies.py`; an import that points up fails it. Two more rules that bite: split source text with `lucille.core.lines.split_source_lines()`, never `str.splitlines()` (form feed and U+2028 shift line numbers); and the analyzers follow "exact by construction, or absent", reporting what they could not check as caveats rather than guessing.

### Public API

```python
from lucille.cobol import parse_cobol, CobolParser, ErrorRecoveryMode

result = parse_cobol(source, filename="prog.cob")   # FAIL_FAST by default
result.ast            # CobolProgram
result.errors         # list[ParseError]
result.success        # ast is not None and no errors
result.ast.to_json()
result.ast.find_all_by_type("MoveStatement")

parser = CobolParser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
result = parser.parse(source)

from lucille.cobol import parse_cobol_with_expansion
result = parse_cobol_with_expansion(source, "prog.cbl", copybook_paths=["copybooks"])

# Analyzers share one shape: <Analyzer>().analyze(ast) -> <Report> with to_dict()
from lucille.cobol import LintAnalyzer, DeadCodeAnalyzer, ComplexityAnalyzer
report = LintAnalyzer().analyze(result.ast)
```

Per-analyzer and per-generator APIs, with examples: the OKF topic for that area.

### Adding a New Statement Parser

1. Create `src/lucille/cobol/parsers/statements/foo_parser.py` implementing `IStatementParser` (`parse()` and `matches()`)
2. Register it in the `ProcedureDivisionParser` (or via the `StatementParserRegistry`)
3. Add a `TokenType` entry in `lexer.py` if the verb isn't already a keyword
4. Add AST node(s) in `src/lucille/cobol/models/statements/<category>.py` with `to_dict()`; the statement parser constructs the node directly (`FooStatement(location)`)
5. Export the parser from `src/lucille/cobol/parsers/statements/__init__.py` and the node from `src/lucille/cobol/models/statements/__init__.py`
6. Add a fixture to the swallow sweep (see `.okf/cobol/parser.md`); its test fails when a parser is registered without one

### Fixed-Format COBOL Column Layout

| Columns | Purpose |
|---------|---------|
| 1-6 | Sequence number (ignored) |
| 7 | Indicator: space=code, `*`/`/`=comment, `-`=continuation |
| 8-11 | Area A (division/section/paragraph headers, level 01/77) |
| 12-72 | Area B (statements, subordinate data items) |
| 73-80 | Identification (ignored) |

`normalize_fixed_format` extracts columns 8-72, drops comment lines, and merges continuation lines.


## Tests

Layout, markers, fixtures and the per-directory breakdown: `.okf/cobol/tests.md`. `tests/cobol/samples/` holds the shared COBOL fixtures (`tests/cobol/samples/enterprise/` has one program per IBM Enterprise COBOL program type, see [`design/cobol/enterprise-program-types.md`](../../../design/cobol/enterprise-program-types.md)); `examples/cobol/cobol/` holds the NIST COBOL-85 suite and the shamrice examples, which must parse cleanly.

**Coverage:** `--cov-fail-under=90` with branch coverage, from `pyproject.toml`'s `addopts`. A subset run fails the floor; that is expected.

## CI/CD

`.github/workflows/ci.yml` runs its lint job (ruff, the mypy ratchet, import contracts, OKF content) on every push to `main` and pull request. The test shards and the coverage job (global and per-language floors, every test ran) run only on manual dispatch: Actions > CI > Run workflow, or `gh workflow run ci.yml --ref <branch>`. Run the full suite locally before pushing, or dispatch CI on your branch.

## Release & Distribution

lucille.cobol ships inside the one `lucille` distribution (AGPL-3.0-or-later, `LICENSE` at the repository root), with one version. `release-please` (root `release-please-config.json`, Conventional Commits) bumps it and writes `packages/lucille/CHANGELOG.md`. lucille is not published to PyPI; install it from the repository. CI runs only lint on push and PR (tests on manual dispatch, see CI/CD above); run the commands above before pushing.

`design/cobol/CHANGELOG.md` is the history of the old `cobol-parser` releases, kept for reference.

## Code Style and Conventions

- **Formatter and linter**: ruff, one config for the whole package (line length 88, target py311; E501 ignored)
- **Type checker**: mypy with strict settings (`disallow_untyped_defs`, `strict_equality`, etc.; tests are exempted from typed def requirements)
- **Python**: `>=3.11`, uses modern syntax (`list[]`, `dict[]`, `X | None` unions)
- **No runtime dependencies**: zero external dependencies for the core library. `lucille.cobol.jcl` reads JCL through `lucille.jcl` -- never re-implement JCL parsing here; likewise the MCP server reads PL/I and assembler through `lucille.pl1` and `lucille.asm`, and CICS/DB2/IMS definitions come from `lucille.defs`
- **Imports**: `__init__.py` files may have unused imports (F401 ignored via ruff per-file config)

## File Organization Conventions

- One parser file per COBOL verb or verb group
- AST models grouped by category (arithmetic, control, data, io, call, misc)
- All parsers implement `IStatementParser` with `parse()` and `matches()` methods
- All AST nodes extend `ASTNode` and implement `to_dict()`
- Exception hierarchy rooted at `ParseError` in `_errors.py` (except the preprocessing errors -- `PreprocessingError` and its subclasses extend plain `Exception`)


## Other Directories

- `design/cobol/` -- [`design/cobol/README.md`](../../../design/cobol/README.md) maps where each kind of doc lives; user guides ([`design/cobol/mcp-server.md`](../../../design/cobol/mcp-server.md), [`design/cobol/project-config.md`](../../../design/cobol/project-config.md), [`design/cobol/fixture-bundle-schema.md`](../../../design/cobol/fixture-bundle-schema.md)), design docs in `design/cobol/plans/`, and the idea backlog in [`design/cobol/feature-ideas.md`](../../../design/cobol/feature-ideas.md)
- `tools/` (shared by every language) -- `okf_check.py` (OKF claims vs. code, run by the pre-commit hook), `okf_staleness_check.py` with `okf_maps/cobol.py` (which OKF file a source file maps to), `mypy_ratchet.py`
- `scripts/cobol/` -- `validate_io_coverage.py`
- `tools/cobol/` -- IO catalog, IO coverage, metrics and perf-threshold utilities
- `benchmarks/cobol/` -- benchmark programs
- `ai/skills/cobol-analysis/` (repository root) -- the shipped `cobol-analysis` skill; `ai/plugins/cobol/hooks/` -- the `cobol` plugin's check and ask hooks
