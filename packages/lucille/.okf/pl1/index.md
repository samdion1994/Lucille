---
okf_version: "0.1"
---
# lucille pl1 — OKF Knowledge Bundle

Knowledge bundle for the **lucille.pl1** Python library — PL/1 → AST with dependency extraction and JSON serialization.

**Quick-start for agents:** Load this index first, then follow the link for your task area.

## Concepts

* [Lexer](lexer.md) — `Lexer`, `TokenType` (34 members); no fixed/free-format detection, no EXEC SQL support (see [gotchas.md](gotchas.md))
* [Parser](parser.md) — `PL1Parser`, `ParseResult`, `PL1Program` AST, nesting, error recovery (FAIL_FAST, or COLLECT_ALL with a partial AST), statement dispatch, `parse_files` batch API
* [AST Models](ast-models.md) — `ASTNode` hierarchy, `PL1Program`/`PL1Procedure`/`PL1Block`, dependency extraction, `to_dict()` contract
* [Testing](testing.md) — 259 tests in 9 files (lexer / parser / nesting / edge / enterprise / include regression / CLI), coverage (no floor, 74% branch), CI (lint on push/PR, tests on manual dispatch), TDD workflow
* [Integration Contract](integration.md) — Dict shape returned by `lucille.pl1` and consumed by `backend/src/parsers/pl1/parser.py`; Call/Fetch/Include sub-object contracts
* [Gotchas](gotchas.md) — Non-obvious parsing behaviors, discrepancies between OKF docs and actual code, nesting edge cases, EXEC SQL / ON condition gaps
* [CLI Reference](cli.md) — `lucille pl1` command: subcommands (`parse`, `deps`, `batch`, `tokenize`), global flags, JSON output shape, exit codes, and example invocations

## Tech Summary

| Attribute | Value |
|-----------|-------|
| Package | `lucille.pl1`, in the `lucille` distribution |
| Version | one `lucille` version (`src/lucille/__init__.py`, re-exported as `lucille.pl1.__version__`) |
| Python | ≥3.11 |
| Runtime deps | **None** |
| License | AGPL-3.0-or-later (`LICENSE` at the repository root) |
| CI | `.github/workflows/ci.yml`: lint on push/PR; tests and coverage on manual dispatch only (`gh workflow run ci.yml --ref <branch>`). Run `pytest tests/pl1 --no-cov` before pushing |
| Release | Ships inside the one `lucille` distribution (release-please at the repository root); not published to PyPI |
| Backend | Still installs the old `pl1-parser` repository until the backend phase moves it onto lucille |

## Pipeline

```
PL/1 Source → Lexer.tokenize()   → List[Token]
            → PL1Parser.parse()  → ParseResult(ast=PL1Program)
            → ast.dependencies   → extracted external calls
            → ast.to_json()      → full AST as JSON
```

## Public API Quick Reference

```python
from lucille.pl1 import parse_pl1, PL1Parser, ErrorRecoveryMode

# Functional API (simplest)
result = parse_pl1(source, filename="prog.pli")
if result.success:
    json_str = result.ast.to_json()
    deps = result.ast.dependencies

# Skip a statement the parser fails on and keep a partial AST (parser.md)
parser = PL1Parser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)

# Batch parsing (parallel, lucille.core.isolated: a dead worker costs one file); no BatchParser class
from lucille.pl1 import parse_files
results = parse_files(["a.pli", "b.pli"])   # list[BatchResult(path, result, read_error)]
```

## Key Cross-Cutting Facts

- **Fixed vs free-format:** PL/1 is traditionally column-based; **the lexer has no format-detection logic** — it processes source left-to-right regardless of column position. See [gotchas.md](gotchas.md).
- **PROCEDURE / BEGIN / END:** `PROCEDURE` headers are recorded (flat `ProcedureDecl` list, no bodies); `test_nesting.py` is the authoritative correctness test. `BEGIN` tokenizes as `IDENTIFIER` and `PL1Block` is never instantiated, but a statement-initial `BEGIN` pushes a block frame so its `END` closes the right group (2026-10-28). See [gotchas.md](gotchas.md).
- **Dependency producers:** `CALL` statements, `FETCH` statements, and `%INCLUDE`/`%COPY` directives. **`ON` conditions are not dependency producers** — `ON` tokenizes as `IDENTIFIER`. See [gotchas.md](gotchas.md).
- **DB2 SQL:** `EXEC SQL ...;` is **not supported** — no `EXEC_SQL` token type and no `ExecSqlStatement` class. SQL words inside it (`SELECT`, `CASE ... END`) do not change the `nesting` of later calls, since control words count only where a statement begins. See [gotchas.md](gotchas.md) §1.
- **DECLARE:** not parsed (`DECLARE`/`DCL` are plain identifiers). `ENTRY` inside a DECLARE is correctly *not* taken for an entry point (§12).
- **No runtime dependencies** — zero external imports in the core library.
- **Interface contract:** [`design/pl1/interface-contract.md`](../../design/pl1/interface-contract.md) — read before changing public API shapes.

## Change History

* [log.md](log.md) — Dated update log, closed on 2026-11-25 (add no entries)
