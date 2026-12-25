---
type: Module
title: Sandbox, threat model, oracle runner, LE services, and EBCDIC tables
description: Docker container threat model (_HARDENING_FLAGS), sandbox lifecycle and dead-run sweeping (sandbox.py), LegacyLens oracle runner and pack containment (src/lucille/mock/runner/, docker/mock/runner/Dockerfile), Language Environment callable services (runtime/le/CEEDAYS.cbl), and shared EBCDIC tables (_ebcdic.py).
tags: [runtime, sandbox, security, runner, le, ebcdic]
timestamp: 2026-12-19T00:00:00Z
---

# Sandbox, threat model, oracle runner, LE services, and EBCDIC tables

This page covers the isolation boundaries around compiled COBOL execution
(Docker container hardening and host sandbox directories), the LegacyLens
change-impact oracle runner (`src/lucille/mock/runner/`), bundled Language
Environment COBOL services (`runtime/le/`), and the shared EBCDIC codec/table
module (`runtime/_ebcdic.py`).

## Threat model (`docker_toolchain.py` vs `native_toolchain.py`)

`lu mock` compiles and **executes untrusted COBOL**. A hostile `.cbl` — or a
`MOCK` body, which the splicer injects verbatim — can invoke `CALL "SYSTEM"`
(supported by GnuCOBOL) and run arbitrary shell commands.

### Docker container hardening (`_HARDENING_FLAGS`)

`_create_container()` in `src/lucille/mock/runtime/docker_toolchain.py` starts
`lucille-cobc-<tag>` with:

| Flag | Purpose |
|---|---|
| `--network none` | Blocks outbound exfiltration and callbacks (`docker build` still has network; `cobc` and test binaries never need it). |
| `--pids-limit <PIDS_LIMIT>` (`512`) | Fork-bomb ceiling. |
| `--memory <MEMORY_LIMIT>` / `--memory-swap <MEMORY_LIMIT>` (`1g` / `1g`) | Hard memory ceiling with swap pinned equal so the limit bites. |
| `--cap-drop ALL` + `--cap-add DAC_OVERRIDE` | Drops all container-escape capabilities (`SYS_ADMIN`, `NET_RAW`, `SETUID`/`SETGID`, `MKNOD`, ...) while letting container-root read/write host-owned `0700` sandboxes on the `/work` bind mount. |
| `--security-opt no-new-privileges` | Prevents setuid escalation. |
| `--init` | Runs Docker's init as PID 1 above `sleep infinity` so orphans killed by `timeout -k` are reaped immediately instead of leaking zombies against `--pids-limit`. |

- **Why root + `DAC_OVERRIDE` instead of non-root `USER`:** sandboxes are created host-side by `tempfile.mkdtemp` (mode `0700`, owned by host UID) and bind-mounted onto `/work`. A fixed non-root UID breaks writes on hosts with different UIDs and on Windows Docker Desktop. Root is neutralized by dropping capabilities, disabling network and privilege escalation, and bounding memory/PIDs.
- **Automatic rotation:** changing `PIDS_LIMIT`, `MEMORY_LIMIT`, or any flag in `_HARDENING_FLAGS` changes `_image_tag()` automatically, rotating `IMAGE` and `CONTAINER` on the next `ensure_toolchain()` without manual Dockerfile edits.
- **Residual risk (Docker):** a workload can still consume up to the PID/memory ceilings and read/write sibling sandboxes under the shared `/work` bind mount (per-run mount isolation and a portable non-root UID strategy are not yet implemented).
- **Native backend trust boundary:** `native_toolchain.py` has **none** of `_HARDENING_FLAGS` — compiled binaries run as the host user with host files and network, bounded only by timeouts (and Windows Smart App Control / WDAC can still refuse unsigned binaries). Use `LUCILLE_MOCK_TOOLCHAIN=docker` for CI or untrusted repositories.

## Sandbox model (`sandbox.py`)

`src/lucille/mock/runtime/sandbox.py` manages temporary build/run directories
(`PREFIX = "lucille-mock-"`):

- `sandbox_dir(root=None)`: creates a temp directory (under `root`, creating `root` first if needed) and removes it on exit (`shutil.rmtree(..., ignore_errors=True)`). Docker callers **must** pass `root=docker_toolchain.WORK_ROOT` so the directory lies inside the `/work` bind mount (`to_container_path` raises `ValueError` otherwise).
- `sandbox_dir_maybe_kept(root, keep)`: used by `lu mock run`. When `keep=True`, leaves the sandbox on disk:
  - `--keep-sandbox` keeps it unconditionally and prints its path.
  - `--verbose` keeps it through compile so a compile-failure message's printed `.cbl` path stays valid on disk (covered by `tests/mock/integration/test_cli.py`), then removes it in a `try/finally` around `run_binary`/`run_gcov` when `--keep-sandbox` was not also set (so runtime exceptions never leak sandboxes).
- **Dead-run sweeping (`sweep_dead_sandboxes`):** every sandbox created under a `root` triggers a sweep of leftover `lucille-mock-*` directories. `_make` writes `KEPT_MARK` (`.lucille-kept`) *before* `OWNER_MARK` (`.lucille-owner`, containing `os.getpid()`) so a failed second write never leaves a kept sandbox sweepable. Sandboxes without `OWNER_MARK` (older `lucille` versions or foreign dirs), with `KEPT_MARK`, or whose owner PID is still alive (`os.kill(pid, 0)` on POSIX; `OpenProcess` + `GetExitCodeProcess == STILL_ACTIVE` on Windows) are untouched.

## LegacyLens oracle runner (`src/lucille/mock/runner/`)

The runner claims baseline and compare job packs from the LegacyLens backend,
runs each suite with `--record-baseline` / `--baseline` (and JCL jobs via
`lu mock job`), and posts results and logs back. Standard library only.

### Container (`docker/mock/runner/Dockerfile`)

- `FROM debian:trixie-slim`, installs `gnucobol`, `gcc`, `libc6-dev`, `python3`, `python3-venv`, `ca-certificates`.
- Builds a symlinked relocatable tree at `/opt/gnucobol` (`bin/`, `lib/`, `include/`, `share/gnucobol/{config,copy}`) so the native backend runs without Docker-in-Docker.
- Runs as non-root `USER runner` (UID `10001`). Should be deployed without privileges, with memory/PID limits, and on a network that reaches only the backend (`LEGACYLENS_URL`, `RUNNER_TOKEN`).

### HTTP client & download bounds (`runner/client.py`)

- `MAX_PACK_BYTES` (200 MiB) is the canonical pack size limit.
- `_read_response` streams downloads in 64 KiB chunks: rejects oversized `Content-Length` before reading, aborts chunked/lying streams immediately once cumulative bytes exceed `MAX_PACK_BYTES`, raises `RunnerClientError` on premature EOF (`response.length` unread), caps `HTTPError` bodies to 2 KiB, and converts `http.client.HTTPException` to `RunnerClientError`.

### Pack containment & manifest validation (`runner/jobs.py`)

The runner treats every job pack and manifest from the backend as untrusted and
confines all reads and writes inside the unpacked pack directory:

- **Archive extraction (`extract_pack`):** rejects entries escaping the work directory, symbolic links, and packs exceeding `MAX_PACK_BYTES`.
- **Path containment (`_inside(pack, ...)`):** every manifest path (`program`, `cut`, `baseline`, `copybook_path`, `source_path`, `proclib_path`, job `jcl`/`data`/`expected`, and path flags in `generate`) must resolve inside the pack; absolute or escaping paths raise `JobPackError` (`"... leaves the pack: X"`), recorded as that suite's or job's `error`.
- **Result filename sanitization (`_result_name`, `_result_file`):** suite `entry` and job `name` select files under `.oracle-results/` (`<entry>.json`, `<entry>.report.json`, `<entry>.coverage.json`, `job-<name>.json`) that the runner deletes before running the child. `_result_name` allows only plain names matching `[A-Za-z0-9@#$._-]+` (excluding `.` and `..`), rejecting anything else before execution (`"entry is not a plain name: X"` / `"job name is not a plain name: X"`), and `_result_file` re-checks containment via `_inside(results, ...)`.
- **`generate` command whitelist (`_generate_args`):** for suites without a `.cut`, only whitelisted flags are forwarded to `lu mock generate`:
  - `--scenarios happy|branches|all`
  - `--real-files` (`_GENERATE_SWITCHES`)
  - `--real PATH` (`_GENERATE_PATH_FLAGS`, checked via `_inside`)
  - `--real-file FILE` (`_GENERATE_NAME_FLAGS`, repeatable FD name, no path check)
  - Anything else raises `JobPackError`.
- **Child execution & log bounds (`_run_step_timed`, `_stop`, `_execute_claimed_job`):**
  - `serve` delegates each claimed job's pack download, execution, and result reporting to `_execute_claimed_job`.
  - Runs child processes with `scrubbed_env()` (stripping `RUNNER_*`, `LEGACYLENS_*`, tokens, secrets — see [toolchain.md](toolchain.md)).
  - Opens binary pipes and drains stdout/stderr concurrently on daemon threads into `_TailBuffer` ring buffers capped at `MAX_LOG_CHARS` using `read1` + incremental UTF-8 (`errors="replace"`) universal-newline decoding, preserving exact `(stdout + stderr)[-MAX_LOG_CHARS:]` tail semantics without pipe deadlocks or unbounded RAM.
  - On timeout, `_stop` sends `SIGTERM` to the child's process group, waits `TERMINATE_GRACE_SECONDS`, then escalates `SIGKILL` to the process group even if `proc` itself already exited (cleaning up `SIGTERM`-ignoring grandchildren like orphaned `cobc`/`gcc` holding pipes).

### Job logging (`runner/logs.py`)

`JobLog` records every job step twice: into the per-job timestamped text posted
to the backend (tail capped at `MAX_JOB_LOG_CHARS = 50_000`) and into the
`lucille.mock.runner` logger with structured `extra` fields (supporting
`--log-file` and `--log-format json`). Resolves `cobc` version via
`find_executable` (`_cobc_version`).

## Language Environment services (`runtime/le/`)

`src/lucille/mock/runtime/le/` holds COBOL implementations of IBM Language
Environment callable services automatically linked into `lu mock screens`
programs that `CALL` them (`engine/screen_chain.LE_SERVICES`):

- **`CEEDAYS.cbl`:** accepts VSTRING date and picture inputs (halfword length; trailing blanks or `LOW-VALUES` are not read).
  - Picture tokens: runs of `Y` (2 or 4), `M` (2), `D` (2), or `DDD` (with `YYYY`/`YY`); any non-letter is a single-character separator; any other letter (month names, eras) or unsupported run (including `MMM`) returns message `2518`, checked before reading the corresponding date position (`CEE-CHECK-RUN`).
  - Two-digit `YY` uses the default 80-year sliding window.
  - Lilian day calculation: `INTEGER-OF-DATE` + `6653` (years before 1601 shifted by 400 years).
  - Feedback token: `LOW-VALUES` on success; on error, big-endian `BINARY` severity `3`, message number, `X'59'`, and EBCDIC `"CEE"` (`X'C3C5C5'`), matching z/OS hex level-88 checks (e.g. CardDemo `CSUTLDTC`):
    - `2507`: date shorter than picture
    - `2508`: invalid day
    - `2513`: date before `1582-10-15`
    - `2517`: invalid month
    - `2518`: invalid picture
    - `2520`: non-digit where digit expected

## Shared EBCDIC codec & collation (`_ebcdic.py`)

`src/lucille/mock/runtime/_ebcdic.py` is the single source of truth shared by
`dialect.py`, `db2_sqlite.py`, `db2_functions.py`, `vsam_store.py`, and
`dli_store.py`:

- `DEFAULT_CODEPAGE = "cp037"`, `EBCDIC_TABLE = ebcdic_table("cp037")`.
- `validate_codepage(codepage) -> str`: verifies `codepage` is a valid Python EBCDIC text codec (checking `b"\xc1\xc2\xc3" == "ABC"`, digits `0xF0..0xF9`, space `0x40`); rejects `utf-8`, `ascii`, `latin-1`, `cp1252`, etc. with `ValueError`.
- `ebcdic_table(codepage) -> bytes` (`lru_cache(maxsize=32)`): builds a strict 256-byte Latin-1 -> EBCDIC permutation where `X'00'` (`LOW-VALUES`) stays `0x00` and `X'FF'` (`HIGH-VALUES`) stays `0xFF` (swapping `0x9F`/`0xFF` so Latin-1 `U+00FF` sorts last rather than becoming `0xDF`). Unmapped Latin-1 bytes receive unused EBCDIC values in order.
- `ebcdic_order(text: bytes, codepage=...) -> bytes`: translates bytes via `ebcdic_table(codepage)`.
- `gnucobol_ebcdic_table(codepage) -> str`: maps validated codecs to verified GnuCOBOL 3.2 `-febcdic-table=` names (`GNUCOBOL_EBCDIC_TABLES`: `cp037` -> `"default"`, `cp500` -> `"ebcdic500_latin1"`, all other validated EBCDIC codepages -> `"default"`).

## See also

- [toolchain.md](toolchain.md) — `docker_toolchain.py` container lifecycle, `WORK_ROOT`, `DialectConfig`, `_proc.py` (`scrubbed_env`), and child termination.
- [db2-emulator.md](db2-emulator.md) — DB2 EBCDIC collation and `HEX`/`TRANSLATE` consumers of `_ebcdic.py`.
- [cics-and-ims.md](cics-and-ims.md) — VSAM and DL/I EBCDIC key ordering consumers of `_ebcdic.py`.
