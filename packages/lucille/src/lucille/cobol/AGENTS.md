# AGENTS.md — `lucille.cobol`

Orientation for coding agents working in `packages/lucille/src/lucille/cobol/`.
For repository-wide rules (import layers, ratchets, CI, CLI contracts, release
process), read the root [`AGENTS.md`](../../../../../AGENTS.md).

## OKF Knowledge Bundle

**Load [`.okf/cobol/index.md`](../../../.okf/cobol/index.md) before editing** — it
routes to the topic page for your task:

| Task type | Load |
|-----------|------|
| Tokenization, `TokenType`, literal helpers | `.okf/cobol/lexer.md` |
| Parser, `DivisionParserFactory`, statement parsers | `.okf/cobol/parser.md` (routing page for `.okf/cobol/parser/`) |
| `normalize_fixed_format`, copybook expansion | `.okf/cobol/preprocessing.md` (routing page for `.okf/cobol/preprocessing/`) |
| `ASTNode` hierarchy, `CobolProgram`, `to_dict()` | `.okf/cobol/ast-models.md` (routing page for `.okf/cobol/ast-models/`) |
| Static analysis (`DeadCodeAnalyzer`, `ProgramFlowAnalyzer`, `LintAnalyzer`, `XrefAnalyzer`, `ProgramSignatureExtractor`, `CodebaseGraphBuilder`, `SqlCicsAnalyzer`, `ProgramDiffer`, `FieldWideningAnalyzer`, etc.) | `.okf/cobol/analysis.md` (routing page for `.okf/cobol/analysis/`) |
| Dialects, EXEC SQL/CICS/IMS nodes, LE/intrinsic signature lookups | `.okf/cobol/dialects.md` |
| Flowcharts, copybook → CSV/record-image data (`CopybookDataGenerator`), decode/compare, `gen-fixtures` bundles and scenarios | `.okf/cobol/generators.md` (routing page for `.okf/cobol/generators/`) |
| `parse_files`, `parse_files_with_copybooks`, `scan_files`, batch fault isolation | `.okf/cobol/batch.md` |
| z/OS JCL: jobs/steps, DD → dataset bindings (read by `lu jcl`) | `.okf/cobol/jcl.md` |
| CICS CSD and BMS maps, DB2 DDL, IMS DBD/PSB (`lucille.defs`, its own package) | `.okf/defs/index.md` |
| CLI subcommands and flags, the `lucille.toml` project config | `.okf/cobol/cli.md` (routing page for `.okf/cobol/cli/`) |
| The MCP server for AI agents (`lu mcp`), its tools, envelope and caveats | `.okf/cobol/mcp.md` (routing page for `.okf/cobol/mcp/`) |
| Test layout, markers, coverage floor | `.okf/cobol/tests.md` (routing page for `.okf/cobol/tests/`) |
| Backend adapter dict shape (summary of `design/cobol/interface-contract.md`) | `.okf/cobol/integration.md` |

The OKF is more specific and more current than this file for the topics above;
when they conflict, trust the OKF. `.okf/cobol/history/` and `.okf/cobol/log.md`
are closed archives — never add entries to them. Pre-commit and the Claude Code
`PostToolUse` hook run `tools/okf_staleness_check.py`; `tools/okf_check.py`
validates OKF claims, paths, links, and generated `<!-- okf:gen -->` spans
(including this file and the guides in `design/cobol/`); run
`python tools/okf_check.py --write` to refresh generated spans.

## Overview & Consumers

**`lucille.cobol`** is an IBM Enterprise COBOL parser, AST builder, static
analysis suite, and test-data generator with zero core runtime dependencies.

- **Internal consumers**: `lucille.scan`, `lucille.workspace`, and `lucille.mock`
  (notably `ProgramFixtureGenerator`) consume `lucille.cobol` strictly through
  `lucille.cobol`, `lucille.cobol.api`, and `lucille.cobol.ast` (`.importlinter`).
- **Interface contract**: [`design/cobol/interface-contract.md`](../../../design/cobol/interface-contract.md)
  documents the adapter dict shape and `lucille.mock`'s generator surface
  (`ProgramFixtureGenerator`, gated on `FixtureBundle`'s `bundle_version`). Read
  it before changing a public API shape; a breaking change bumps the relevant
  version field.

## Commands

Run from `packages/lucille/` with the workspace venv (`.venv`):

```bash
pytest tests/cobol -n auto --no-cov            # cobol tests only (--no-cov skips global floor)
pytest tests/cobol/path/test_x.py::TestY::test_z --no-cov
COBOLPARSER_PERF=1 pytest tests/cobol/performance/test_large_program.py --no-cov   # 40k-line lane
python tools/okf_check.py [--write]            # check claims / refresh generated spans
lint-imports --no-cache                        # import contracts

# CLI examples (full reference: .okf/cobol/cli.md)
lu cobol parse prog.cbl --copybook-path ./copybooks -o out.json
lu cobol lint prog.cbl --format sarif
lu cobol analyze --tree src/*.cbl --analyzer health --cache-dir .cache
lu cobol analyze change-scope CUST-ID --to '9(9)' --root src/
lu cobol generate fixtures prog.cbl --scenarios all -o bundle.json
lu mcp --root .                                # MCP server ([mcp] extra)
```

Every subcommand takes `--config FILE` / `--no-config` for `lucille.toml`
([`design/cobol/project-config.md`](../../../design/cobol/project-config.md);
precedence: CLI flag > config file > built-in default). Parsing subcommands take
`--error-recovery fail-fast|collect-all` (CLI defaults to `collect-all`, library
to `fail-fast`).

## Architecture

Multi-stage pipeline: **preprocess → lex → parse → AST**, with layout, analyzers,
and generators reading the AST:

```text
COBOL source (.cbl/.cob)
  -> preprocess/   normalize_fixed_format, copybook expansion + source map, REPLACE, >>IF/>>DEFINE
  -> lexer.py      CobolLexer -> List[Token]
  -> parser.py     CobolParser -> ParseResult(ast, errors, warnings, statistics, expansion_source_map)
  -> models/       ASTNode classes with to_dict()/to_json()
  -> layout/       record layout (field specs, offsets)
  -> analysis/, generators/, portfolio.py (and sibling packages lucille.scan, lucille.workspace, lucille.mcp)
```

| Package | What it holds | OKF |
|---|---|---|
| `src/lucille/cobol/preprocess/` | fixed-format normalization, `expand_copybooks`, source map, conditional compilation, REPLACE, secure path resolution | `.okf/cobol/preprocessing.md` |
| `src/lucille/cobol/lexer.py` | `CobolLexer`, `TokenType` (<!-- okf:gen tokentype-count -->220<!-- /okf:gen --> members) | `.okf/cobol/lexer.md` |
| `src/lucille/cobol/parser.py`, `frontend/`, `parsers/` | `CobolParser`, `TokenStream`, `DivisionParserFactory`, <!-- okf:gen statement-parser-file-count -->33<!-- /okf:gen --> statement parser files | `.okf/cobol/parser.md` |
| `src/lucille/cobol/models/` | `CobolProgram` and every AST node | `.okf/cobol/ast-models.md` |
| `src/lucille/cobol/dialects/` | IBM Enterprise dialect, EXEC SQL/CICS/IMS, LE and intrinsic signatures | `.okf/cobol/dialects.md` |
| `src/lucille/cobol/layout/` | record layout: field specs, byte offsets, `ProgramLayoutIndex`, copybook record parsing (read by analysis and generators) | `.okf/cobol/generators/layout.md`, `.okf/cobol/generators/program-layout.md` |
| `src/lucille/cobol/analysis/` | <!-- okf:gen analysis-module-count -->55<!-- /okf:gen --> analyzer modules plus `program_flow/` | `.okf/cobol/analysis.md` |
| `src/lucille/cobol/generators/` | flowcharts, copybook data and record images, decode/compare, `gen-fixtures` bundles and scenarios | `.okf/cobol/generators.md` |
| `src/lucille/cobol/batch.py`, `portfolio.py`, `_facts_cache.py` | parallel parsing, multi-file analysis with per-file fault isolation, on-disk cache | `.okf/cobol/batch.md` |
| `src/lucille/cobol/jcl/` | JCL jobs, steps, DD bindings (through `lucille.jcl`) | `.okf/cobol/jcl.md` |
| `src/lucille/cobol/cli/`, `config/` | the CLI and the `lucille.toml` reader | `.okf/cobol/cli.md` |
| `src/lucille/workspace/agent/` (`lucille.workspace`, outside this package) | the MCP server's tools ([`design/cobol/mcp-server.md`](../../../design/cobol/mcp-server.md)) | `.okf/cobol/mcp.md` |

### Key Invariants

- **Internal layers**: dependencies flow one way down the layers listed in
  `.okf/cobol/index.md` ("Layers"), enforced by
  `tests/cobol/contracts/test_layer_dependencies.py`.
- **Cross-language boundary**: `lucille.cobol` reads JCL through `lucille.jcl`
  (never re-implement JCL parsing here) and definitions through `lucille.defs`.
  `tests/cobol/contracts/test_cross_language_imports.py` pins the allowed sites;
  new cross-language workflows belong in `lucille.workspace`.
- **Line splitting**: always use `lucille.core.lines.split_source_lines()`, never
  `str.splitlines()` (form feed and U+2028 shift line numbers).
- **Exact or absent**: analyzers follow "exact by construction, or absent",
  reporting what they could not verify as caveats rather than guessing.
- **Exception hierarchy**: rooted at `ParseError` in `_errors.py` (except
  preprocessing errors: `PreprocessingError` and its subclasses extend plain
  `Exception`).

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

### Adding a New Statement Parser

1. Create `src/lucille/cobol/parsers/statements/foo_parser.py` implementing `IStatementParser` (`parse()` and `matches()`).
2. Register it in `ProcedureDivisionParser` (or via `StatementParserRegistry`).
3. Add a `TokenType` entry in `lexer.py` if the verb is not already a keyword.
4. Add AST node(s) in `src/lucille/cobol/models/statements/<category>.py` extending `ASTNode` with `to_dict()`; the parser constructs the node directly (`FooStatement(location)`).
5. Export the parser from `src/lucille/cobol/parsers/statements/__init__.py` and the node from `src/lucille/cobol/models/statements/__init__.py`.
6. Add a fixture to the swallow sweep (see `.okf/cobol/parser.md`); its test fails when a parser is registered without one.

### Fixed-Format COBOL Column Layout

| Columns | Purpose |
|---------|---------|
| 1–6 | Sequence number (ignored) |
| 7 | Indicator: space=code, `*`/`/`=comment, `-`=continuation |
| 8–11 | Area A (division/section/paragraph headers, level 01/77) |
| 12–72 | Area B (statements, subordinate data items) |
| 73–80 | Identification (ignored) |

`normalize_fixed_format` extracts columns 8–72, drops comment lines, and merges
continuation lines.

## Tests & Coverage

Layout, markers, and fixtures: `.okf/cobol/tests.md`.
- `tests/cobol/samples/` holds shared fixtures (`tests/cobol/samples/enterprise/`
  has one program per IBM Enterprise COBOL program type; see
  [`design/cobol/enterprise-program-types.md`](../../../design/cobol/enterprise-program-types.md)).
- `examples/cobol/cobol/` holds the NIST COBOL-85 suite and shamrice examples,
  which must parse cleanly.
- **Coverage floor**: 90% branch coverage for `lucille.cobol`
  (`tools/coverage_floors.py`, checked after a full `pytest` run).

## Other Directories

- `design/cobol/` — [`design/cobol/README.md`](../../../design/cobol/README.md)
  maps user guides ([`design/cobol/mcp-server.md`](../../../design/cobol/mcp-server.md),
  [`design/cobol/project-config.md`](../../../design/cobol/project-config.md),
  [`design/cobol/fixture-bundle-schema.md`](../../../design/cobol/fixture-bundle-schema.md))
  and the backlog ([`design/cobol/feature-ideas.md`](../../../design/cobol/feature-ideas.md))
- `scripts/cobol/` — `validate_io_coverage.py`
- `tools/cobol/` — IO catalog, IO coverage, metrics, and perf-threshold utilities
- `benchmarks/cobol/` — benchmark programs
- `ai/skills/cobol-analysis/` (repo root) and `ai/plugins/cobol/hooks/` — shipped skill and hooks
