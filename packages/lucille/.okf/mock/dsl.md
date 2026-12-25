---
type: Module
title: DSL (.cut test files)
description: Routing page for the .cut test DSL, .screens session format, AST model, parser, static helpers, and starter-suite generator. Says which file under dsl/ to load for a task.
tags: [dsl, parser, cut-file, screens, generator]
timestamp: 2026-12-19T00:00:00Z
---

# DSL (`.cut` test files)

`src/lucille/mock/dsl/` and `src/lucille/mock/model.py` implement the test-file layer for
`lucille.mock`: `.cut` unit/integration suites (parsed into `MockTestSuite`), `.screens`
CICS/IMS terminal sessions (parsed into `ScreenScript`), static validation and PICTURE/stub
helpers, and the `generator/` scaffolder that produces starter `.cut` files from static
analysis (`MockSurface`) and optional `FixtureBundle` data. The reference is split under
[dsl/](dsl/) -- load only the file the table below names.

## Which file?

| Task / module | Load |
|---|---|
| `.cut` grammar, `TESTSUITE`/`PROGRAM`/`TESTCASE`/`TAGS`, multi-call `PERFORM`, statement order & case rules | [dsl/syntax.md](dsl/syntax.md) |
| `EXPECT` operators, numeric-edited & level-88 assertions, `VERIFY` counts / ordering / flow & branch probes | [dsl/syntax.md](dsl/syntax.md) |
| Suite hooks (`BEFORE-*`/`AFTER-*`), `USE PROFILE`, `MOCK` categories (`READ` forms, `OPEN` modes, `MQ`/`DYNCALL`, Report Writer) | [dsl/syntax.md](dsl/syntax.md) |
| Mock-body directives (`FILE-STATUS IS`, `CONDITION IS`, `CAPTURE ARG`, `DFHRESP`/`DFHVALUE`), `ROWS`/`TERMINAL`/`FROM CSV`, `PROVIDER`, `*> STUB EXPECT`, gotchas | [dsl/syntax.md](dsl/syntax.md) |
| `USE REAL CALL`, `USE REAL FILE` / `EXPECT FILE` / `SAVE FILE`, `USE REAL SQL`, `module_suite.py`, `real_branches.py`, `real_file_suite.py` | [dsl/real-and-screens.md](dsl/real-and-screens.md) |
| `.screens` terminal session syntax & parser (`screen_script.py`) for CICS and IMS | [dsl/real-and-screens.md](dsl/real-and-screens.md) |
| `lucille.mock.model` dataclasses & category sets, `parser.py` (`_CutParser`, `parse_cut`, `parse_cut_all_errors`), `cut_names.py`, `pictures.py`, `stub_expectations.py` | [dsl/model-and-parser.md](dsl/model-and-parser.md) |
| `dsl/generator/` package layout, `scaffold_cut` placeholder & shared rules, `directive_snippet`, `entry_parameters.py`, DL/I / MQ / CICS / file I/O / branch-reach / batch state helpers | [dsl/generator.md](dsl/generator.md) |
| Bundle-driven scaffold (`generate --with-data`, `--fixtures`, `--rows`, `--placeholder`), `fixture_bundle.py`, `call_arguments.py`, `normalize.py`, `bundle.py`, `counts.py` | [dsl/bundle-scaffold.md](dsl/bundle-scaffold.md) |

## Pipeline at a glance

```
.cut text ──▶ dsl/parser.py: parse_cut() / parse_cut_all_errors() ──▶ model.py: MockTestSuite
                                                                            │
                                                         (consumed by splicer/ & engine/)

MockSurface [+ FixtureBundle] ──▶ dsl/generator/: scaffold_cut() ──▶ starter .cut text

.screens text ──▶ dsl/screen_script.py: parse_screens() ──▶ ScreenScript
```

## Minimal `.cut` example

```
TESTSUITE "Discount calculator"
PROGRAM "DISCALC.cbl"

TESTCASE "applies 15% tier" TAGS "happy"
    MOCK CALL "DISCRATE"
        CAPTURE ARG 1 INTO UT-CAP-DISCRATE-1
        MOVE 0 TO RETURN-CODE
    END-MOCK
    MOVE 100 TO WS-AMOUNT
    PERFORM CALC-DISCOUNT
    EXPECT WS-DISCOUNT TO BE 15
    EXPECT UT-CAP-DISCRATE-1 TO BE 0.15
    VERIFY CALL "DISCRATE" WAS CALLED ONCE
```

## Key invariants

- **Keywords are uppercase**, with one deliberate exception: `END-MOCK` is case-insensitive
  and accepts an optional trailing period (`END-MOCK.`). Bare keys are upper-cased; quoted
  keys are preserved verbatim.
- **No `MockCategory.MQ` and no `DYNCALL` keyword**: `MOCK MQ "X"` is sugar for static
  `MockCategory.CALL`; `MOCK CALL WS-PGM` (bare key) resolves to `MockCategory.DYNCALL`.
- **Statement order is fail-closed**: setup `MOVE`s precede `PERFORM`; `EXPECT`/`VERIFY`
  follow the last `PERFORM`; multiple `PERFORM`s form a multi-call case (`HookStep`s on
  `MockTestCase.steps`).
- **`MockTestSuite.all_mock_keys()` preserves first-appearance order** across all cases;
  the tally registry, driver bookkeeping, and splice loop depend on this ordering.
- **`model.py` is pure data** (beyond `describe()`, `keys()`, `all_mock_keys()`, and
  expectation helpers); parsing, static checks, splicing, and scaffolding stay in their own
  layers.

## See also

- [splicer.md](splicer.md) — consumes `MockTestSuite` to instrument COBOL source
- [analysis.md](analysis.md) — `MockSurface`, static refusal gates, flow/branch probes
- [cli.md](cli.md) — `lu mock generate`, `lint`, `run`, `init`, `screens`
- [report.md](report.md) — JSON reports, failure attribution, `record_rewrite.py`
- [runtime.md](runtime.md) — compiled driver execution, DB2 SQLite broker, CICS/IMS runtime
