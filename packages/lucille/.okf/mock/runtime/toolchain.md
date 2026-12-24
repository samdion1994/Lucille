---
type: Module
title: Runtime toolchains, compilation, execution, and caching
description: Backend dispatch (toolchain.py), native discovery/version gate/safe downloads (native_toolchain.py, gnucobol_download.py, install_guide.py), Docker lifecycle & --rebuild (docker_toolchain.py, runtime/docker/Dockerfile), compile/exec contracts (compiler.py, executor.py, dialect.py, reserved_words.py, binary_cache.py, _proc.py, _trace_fifo.py), and read-only probing (status.py).
tags: [runtime, toolchain, native, docker, gnucobol, compiler, executor, dialect, cache, tracing, proc, status]
timestamp: 2026-12-24T00:00:00Z
---

# Runtime toolchains, compilation, execution, and caching

`src/lucille/mock/runtime/toolchain.py` dispatches every CLI command to
`src/lucille/mock/runtime/native_toolchain.py` (default) or
`src/lucille/mock/runtime/docker_toolchain.py` (opt-in hardened container). Both
expose the same module-level contract: `ensure_toolchain`, `compile_source`,
`run_binary`, `run_gcov`, `start_gdb_session`, `cobc_version`,
`toolchain_failure`, `container_identity`, `docker_failure_line`, `WORK_ROOT`,
`CONTAINER`, and `ToolchainNotAvailableError` (`DockerNotAvailableError` is the
same class).

## Backend selection (`toolchain.py`)

| `LUCILLE_MOCK_TOOLCHAIN` | Backend selected |
|---|---|
| unset / `auto` | `native` whenever a qualifying GnuCOBOL is found or this `lucille` can download one for the platform (and a C compiler is on `PATH` for non-Windows trees); else `docker` when `docker` is on `PATH`; else `native` so the error prints `install_guide.install_hint()` rather than demanding Docker. |
| `docker` | `docker`, even if `LUCILLE_MOCK_GNUCOBOL_HOME` is set. |
| `native` | `native`; a `cobc` on `PATH` older than 3.2 is refused with its version (unless a home or downloaded tree exists). |
| any other value | Raises `ToolchainNotAvailableError`. |

- `_tree_selection` checks for a C compiler (`COB_CC`, else `gcc`; Windows trees bundle their own) before picking a downloaded/downloadable tree under `auto`. Without one and with `docker` on `PATH`, `auto` picks Docker (`... but no C compiler is on PATH for it`).
- `decision()` returns `(backend, reason)` (e.g. `auto: cobc (GnuCOBOL) 3.2.0 at /usr/bin/cobc`, `auto: no usable GnuCOBOL found; ignored cobc (GnuCOBOL) 3.1.2 at /usr/bin/cobc, older than GnuCOBOL 3.2`, `LUCILLE_MOCK_TOOLCHAIN=docker`). `selected()` returns the backend name; `active()` returns the module.

## Native toolchain (`native_toolchain.py`, `gnucobol_download.py`, `install_guide.py`)

### Home precedence (`gnucobol_home()`, read-only)

1. **`LUCILLE_MOCK_GNUCOBOL_HOME`** — explicit tree (e.g. bundled by the VS Code extension). Not version-gated.
2. **Qualifying `cobc` on `PATH`** (`<prefix>/bin/cobc`, symlinks resolved) — Homebrew, distro package, or local build. On Windows, if no qualifying `cobc` is on `PATH`, `_installer_home()` checks `%LOCALAPPDATA%\Programs\GnuCOBOL*` then Program Files `GnuCOBOL*` (highest numeric version first; `home_source` = `installed, not on PATH in this terminal`).
3. **Downloaded tree** — installed by `gnucobol_download.py` under `<toolchains>/gnucobol/<RELEASE_TAG>/gnucobol` (pinned 3.2, not version-gated; `lu cache info` prints `<toolchains>`).

The user's own `cobc` (2) beats the downloaded tree (3) so deliberate installs
are never bypassed and work offline/air-gapped. A previously downloaded tree
stays as fallback if `cobc` is removed or downgraded.

### Version gate

`native_toolchain.path_cobc()` probes `cobc --version` (10 s timeout, never
downloads). Successful lines cache in `_VERSION_CACHE` by `(path, mtime, size)`;
failures cache in `_VERSION_FAILURES` for `_VERSION_FAILURE_TTL` (60 s) under
the same key. `_parse_version` anchors on `(GnuCOBOL) X.Y[.Z[.W]]` or
`(OpenCOBOL)` (handling 4-part Ubuntu versions like `3.1.2.0`). `_is_prerelease`
rejects `-` suffixes (`3.2-dev.0`, `3.2-rc1`, `4.0-early-dev.0`) while accepting
`+build` metadata (`4.0+svn`). Must be `>= MIN_PATH_VERSION` (`(3, 2)`) and
non-prerelease; otherwise ignored under `auto` and named in `_missing_message()`
under forced `native`.

### Relocation, C compiler, and executable lookup

- **Relocation (`_env(home)`):** overrides `COB_CONFIG_DIR`, `COB_COPY_DIR`, `COB_CFLAGS` (`-I<home>/include` for `gmp.h`), `COB_LDFLAGS`, `COB_LIBS`, `COB_LIBRARY_PATH`, `PATH`, and `LD_LIBRARY_PATH`/`DYLD_LIBRARY_PATH` (Windows `PATH` covers DLLs) via `setdefault` so user-exported variables win. A non-Windows `PATH` `cobc` is **not** relocated (`_relocated`) to avoid breaking Homebrew's external `gmp.h` (only the C compiler check runs). `_tree_dir` handles both Unix (`share/gnucobol/{config,copy}`) and MinGW root-level (`config/`, `copy/`, `extras/`) layouts (verified with Chocolatey's 32-bit MinGW GC32-BDB build).
- **C compiler:** non-Windows trees require a system C compiler; `ensure_toolchain` reads `COB_CC` (env, else `cobc --info`, cached per process) and parses `_compiler_program` (shortest leading executable path, supporting flags and unquoted Windows paths with spaces).
- **No current-directory lookup:** every spawned executable (`cobc`, C compiler, `gcov` via `LUCILLE_MOCK_GCOV`, `gdb`, `docker` via `docker_toolchain._docker_program`, `git` via `_git_program` in `project/affected.py` and `jobstream/app_diff.py`, `runner/logs.py`'s `_cobc_version`) resolves via `lucille.core.paths.find_executable` (never `shutil.which`, which searches CWD on Windows). `taskkill` resolves from System32 via `lucille.core.paths.windows_system_program`. `_resolve` resolves `gcov`/`gdb` against child `PATH` before spawn (Windows `CreateProcess` ignores `env=` for bare names); missing `gcov` fails `run_gcov` cleanly. `container_identity()` is always `None` on native.

### Safe downloads (`gnucobol_download.py`) & install guide (`install_guide.py`)

`gnucobol_download.py` fetches relocatable trees from GitHub release
`RELEASE_TAG` (`gnucobol-3.2-1`), built by `.github/workflows/gnucobol-trees.yml`
from `scripts/mock/gnucobol/` (`build-linux.sh` patches `$ORIGIN` RUNPATH via
`patchelf`; `smoke-test.sh` tests packed-decimal, indexed I/O, and `--coverage`;
`SHA256SUMS` uploads last and fails on duplicate release runs).

- **Trust anchor:** `ASSETS` maps `platform_key()` (`linux-x64`, `linux-arm64`, `win32-x64`) to pinned SHA-256 hashes from `gnucobol-3.2-1`; an empty hash means not downloadable (`asset()` returns `None`). `RELEASE_PUBLISHED` is `True` with all three `ASSETS` hashes pinned, so `tests/mock/unit/test_gnucobol_download.py` fails if any entry is unpinned and `setup_hint()` recommends `lu mock setup` on those platforms (falling back to `install_guide.install_hint()` on macOS/other platforms).
- **Install guide (`install_guide.py`):** pure per-platform module (never imports `gnucobol_download`): Windows -> SuperBOL GnuCOBOL 4.0 All-in-One (`WINDOWS_AIO_URL`, bundles MinGW gcc/gdb, no gcov); macOS -> `brew install gnucobol`; Linux -> distro 3.2 package or source build (`docs/mock/install-gnucobol.md`). Used by `_missing_message()`, `unsupported_reason()`, and `setup_hint()` (which `docker_toolchain._daemon_hint()` and `doctor` call lazily, recommending `lu mock setup` on Linux/Windows and delegating to `install_guide` on macOS/other platforms).
- **Safe concurrent `install()` protocol:**
  1. **OS lock:** exclusive lock on `<install_root>/.install.lock` (`msvcrt.locking` on Windows, `fcntl.flock` on POSIX; kernel releases on death). Only `_BUSY_ERRNOS` (`EACCES`, `EAGAIN`, `EWOULDBLOCK`, `EDEADLOCK`) wait; non-locking filesystems (`ENOLCK`, `EOPNOTSUPP`) fail immediately with `DownloadError` pointing at `LUCILLE_MOCK_GNUCOBOL_HOME`. Holder writes PID to `.install.owner`; waiters log immediately (noting same-process thread waits) and every 30 s up to `LOCK_TIMEOUT` (900 s). Unlock never raises.
  2. **Crash recovery (`_restore_aside`):** if `gnucobol/` lacks `MARKER` (`gnucobol.complete`) but has `.lucille-verified` matching the pinned SHA-256, writes `MARKER` and removes the sentinel. Otherwise, if `gnucobol/` is unusable and a `.old-*` has `bin/cobc`, moves the broken tree to `.stale-*`, writes `MARKER` *before* moving the newest `.old-*` back, and best-effort deletes `.stale-*`. Re-checks `installed_home()` so race losers reuse the winner's tree (and `force` skips re-download if another process just rebuilt, but not if recovery touched the marker).
  3. **Leftover cleanup (`_discard`):** clears `.download-*`, `.old-*`, `.stale-*`, always atomically renaming `.old-*` to `.stale-*` *before* `rmtree` so interrupted deletions never leave a half-deleted `.old-*`.
  4. **Download, verify, atomic swap (`_fetch`, `_swap_in`):** caps download at `MAX_DOWNLOAD_BYTES` (512 MiB, checking `Content-Length` and stream), verifies SHA-256 *before* unpacking into `.download-*` with Python 3.11.4+ `tarfile` `data` filter (refusing older 3.11), writes `.lucille-verified` before moving, renames old tree aside (`.old-<id>` if complete, `.stale-<id>` if not), renames new tree in (`_put_back` restores on failure), writes `MARKER` last, removes `.lucille-verified`, and discards the aside copy.
  5. **Sentinel hygiene:** `_drop_stale_sentinel` deletes `.lucille-verified` next to `MARKER` under a non-blocking lock on no-op installs. `installed_home()` is read-only, ignores the sentinel, and requires both `MARKER` and `bin/cobc`. All `OSError`s become `DownloadError` -> `ToolchainNotAvailableError` (adding a close-handles hint on access denied).

`ensure_toolchain(force_rebuild=False)` calls `install()` (no-op for `HOME_ENV`
or qualifying `PATH` `cobc`, where `--rebuild` logs `nothing to download`) then
`check_toolchain()`. `toolchain_failure()` and `status.probe()` call only
`check_toolchain()`.

## Docker toolchain (`docker_toolchain.py`, `runtime/docker/Dockerfile`)

Opt-in via `LUCILLE_MOCK_TOOLCHAIN=docker` (or automatic fallback when native
GnuCOBOL is unavailable and `docker` is on `PATH`). Eliminates Windows
`COB_CONFIG_DIR` failures and Smart App Control / WDAC flakes (`WinError 4551`),
and keeps per-call overhead at ~100–300 ms via a long-lived container + `docker
exec` (vs ~1 s per `docker run`). CI pins exact `gcov` counts against it.

- **Image & build context:** `Path(__file__).resolve().parent / "docker"` (`src/lucille/mock/runtime/docker/Dockerfile`, bundled inside the wheel for `uv tool install`): `FROM debian:trixie-slim`, installs `gnucobol` (3.2), `WORKDIR /work`, runs `sleep infinity` under `--init` so Docker's init reaps orphans/zombies (see [sandbox-and-runner.md](sandbox-and-runner.md) for `_HARDENING_FLAGS`).
- **Constants** (asserted by unit tests):
  - `IMAGE`: `lucille-gnucobol:<8-char sha256>` computed by `_image_tag()` from `Dockerfile` content + `_HARDENING_FLAGS` + `WORK_ROOT`. Editing any of those rotates `IMAGE` and `CONTAINER` automatically.
  - `CONTAINER`: `lucille-cobc-<tag>` (one container per tag so multiple checkouts/versions never `docker rm -f` each other's in-flight containers, which exited binaries 137). `other_containers()` reports other `lucille-cobc*` containers during `lu mock setup` without deleting them.
  - `WORK_ROOT`: `toolchains_dir() / "work"` (`lucille.mock._state`).
- **`_docker(*args, timeout=600)`** wraps all CLI calls; `OSError`/`TimeoutExpired` become `DockerNotAvailableError` with `_daemon_hint()`.

### Container lifecycle (`ensure_toolchain(force_rebuild=False)`)

| Step | Check | Action |
|---|---|---|
| 1. Daemon | `docker info` (30 s timeout) | Non-zero -> `DockerNotAvailableError` with `_daemon_hint()` |
| 2. Image | `docker image inspect <IMAGE>` | Missing or `force_rebuild=True` -> `docker build -t <IMAGE> <pkg>/runtime/docker/` |
| 3. Forced remove | `force_rebuild=True` only | `docker rm -f <CONTAINER>` before step 4 (same content-hash tag on a new image ID would otherwise fool step 4's tag check); errors other than "no such container" raise `DockerNotAvailableError` |
| 4. Container | `docker inspect -f "{{.State.Running}} {{.Config.Image}}" <CONTAINER>` | Absent -> `_create_container()`; different image tag -> `docker rm -f` then recreate; stopped -> `docker start <CONTAINER>` |

- **Concurrency races:** on *"name already in use"*, `_adopt_race_winner()` inspects up to `_RACE_INSPECTS` (10) times, `_RACE_INSPECT_DELAY` (0.5 s) apart, adopting/starting the winner (or retrying `docker run` once if the winner failed; max 3 runs). On stale-image `rm -f`, *"No such container"* falls through to `_create_container()`.
- **Filesystem boundary:** `WORK_ROOT -> /work` is bind-mounted once at creation. Every sandbox must live under `WORK_ROOT`; `to_container_path(host_path, work_root=WORK_ROOT)` maps to POSIX `/work/...` (raising `ValueError` outside `work_root`). Instrumented `.cbl` files **must** use `newline="\n"` (Linux `cobc -free` misparses CRLF silently). Binaries are extensionless Linux ELFs (`source_path.with_suffix("")`).

## Compilation, dialect parity, and binary cache

### Shared types (`compiler.py`, `executor.py`)

- `compiler.py`: `CompileResult(success, binary_path, stdout, stderr, returncode, cached=False)` (`returncode == 137` indicates `SIGKILL` / container OOM).
- `executor.py`: `ExecutionResult`, `TIMEOUT_EXIT_CODE = 124`, `NOT_FOUND_EXIT_CODE = 127`, `_coerce_output()` (normalizes `TimeoutExpired.stdout`/`.stderr` to `str`), `DEFAULT_CURRENT_DATE`, `fixed_clock_env()`, `fixed_now()`.

### `compile_source`, `dialect.py`, and `reserved_words.py`

Both backends compile from the sandbox directory (`TMPDIR` = sandbox on native,
for `.gcno` paths) with:
`cobc -free -std=mvs -fno-arithmetic-osvs [dialect/sign/not-reserved/coverage/debug flags] -x <source> [extra_sources...] -o <binary>`

- **`-std=mvs`:** enables IBM `EJECT` / `SKIP1`/`SKIP2`/`SKIP3`.
- **`-fno-arithmetic-osvs`** (unconditional on both backends): disables GnuCOBOL 3.2's buggy OS/VS intermediate arithmetic where `COMPUTE X = P * (1 - D)` evaluates to `0` when `D = 0` (pinned by `tests/mock/integration/test_osvs_arithmetic.py`).
- **`mainframe_signs=True`** (`--signs mainframe`): adds `MAINFRAME_SIGN_FLAG` (`-fsign=EBCDIC`) so signed DISPLAY uses z/OS overpunch bytes (`{`, `A`–`I`; `}`, `J`–`R`) instead of ASCII `p`–`y`. Passed only when requested for stand-in compatibility.
- **`extra_sources=()`** (`USE REAL CALL`): compiles linked real subprograms into one executable; `_prepared` inspects primary + extra sources together for `not_reserved_flags`.
- **Guards & timeouts:** success requires **both** `returncode == 0` **and** host `binary_path.exists()` (phantom-success guard). Docker wraps `compile_source` in `timeout -k 5 585` (600 s host guard) and `run_gcov` in `timeout -k 5 50`. Both `compile_source` and `run_binary` strip Debian's `_LIBXML_VERSION_WARNING_RE`. Exact `gcov` count tests gate on `tests/mock/integration/_docker.py`'s `pinned_coverage_toolchain()` because counts drift across `gcc` / `debian:trixie-slim` updates.
- **Dialect parity (`dialect.py`):** `DialectConfig` validates `[mock.dialect]` (`trunc`, `collating`, `signs`, `codepage`, `arith`), validating `codepage` through `runtime/_ebcdic.py`, and emits `-fbinary-truncate`/`-fno-binary-truncate`, `-fdefault-colseq=EBCDIC` + `-febcdic-table=<table_name>` (`cp037` -> `default`, `cp500` -> `ebcdic500_latin1`, others -> `default`), and `-fsign=EBCDIC` for both backends (folded into binary cache key). `arith = "COMPAT"` never emits `-farithmetic-osvs`; `INTERMEDIATE_PRECISION` stays in `UNNEUTRALIZABLE_RISK_CODES`.
- **GnuCOBOL quirks (`reserved_words.py`):** `not_reserved_flags` passes `-fnot-reserved=CHAR` (`IBM_UNRESERVED`) only when source declares `<level> CHAR` (outside `*>` comments and literals) without calling `FUNCTION CHAR`. `prepare_free_source` / `shield_column_7` shifts any line with `$` in column 7 right by blanks so GnuCOBOL does not misread it as a directive in `-free` format.

### Compiled-binary cache (`binary_cache.py`)

`CACHE_SCHEMA_VERSION = "2"`, stored at `_state.binaries_cache_dir()`
(`<state>/cache/binaries`, override `LUCILLE_MOCK_BINARY_CACHE_DIR`, disable
`LUCILLE_MOCK_NO_CACHE=1`):

- `compute_cache_key` hashes `(schema version, sys.platform, platform.machine(), target, compiler version, COB_CC/COB_CFLAGS/COB_LDFLAGS/COB_LIBS, compile flags, primary source bytes, extra source names + bytes)`. Native uses `target="native"`, `_env(home)`, cached `cobc_version()`; Docker uses `target=f"docker:{IMAGE}"`, `compiler_version=IMAGE`, `env={}`.
- `lookup_binary` returns `CompileResult(..., cached=True)` on hit (deleted-mid-check -> miss). Misses write atomically (rejecting 0-byte binaries) with cross-thread/cross-process `_eviction_lock` LRU eviction (`DEFAULT_MAX_ENTRIES = 64`, never evicting `keep_key`).
- **Bypasses:** `coverage=True`, `debug=True`, `reads_copybooks` (any live `COPY` outside col-7 `*`/`/` comments, `*>` comments, literals, and hyphenated identifiers), or failed `cache_is_private` (root, slot, and binary must be user-owned and not group/other-writable; dirs `0o700`).
- `clear_binary_cache()` returns `(removed, failed)` for `lu mock clean --cache` / `--all`.

## Execution, capture, tracing, cleanup, and clock (`_proc.py`, `_trace_fifo.py`)

- **Bytes + UTF-8 replace:** all binary stdout/stderr captures raw `bytes` decoded UTF-8 with `errors="replace"` and **no** newline translation (preventing `UnicodeDecodeError` on `HIGH-VALUES`/COMP bytes and lone CR -> LF splitting `__LUCILLE__` markers). All `.gcov` and subprocess text reads also pass `errors="replace"`.
- **Bounded capture (`_run_capped` in `_proc.py`, Docker via `_exec_binary`):** `stdout` keeps up to `STDOUT_CAPTURE_BYTES` (64 MiB), then only `__LUCILLE__` marker lines up to `MARKER_CAPTURE_BYTES` (16 MiB) more (`_CappedStdout`); `stderr` caps at `STDERR_CAPTURE_BYTES` (4 MiB) with `_not_kept_note`. Timeouts also bound pipe reads so grandchildren holding stdout open (`CALL "SYSTEM" USING "cmd &"`) are killed with the process group at deadline.
- **Timeouts & exit codes:** Docker runs `timeout -k 5 <timeout>` container-side (exit `124` = `TIMEOUT_EXIT_CODE`) under a host `timeout + 15` s guard (`+ _TRACE_COPY_SECONDS = 30` when traced), coercing host-side hangs to `124` too (distinguish infinite-loop hint vs wedged daemon via `stderr`). Missing `docker` CLI exits `NOT_FOUND_EXIT_CODE = 127`. Native kills the whole process group (`start_new_session` + `killpg`; `CREATE_NEW_PROCESS_GROUP` + `taskkill /T` on Windows) exiting `124`, and reports signal deaths as `128 + signal` (matching Docker's `137` SIGKILL).
- **Capped tracing (`TRACE_BYTE_CAP + 1` so `read_trace` sets `traceCut`):**
  - **Docker (`_TRACED_RUN`):** points `COB_TRACE_FILE` at in-container FIFO `/tmp/<sandbox>-<name>` (avoiding host-mount line overhead), saves first `TRACE_BYTE_CAP + 1` bytes, drains the rest to `/dev/null` (avoiding `SIGPIPE`), copies kept bytes to sandbox on exit, runs `"$@"` in a background `/dev/null`-stderr group (own stderr on fd 3, suppressing `dash` signal chatter), and preserves stdin via fd 5 (`exec 5<&0`, `<&5`) so traced brokered runs receive broker responses.
  - **Native POSIX (`CappedTraceFifo` in `_trace_fifo.py`):** opens `<sandbox trace>.fifo` non-blocking read + held write end; reader thread saves the cap and drains the rest (5 s post-exit grace). Errors set `CappedTraceFifo.error` (stderr warning, never faking `traceCut`); read errors unlink the FIFO and watch `file_cap=(fifo, TRACE_DISK_LIMIT)`.
  - **Native Windows (or `mkfifo` failure):** writes directly to the trace file, guarded every 0.1 s by `_run_capped(file_cap=(path, TRACE_DISK_LIMIT))` (`TRACE_DISK_LIMIT` = 2 GiB -> `FileCapReached`), then truncates to `TRACE_BYTE_CAP + 1` after exit.
- **Termination & scrubbed env (`_proc.py`):** active children register in `_ACTIVE`. `main(argv=None)` installs `install_termination_handler()` so `SIGTERM`/`SIGHUP` kills active trees (`run_child`/`stop_child`) and exits `128 + signal` (`lucille.core.interrupt.Stopped`). On Ctrl+C, `_run`/`_run_capped` kill via `_abandon` (abandoning pipes held by surviving grandchildren) and `run_command_line` kills all `_ACTIVE` children across worker threads. `SENSITIVE_ENV_RE` / `scrubbed_env(**extra)` strip `TOKEN`, `SECRET`, `PASSWORD`, `PASSWD`, `API_KEY`, `PRIVATE_KEY`, `ACCESS_KEY`, `CREDENTIAL`, `RUNNER_*`, `LEGACYLENS_*` for MCP (`agent.py`) and oracle runner (`runner/jobs.py`) children.
- **Fixed test clock (`executor.py`):** `fixed_clock_env()` exports `COB_CURRENT_DATE` (precedence: exported `COB_CURRENT_DATE` > `LUCILLE_MOCK_CURRENT_DATE` (`real` = wall clock) > `DEFAULT_CURRENT_DATE = "2026/01/15 10:30:00.00"`). CICS, IMS (`ImsSession.clock = executor.fixed_now`), and DB2 all read the same instant via `executor.fixed_now(given, hour=...)`.

## Read-only status (`status.py`) & CLI mapping

`status.probe() -> ToolchainStatus` mirrors `ensure_toolchain()` with pure
reads only: Docker reports `daemon`, `image`, `container`, `cobc`, `selection`;
native reports `home` (`home_source`), `cc`, `cobc`, `selection`
(`container="native"`, `image=<home>`).

| Command | Toolchain interaction |
|---|---|
| `lu mock setup [--rebuild]` | Calls `ensure_toolchain(force_rebuild=args.rebuild)` then `cobc_version()`; prints `other_containers()` on Docker. |
| `setup --check` / `dashboard` / `doctor` | Read-only `status.probe()` only (see [../dashboard.md](../dashboard.md)). |
| `lu mock debug` | Long-lived `start_gdb_session(binary_path)` (`gdb` native or `docker exec -i ... gdb`). |
| `lu mock run` | Validates paths first, calls `ensure_toolchain()` before parsing/sandbox creation, writes `.cbl` with `newline="\n"`, then runs `compile_source` / `run_binary`. |

## See also

- [sandbox-and-runner.md](sandbox-and-runner.md) — `_HARDENING_FLAGS` threat model, `sandbox.py`, oracle runner, LE, and `_ebcdic.py`.
- [db2-emulator.md](db2-emulator.md) — `broker.py` integration with `run_binary(..., broker_handler=)` and DB2 emulator.
- [../coverage.md](../coverage.md) — `--coverage` and `run_gcov`.
- [../dashboard.md](../dashboard.md) — `status.probe()` consumers.
