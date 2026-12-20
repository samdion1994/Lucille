# AGENTS.md — `lucille.asm`

Orientation for coding agents working in `packages/lucille/src/lucille/asm/`.
For repository-wide rules (import layers, ratchets, CI, CLI contracts, release
process), read the root [`AGENTS.md`](../../../../../AGENTS.md).

## OKF Knowledge Bundle

**Load [`.okf/asm/index.md`](../../../.okf/asm/index.md) before editing** — it
routes to the topic page for your task:

| Task type | Load |
|-----------|------|
| Tokenization, `TokenType`, fixed-column format | `.okf/asm/lexer.md` |
| Parser, `ParseResult`, CSECT/DSECT, error modes | `.okf/asm/parser.md` |
| Dependency detection, `DependencyNode`, MQ/IMS/CICS/DB2 | `.okf/asm/deps.md` |
| Macro libraries, macro expansion, COPY members | `.okf/asm/macros.md` |
| `lu asm` verbs and flags | `.okf/asm/cli.md` |
| Adapter contract | `.okf/asm/integration.md` |
| Known limitations | `.okf/asm/limitations.md` |
| Test layout, coverage, markers | `.okf/asm/testing.md` |

The OKF is more specific and more current than this file; when they conflict,
trust the OKF. `.okf/asm/log.md` is a closed archive — never add entries to it.

## Overview & Contract

**`lucille.asm`** is a pure-Python IBM HLASM (High Level Assembler) parser with
zero runtime dependencies. Its primary goal is **dependency identification** —
detecting subprogram calls (`CALL`, `LINK`/`LOAD`/`XCTL`/`ATTACH` and `X`
variants), IMS DL/I (`CBLTDLI`, `ASMTDLI`, `PLITDLI`, `CEETDLI`, `CTDLI`,
`AIBTDLI`, `AERTDLI`, `EXEC DLI`), CICS (`EXEC CICS`), MQ (all 25 MQI entry
points), Db2 (`EXEC SQL`), `COPY` members, and library macros.

- **Layering**: standalone peer of `jcl`, `pl1`, and `defs`
  (`cli > mcp > (mock | workspace) > scan > cobol > (jcl | pl1 | asm | defs) > core`).
  Imports only `lucille.core`. Other subpackages import only `lucille.asm` and
  `lucille.asm.api` (enforced by `.importlinter`).
- **Interface contract**: [`design/asm/interface-contract.md`](../../../design/asm/interface-contract.md)
  documents the public functions and `program_structure` dict shape consumed by
  adapters. Read it before changing a public API shape.

## Commands

Run from `packages/lucille/` with the workspace venv (`.venv`):

```bash
pytest tests/asm -n auto --no-cov              # asm tests only (--no-cov skips global floor)
pytest tests/asm/path/test_x.py::TestY::test_z --no-cov
lint-imports --no-cache                        # import contracts
python tools/okf_check.py                      # verify OKF claims, paths, and links

# CLI (full reference: .okf/asm/cli.md)
lu asm parse <file.asm> [...]                  # ParseResult as JSON
lu asm deps <file.asm> [...]                   # dependencies only
# Flags: --format json/--json, -o FILE, --indent N, --macro-path DIR (repeatable),
# --error-recovery {fail-fast,collect-all} (CLI default collect-all: partial AST exits 1;
# fail-fast: no output, exit 2)
```

## Architecture

Pipeline: `HLASM Source -> HlasmLexer.tokenize() -> HlasmParser.parse() -> DependencyExtractor -> to_dict() / JSON`.

### Package Structure

```text
src/lucille/asm/
├── __init__.py           # Public API: parse_hlasm(), tokenize_hlasm(), re-exports
├── api.py                # Surface for other packages; main(argv, prog) and command_help()
├── cli.py                # lu asm parse|deps
├── lexer.py              # HlasmLexer — fixed-column tokenization
├── parser.py             # HlasmParser — AST construction, CSECT/DSECT detection
├── macros/
│   ├── __init__.py       # MacroLibrary, DictMacroLibrary, DirectoryMacroLibrary, ...
│   ├── library.py        # SYSLIB/macro-path lookup ($HLASM_MACLIB_PATH, COPY & macro files)
│   ├── expander.py       # Macro expansion engine (inline and library macros)
│   └── expressions.py    # Conditional-assembly expression evaluator
├── models/
│   ├── ast_base.py       # ASTNode, SourceLocation
│   ├── program.py        # HlasmProgram — root AST node with dependencies list
│   ├── schema.py         # JSON output schema_version ("1")
│   ├── statements.py     # HlasmStatement, MacroStatement, MachineInstruction, AssemblerDirective
│   └── dependencies.py   # DependencyType enum, DependencyNode dataclass
├── analysis/
│   └── dependency_extractor.py  # DependencyExtractor — walks statements, classifies deps
├── dialects/
│   └── ibm_hlasm.py      # IBM_MQI_CALLS, IBM_IMS_ENTRY_POINTS, HLASM_ASSEMBLER_DIRECTIVES
└── plugins/
    ├── options.py        # ErrorRecoveryMode, ParseStatistics, MemoryConfiguration, SerializationConfig
    ├── errors.py         # ParseError
    └── result.py         # ParseResult
```

### Public API

```python
from lucille.asm import parse_hlasm, tokenize_hlasm, DictMacroLibrary

result = parse_hlasm(
    source_code,
    filename="MYPGM.ASM",
    macro_library=DictMacroLibrary({"GETREC": getrec_text}),
    macro_paths=["maclib/"],
)
if result.success:
    for dep in result.ast.get_dependencies():
        print(f"{dep.dep_type.value}: {dep.target} at line {dep.location.line}")
```

## Key Invariants & Domain Notes

- **HLASM source format**: cols 1–8 optional label, col 9 blank, cols 10–14
  operation, col 15 blank, cols 16–71 operands + inline comments, col 72
  continuation indicator (non-blank folds next line), cols 73–80 sequence
  (ignored). Fields are located by scanning separating blanks (not rigid column
  cuts), so long macro names (`GETMAIN`) keep operands intact. `*` in col 1 and
  `.*` are comments; operands end at the first blank outside quoted literals.
- **Token types** (`lexer.py`): `LABEL`, `OPCODE`, `OPERAND`, `COMMENT`,
  `CONTINUATION`, `STRING_LITERAL`, `HEX_LITERAL`, `BLANK_COMMENT`,
  `SEQUENCE_NUMBER` (declared, never emitted). There is no `REGISTER`, `BLANK`,
  or `EOF` token type.
- **Dependency types** (`DependencyType`): `SUBPROGRAM_CALL`, `CICS`, `IMS`,
  `MQ`, `DB2_SQL`, `ZOS_SERVICE` (reserved, not yet auto-detected), `COPYBOOK`,
  `MACRO`.
- **Dependency extraction rules** (`.okf/asm/deps.md`): `DependencyExtractor`
  builds a symbol table of `DC` character constants first, resolves `EP=` /
  `EPLOC=` and `EXEC CICS LINK/XCTL/LOAD PROGRAM(...)`, skips statements inside
  `MACRO`…`MEND` definitions and after the first `END`, and skips `&variable`
  targets / `SQLCA` / `SQLDA`.
- **Error recovery**: `HlasmParser(recovery_mode=...)` defaults to `FAIL_FAST`
  in library use and `COLLECT_ALL` in the CLI; `COLLECT_ALL` skips failing
  statements without repairing them and returns a partial AST (CLI exits 1).
- **Known limitations** (`.okf/asm/limitations.md`): `BALR`/`BASR` register
  linkage, `V`-constants, and `EXTRN` are not extracted inside `lucille.asm`
  (`lucille.scan` extracts `EXTRN`/`WXTRN`/`V`-constants separately); open-code
  conditional assembly is not evaluated.

## Tests & Coverage

Organized into `tests/asm/unit/`, `tests/asm/integration/` (marked
`integration`), and `tests/asm/contracts/` (`test_api_contracts.py`); full
inventory in `.okf/asm/testing.md`.

- **Coverage floor**: 80% branch coverage for `lucille.asm` (`tools/coverage_floors.py`).
- **Additional docs**: `src/lucille/asm/README.md`, `docs/asm/commands.md`,
  `design/asm/dependency-extraction.md`.
