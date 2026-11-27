---
okf_version: "0.1"
---
# lucille asm — OKF Knowledge Bundle

Knowledge bundle for the **lucille.asm** Python library — HLASM → dependency graph for IBM High Level Assembler source.

**Quick-start for agents:** Load this index first, then follow the link for your task area.

## Concepts

* [Lexer](lexer.md) — `HlasmLexer`, `TokenType` (9 declared / 8 emitted), blank-delimited fields (columns are convention), column-72 continuation records merged into one statement, `EXEC` operands kept whole
* [Parser](parser.md) — `HlasmParser`, `ParseResult`, `HlasmProgram` AST, CSECT/DSECT detection, error recovery modes
* [Dependency Extraction](deps.md) — `DependencyExtractor`, `DependencyType`, IMS/MQ/CICS/DB2 detection flow, symbol-table variable resolution, dynamic-load macros (`LINK`/`LOAD`/`XCTL`/`ATTACH`), `EPLOC=` resolution
* [CLI](cli.md) — `lucille asm parse|deps` (`lint`/`analyze` not yet supported), `lucille.asm.api.main` and `command_help`
* [Testing](testing.md) — Test layout (unit / integration / contract, 413 tests, all passing), coverage floor (80%, currently 98.80%), pytest markers, CI
* [Integration Contract](integration.md) — Dict shape returned by `lucille.asm` and consumed by `backend/src/parsers/hlasm/parser.py`; dependency-type → relationship mapping
* [Macro Expansion](macros.md) — `MacroLibrary` (dict / directories / composite, `$HLASM_MACLIB_PATH`), macro calls expanded with conditional assembly, `COPY` / `EXEC SQL INCLUDE` members included, `MacroInvocation` records, `MACRO` dependencies, `expanded_from`
* [Known Limitations](limitations.md) — Unimplemented features: `ZOS_SERVICE` detection, `BALR`/`BASR` / `V`-con linkage, what macro expansion leaves unexpanded

## Tech Summary

| Attribute | Value |
|-----------|-------|
| Package | `lucille.asm`, in the `lucille` distribution |
| Version | one `lucille` version (`src/lucille/__init__.py`, re-exported as `lucille.asm.__version__`) |
| Python | ≥3.11 |
| Runtime deps | **None** |
| License | AGPL-3.0-or-later (`LICENSE` at the repository root) |
| CI | `.github/workflows/ci.yml`: lint on push/PR; tests and coverage on manual dispatch only (`gh workflow run ci.yml --ref <branch>`). Run `pytest tests/asm --no-cov` before pushing |
| Release | Ships inside the one `lucille` distribution (release-please at the repository root); not published to PyPI |
| Backend | Still installs the old `hlasm-parser` repository until the backend phase moves it onto lucille |

## Pipeline

```
HLASM Source → HlasmLexer.tokenize() → List[Token]
             → HlasmParser.parse()    → ParseResult(ast=HlasmProgram)
             → DependencyExtractor     → List[DependencyNode]
             → to_dict() / JSON
```

## Public API Quick Reference

```python
from lucille.asm import parse_hlasm, tokenize_hlasm

result = parse_hlasm(source_code, filename="MYPGM.ASM")
result.success        # bool
result.ast            # HlasmProgram or None
result.errors         # List[ParseError]
result.statistics     # ParseStatistics

if result.success:
    for dep in result.ast.get_dependencies():
        print(f"{dep.dep_type.value}: {dep.target} at line {dep.location.line}")

tokens = tokenize_hlasm(source_code)
```

## Key Cross-Cutting Facts

- **Dependency-first design** — `DependencyExtractor` is the primary consumer of the AST; dependency logic is decoupled from parsing.
- **No runtime dependencies** — zero external imports in the core library.
- **Error recovery:** `FAIL_FAST` (default) stops at the first failure with no AST; `COLLECT_ALL` skips (or keeps unexpanded) each failing statement and returns the partial AST with every error. See [parser.md](parser.md).
- **`EPLOC=` targets are resolved:** `DependencyExtractor` builds a symbol table from `DC` character constants and resolves the `EPLOC=` field of `LINK`/`LOAD`/`XCTL`/`ATTACH` (and `X` forms), recording the field in `DependencyNode.resolved_from`. A bare `CALL` symbol is the entry name itself and is not looked up (2026-10-28). See [deps.md](deps.md).
- **Fixed-column format:** HLASM uses columns 1–8 (label), 10–14 (opcode), 16–71 (operands), 72 (continuation), 73–80 (sequence number, ignored). Only 72 and 73–80 are hard boundaries in the lexer; the other fields are found by scanning for blanks, and a record flagged in column 72 folds the next record (from column 16) into the same statement. See [lexer.md](lexer.md).
- **Coverage floor:** 80% minimum with branch coverage (enforced by `pyproject.toml`).
- **Interface contract:** [`design/asm/interface-contract.md`](../../design/asm/interface-contract.md) — read before changing public API shapes.

## Change History

* [log.md](log.md) — Dated update log, closed on 2026-11-25 (add no entries)
