---
type: concept
title: HLASM Parser Testing
description: Test layout, coverage floor, pytest markers, and what each suite covers for the lucille.asm library
tags: [testing, pytest, coverage, unit, integration, contracts]
timestamp: 2026-11-24
---
# Testing

479 tests collected (full suite, `python -m pytest tests/asm --collect-only -q`, 2026-11-19), all passing. Organized into unit, integration, and contract suites.

> **Correction (2026-10-04):** The 2026-06-30 revision counted 169 tests and recorded one failing test (`test_parse_failure_returns_unsuccessful_result`, `parse(None)` raising `TypeError` from a `logger.debug` call outside the `try`). That bug was fixed on 2026-09-20 (commit `54dfa23`: the log call moved inside the guarded block) and the suite is green. Since then `test_exec_operands.py`, `test_phantom_dependencies.py` and `tests/asm/integration/test_exec_blocks.py` were added and `test_lexer.py` / `test_parse_hlasm.py` grew continuation-merging tests, bringing the total to 203.

## Test Layout

```
tests/
├── conftest.py                    — clears `$HLASM_MACLIB_PATH` for every test (#374 review)
├── unit/
│   ├── test_lexer.py                (30 tests) — tokenization; TestLongOpcodeField, TestOperandFieldEndsAtUnquotedBlank, TestContinuationRecordsAreMerged, TestContinuedCommentField, TestSparseRecords; #14 attribute references, #15 record breaks, #37/#39 MF=L and REPRO data
│   ├── test_parser.py               (21 tests) — parse result shape, AST structure, statistics, filename, error modes, parse(None)
│   ├── test_ast_base.py             (18 tests) — parent/child, metadata, traversal, JSON serialization
│   ├── test_dependencies.py         (6 tests)  — all 7 DependencyType values, to_dict() output
│   ├── test_plugins_core.py         (13 tests) — ErrorRecoveryMode, ParseError, ParseStatistics, MemoryConfiguration, SerializationConfig
│   ├── test_entry_points.py         (105 tests) — every IMS/MQ entry point and service-call detection branch
│   ├── test_statements.py           (6 tests)  — MacroStatement / MachineInstruction / AssemblerDirective node behavior
│   ├── test_exec_operands.py        (7 tests)  — added 2026-09-26: EXEC CICS / EXEC SQL operands kept past the first blank and across continuations (incl. a word split at column 71)
│   ├── test_cics_program_targets.py (2 tests)  — added 2026-11-12: `EXEC CICS LINK/XCTL PROGRAM(...)` yields a SUBPROGRAM_CALL (#48)
│   ├── test_phantom_dependencies.py (10 tests) — added 2026-09-27: `.*` internal comments, unresolvable EPLOC= yields no dependency
│   ├── test_cli.py                  (47 tests) — added 2026-11-22: `api.main` parse / deps / lint / analyze, exit codes without `SystemExit`, `--macro-path`, `command_help`; P4: `--format`/`--json`/`-o`/`--indent`, `--error-recovery` (collect-all default, exit 1 with a partial AST), message format; #156: parse warnings (an unexpanded macro, statements after END) on stderr, in each `deps` entry, and exit 1; #149: an unreadable file exits 2 with `cannot read` (simulated by patching `builtins.open`, which `lucille.core.source_io.read_source` opens through; the chmod variant skips on Windows and as root); #226: a `--macro-path` / `$HLASM_MACLIB_PATH` entry that is not a directory warns once and exits 1; #445: an EBCDIC member with no record separators and a length that is not a multiple of 80 warns on stderr (as `warning: <message>`, the file named once, #485), in `warnings` (parse and deps) and exits 1. R15: builds a `ParseResult` without `success`, which is computed now (the subclass check and computed `success` are in `tests/test_frontend_contract.py`).
│   ├── test_core_adoption.py        (9 tests) — added 2026-11-22: `split_source_lines`, `SourceLocation`, `ErrorRecoveryMode` are the `lucille.core` objects; record-only line breaks; the parser's locations and recovery mode
│   ├── test_macro_library.py        (16 tests) — dictionary / directory / composite libraries; #333: EBCDIC members (NL-separated and FB80) expand like UTF-8 ones, UTF-8 members unchanged under detection, member decode warnings reach `ParseResult.warnings`
│   └── test_error_recovery.py       (23 tests) — added 2026-11-19: COLLECT_ALL per-statement recovery (lexer, expansion, build, extraction), FAIL_FAST unchanged
├── integration/
│   ├── test_parse_hlasm.py          (8 tests) — realistic programs (MQ, IMS, subprogram calls, CSECTs) + TestContinuedStatements, TestContinuedCommentDependency; the #12-#35 bug-hunt regressions (execute forms, START/RSECT, END, comments, DC forms, AIF, CALL symbol, EXEC DLI, LINKX), each class naming its issue
│   ├── test_variable_resolution.py  (8 tests) — CALL symbol not DC-resolved, EP=/EPLOC= dynamic-load macros, register-indirect CALL (no dep), resolved_from casing, unlabelled DC
│   ├── test_exec_blocks.py          (7 tests) — added 2026-09-26: end-to-end EXEC CICS / EXEC SQL command verbs
│   ├── test_copy_members.py         (7 tests) — added 2026-10-13: COPY members reported as copybook dependencies
│   └── test_macro_expansion.py      (73 tests) — macro calls (incl. #13: a MACRO...MEND body is a template), COPY and EXEC SQL INCLUDE members; the parse budgets, incl. #93's ACTR cap, run budget (one warning) and SETC length limit
└── contracts/
    └── test_api_contracts.py        (11 tests) — version format, ParseResult shape, public API importability
```

## Running Tests

```bash
# From packages/lucille. --no-cov: a one-language run fails the global floor
pytest tests/asm --no-cov
pytest tests/asm/unit --no-cov
pytest tests/asm/integration --no-cov
pytest tests/asm/contracts --no-cov
pytest tests/asm/unit/test_lexer.py::TestLexer::test_call_instruction --no-cov

# Everything, with the coverage floors
pytest -n auto && python tools/coverage_floors.py
```

## Coverage

- **Floor:** 80% for lucille.asm (`[tool.lucille.coverage-floors]`), branch coverage, checked by `tools/coverage_floors.py` after a full run.
- **Config:** `packages/lucille/pyproject.toml`; `addopts` measure `--cov=lucille` and enforce the global floor.
- **Reports:** HTML → `htmlcov/`, terminal summary on every run.
- **Current:** 98.80% (branch) when the full suite runs together (measured 2026-10-13; 97.83% on 2026-10-04, ~96% on 2026-06-30, ~83% at the 2026-06-28 OKF init). Running a single test file in isolation reports much lower coverage since `--cov=lucille.asm` only sees what that file exercises — always run the full suite for a representative number.

## Pytest Markers

| Marker | Usage |
|--------|-------|
| `slow` | Declared for tests that take >1s — **no test uses it** today |
| `integration` | Applied to the classes in `tests/asm/integration/` (4 classes, 21 tests) |
| `contract` | Declared for `tests/asm/contracts/` — **not applied**; select contract tests by path instead |

Markers are strict (`--strict-markers` in `addopts`) — any unregistered marker raises an error.

## CI

`.github/workflows/ci.yml` runs its lint job, the test shards and the coverage job (which checks the asm floor) on every push to `main` and pull request (and by hand: Actions > CI > Run workflow, or `gh workflow run ci.yml --ref <branch>`). To check before pushing, from `packages/lucille`, run `ruff check . && ruff format --check .`, `python tools/mypy_ratchet.py` and the full `pytest -n auto` (then `python tools/coverage_floors.py`, which checks the asm floor of 80%) before pushing.

## What Each Suite Covers

| File | Tests for |
|------|-----------|
| `test_lexer.py` | Token types actually emitted (`LABEL`, `OPCODE`, `OPERAND`, `COMMENT`, `CONTINUATION`, `STRING_LITERAL`, `HEX_LITERAL`, `BLANK_COMMENT`), comment lines, string/hex literals, long opcodes (`GETMAIN`), operand field ending at the first unquoted blank, continuation-record merging (`TestContinuationRecordsAreMerged`) |
| `test_parser.py` | `ParseResult` shape, `HlasmProgram` structure, CSECT detection, `ParseStatistics` fields, `source_filename` |
| `test_ast_base.py` | `ASTNode` parent/child linkage, metadata dict, `find_all_by_type()`, `to_dict()` recursion |
| `test_dependencies.py` | All 6 `DependencyType` values; `DependencyNode.to_dict()` keys and values |
| `test_plugins_core.py` | `ErrorRecoveryMode` enum, `ParseError` attributes, `ParseStatistics`, `MemoryConfiguration`, `SerializationConfig` |
| `test_entry_points.py` | Every individual `IBM_MQI_CALLS` and `IBM_IMS_ENTRY_POINTS` member detected correctly; service-call branch coverage |
| `test_statements.py` | `MacroStatement` / `MachineInstruction` / `AssemblerDirective` construction and `to_dict()` |
| `test_parse_hlasm.py` | Realistic HLASM programs with MQ calls, IMS DL/I calls, subprogram `CALL`s, multiple CSECTs; continued statements parse as one statement |
| `test_exec_operands.py` / `test_exec_blocks.py` | `EXEC CICS LINK PROGRAM(...)` / `EXEC SQL SELECT ...` keep their full operand text, so `command` is `EXEC CICS LINK` / `EXEC SQL SELECT` |
| `test_phantom_dependencies.py` | `.*` comment lines produce no statement; `EPLOC=` resolving to a `DS`, hex constant or undefined field produces no dependency; `EPLOC==CL8'PGM'` resolves |
| `test_variable_resolution.py` | `DC`-resolved CALL targets, `EP=`/`EPLOC=` on `LINK`/`LOAD`/`XCTL`/`ATTACH`, register-indirect `CALL (15)` (no dependency), `resolved_from` casing, EP= literal bypass of symbol table |
| `test_api_contracts.py` | `lucille.asm.__version__` format, `ParseResult` public attributes, all public symbols importable |
| `test_api.py` | `lucille.asm.api`, the surface other subpackages import: `parse_hlasm`, the suffix tuples, `LIMITS` |

## Writing New Tests

- New lexer behavior → `tests/asm/unit/test_lexer.py`
- New parser output → `tests/asm/unit/test_parser.py` or `tests/asm/integration/test_parse_hlasm.py`
- New dependency type or detection rule → `tests/asm/unit/test_dependencies.py`, `tests/asm/unit/test_entry_points.py`, or `tests/asm/integration/test_variable_resolution.py`
- New public API symbol → `tests/asm/contracts/test_api_contracts.py`

TDD is the standard workflow: write a failing test first, then implement.

# Citations

- [lexer.md](lexer.md), [parser.md](parser.md), [deps.md](deps.md) — concepts under test
- Source of truth: `tests/asm/` directory and `pyproject.toml` (`[tool.pytest.ini_options]`, `[tool.coverage.report]`). Originally distilled from the pre-merge docs/okf/testing.md (since superseded by this file).

2026-12-09: `tests/asm/unit/test_lexer.py` covers continued comment records (column 72), and `test_phantom_dependencies.py` the duplicated `DC 2V(X)` V-constant.

2026-12-10 (bug hunt): `tests/asm/test_bug_hunt_1210_asm.py` (14 tests) covers `OR NOT`/`XOR NOT` precedence, parenthesized character substrings, computed `AGO` with quoted `).`, `split_sublist`/subscript with quoted parens, national-char attribute refs in `split_operands`, macro-generated `*` comment lines, `AIFB`/`AGOB`, omitted entry point in `CALL ,PARM1,MF=(E,LIST)`, `EXEC CICS PROGRAM(=CL8'...')`/`=CL(8)'...'`, and blank-line col 72 continuation guard.

2026-12-23 (bug hunt): `tests/asm/test_bug_hunt_1223_asm.py` (6 tests) covers quote-aware `EXEC CICS PROGRAM(...)` scanning, non-EBCDIC `CA`/`CU` `DC` rejection (also updated in `tests/asm/integration/test_parse_hlasm.py`), `DC` duplication factors `> 1` up to 8 bytes (`2CL4'ABCD'`, `2CL8'DUPPGM'`), and subscripted `&SYSMAC(n)` / `N'&SYSMAC` across nested macro invocations.

2026-12-23 (wave 2 bug hunt): `tests/asm/test_bug_hunt_w2_asm.py` (17 tests) covers `DSECT`/`COM` `DC` filtering, `LOCTR` section ownership for `DC` resolution and `&SYSECT`, 8-byte `DC` truncation (`CL16`), parenthesized duplication factors `(2)CL4`, multi-operand `DC` concatenation (`CL4'PAYR',CL4'OLL1'`), `T'` on negative `SETA`/`SETB`, `SETC` duplication factor shift/bitwise arithmetic, `COPY` splicing inside inline/library macro definitions (including `MEND` inside `COPY` members, accurate `statements_generated` on spliced `COPY` invocations, and nested/dynamic/missing/recursive cases), `&SYSECT` updates on `COM` and unnamed sections, `END` termination from macros and `COPY` members, and `EXEC` continuation quote-space preservation across column 71 -> column 16.

2026-12-29 (Wave 3): `tests/asm/unit/test_wave3_regressions.py` covers `ICTL begin,end,continue` custom margins, `ICTL 1,80` (no continuation column), invalid `ICTL` bounds, and non-first-statement `ICTL` ignored.

2026-12-31 (Wave 4): `tests/asm/unit/test_wave4_regressions.py` covers unquoted HLASM arithmetic relations on self-defining terms (`X'0A'`, `05`, `B'1010'`, `C'A'`) vs quoted character relations (`'05' NE '5'`).



