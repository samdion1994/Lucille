---
type: Module
title: CLI screens and lu mcp server
description: Reference for lu mock screens (CICS and IMS terminal session runner, static CALL/LE linking, TESTDATA, --save-data) and lu mcp (MCP stdio server, MockyTools, 18 tools, process isolation and hardening).
tags: [cli, screens, cics, ims, mcp, agent]
timestamp: 2026-12-19T00:00:00Z
---

# CLI `screens` and `lu mcp`

Multi-turn CICS/IMS terminal scenario execution (`lu mock screens`) and the Model Context
Protocol server (`lu mcp`). See [../cli.md](../cli.md) for the routing table.

## Contents

- [`screens` (CICS & IMS terminal sessions)](#screens-cics--ims-terminal-sessions)
- [`lu mcp` (MCP stdio server)](#lu-mcp-mcp-stdio-server)

## `screens` (CICS & IMS terminal sessions)

```
lu mock screens FILE.screens [--copybook-path DIR ...] [--signs native|mainframe]
  [--show-screens] [--save-data DIR] [--keep-sandbox] [--format text|json]
```

`cli/commands/screens.py` parses `FILE.screens` via `src/lucille/mock/dsl/screen_script.py::parse_screens`
(missing/unreadable/invalid file exits `2` on stderr) and dispatches to:
- **CICS (`not script.is_ims`):** `src/lucille/mock/engine/screen_chain.py`
  (`prepare_session`, `ProgramBuilder`, `TaskExecutor`, `run_screens`).
- **IMS (`script.is_ims`):** `src/lucille/mock/engine/ims_chain.py`
  (`prepare_ims_session`, `run_ims_screens`, re-exporting `ims_entry_using`), using
  `ProgramBuilder(..., ims=True)` so only IMS scenario programs have their DL/I `CALL`s
  answered by the session (`expand_real_cics` also supports batch `real_ims` alongside
  `expand_real_sql` while honoring explicit `MOCK CALL` overrides).

See [../dsl.md](../dsl.md) for `.screens` syntax, [../runtime.md](../runtime.md) for
`CicsSession`/`ImsSession`, and [../splicer.md](../splicer.md) for wire splicing.

### Execution flow and setup validation

1. **Pre-toolchain validation (`prepare_session` / `prepare_ims_session`):** validates setup
   directives before looking for any compiler — missing CSD or `FILE`, missing transaction
   or `START` program, missing `PROGRAMS`/`COPYBOOKS`/`MAPS` paths, ambiguous `FILE` framing
   (both line and block without `LINES` or `FIXED`), `--save-data` without `TESTDATA` (also
   refused on IMS), or unusable `TESTDATA` folders (`engine/screen_testdata.py::served_files`:
   missing `testdata.json`, EBCDIC data, incompatible `--signs mainframe`, keyless file, or
   no matching CICS file).
2. **Copybook precedence:** `.screens` `COPYBOOKS` first, then `--copybook-path`, then
   project config (only when both are empty), plus system copybooks always
   (`_apply_config_to_args`).
3. **Toolchain & sandbox:** calls `ensure_toolchain`, creates a sandbox under `WORK_ROOT`
   (kept if `--keep-sandbox`), and runs `ProgramBuilder` + `run_screens`.
4. **Building programs (`ProgramBuilder.build`):** compiles each program once as a one-case
   suite `PERFORM`ing its main line, checked via `run_static_checks(..., real_cics=True)`
   (`engine/real_cics.py::expand_real_cics` injects `MockDirective(real_cics=True)` for each
   reachable `EXEC CICS` site), `build_instrumented`, and `compile_source`.
   - **Static `CALL` & LE linking (`ProgramBuilder._check`):** iteratively links unmocked
     static `CALL`s (`_unmocked_calls`, `_link_calls`) by resolving callees strictly inside
     a `PROGRAMS` folder (`_own_source` verifies the resolved path stays inside `PROGRAMS`
     and reads that exact resolved path) or from `LE_SERVICES` (currently `CEEDAYS`,
     `src/lucille/mock/runtime/le/CEEDAYS.cbl`, with EBCDIC `"CEE"` condition tokens),
     copying callee source beside the synthetic `.cut`, adding `USE REAL CALL "X" FROM "X.cbl"`,
     and passing `build_instrumented`'s `extra_sources` from `<work>/<program>/linked/` into
     `compile_source(extra_sources=...)`.
   - Duplicate exit-only paragraph names (`EXIT` / `CONTINUE`, `_inert_body`) are ignored by
     `duplicated_paragraph_names`.
5. **Running turns (`TaskExecutor`):** executes one `run_binary` per hop with a `CicsTask`
   broker handler; unrunnable programs abend `AEI0` with reasons recorded in the journal.
   `check_turns` checks each `TURN`'s `EXPECT` lines (last screen, programs run, last
   `RETURN TRANSID`, abend code); any unexpected abend (such as `ATNI` on an unmapped
   `RETURN TRANSID`) adds a failed check (`_unexpected_abend`). `ScreensResult.passed`
   requires every turn to run and pass with zero journal problems.
6. **`TESTDATA` & `--save-data DIR`:** `prepare_session` logs one `data` line per CICS file
   served from `TESTDATA` (included in `ScreensResult.data`). After `run_screens`, if
   `--save-data DIR` is set and `result.passed` is true, `_save_data` calls
   `screen_testdata.save_files(base / TESTDATA, DIR, session.vsam_store, session.data_sources)`;
   refusals or `OSError` become `result.problems` (failing the scenario while still emitting
   the report). If `result.passed` is false, nothing is written and a `data` line notes why.
7. **Output & exit codes:** text report (`_text_report`: `PASS`/`FAIL`/`SKIP` per turn,
   per-check lines, screen dumps on failures or all turns with `--show-screens`, `data`
   lines, `problems:` count) or `--format json` (`ScreensResult.to_dict`). Exits `0` passed,
   `1` failed or could not run, `2` bad file.

### Known CICS limits

- `HANDLE` labels are never jumped to (an `ABEND` under `HANDLE ABEND` is reported as a
  problem).
- `LINK` and backout are emulated ([../runtime.md](../runtime.md)); `XCTL` at a linked level
  with a `COMMAREA` is reported as a problem.

## `lu mcp` (MCP stdio server)

```
lu mcp [--root DIR] [--cobol-tools SPEC] [--timeout S]
```

Stdio MCP server for external coding agents (Cursor, GitHub Copilot, Codex), requiring the
optional `[mcp]` extra (`lucille[mcp]`, MCP SDK `< 2`).

### Tool runner (`src/lucille/mock/agent.py`)

- **`MockyTools(root, timeout=1800)`:** plain Python methods with zero MCP SDK import
  (`run_job` and `app_init` also accept optional `ddl`, `db_seed`, `dbd`, `psb`, and
  `ims_data` path lists forwarded to `--ddl`/`--db-seed`/`--dbd`/`--psb`/`--ims-data`). Each
  tool spawns `python -P -m lucille.mock <cmd>` in a child process (`cwd=root`, stdin closed;
  `-P` prevents importing planted Python files from `root`), returning `{command, exit_code,
  outcome, report, output, messages}` (`outcome` from `EXIT_MEANINGS`; `report` from stdout
  JSON for `run --json`/`affected --json` or temp `--json-report` files for `job`/`app run`;
  `output`/`messages` tail-capped at `OUTPUT_LINES = 120`, decoded UTF-8 with
  `errors="replace"`).
- **Process-group isolation & cancellation:** children start in their own process group and
  are polled every `_POLL_SECONDS` (`0.25s`). On timeout or per-thread cancellation
  (`cancel_on(event)`), `lucille.mock.runtime._proc.kill_tree` terminates and reaps the
  entire process tree (compilers, binaries, Docker CLI) and raises `MockyToolError`.
- **Input & environment hardening:**
  - Paths outside `root`, invalid paths containing embedded NUL bytes (`ValueError` from
    `Path.resolve()`), or missing inputs raise `MockyToolError`.
  - Before spawning a child, `_run()` validates root and subdirectory `lucille.toml` /
    `pyproject.toml` `[mock]` (`test_root`, `source_root`, `copybook_path`,
    `copybook_aliases`, `profiles.*.cut`), `[cobol]`/`[cobol.project]` search paths, and
    `[preprocess] modules` stay under `root`, raising `MockyToolError` otherwise.
  - `_value` rejects any argument value (`case`, `tag`, `name`, `job`, `since`, `code`, or
    path) starting with `-` before spawning (a root file literally named `-x.cbl` given by
    absolute path is normalized to `./-x.cbl`).
  - Child environments pass through `runtime._proc.scrubbed_env()`, stripping variables
    matching `SENSITIVE_ENV_RE` (`RUNNER_*`, `LEGACYLENS_*`, `TOKEN`, `SECRET`, `PASSWORD`,
    `PASSWD`, `API_KEY`, `PRIVATE_KEY`, `ACCESS_KEY`, `CREDENTIAL`).

### Registered tools (`MOCKY_TOOLS`, 18 tools)

| Tool | Underlying `lu mock` command | Hints / forwarded flags |
|---|---|---|
| `run_tests` | `run` | Idempotent; `coverage`, `branch_coverage`, `trace`, `signs` |
| `affected_tests` | `affected` | Idempotent |
| `init_tests` | `init` | — |
| `lint_tests` | `lint` | Read-only, idempotent |
| `generate_tests` | `generate` | — |
| `test_dependencies` | `dependencies` | Read-only, idempotent |
| `list_suites` | `suites` | Read-only, idempotent |
| `mutate_tests` | `mutate` | Idempotent |
| `test_report` | `report` | — |
| `carve_tests` | `carve` | — |
| `explain_code` | `explain` | Read-only, idempotent |
| `check_setup` | `setup --check` | Read-only, idempotent |
| `run_job` | `job` | `signs`, `allow_degraded` |
| `app_init` | `app init` | `data`, `mask_pii`, `signs` |
| `app_run` | `app run` | `allow_degraded` |
| `app_diff` | `app diff` | Idempotent |
| `generate_datasets` | `datasets` | — |
| `run_screens` | `screens` | — |

### Server wiring (`src/lucille/mcp/mock.py`)

- `build_server()` starts from `lucille.mcp.cobol.build_server` over a `Workspace(root)`
  (with disk facts cache, `--cobol-tools` spec, and background warm-up thread), registers
  the 18 mock tools (`add_mock_tools`, `_add_suite_tools`, `_add_app_tools` sharing schema
  types `Program`, `Cut`, `CopybookPaths`, `Signs`, `AllowDegraded`), and appends
  `INSTRUCTIONS` on server name `lucille`. Passing `--cobol-tools none` serves only the 18
  mock tools.
- `run_stdio()` delegates to `lucille.mcp.cobol._serve_stdio` (flushing pending responses
  when a client closes stdin). Its `off_loop` helper responds immediately to cancelled MCP
  requests and triggers the tool's cancel event so child trees terminate within one poll.
- Tested (Docker-free) in `tests/mock/unit/test_mcp_server.py` (argv, path guards, report
  files, in-memory sessions) and `tests/mcp/test_mock_server.py` (cancel/timeout tree kills).
