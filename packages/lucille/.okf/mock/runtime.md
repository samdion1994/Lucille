---
type: Module
title: GnuCOBOL Runtime
description: Routing page for the lu mock runtime layer — native and Docker GnuCOBOL toolchains, compile/run/cache/process contracts, sandbox and threat model, LegacyLens oracle runner, LE/EBCDIC helpers, IPC broker, and SQLite DB2 / CICS / VSAM / IMS emulators.
tags: [runtime, docker, gnucobol, native, broker, db2, cics, ims, vsam, runner]
timestamp: 2026-12-24T00:00:00Z
---

# GnuCOBOL Runtime

`src/lucille/mock/runtime/` compiles and executes spliced COBOL programs through
a pluggable toolchain (`native` by default, `docker` on demand) and hosts the
in-process IPC broker and stateful boundary emulators (DB2 over SQLite, CICS,
VSAM KSDS/AIX, IMS/DL/I, and Language Environment services). The paired
`src/lucille/mock/runner/` package runs untrusted job packs for the LegacyLens
change-impact oracle.

Commands never import a backend directly: they call
`src/lucille/mock/runtime/toolchain.py`'s `active()` and use the module it
returns (`native_toolchain.py` or `docker_toolchain.py`, sharing identical
module-level signatures and `ToolchainNotAvailableError`, aliased as
`DockerNotAvailableError`).

## Which file?

| Task / module | Load |
|---|---|
| Backend selection (`toolchain.py`), native discovery/version gate/safe downloads (`native_toolchain.py`, `gnucobol_download.py`, `install_guide.py`), Docker lifecycle & `--rebuild` (`docker_toolchain.py`, `runtime/docker/Dockerfile`), `compile_source`/`run_binary`/`run_gcov`, shared types & fixed clock (`compiler.py`, `executor.py`), `[mock.dialect]` (`dialect.py`), reserved-word/col-7 prep (`reserved_words.py`), binary cache (`binary_cache.py`), bounded capture & child cleanup (`_proc.py`), capped tracing (`_trace_fifo.py`), read-only probe (`status.py`) | [runtime/toolchain.md](runtime/toolchain.md) |
| Container threat model (`_HARDENING_FLAGS`), sandbox lifecycle & dead-run sweeping (`sandbox.py`), LegacyLens oracle runner (`src/lucille/mock/runner/`, `docker/mock/runner/Dockerfile`, pack containment), Language Environment (`runtime/le/CEEDAYS.cbl`), shared EBCDIC tables (`_ebcdic.py`) | [runtime/sandbox-and-runner.md](runtime/sandbox-and-runner.md) |
| Unified COBOL<->Python IPC broker (`broker.py`) and `USE REAL SQL` SQLite DB2 emulator (`db2_sqlite.py`, `db2_exact.py`, `db2_functions.py`): DDL, seeding, CTEs, VARCHAR, exact decimal/integer arithmetic, durations, scalar UDFs, EBCDIC text/LIKE semantics | [runtime/db2-emulator.md](runtime/db2-emulator.md) |
| Shared wire task (`wire_task.py`), stateful CICS session/wire/resp codes/recovery (`cics_session.py`, `cics_wire.py`, `cics_resp_codes.py`, `cics_recovery.py`), 3270/BMS rules, VSAM KSDS/AIX store (`vsam_store.py`), IMS session/wire & DL/I store (`ims_wire.py`, `ims_session.py`, `dli_store.py`) | [runtime/cics-and-ims.md](runtime/cics-and-ims.md) |

## Pipeline at a glance

```
lu mock setup / lu mock run / lu mock screens
  ├─ toolchain.active()               selects native_toolchain or docker_toolchain
  ├─ ensure_toolchain()               verifies/downloads native tree, or ensures container
  ├─ sandbox_dir_maybe_kept(WORK_ROOT) creates marked sandbox (sweeping dead runs)
  ├─ compile_source(..., dialect=)    binary cache lookup -> cobc -free -std=mvs -fno-arithmetic-osvs
  └─ run_binary(..., broker_handler=) bounded capture + capped trace + fixed clock
        └─ broker.py (optional)       line-framed stdin/stdout IPC -> DB2 / CICS / VSAM / IMS
```

## Native toolchain

By default (`LUCILLE_MOCK_TOOLCHAIN` unset or `auto`), `lu mock` compiles and
executes on the host through `src/lucille/mock/runtime/native_toolchain.py`,
picking GnuCOBOL in order:

1. `LUCILLE_MOCK_GNUCOBOL_HOME` (explicit tree, e.g. bundled by the VS Code extension; not version-gated).
2. A GnuCOBOL 3.2+ non-prerelease `cobc` on `PATH` (or on Windows, the SuperBOL installer folder under `%LOCALAPPDATA%\Programs\GnuCOBOL*` / Program Files).
3. A pinned relocatable tree downloaded by `src/lucille/mock/runtime/gnucobol_download.py` into `<toolchains>/gnucobol/<RELEASE_TAG>/gnucobol` (when `ASSETS` carries a pinned SHA-256 for the platform, plus a C compiler on `PATH` for non-Windows trees).

If no usable native GnuCOBOL is found or downloadable, `auto` falls back to the
hardened Docker backend (`lucille-cobc-<tag>`) when `docker` is on `PATH`, or
stays on `native` so the error prints platform install instructions from
`src/lucille/mock/runtime/install_guide.py`. Set `LUCILLE_MOCK_TOOLCHAIN=docker`
to force the hardened container (recommended for CI and untrusted sources), or
`LUCILLE_MOCK_TOOLCHAIN=native` to refuse Docker fallback.

See [runtime/toolchain.md](runtime/toolchain.md) for the full selection matrix,
version gate, safe locking installer, relocation rules, Docker container
lifecycle, compilation/caching, and execution contracts, and
[runtime/sandbox-and-runner.md](runtime/sandbox-and-runner.md) for the
container threat model vs native host trust boundary.

## See also

- [splicer.md](splicer.md) — produces the instrumented `.cbl` source compiled and executed by the runtime.
- [cli.md](cli.md) — `setup`, `run`, `debug`, `mutate`, `clean`, and `screens` wiring over `toolchain.active()`.
- [coverage.md](coverage.md) — `compile_source(..., coverage=True)` and `run_gcov` integration.
- [dashboard.md](dashboard.md) — `runtime/status.py`'s read-only `probe()` consumed by `dashboard` and `doctor`.
- [dsl.md](dsl.md) — `.cut` / `.screens` directives that activate `USE REAL SQL`, `USE REAL CALL`, and brokered sessions.
