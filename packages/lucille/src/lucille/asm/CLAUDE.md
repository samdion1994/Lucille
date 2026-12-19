# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## OKF hooks

The repository's pre-commit dispatcher (`git config core.hooksPath .githooks`, once per clone) blocks a commit that changes OKF-covered source without its `.okf/asm/` page. The Claude Code `PostToolUse` hook in the root `.claude/settings.json` prints the same reminder inline. Bypass with `git commit --no-verify` when you intentionally skip the OKF.

## Open Knowledge Format (OKF)

This repo uses a structured knowledge base at `.okf/asm/`. **Load `.okf/asm/index.md` at the start of every session** — it tells you which sub-file to load for your task:

| Task type | Load |
|-----------|------|
| Tokenization, `TokenType`, fixed-column format | `.okf/asm/lexer.md` |
| Parser, `ParseResult`, CSECT/DSECT, error modes | `.okf/asm/parser.md` |
| Dependency detection, `DependencyNode`, MQ/IMS/CICS/DB2 | `.okf/asm/deps.md` |
| Macro libraries, macro expansion, COPY members | `.okf/asm/macros.md` |
| Test layout, coverage, markers | `.okf/asm/testing.md` |

The OKF is more specific and more current than this file for the above topics. When they conflict, trust the OKF.

## Project Purpose

HLASM (High Level Assembler) parser for IBM mainframe source code. Primary goal is **dependency identification** — detecting calls to subprograms and external services including:
- Subprogram calls (`CALL` instruction with literal operand)
- IMS (DL/I calls: `CALL 'CBLTDLI'`, `CALL 'ASMTDLI'`, `CALL 'PLITDLI'`, `CALL 'CEETDLI'`, `CALL 'CTDLI'`, `CALL 'AIBTDLI'`, `CALL 'AERTDLI'`)
- CICS (`EXEC CICS` commands)
- MQ (MQI calls: `CALL 'MQCONN'`, `CALL 'MQPUT'`, `CALL 'MQGET'`, etc. — all 25 MQI entry points)
- Db2 (`EXEC SQL` statements)
- z/OS system services (type defined, detection reserved for future)

The parser produces structured output (AST + JSON) suitable for dependency graph generation and modernization analysis. Inspired by `lucille.cobol` in the same package.

**Version:** the one `lucille` version (`src/lucille/__init__.py`) | **License:** AGPL-3.0-or-later | **Python:** >=3.11 (ruff and mypy target 3.11) | **No runtime dependencies**

## Backend

The LegacyLens backend still runs the old `hlasm-parser` code (an editable install of the old repository) until the backend phase moves it onto lucille, so a change here does not reach it yet.

**Interface contract:** [`design/asm/interface-contract.md`](../../../design/asm/interface-contract.md) documents which functions the backend adapter calls, what it reads off the results, and the `program_structure` dict it produces. Read it before changing a public API shape.

## Development Commands

```bash
# From packages/lucille, with the workspace venv (`uv sync --all-packages` at the repo root)
pytest tests/asm -n auto --no-cov            # this language (the coverage floors need a full run)
pytest tests/asm/path/test_x.py::TestY::test_z --no-cov
pytest -n auto                                # everything, with the global coverage floor
python tools/coverage_floors.py               # per-language floors, after a full run
ruff check . && ruff format .                 # one ruff config for the whole package
python tools/mypy_ratchet.py                  # strict mypy against mypy-baseline.txt

# CLI
lu asm parse <file.asm> [...]              # ParseResult as JSON
lu asm deps <file.asm> [...]               # dependencies only
# flags: --format json/--json, -o FILE, --indent N, --macro-path DIR (repeatable),
# --error-recovery {fail-fast,collect-all} (default collect-all: a partial AST exits 1;
# fail-fast: no output, exit 2). Full reference: .okf/asm/cli.md
```

**Note:** lucille.asm's coverage floor is 80% with branch coverage (`[tool.lucille.coverage-floors]`, checked by `tools/coverage_floors.py`). Current coverage: ~99% (98.80%, 2026-10-13). HTML reports go to `htmlcov/`.

## Architecture

The parser follows a pipeline: source text → tokens → AST → dependency extraction → JSON output.

```
HLASM Source → HlasmLexer.tokenize() → List[Token]
             → HlasmParser.parse()    → ParseResult(ast=HlasmProgram)
             → DependencyExtractor     → List[DependencyNode]
             → to_dict() / JSON
```

### Package Structure

```
src/lucille/asm/
├── __init__.py           # Public API: parse_hlasm(), tokenize_hlasm(), re-exports
├── api.py                # Surface for other packages; main(argv, prog) and command_help()
├── cli.py                # lu asm parse|deps (lint/analyze: not yet supported)
├── lexer.py              # HlasmLexer — fixed-column tokenization
├── parser.py             # HlasmParser — AST construction, CSECT/DSECT detection
├── macros/
│   ├── __init__.py       # Re-exports MacroLibrary, DictMacroLibrary, DirectoryMacroLibrary, ...
│   ├── library.py        # SYSLIB/macro-path lookup ($HLASM_MACLIB_PATH, COPY & macro files)
│   ├── expander.py       # Macro expansion engine (inline and library macros)
│   └── expressions.py    # Conditional-assembly expression evaluator
├── models/
│   ├── __init__.py       # Re-exports all model classes
│   ├── ast_base.py       # ASTNode base class, SourceLocation dataclass
│   ├── program.py        # HlasmProgram — root AST node with dependencies list
│   ├── schema.py         # JSON output schema_version ("1")
│   ├── statements.py     # HlasmStatement, MacroStatement, MachineInstruction, AssemblerDirective
│   └── dependencies.py   # DependencyType enum, DependencyNode dataclass
├── analysis/
│   ├── __init__.py
│   └── dependency_extractor.py  # DependencyExtractor — walks statements, classifies deps
├── dialects/
│   ├── __init__.py
│   └── ibm_hlasm.py      # IBM_MQI_CALLS, IBM_IMS_ENTRY_POINTS, HLASM_ASSEMBLER_DIRECTIVES, etc.
└── plugins/
    ├── __init__.py
    ├── options.py        # ErrorRecoveryMode, ParseStatistics, MemoryConfiguration,
    │                     # SerializationConfig
    ├── errors.py         # ParseError
    └── result.py         # ParseResult
```

### Key Classes and Relationships

```
ASTNode (base — node_type, location, children, parent, metadata, to_dict())
├── HlasmProgram (root — program_name, csects, dsects, get_dependencies())
├── HlasmStatement
│   ├── MacroStatement (opcode, operands, label)
│   ├── MachineInstruction (opcode, operands, label)
│   └── AssemblerDirective (opcode, operands, label)
└── DependencyNode (dep_type, target, command, raw_operands)
```

**Token types** (`lexer.py`): `LABEL`, `OPCODE`, `OPERAND`, `COMMENT`, `CONTINUATION`, `STRING_LITERAL`, `HEX_LITERAL`, `BLANK_COMMENT`, `SEQUENCE_NUMBER` (declared, never emitted). There is no `REGISTER`, `BLANK` or `EOF` type.

**Dependency types** (`DependencyType` enum): `SUBPROGRAM_CALL`, `CICS`, `IMS`, `MQ`, `DB2_SQL`, `ZOS_SERVICE`, `COPYBOOK`, `MACRO`

### Key Design Patterns

1. **AST Node Hierarchy**: All nodes inherit from `ASTNode` with mandatory `to_dict()` for JSON serialization and `SourceLocation` tracking (line, column, optional length).
2. **Two-phase result**: `ParseResult` carries `.success`, `.ast`, `.errors`, `.warnings`, `.statistics`, `.source_filename`.
3. **Error Recovery Modes**: `FAIL_FAST` (the library default) and `COLLECT_ALL` (the CLI default, `--error-recovery`) via `ErrorRecoveryMode` enum (`HlasmParser(recovery_mode=...)`); `COLLECT_ALL` recovers per statement and returns the partial AST with every error (`.okf/asm/parser.md`).
4. **Dependency-first design**: The `DependencyExtractor` is the primary consumer of the AST — dependency detection logic is separate from parsing.
5. **TDD**: Tests live in `tests/asm/unit/`, `tests/asm/integration/`, `tests/asm/contracts/`.
6. **Pure Python**: Zero runtime dependencies. Dev tools live in the workspace's dev dependency group.

### HLASM Source Format

HLASM uses fixed-column source format:
- **Columns 1–8:** Label (optional)
- **Column 9:** Blank separator
- **Columns 10–14:** Operation (opcode or macro name)
- **Column 15:** Blank separator
- **Columns 16–71:** Operands and inline comments
- **Column 72:** Continuation indicator (non-blank = next line continues)
- **Columns 73–80:** Sequence number (ignored)

The lexer handles continuation lines (a record flagged in column 72 folds the next record's operands into the same statement), string literals (`C'...'`), hex literals (`X'...'`), comment lines (`*` in column 1, or `.*` internal macro comments), and inline comments (the operand field ends at the first blank *outside* a quoted literal; the rest of the record is its comment). The column numbers are HLASM convention, not a hard layout — fields are located by scanning for their separating blanks, so a macro name longer than the five-character operation field (`GETMAIN`) keeps its operands intact. See `.okf/asm/lexer.md`.

### Dependency Detection

| Dependency Type | `DependencyType` | Detection Pattern |
|---|---|---|
| Subprogram CALL | `SUBPROGRAM_CALL` | `CALL` (or `LINK`/`LOAD`/`XCTL`/`ATTACH` and `LINKX`/`XCTLX`/`ATTACHX` with `EP=`/`EPLOC=`) whose target is not MQ/IMS — literal, bare symbol (the entry name itself), or for `EPLOC=` resolved through a `DC` character constant; also `EXEC CICS LINK`/`XCTL`/`LOAD PROGRAM(...)`, resolved the same way |
| CICS | `CICS` | `EXEC CICS <command>` macro |
| Db2 SQL | `DB2_SQL` | `EXEC SQL <statement>` macro |
| IMS DL/I | `IMS` | `CALL` where target in `IBM_IMS_ENTRY_POINTS`, or `EXEC DLI <call>` |
| MQI | `MQ` | `CALL` where target in `IBM_MQI_CALLS` |
| z/OS Services | `ZOS_SERVICE` | Reserved — not yet auto-detected |
| COPY member | `COPYBOOK` | `COPY member` directive (an `&variable` member is skipped), or `EXEC SQL INCLUDE member` other than `SQLCA`/`SQLDA` |
| Library macro | `MACRO` | Call of a macro whose definition came from the macro library |

**Detection flow** (`DependencyExtractor.extract()`):
1. Build a symbol table of `DC` character constants (label → value)
2. Iterate over parsed statements (`MACHINE_INSTRUCTION` / `MACRO_STATEMENT`)
3. For `CALL` and the dynamic-load macros: split operands outside parentheses, resolve the target (`EP=` literal, `EPLOC=` via the symbol table or an inline literal, a keyword-only list such as `SF=(E,L)` → none, else the first operand — quoted literal, register `(15)` or `&var` → none, symbol → itself), then `IBM_MQI_CALLS` → MQ, `IBM_IMS_ENTRY_POINTS` → IMS, else → SUBPROGRAM_CALL
4. For `COPY` directives: the first operand word, upper-cased, is a `COPYBOOK` dependency
5. For `EXEC` opcodes: the first operand word `CICS` → CICS, `SQL` → DB2_SQL, `DLI` → IMS (`command` = `EXEC CICS <verb>` / `EXEC SQL <verb>` / `EXEC DLI <call>`)
6. Statements inside `MACRO`…`MEND` definitions and after the first `END` yield no dependency

Full detail: `.okf/asm/deps.md`.

### Public API

```python
from lucille.asm import parse_hlasm, tokenize_hlasm

# Parse full program
result = parse_hlasm(source_code, filename="MYPGM.ASM")
result.success       # bool
result.ast           # HlasmProgram or None
result.errors        # List[ParseError]
result.warnings      # List[str]
result.statistics    # ParseStatistics (lines_processed, lines_parsed, tokens_processed, total_time_ms, ...)

# Expand macros and COPY members from a macro library (SYSLIB)
from lucille.asm import DictMacroLibrary
result = parse_hlasm(source_code, filename="MYPGM.ASM",
                     macro_library=DictMacroLibrary({"GETREC": getrec_text}),
                     macro_paths=["maclib/"])   # directories, searched in order

# Get dependencies
if result.success:
    for dep in result.ast.get_dependencies():
        print(f"{dep.dep_type.value}: {dep.target} at line {dep.location.line}")

# Tokenize only
tokens = tokenize_hlasm(source_code)

# JSON serialization
import json
json.dumps(result.to_dict(), indent=2)
```

## Testing

**636 tests** (`pytest tests/asm --collect-only -q --no-cov`; per-file notes in `.okf/asm/testing.md`). Organized as:
- `tests/asm/unit/` — lexer tokens, parser results, AST hierarchy, dependency nodes, config classes
  - `test_lexer.py` — tokenization (empty source, comments, opcodes, labels, multiline, line numbers)
  - `test_parser.py` — parse result shape, AST structure, statistics, filename, error modes
  - `test_ast_base.py` — parent/child, metadata, traversal, JSON serialization
  - `test_dependencies.py` — the dependency types, to_dict output
  - `test_plugins_core.py` — ErrorRecoveryMode, ParseError, ParseStatistics, MemoryConfiguration, SerializationConfig
  - `test_error_recovery.py` — COLLECT_ALL per-statement recovery, FAIL_FAST unchanged
  - `test_entry_points.py` — every IMS/MQ entry point and service-call branch
  - `test_statements.py` — statement node classes
  - `test_exec_operands.py` — EXEC CICS / EXEC SQL operand text
  - `test_cics_program_targets.py` — EXEC CICS LINK/XCTL PROGRAM(...) as subprogram calls
  - `test_phantom_dependencies.py` — `.*` comments, unresolvable `EPLOC=`
- `tests/asm/integration/` — full parse of realistic HLASM programs
  - `test_parse_hlasm.py` — MQ deps, IMS deps, subprogram calls, CSECT detection, continued statements
  - `test_variable_resolution.py` — DC-resolved targets, `EP=`/`EPLOC=` macros
  - `test_exec_blocks.py` — EXEC CICS / EXEC SQL end to end
  - `test_copy_members.py` — COPY members as copybook dependencies
- `tests/asm/contracts/` — API stability
  - `test_api_contracts.py` — version format, ParseResult shape, public API importability

**pytest markers**: `slow`, `integration`, `contract` (strict markers enforced); only `integration` is actually applied (to `tests/asm/integration/`).

## Documentation

- `src/lucille/asm/README.md` — Overview, quickstart, API reference
- `docs/asm/README.md`, `docs/asm/commands.md` — `lu asm` command examples
- `design/asm/dependency-extraction.md` — Detailed dependency detection patterns with examples
- `docs/getting-started.md` — Installation and first commands, for every language

## Code Quality Configuration

All configured once in `packages/lucille/pyproject.toml`:
- **ruff**: py311, 88-char lines, one config for every language (McCabe 12 via `tools/complexity_ratchet.py`: existing functions in `complexity-baseline.txt` stay allowed until split)
- **mypy**: strict over `src/lucille`, gated by `tools/mypy_ratchet.py`
- **coverage**: branch coverage; lucille.asm's floor is 80%

## Known Limitations

- **ZOS_SERVICE** dependency type is defined but not auto-detected (reserved for future z/OS macro support)
- **BALR/BASR linkage** detection not implemented (register-based, no extractable module name); `V`-type address constants and `EXTRN` are not read either
- **Macro expansion** is partial — calls of source and library macros are expanded (`src/lucille/asm/macros/`, `.okf/asm/macros.md`), but a body needing an unsupported conditional-assembly feature is left unexpanded with a warning, and open-code conditional assembly is not run
- **COLLECT_ALL error recovery** is per statement: a failing statement is skipped (or kept unexpanded), never repaired. The CLI's `--error-recovery` defaults to it, so a file with a failing statement exits 1 with the partial result
- **CI**: `.github/workflows/ci.yml` runs lint (ruff, mypy ratchet, import contracts, OKF), the tests and the coverage floors on every push to `main` and pull request (and by hand: Actions > CI > Run workflow, or `gh workflow run ci.yml --ref <branch>`)
