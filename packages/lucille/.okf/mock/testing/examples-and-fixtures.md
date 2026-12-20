---
type: Test Suite
title: Testing -- Fixtures, Examples & Enterprise Corpus
description: Integration fixtures corpus, DSL parse-error golden, worked examples under examples/mock/, enterprise program-type corpus, and testing gotchas.
tags: [testing, fixtures, examples, corpus, gotchas]
timestamp: 2026-12-19T00:00:00Z
---

# Fixtures, Worked Examples & Enterprise Corpus

## Integration `fixtures/` corpus & parse-error golden

`tests/mock/integration/fixtures/` holds narrow, purpose-built `.cbl`/`.cut`
regression pairs (distinct from the polished `examples/mock/` demos):

| Fixture | Exercises | Integration test |
|---|---|---|
| `dynamic_call.cbl` / `.cut` | Bare-key `MOCK CALL` matching dynamic `CALL WS-PGM-NAME`; also mutates an `EXPECT` / `VERIFY` literal to prove `exit_code == 1` fail-closed behavior | `test_dynamic_call_example.py` |
| `nested_boundaries.cbl` / `.cut` | Mock boundaries nested inside control structures | `test_nested_boundaries.py` |
| `thru_boundaries.cbl` / `.cut` | `PERFORM ... THRU` range expansion in reachability | `test_thru_boundaries.py` |
| `walking_skeleton.cbl` | Minimal CLI smoke program | `test_walking_skeleton.py` |
| `copybook_example/` | `COPY` expansion (`MAINPGM.cbl`/`.cut` + `copybooks/`) | `test_copybook_expansion.py` |
| `record_expectations_example.cbl` / `.cut` | `run --record-expectations` rewrite, idempotent re-run, `--case` exclusion | `test_record_expectations.py` |
| `shared_paragraph.cut` / `same_line_arms.cut` | Section-qualified `PERFORM`/`MOCK`/`VERIFY PARAGRAPH` and same-line `IF`/`ELSE`/`WHEN` branch probes | `test_flow_probes.py` |
| `payroll_load_module/` | PAYMAIN / PAYCALC load-module integration | `test_real_call.py` |

**DSL parse-error golden:** `tests/mock/unit/test_dsl_parse_error_golden.py`
mutates every `.cut` under `tests/mock/fixtures/` (delete, duplicate, swap
adjacent lines, append `.`) and compares every parse outcome and error line
against `tests/mock/unit/dsl_parse_errors.golden`. Regenerate after an intended
parser change with:

```bash
LUCILLE_UPDATE_GOLDEN=1 pytest tests/mock/unit/test_dsl_parse_error_golden.py
```

## Worked examples (`examples/mock/`)

Polished, runnable demos with their own READMEs and integration tests:

| Example | Path | What it proves |
|---|---|---|
| **INVUPDT** | `examples/mock/invupdt/` | Every boundary category in one program (`OPEN`/`READ` tally-driven EOF/`WRITE`/`CLOSE`, `EXEC SQL` + generated `SQLCA`, `MOCK MQ`, `ACCEPT`), FD writes without `OPEN`, static reachability requiring `MOCK WRITE` on an unreached branch (`VERIFY ... NEVER`), and `SQLCODE = -911` error paths. |
| **ORDRPROC** | `examples/mock/ordrproc/` | Minimal teaching demo: static `CALL "DISCRATE"` mocking + `CAPTURE ARG <n> INTO <target>`. |
| **CUSTINQ** | `examples/mock/custinq/` | `EXEC CICS READ`/`RETURN` without a CICS translator, plus terminator neutralization from `0000-MAIN` to `GOBACK`. |
| **RATERTE** | `examples/mock/raterte/` | Business-flavored dynamic `CALL WS-PGM-NAME` dispatch across `STDRATE`/`PRMRATE`/`VIPRATE` + `WHEN OTHER` fallback. |
| **CUSTPROG** | `examples/mock/custprog/` | `MOCK SQL "..." ROWS (...)` cursor sugar + DCLGEN `EXEC SQL INCLUDE <member>` via `--copybook-path`. |
| **CLAIMSEG** | `examples/mock/claimseg/` | `EXEC DLI GU` / `EXEC DLI ISRT` (`MOCK DLI`) + static-reachability refusal lesson. |
| **REGNAVG** | `examples/mock/regnavg/` | Subscripted 2-D `OCCURS` `MOVE`/`EXPECT` (`WS-MONTH-AMT(1, 1)`), `REDEFINES` aliasing, `DIVIDE ... ROUNDED`, `run --trace`, and load-bearing per-case `INITIALIZE` reset verification (split into two paragraphs so untouched region slots prove reset). |
| **FIXTUREDEMO** | `examples/mock/fixtures/` | Cross-repo golden (`FIXTUREDEMO.cbl` + seed-42 `FIXTUREDEMO.bundle.json` -> checked-in `FIXTUREDEMO.cut` via `--fixtures`, touching `ACCEPT`, `OPEN`/`READ`/`CLOSE`, `SQL`, `CALL` with zero gaps). Pinned Docker-free for byte-identity, determinism, and `lint` in [`test_fixturedemo_golden.py`](../../../tests/mock/integration/test_fixturedemo_golden.py) plus `@requires_docker` execution. |
| **Screens (CICS)** | `examples/mock/screens/` | Two CICS programs (`BANKSGN`, `BANKMENU`), BMS mapset, and `signon.screens` for `lu mock screens` (`integration/test_screens_example.py`). |
| **IMS screens** | `examples/mock/ims-screens/` | Three IMS MPPs (`ACCTINQ`, `ACCTDEP`, `ACCTUPD`), MFS, PSBs, DBD, stage-1 `ACCTGEN.gen`, and 17-turn `accounts.screens`/`update.screens` (`integration/test_ims_screens_example.py`). |
| **Additional single-feature demos** | `examples/mock/flowmock/`, `examples/mock/taxfile/`, `examples/mock/statelkup/`, `examples/mock/cpyproc/` | Flow-target mocks, `BEFORE-EACH`/`FILE-STATUS IS`, `PROVIDER`, and `PROCEDURE DIVISION` copybook mocking (`MOCK PARAGRAPH`). Documented in their own READMEs. |
| **Real-world & NIST sets** | `examples/mock/real-world/` (17 programs, 241 cases), `examples/mock/nist-cobol85/` (`IC101A`, `IC116M`, `IC117M`, `OBIC1A`) | Corpus-driven suites. **Not run in CI** — re-run manually after reachability or key-matching changes. |

## Enterprise program-type corpus

`tests/mock/unit/test_enterprise_corpus.py` reads `lucille.cobol`'s corpus in
place at `tests/cobol/samples/enterprise/` (`*.cbl` + `copybooks/`), runs
`lu mock generate` in-process (no Docker) on every program, and asserts the
exact outcome table `EXPECTED` (scaffold with cases, scaffold with zero
boundaries, or refusal under one exact code). Adding a program type requires
updating both the corpus and `EXPECTED` (matrix:
`design/cobol/enterprise-program-types.md`).

Other tests reading the same enterprise corpus directly: `test_flow_probes.py`,
`test_cics_eib.py`, `test_cli_generate_with_data.py`, and
`test_generator_mq_success_reply.py`.

## Gotchas

- **Stale global `uv tool install` binary on `PATH`:** A global `uv tool
  install` uses an isolated, non-editable venv and does **not** track checkout
  edits (unlike the workspace venv). If `lu` on `PATH` disagrees with
  in-process `from lucille.mock.cli.main import main`, reinstall from repo root
  with `uv tool install --from ./packages/lucille lu --force`. The VS Code
  extension resolves `lu` from `PATH` too.
- **`lucille.cobol` parser fixture landmines:** When crafting a fixture that
  must trigger an unsupported-verb `PARSE_WARNING`, prefer a quoted-literal
  operand (`TRANSFORM "x".`) rather than a bare identifier (some unsupported
  verbs misparse a bare identifier as a spurious paragraph name), and never use
  a bare `RESUME.` without a wrapping timeout.
