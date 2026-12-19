# AGENTS.md — `lucille.pl1`

Orientation for coding agents working in `packages/lucille/src/lucille/pl1/`.
For repository-wide rules (import layers, ratchets, CI, CLI contracts, release
process), read the root [`AGENTS.md`](../../../../../AGENTS.md).

## OKF Knowledge Bundle

**Load [`.okf/pl1/index.md`](../../../.okf/pl1/index.md) before editing** — it
routes to the topic page for your task:

| Task type | Load |
|-----------|------|
| Tokenization, `TokenType`, fixed vs free format | `.okf/pl1/lexer.md` |
| Parser, `ParseResult`, error recovery modes | `.okf/pl1/parser.md` |
| AST node hierarchy, `PL1Program`, `to_dict()` | `.okf/pl1/ast-models.md` |
| Test layout, nesting tests, coverage | `.okf/pl1/testing.md` |
| `lu pl1` verbs and flags | `.okf/pl1/cli.md` |
| Known traps (EXEC SQL, margins, ...) | `.okf/pl1/gotchas.md` |
| Adapter contract | `.okf/pl1/integration.md` |

The OKF is more specific and more current than this file; when they conflict,
trust the OKF. `.okf/pl1/log.md` is a closed archive — never add entries to it.

## Overview & Contract

**`lucille.pl1`** is a pure-Python IBM PL/I parser providing an AST, dependency
extraction, and JSON serialization with zero runtime dependencies.

- **Layering**: standalone peer of `jcl`, `asm`, and `defs`
  (`cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core`).
  Imports only `lucille.core`. Other subpackages import only `lucille.pl1` and
  `lucille.pl1.api` (enforced by `.importlinter`).
- **Interface contract**: [`design/pl1/interface-contract.md`](../../../design/pl1/interface-contract.md)
  documents the public functions and `program_structure` dict shape consumed by
  adapters. Read it before changing a public API shape.

## Commands

Run from `packages/lucille/` with the workspace venv (`.venv`):

```bash
pytest tests/pl1 -n auto --no-cov              # pl1 tests only (--no-cov skips global floor)
pytest tests/pl1/test_lexer.py -v --no-cov
pytest tests/pl1/test_enterprise.py -v --tb=short --no-cov
lint-imports --no-cache                        # import contracts
python tools/okf_check.py                      # verify OKF claims, paths, and links

# CLI (full reference: .okf/pl1/cli.md)
lu pl1 parse <file.pli> [--errors] [--stats]
lu pl1 deps <file.pli> [--calls-only]
lu pl1 parse <dir> [--extensions ...] [--glob ...] [--exclude ...] [-j N] [-o out.json]
lu pl1 tokenize <file.pli>
# Global flags before or after subcommand: --format json/--json, -o, --indent N,
# --no-raw, --margins, --config/--no-config ([pl1] table),
# --error-recovery {fail-fast,collect-all} (CLI default collect-all: partial AST exits 1)
```

## Package Layout

```text
src/lucille/pl1/
├── __init__.py           # public API: PL1Parser, parse_pl1, ErrorRecoveryMode
├── api.py                # surface for other packages; main(argv, prog) and command_help()
├── lexer.py              # Lexer, Token, TokenType, tokenize_pl1()
├── parser.py             # PL1Parser: top-level parse() entry point
├── _errors.py            # ParseError (LexerError lives in lexer.py)
├── _margins.py           # *PROCESS MARGINS handling and sequence-number margin stripping
├── _preprocess.py        # preprocessor directive scanning (%DECLARE, %IF, %INCLUDE, ...)
├── _source_manager.py    # source-manager include extraction
├── batch.py              # parse_files(), BatchResult for multi-file parsing
├── cli/                  # entry point: lu pl1 command
├── models/
│   ├── ast_base.py       # ASTNode, SourceLocation, ASTValidator
│   ├── program.py        # PL1Program, PL1Procedure, PL1Block
│   ├── schema.py         # JSON output schema_version ("1")
│   └── statements/       # CallStatement, FetchStatement, IncludeDirective,
│                         # ProcedureDecl, EntryStatement, NestingContext, ...
├── parsers/
│   └── statements/       # per-statement parsers (parse_from_tokens, called by _walk_tokens)
│                         # plus declare_scanner.py (ENTRY ... EXTERNAL('alias') scan)
└── plugins/
    ├── options.py        # ErrorRecoveryMode, ParseStatistics (lucille.core.frontend),
    │                     # MemoryConfiguration, SerializationConfig
    └── errors.py         # LexerError (re-exports ParseError)
```

## Public API

```python
from lucille.pl1 import parse_pl1, PL1Parser, ErrorRecoveryMode, parse_files

result = parse_pl1(source, filename="prog.pli")          # FAIL_FAST by default
if result.success:
    json_str = result.ast.to_json()
    deps = result.ast.dependencies

parser = PL1Parser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
results = parse_files(["a.pli", "b.pli"])                # list[BatchResult]
```

## Key PL/I Invariants & Domain Notes

- **Fixed vs free-format source**: `PL1Parser(margins="auto")` (default) applies
  the `MARGINS` option of leading `*PROCESS` statements, otherwise blanks
  columns 1 and 73–80 when the source looks sequence-numbered; the lexer itself
  ignores columns.
- **PROCEDURE / BEGIN / END nesting**: tracked as `IF`/`DO`/`SELECT` context on
  each `CALL`/`FETCH`; `BEGIN`/`PROC`/`PACKAGE` push block frames (no model) so
  `END` and `END label` close the right group. `tests/pl1/test_nesting.py` is
  the authoritative correctness suite.
- **DECLARE scanning**: `declare_scanner.py` scans narrowly for
  `ENTRY ... EXTERNAL('alias')` declarations to resolve aliased calls; full
  variable type declarations (`CHAR(80) VARYING`, `FIXED BINARY(31)`) are not
  modeled as AST nodes yet.
- **Dependency-producing constructs**: `CALL`, `FETCH`, and `%INCLUDE`/`%COPY`.
  `ON` conditions are not recognized.
- **Embedded SQL**: `EXEC SQL ...;` is not parsed as a dependency inside
  `lucille.pl1` (see `.okf/pl1/gotchas.md` §1; `lucille.scan` extracts PL/I SQL
  and CICS separately).
- **IMS/CICS patterns**: entry points mirror HLASM patterns; see
  `src/lucille/asm/AGENTS.md` for context.

## Tests & Coverage

```text
tests/pl1/                      (full list in .okf/pl1/testing.md)
├── test_lexer.py               # token types, strings, comments, directives
├── test_parser.py              # CALL/FETCH/%INCLUDE/PROC/ENTRY extraction
├── test_nesting.py             # IF/ELSE/DO/SELECT nesting context on calls
├── test_edge_cases.py          # dangling ELSE, DO/SELECT variants, malformed input
├── test_enterprise.py          # samples/enterprise_*.pl1 programs
├── test_include_regression.py  # %INCLUDE lists and quoted names
└── test_cli.py                 # parse/deps/batch subcommands
```

- **Coverage floor**: 80% branch coverage for `lucille.pl1` (`tools/coverage_floors.py`).
