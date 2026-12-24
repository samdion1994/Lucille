---
type: Test Suite
title: Testing
description: Routing page for tests/mock/ -- unit vs integration tiers, CI and Docker-availability skip guards, regression conventions, E2E improvements suite, integration fixtures, worked examples, and enterprise corpus.
tags: [testing, ci, examples, fixtures]
timestamp: 2026-12-23T00:00:00Z
---

# Testing

Tests for `lu mock` live under `tests/mock/` in two primary tiers (plus an
opaque-box, compiler-free E2E suite under `tests/mock/e2e_improvements/`). Load
only the sub-page the table below names.

## Which file?

| Topic | Load |
|---|---|
| Unit/integration conventions, `parse` helper (`tests/cobol/_builders.py`), regression-file rules, `ArgvEngine` stand-in, request/layering contract tests, Docker/native skip guard (`@requires_docker`, `LUCILLE_REQUIRE_TOOLCHAIN`), CI lanes, cross-platform rules, trace-cap/toolchain/download/skills/retired-command/MCP/boilerplate-fidelity/E2E suites | [testing/structure-and-ci.md](testing/structure-and-ci.md) |
| `tests/mock/integration/fixtures/` corpus, DSL parse-error golden (`dsl_parse_errors.golden`), worked examples (`examples/mock/` — INVUPDT, ORDRPROC, CUSTINQ, RATERTE, CUSTPROG, CLAIMSEG, REGNAVG, FIXTUREDEMO, `real-world/`, `nist-cobol85/`, `screens/`, `ims-screens/`, flowmock/taxfile/statelkup/cpyproc), enterprise corpus (`tests/cobol/samples/enterprise/`), and testing gotchas | [testing/examples-and-fixtures.md](testing/examples-and-fixtures.md) |

## Tiers at a glance

| Tier | Path | What it exercises | Compiler / Docker? |
|---|---|---|---|
| Unit | `tests/mock/unit/` | DSL parser/generator, splicer, orchestrator, naming, refusal rules, SQLCA, sandbox, source maps, emulators, reporting, jobstream, mutation & AI `improve` (`test_improve.py`, including `_improve_safety.py` allowlist & symlink hardening), MCP — all in-process | No |
| E2E (compiler-free) | `tests/mock/e2e_improvements/` | 4-tier opaque-box E2E across F01–F53 (POSIX subprocesses, SQLite/VSAM/CICS/IMS/broker, HTTP server, CLI, MCP JSON-RPC stdio) | No |
| Integration | `tests/mock/integration/` | Full pipeline: parse -> splice -> compile with real GnuCOBOL -> run -> assert exit code | Yes (`@requires_docker`; skipped otherwise unless `LUCILLE_REQUIRE_TOOLCHAIN=1`) |

## CI

`.github/workflows/ci.yml` runs lint, test shards (the `mock` shard sets
`LUCILLE_MOCK_TOOLCHAIN=docker` and `LUCILLE_REQUIRE_TOOLCHAIN=1`), and
coverage (mock coverage floor: 88%) on every push to `main` and pull request.
Before pushing, run from `packages/lucille`:

```bash
ruff check . && ruff format --check .
python tools/mypy_ratchet.py
pytest -n auto
```

`tests/mock/unit` must pass on Linux, macOS, and Windows (Windows cannot run
Linux Docker containers for the integration tier). Full CI, skip-guard, and
suite details: [testing/structure-and-ci.md](testing/structure-and-ci.md).

## See also

- [analysis.md](analysis.md) — static reachability and refusal checks exercised by unit and example suites
- [splicer.md](splicer.md) — codegen verified end-to-end by integration tests
- [runtime.md](runtime.md) — native and Docker toolchains gated by `@requires_docker`
- [coverage.md](coverage.md) — gcov line coverage reporting
