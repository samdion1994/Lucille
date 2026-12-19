# lu pl1 — Agent Instructions

PL/1 parser library providing an AST, dependency extraction, and JSON serialization for IBM PL/1 mainframe source code. Part of the `lucille` distribution (one version for all languages). Python 3.11+. No runtime dependencies.

## OKF hooks

The repository's pre-commit dispatcher (`git config core.hooksPath .githooks`, once per clone) blocks a commit that changes OKF-covered source without its `.okf/pl1/` page. The Claude Code `PostToolUse` hook in the root `.claude/settings.json` prints the same reminder inline. Bypass with `git commit --no-verify` when you intentionally skip the OKF.

## Open Knowledge Format (OKF)

This repo uses a structured knowledge base at `.okf/pl1/`. **Load `.okf/pl1/index.md` at the start of every session** — it tells you which sub-file to load for your task:

| Task type | Load |
|-----------|------|
| Tokenization, `TokenType`, fixed vs free format | `.okf/pl1/lexer.md` |
| Parser, `ParseResult`, error recovery modes | `.okf/pl1/parser.md` |
| AST node hierarchy, `PL1Program`, `to_dict()` | `.okf/pl1/ast-models.md` |
| Test layout, nesting tests, coverage | `.okf/pl1/testing.md` |
| `lu pl1` verbs and flags | `.okf/pl1/cli.md` |
| Known traps (EXEC SQL, margins, ...) | `.okf/pl1/gotchas.md` |
| Backend adapter contract | `.okf/pl1/integration.md` |

The OKF is more specific and more current than this file for the above topics. When they conflict, trust the OKF.

## Backend

The LegacyLens backend still runs the old `pl1-parser` code (an editable install of the old repository) until the backend phase moves it onto lucille, so a change here does not reach it yet.

**Interface contract:** [`design/pl1/interface-contract.md`](../../../design/pl1/interface-contract.md) documents which functions the backend adapter calls, what it reads off the results, and the `program_structure` dict it produces. Read it before changing a public API shape.

## Key Commands

```bash
# From packages/lucille, with the workspace venv (`uv sync --all-packages` at the repo root)
pytest tests/pl1 -n auto --no-cov            # this language (the coverage floors need a full run)
pytest tests/pl1/path/test_x.py::TestY::test_z --no-cov
pytest -n auto                                # everything, with the global coverage floor
python tools/coverage_floors.py               # per-language floors, after a full run
ruff check . && ruff format .                 # one ruff config for the whole package
python tools/mypy_ratchet.py                  # strict mypy against mypy-baseline.txt

# CLI
lu pl1 parse <file.pli> [--errors] [--stats]   # full AST as JSON
lu pl1 deps <file.pli> [--calls-only]         # dependency list only
lu pl1 parse <dir> [--extensions ...] [--glob ...] [--exclude ...] [-j N] [-o out.json]   # a folder runs batch: flags in `lu pl1 batch --help`
lu pl1 tokenize <file.pli>
# global flags go before or after the subcommand: --format json/--json, -o, --indent N,
# --no-raw, --margins, --config/--no-config ([pl1] table),
# --error-recovery {fail-fast,collect-all} (default collect-all: a partial AST exits 1)
# Full reference: .okf/pl1/cli.md
```

## Package Layout

```
src/lucille/pl1/
├── __init__.py           ← public API: PL1Parser, parse_pl1, ErrorRecoveryMode
├── api.py                ← surface for other packages; main(argv, prog) and command_help()
├── lexer.py              ← Lexer, Token, TokenType (34 types), tokenize_pl1()
├── parser.py             ← PL1Parser: top-level parse() entry point
├── _errors.py            ← ParseError (LexerError lives in lexer.py)
├── _margins.py           ← *PROCESS MARGINS handling and sequence-number margin stripping
├── _preprocess.py        ← preprocessor directive scanning (%DECLARE, %IF, %INCLUDE, ...)
├── _source_manager.py    ← source-manager include extraction
├── batch.py              ← parse_files(), BatchResult for multi-file parsing
├── cli/                  ← entry point: lu pl1 command
├── models/
│   ├── ast_base.py       ← ASTNode, SourceLocation, ASTValidator
│   ├── program.py        ← PL1Program, PL1Procedure, PL1Block
│   ├── schema.py         ← JSON output schema_version ("1")
│   └── statements/       ← CallStatement, FetchStatement, IncludeDirective,
│                            ProcedureDecl, EntryStatement, NestingContext, ...
├── parsers/
│   └── statements/       ← per-statement parsers (parse_from_tokens, called by _walk_tokens)
│                            plus declare_scanner.py (ENTRY ... EXTERNAL('alias') scan)
└── plugins/
    ├── options.py        ← ErrorRecoveryMode, ParseStatistics (lucille.core.frontend),
    │                        MemoryConfiguration, SerializationConfig
    └── errors.py         ← LexerError (re-exports ParseError)
```

## Core Concepts

**ParseResult** — all `parser.parse()` calls return this:
```python
from lucille.pl1 import parse_pl1

result = parse_pl1(source, filename="prog.pli")
if result.success:
    json_str = result.ast.to_json()       # full AST as JSON
    deps = result.ast.dependencies        # extracted external calls
else:
    for err in result.errors:
        print(err.message, err.line_number)
```

**Error Recovery Modes:**
```python
from lucille.pl1 import PL1Parser, ErrorRecoveryMode

# Library default: fail on first error (the CLI defaults to collect-all)
parser = PL1Parser()

# Skip a statement the parser fails on, record the error, keep a partial AST
# (result.success is then False; .okf/pl1/parser.md "Error Recovery Modes")
parser = PL1Parser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)
```

**Batch parsing:**
```python
from lucille.pl1 import parse_files
results = parse_files(["a.pli", "b.pli", "c.pli"])   # list[BatchResult]
```

**Memory/Serialization config:**
```python
from lucille.pl1.plugins.options import MemoryConfiguration, SerializationConfig
# Used when parsing very large PL/1 files or customizing JSON output
```

## Test Layout

```
tests/pl1/                      (the main files; `.okf/pl1/testing.md` lists all)
├── test_lexer.py               ← token types, strings, comments, directives
├── test_parser.py              ← CALL/FETCH/%INCLUDE/PROC/ENTRY extraction
├── test_nesting.py             ← IF/ELSE/DO/SELECT nesting context on calls
├── test_edge_cases.py          ← dangling ELSE, DO/SELECT variants, malformed input
├── test_enterprise.py          ← samples/enterprise_*.pl1 programs
├── test_include_regression.py  ← %INCLUDE lists and quoted names
└── test_cli.py                 ← parse/deps/batch subcommands
```

Run specific suites:
```bash
pytest tests/pl1/test_lexer.py -v --no-cov
pytest tests/pl1/test_enterprise.py -v --tb=short --no-cov
# markers slow/integration/contract are declared but no test uses them
```

## Key PL/1 Domain Notes

- **Fixed vs free-format source** — PL/1 is traditionally column-based; `PL1Parser(margins="auto")` (default) applies the `MARGINS` option of the leading `*PROCESS` statements, else blanks columns 1 and 73–80 when the source looks sequence-numbered; the lexer itself ignores columns
- **PROCEDURE / BEGIN / END** — nesting is tracked as IF/DO/SELECT context on each CALL/FETCH; `BEGIN` / `PROC` / `PACKAGE` push block frames (no model) so `END` and `END label` close the right group; `test_nesting.py` is the authoritative correctness test
- **DECLARE** statements are scanned narrowly for `ENTRY ... EXTERNAL('alias')` declarations (`declare_scanner.py`) to resolve aliased calls; full variable type declarations (`CHAR(80) VARYING`, `FIXED BINARY(31)`) are not modeled as AST nodes yet
- **CALL**, **FETCH** and **%INCLUDE/%COPY** are the dependency-producing constructs; `ON` conditions are not recognized
- **DB2 SQL** embedded via `EXEC SQL ...;` is not recognized — no dependency is produced (see `.okf/pl1/gotchas.md` §1)
- **IMS/CICS** entry points mirror HLASM patterns; look at `src/lucille/asm/CLAUDE.md` for context

## Code Style

- Python 3.11+ type hints on every function signature (use `|` union syntax, not `Optional`)
- `ruff` for linting and formatting (line-length 88), one config for the whole package
- `mypy` strict over `src/lucille`, gated by `tools/mypy_ratchet.py`; no `Any` without a `# type: ignore[reason]` comment
- All public functions have docstrings; no `print()` — raise exceptions or return structured errors
- TDD: write a failing test in the appropriate `tests/pl1/` file first, then implement



