---
type: Reference
title: Tests
description: Routing page for the COBOL test suite (tests/cobol/) — directory layout, markers, fixtures, authoring conventions, corpora, coverage/CI/OKF guards, and per-area behavior pin index.
tags: [tests, pytest, coverage, fixtures, markers]
timestamp: 2026-12-19T00:00:00Z
---

# Tests

The COBOL suite lives under `tests/cobol/` and runs with plain pytest.
Configuration is `[tool.pytest.ini_options]` in `pyproject.toml`
(`testpaths = ["tests"]`, `--strict-markers`, branch coverage enabled, global
**92%** floor and cobol **90%** floor). The library is pure Python, so coverage
sees every line. The reference is split under [tests/](tests/) — load only the
page the table below names.

## Which file?

| Task / topic | Load |
|---|---|
| `tests/cobol/` directory layout, pytest markers (`integration`, `slow`, `contract`, `io`) & per-directory enforcement, shared fixtures (`conftest.py`), running tests, authoring conventions & traps (`_builders.py`, column 72, Windows, self-maintaining registries) | [tests/structure-and-conventions.md](tests/structure-and-conventions.md) |
| Example corpora (`samples/`, NIST COBOL-85, shamrice), open-source AST completeness harness (`tools/cobol/corpus/`), enterprise program-type corpus, coverage detail & performance lane, CI/CD, nested-body / OKF / caveats / AST schema guards | [tests/corpora-and-guards.md](tests/corpora-and-guards.md) |
| Where specific behaviors are pinned by area (preprocessing, lexer, parser, SQL, batch, analyzers, lineage, record data, gen-fixtures, CLI, models, MCP, bug-hunt regressions) | [tests/behavior-pins.md](tests/behavior-pins.md) |
| Archived dated change log of test files | [history/tests.md](history/tests.md) |

## Quick start

```bash
# One-time setup at repo root
uv sync --all-packages

# From packages/lucille/: single file (--no-cov skips global floor)
python -m pytest tests/cobol/unit/test_lexer.py --no-cov

# Full suite with coverage (pytest-xdist)
python -m pytest -n auto
python tools/coverage_floors.py
```

Where to put a new test:

* `tests/cobol/unit/` — single component (`unit/analysis/`, `unit/cli/`,
  `unit/generators/data/`, `unit/io_statements/`).
* `tests/cobol/regression/` — pinned bug fix named for the behavior.
* `tests/cobol/integration/` — end-to-end over a corpus.
* `tests/cobol/contracts/` — public API shapes, layer/import rules, plugin
  manifests, caveats/output contracts.

`tests/cobol/unit/cli/test_retired_verbs.py` pins `verbs.RETIRED` (matching the
cobol slice of `lucille.cli.RETIRED`) and `verbs.mode_argv`;
`tests/cli/test_retired_commands.py` runs each retired spelling against its
replacement through `lu`. Unit tests in `tests/cobol/unit/generators/data/layout/test_tool_agreement.py`,
`tests/cobol/unit/analysis/test_pii.py`, and `tests/cobol/unit/analysis/test_lineage_graph.py`
pin same-line level-66 `RENAMES` placement, PII exposure through `REDEFINES`/FD/`RENAMES`
aliases, and zero-hit `impact()` caveat preservation (`EXEC CICS` / `EXEC DLI`).
`tests/cobol/regression/test_wave2_cobol_fixes.py` pins `DECIMAL-POINT IS COMMA`
capacity/truncation/widening, `GLOBAL`-filtered `undefined-name`, referenced-only
level-66 `RENAMES` spans, category-aware `INITIALIZE ... REPLACING` lineage,
path-preserving `CORRESPONDING`, `>>DEFINE` without `OVERRIDE`, and `Z"..."`
null-terminated `value-clause` checks. Additional unit and contract suites cover
real dialect classes (`tests/cobol/unit/test_dialects.py`, incl. pre-expansion
`$SET`/`SOURCEFORMAT` and `ANSI_UNRESERVED_WORDS` parsing), IMS DBD/PSB validation
(`tests/cobol/unit/analysis/test_ims_dbd_check.py`), JCL nodes and backward-ref
procstep/DUMMY handling (`tests/cobol/unit/analysis/test_codebase_jcl.py`,
`tests/cobol/unit/test_jcl.py`), `diff --expect` guardrails and structural/scope
checks (`tests/cobol/unit/analysis/test_diff_expect.py`), structured caveat
envelopes and `ContextVar` reset isolation
(`tests/cobol/contracts/test_caveat_envelope.py`), structure-aware chunking and
multi-unit bounds (`tests/cobol/unit/analysis/test_chunks.py`), the AST formatter
and `--allow-lossy` / OO / nested / REPORT / SCREEN / encoding round-trips
(`tests/cobol/unit/generators/test_formatter.py`), `lint --fix` safety guards and
raw-byte preservation (`tests/cobol/unit/analysis/test_lint_fixer.py`), and
unit-isolated symbol renaming (`tests/cobol/unit/analysis/test_rename.py`).
`tests/cobol/regression/test_wave3_cobol_fixes.py` pins the Wave-3 formatter,
`lint --fix`, `rename`, ANSI dialect, and CLI fixes (typed/parenthesized
literal wrapping, deep-nesting identifier preservation, level-88 comma decimals
and `WHEN SET TO FALSE` quoting, `SPECIAL-NAMES` ordinals, `STOP` literal
quoting, digit-prefixed identifier casing, `PERFORM FOREVER`, `EXEC CICS`/`IMS`
quotes, `lint --fix` string-literal and free-to-fixed handling, `rename`
section qualifiers / `GO TO` / `OPEN`/`CLOSE` / `USE FOR DEBUGGING ON` /
  free-to-fixed overflow, ANSI dialect literal exclusions, `format --encoding
  auto -o` / `-o <dir>`, and multi-file `--caveat-envelope`).
`tests/cobol/regression/test_wave4_cobol_fixes.py` pins the Wave-4 Deep COBOL
Core fixes: `>>IF` short-circuit `OR`/`AND`, sequence-numbered `CBL`/`PROCESS`
`DEFINE(...)` with quoted commas, `*>` comment protection in `COPY REPLACING`
and multi-line `==...==` pseudo-text (`REPLACE`/`COPY`), multi-line `COPY` on
column-7 `D` debug lines, non-nesting level-78 constants in parsing/layout,
larger-`REDEFINES` cursor advancement and multi-hop `REDEFINES` chains in
`_values._Layout`, unit scope in `IMSSegmentAnalyzer` and
`HostVariableResolver`, qualified and `BINARY-LONG` `CBLTDLI` parmcounts/SSAs,
level-66 `RENAMES` initialization in `NUMERIC_NEVER_SET`, and `OF`/`IN`-qualified
operands in `COMPUTE` truncation checks.

## See also

* [cli.md](cli.md) — CLI subcommands (`tests/cobol/unit/cli/`)
* [generators.md](generators.md) — flowcharts, record data, layout, fixtures
* [analysis.md](analysis.md) — static analyzers (`tests/cobol/unit/analysis/`)
* [parser.md](parser.md) — parser & integration suites
* [lexer.md](lexer.md) — lexer & literal behavior
* [mcp.md](mcp.md) — MCP & agent tests (`tests/workspace/agent/`, `tests/mcp/`)
* [history/tests.md](history/tests.md) — archived dated test log
