---
type: Module
title: GnuCOBOL Runtime
description: The native backend (`auto`'s choice since 2026-11-20 wherever GnuCOBOL is found or downloadable) that runs GnuCOBOL on the host from a configured, downloaded or installed copy, and the opt-in lucille-cobc Docker container with its lifecycle, docker exec-based compile/run and sandbox model.
tags: [runtime, docker, gnucobol, native]
timestamp: 2026-12-15T15:30:00Z
---

# Overview

Since 2026-11-20 lu mock compiles and executes on the host by default,
through the **native backend** (see **Native toolchain** below): the
GnuCOBOL in `LUCILLE_MOCK_GNUCOBOL_HOME`, else a GnuCOBOL 3.2+ `cobc` on
PATH, else the pinned tree `lu mock setup` downloads (none is pinned yet,
so today a host GnuCOBOL 3.2+ or Docker). Docker had been the default since
2026-07-04 (the 2026-07-04 docker-toolchain design note (removed)); it was
swapped because Docker is the larger obstacle for most users, and the
native backend had been proven since 2026-10-25 by the VS Code extension.

`LUCILLE_MOCK_TOOLCHAIN=docker` selects the **Docker backend** this page
mostly describes: `cobc` and every compiled test binary live and execute
inside a single long-lived container, `lucille-cobc-<tag>` (one per image
tag, so per lucille version: #523). If the daemon is
unreachable, the CLI fails loudly and exits 1. CI's test jobs run the suite this way (exact gcov counts are pinned
against the image's gcc). Commands never import a backend directly: they
call `runtime/toolchain.py`'s `active()` and use the module it returns.

```
lu mock setup / lu mock run
   │
   ├─ ensure_toolchain()                 docker_toolchain.py
   │     docker daemon unreachable ───▶ DockerNotAvailableError (exit 1)
   │     image "lucille-gnucobol:<hash>" missing ───▶ docker build -t ... runtime/docker/
   │     container "lucille-cobc-<hash>" missing ───▶ docker run -d --name lucille-cobc-<hash>
   │                                              --init -v <toolchains>/work:/work ... sleep infinity
   │     container built from a stale image tag ───▶ docker rm -f + recreate
   │     container stopped ───▶ docker start lucille-cobc-<hash>
   │
   ├─ sandbox_dir_maybe_kept(root=WORK_ROOT, keep=...)   <toolchains>/work/lucille-mock-XXXX/
   │     instrumented .cbl written with newline="\n" (cobc runs Linux-side)
   │
   ├─ compile_source()   docker exec lucille-cobc-<hash> cobc -free -std=mvs -fno-arithmetic-osvs -x /work/<sb>/PROG.cbl -o /work/<sb>/PROG
   │
   └─ run_binary()       docker exec -w /work/<sb> lucille-cobc-<hash> timeout -k 5 30 /work/<sb>/PROG
                            stdout parsed by report/results.py, unchanged
```

# Why everything moved into the container

Before 2026-07-04 lu mock shelled out to a host-installed `cobc` and ran the
compiled binary directly on the host. Two chronic Windows failures forced the
move (the 2026-07-04 docker-toolchain design note (removed) §1):

1. **`COB_CONFIG_DIR` propagation** — Chocolatey-installed GnuCOBOL needs a
   user-scope env var; any shell that doesn't inherit it fails every compile
   with `configuration error: default.conf: No such file or directory`.
2. **Smart App Control / WDAC flake** — Windows intermittently refused to
   execute freshly compiled unsigned binaries (`WinError 4551`), failing
   roughly 1 in 3 full integration runs.

Both disappear once compilation *and* execution happen inside a Linux
container: the image bakes in a correctly configured `cobc`, and the binary
never touches the host's application-control policy. `runtime/gnucobol_bootstrap.py`
(choco/brew/apt install logic) was deleted outright, not kept as a fallback.

A **persistent container + `docker exec`** was chosen over a fresh `docker run`
per compile/run: `docker exec` costs ~100-300 ms per call, whereas a per-call
`docker run` costs ~1 s under Docker Desktop — a 19-test integration sweep
would otherwise spin up ~40 containers.

# Container lifecycle

`ensure_toolchain(force_rebuild: bool = False)` in
`src/lucille/mock/runtime/docker_toolchain.py` is idempotent and is called at the
start of **both** `lu mock setup` and every `lu mock run` (so a
container that died between runs is restarted automatically; `setup` is
therefore optional). `force_rebuild=True` is passed only by `lucille
mock setup --rebuild` — see **Forced rebuild** below. Nothing else in the CLI
mutates the toolchain: `dashboard` and `doctor` go through
`runtime/status.py`'s read-only `probe()` instead (see
[dashboard](dashboard.md)).

| Step | Check | Action if missing/stopped/stale |
|------|-------|---------------------------------|
| 1. Daemon | `docker info` (30s timeout) | non-zero exit -> `DockerNotAvailableError` with `_DAEMON_HINT` |
| 2. Image | `docker image inspect <IMAGE>` | build via `docker build -t <IMAGE> <package>/runtime/docker/` |
| 3. Container | one `docker inspect -f "{{.State.Running}} {{.Config.Image}}" <CONTAINER>` yields both running state and creating image | absent -> `_create_container()` (`docker run -d --name <CONTAINER> <hardening flags> -v <WORK_ROOT>:/work <IMAGE> sleep infinity`); **created from a different image tag** -> `docker rm -f` then `_create_container()` (a stale container would otherwise defeat the content-hash tag forever); present-but-stopped -> `docker start <CONTAINER>` |

`<hardening flags>` is `_HARDENING_FLAGS` — see the **Threat model** section
below. `_image_tag()` hashes the Dockerfile content *and* `_HARDENING_FLAGS`
together (fixed 2026-08-10, audit finding F2 — previously only the Dockerfile
fed `IMAGE`, so an edit to the flags alone left a running container's
hardening silently stale): editing either one changes `IMAGE`, and with it
`CONTAINER` (#523), so step 3 finds no container under the new name and
creates one with the current flags. No manual "bump the Dockerfile" step is needed for a flags-only change.

## Forced rebuild (`setup --rebuild`)

`force_rebuild=True` makes step 2 run `docker build` unconditionally, and
then — since 2026-09-15 — also `docker rm -f <CONTAINER>` before step 3.
The removal is not belt-and-braces: `docker build -t IMAGE` re-tags the
**same content-hash tag** onto the newly built image ID, so step 3's
stale-image check (which compares tag strings, not image IDs) sees no
difference and keeps the container created from the *old* image. Without
the removal, `--rebuild` rebuilt the image and every subsequent compile
still ran in exactly the toolchain the user asked to replace. An `rm -f`
that fails for any reason other than *"no such container"* raises
`DockerNotAvailableError` naming both the image and the container, rather
than silently continuing into the same stale state.

Note the asymmetry with the ordinary stale path below: there the tag
really did change, so comparing tags is sufficient; only a forced rebuild
can produce a new image under an unchanged tag.

`_create_container()` also absorbs the concurrent-first-run race: if
`docker run --name` fails with *"name already in use"* (another invocation
won the race between our inspect and run), it re-inspects and adopts the
winner's container — starting it if it exists but is stopped — instead of
raising. Docker takes the name before the winner's container can be
inspected, so the loser inspects up to `_RACE_INSPECTS` (10) times,
`_RACE_INSPECT_DELAY` (0.5 s) apart (2026-11-27: one inspect lost a
worker's session when eight xdist workers first started after a tag
change). Adoption itself is `_adopt_race_winner()`. If no container
appears at all, the winner's own create failed after reserving the name,
which frees it again: the loser runs `docker run` once more, and raises
only if that second attempt fails too. The recreate that replaces a
stale-image winner gets no such rerun, so a lost race costs at most three
`docker run`s. Any other `docker run` failure still raises
`DockerNotAvailableError`.

The stale-image path (step 3's `docker rm -f` + recreate) has the mirror
-image race: two invocations can both see the same stale tag and both try
to remove it. The winner's `rm -f` succeeds; the loser's then fails
against an already-gone container with stderr containing *"No such
container"* — not a real failure, just evidence the winner got there
first. Fixed 2026-08-10 (audit finding F9) to fall through to
`_create_container()` in that case instead of raising
`DockerNotAvailableError`, same treatment as the "already in use" race
above, just on the removal side of the sequence rather than the creation
side.

**One container per tag (issue #523).** `CONTAINER` is `lucille-cobc-<tag>`,
the tag `IMAGE` carries. Every version used to share `lucille-cobc`, and every
`lu mock run` calls `ensure_toolchain()`: two versions on one machine
whose tags differed (two worktrees, an installed tool beside a dev
checkout) each saw the other's container as stale and `docker rm -f`ed it
while its `docker exec` calls were in flight. The killed binaries exited
137 with nothing on stderr, which read as a crash of the program under
test. The xdist workers of one run did the same to each other after a tag
change ("removal of container lucille-cobc is already in progress"). Now a
tag change just creates a container under the new name, the workers race
only on `docker run --name` (the "already in use" adoption above), and the
step-3 stale-image path is left for a container under this version's name
made from another image. No version removes another's container; `lucille
mock setup` names them (`other_containers()`: `docker ps -a`, names
`lucille-cobc` or `lucille-cobc-<8 hex>` other than `CONTAINER`) with the
`docker rm -f <name>` to remove one once no run of that version is going.
On a shared daemon those may be another user's or checkout's, which the
message says.

Constants (asserted by unit tests, must not drift in shape):

| Name | Value |
|------|-------|
| `IMAGE` | `lucille-gnucobol:<8-char sha256 of docker/Dockerfile content + _HARDENING_FLAGS>` — computed by `_image_tag()` at import, so editing *either* the Dockerfile *or* the hardening flags changes the tag, the image-inspect misses, a rebuild happens, **and** step 3 recreates the container from the new image |
| `CONTAINER` | `lucille-cobc-<tag>`, the tag `IMAGE` carries (#523) |
| `WORK_ROOT` | `toolchains_dir() / "work"` (`<toolchains>/work`, from `lucille.mock._state`) |

The `docker build` context is resolved as `Path(__file__).resolve().parent /
"docker"` (`src/lucille/mock/runtime/docker/`, bundled *inside* the package, not
repo-root `docker/mock/`) so the build context ships in the wheel and is found
under any install mode — editable sibling checkout or a real `uv tool
install` with no repo checkout present at all. Prior to 2026-07-09 the
Dockerfile lived at repo-root `docker/mock/` and was resolved via
`parents[2]`, which broke `uv tool install` (FileNotFoundError on
`lu mock setup`) because setuptools never packaged anything outside
`src/lucille/mock/`.

`_docker(*args, timeout=600)` is the sole subprocess wrapper: any `OSError` or
`subprocess.TimeoutExpired` from the docker CLI itself (not the workload inside
it) becomes `DockerNotAvailableError` with the actionable `_DAEMON_HINT`
message ("Start Docker Desktop ... and re-run").

# Image

`src/lucille/mock/runtime/docker/Dockerfile`: `FROM debian:trixie-slim`, `apt-get install -y
--no-install-recommends gnucobol` (GnuCOBOL 3.2, same major version as the
former local toolchain), `WORKDIR /work`. No entrypoint — the container is
started with `sleep infinity` and driven entirely via `docker exec`.
`--init` (one of `_HARDENING_FLAGS`) makes Docker's init PID 1, with
`sleep` its child: in a PID namespace PID 1 inherits every orphan and is the
only process that can reap it, and `sleep` never calls `wait()`. Before it
(issue #519), every process `timeout -k` killed and every orphan a binary
left behind stayed a zombie for the container's life, each holding one of
the `--pids-limit` slots: three killed runs left three zombies and took
`pids.current` from 3 to 6. With `--init` they are reaped at once.

# Threat model

lu mock compiles and **runs untrusted COBOL**. A hostile `.cbl` — or a
`MOCK` body, which the splicer injects into the program *verbatim* — can reach
`CALL "SYSTEM"` (GnuCOBOL supports it) and execute arbitrary shell inside the
container. Docker gives no host escape here, but an unhardened container still
lets that shell exfiltrate data over the network, fork-bomb, exhaust host
memory, or tamper with other concurrent runs' sandboxes under the shared
`/work` mount.

`_create_container()` therefore launches with `_HARDENING_FLAGS`
(`src/lucille/mock/runtime/docker_toolchain.py`):

| Flag | Purpose |
|------|---------|
| `--network none` | no outbound network — blocks exfiltration and callbacks |
| `--pids-limit <PIDS_LIMIT>` (512) | fork-bomb ceiling |
| `--memory <MEMORY_LIMIT>` / `--memory-swap <MEMORY_LIMIT>` (1g / 1g) | memory ceiling; swap pinned to the same value so the limit actually bites |
| `--cap-drop ALL` + `--cap-add DAC_OVERRIDE` | drop every Linux capability except the one root needs to read/write the bind mount (see below) |
| `--security-opt no-new-privileges` | setuid binaries cannot escalate |
| `--init` | Docker's init is PID 1 and reaps orphans, so killed runs cannot fill the pids ceiling with zombies (issue #519, see **Image**) |

`DAC_OVERRIDE` is added back deliberately: sandboxes are created host-side by
`tempfile.mkdtemp` (mode `0700`, owned by the host uid) and bind-mounted in, so
container-root reads the `.cbl` and writes the compiled binary through the mount
purely via `CAP_DAC_OVERRIDE` (root's bypass of file-permission bits).
`--cap-drop ALL` alone strips it and `cobc` fails with `Permission denied` on
the host-owned source. `DAC_OVERRIDE` only bypasses DAC checks on the
already-isolated `/work` mount; the caps that matter for container escape
(`SYS_ADMIN`, `NET_RAW`, `SETUID`/`SETGID`, `MKNOD`, …) stay dropped.

Image **build** still has network (it's a separate `docker build`, not the
container run); only the long-lived container is network-isolated, which is
fine because `cobc` and the compiled binaries never need the network.

**Why still root, not a non-root `USER`.** The bind-mounted work root is owned
by the host user, whose uid is not portable across machines and is absent on
the Windows Docker Desktop host lu mock explicitly targets. A fixed non-root
uid in the image would fail to write the compiled binary into `/work` on hosts
where the uids don't line up. Root is instead *neutralized* by the flags above
(no capabilities, no privilege escalation, no network, bounded pids/memory).

**Residual risk.** Within a single run the workload can still consume up to the
pids/memory ceilings and read/write any sandbox under `/work` (all runs share
one mount). Per-run mount isolation and a non-root uid strategy that survives
the Windows bind mount are the remaining hardening steps, not yet done.

Tuning: `PIDS_LIMIT` and `MEMORY_LIMIT` are module-level constants. Changing
either, or any of `_HARDENING_FLAGS`, changes `IMAGE` automatically
(`_image_tag()` hashes the flags alongside the Dockerfile content — see
above) and step 3 rm+recreates the container on the next `ensure_toolchain()`
call; no manual Dockerfile edit is needed to force that.

# Host <-> container filesystem boundary

The bind mount `WORK_ROOT (<toolchains>/work, lucille.core.state, #66; folded into the image tag, so a moved work root recreates the container) -> /work` is established **once**,
at container creation. This is the only path the container can see — it is not
re-mounted per run. Consequences:

- Every sandbox must be created under `WORK_ROOT` via
  `sandbox_dir(root=docker_toolchain.WORK_ROOT)` (see `runtime/sandbox.py`
  and [splicer](splicer.md) for how the instrumented `.cbl` is produced before
  being written into the sandbox). A temp dir created elsewhere on the host
  (e.g. plain `tempfile.mkdtemp()` with no root) would be invisible to
  `docker exec` and every compile/run would fail.
- `to_container_path(host_path, work_root=WORK_ROOT) -> str` is the one pure,
  Docker-free function that maps a host path to its container path
  (`work_root/X/Y` -> `/work/X/Y`, POSIX separators via `Path.as_posix()`
  regardless of host OS). Paths outside `work_root` raise `ValueError` — this
  is treated as a programming error, not a runtime condition to recover from.
- Instrumented COBOL source must be written with `newline="\n"` — `cobc` runs
  Linux-side inside the container and CRLF line endings from a Windows host
  are not translated across the bind mount.
- Compiled binaries are **Linux ELF** with no suffix (`source_path.with_suffix("")`).
  They are transient test artifacts that only ever execute inside the
  container; the old `platform.system()`-based `.exe` suffix logic is gone
  entirely.

# Compile and run

`compile_source(source_path: Path) -> CompileResult`:
- Maps source and binary paths to container paths via `to_container_path`.
- Runs `docker exec <CONTAINER> timeout -k 5 585 cobc -free -std=mvs -fno-arithmetic-osvs -x <container_source> -o <container_binary>`
  (fixed 2026-08-10, audit finding F1 — previously unwrapped: a `cobc`
  invocation that hung inside the shared container had no container-side
  bound at all and outlived even the host's own 600s `subprocess.run`
  timeout, leaking an orphaned process into a container every other run
  also uses). The container-side ceiling (585s) stays under the host-side
  `subprocess.run(timeout=600)` guard, same `-k 5` SIGKILL-escalation
  pattern as `run_binary` below.
- `-std=mvs` is required because GnuCOBOL's default dialect doesn't
  implement the IBM compiler-directing statements (`EJECT`,
  `SKIP1`/`SKIP2`/`SKIP3`) that real z/OS mainframe sources use between
  paragraphs/sections — those otherwise fail to compile even though
  lu cobol itself already treats them as no-ops.
- `mainframe_signs=True` (both backends; `lu mock run --signs mainframe`)
  adds `MAINFRAME_SIGN_FLAG`, `-fsign=EBCDIC`: a signed DISPLAY field keeps
  its sign as z/OS does once a file is transcoded to ASCII (`{`, A to I for a
  positive last digit, `}`, J to R for a negative one; `+12.34` in
  `S9(3)V99` is `0123D`), read and written. Without it GnuCOBOL uses its own
  ASCII form (a plain digit, `p` to `y`), and reads the mainframe's
  characters as other numbers. Checked on GnuCOBOL 3.2. `run` passes the
  argument only when asked, so a toolchain stand-in with the earlier
  signature still works. DISPLAY of a signed item prints a separate sign in
  both modes, so recorded values and EXPECTs do not change.
- `-fno-arithmetic-osvs` undoes one setting `-std=mvs` brings with it.
  GnuCOBOL 3.2's OS/VS intermediate-result emulation is wrong:
  `COMPUTE X = P * (1 - D)` (and `P * (1 + D)`, `(1 - D) * P`,
  `P * (ONE - D)`) gives 0 whenever `D` is zero. Found 2026-10-25 from
  PREMCALC's 18 false failures; a differential run of 2,283 random `+ - *`
  COMPUTEs had 393 wrong with the setting on and none with it off, and
  divisions came out the same either way. Enterprise COBOL does not use
  the OS/VS rules, so nothing is lost. Pinned by
  `tests/mock/integration/test_osvs_arithmetic.py`.
- Success requires **both** `returncode == 0` **and** `binary_path.exists()`
  on the host side — a zero exit with no binary materializing (e.g. a stale
  mount) is treated as failure, not a phantom success.
- `OSError` (docker CLI vanished mid-call) and `subprocess.TimeoutExpired`
  (600s) are both caught and turned into a failed `CompileResult` with an
  explanatory `stderr`, never an unhandled exception.

`run_gcov(source_path: Path) -> GcovResult` is wrapped the same way (`timeout
-k 5 50`, fixed alongside F1 for the identical orphaned-process risk).

`run_binary(binary_path: Path, timeout_seconds: int = 30, trace_path: Path | None = None) -> ExecutionResult`:
- Runs `docker exec -w <container_dir> <CONTAINER> timeout -k 5 <timeout_seconds> <container_binary>`
  — working directory is set to the binary's own sandbox dir inside the
  container. `-k 5` escalates to SIGKILL five seconds after the SIGTERM,
  so a binary that ignores SIGTERM cannot keep burning CPU as an orphan
  inside the persistent container.
- Drops libxml2's own `Warning: program compiled against libxml N using
  older M` line from the binary's stderr (`_LIBXML_VERSION_WARNING_RE`):
  the Debian image's GnuCOBOL build prints it on every run and it is
  harmless (2026-10-24). `compile_source` drops it from cobc's stderr
  too (2026-10-25).
- **Output is captured as bytes**, then decoded UTF-8 with
  `errors="replace"` and no newline translation (2026-09-30, bug hunt round
  11). `text=True` decoded strictly, so one DISPLAY of a non-UTF-8 byte
  (HIGH-VALUES, a COMP field) raised `UnicodeDecodeError` out of the whole
  run, and its universal newlines turned a lone CR inside a DISPLAYed value
  into LF, splitting a `__LUCILLE__` marker before `parse_stdout`'s
  LF-only split saw it. All remaining `text=True` subprocess reads and
  `.gcov` file reads in `src/lucille/mock/runtime/_proc.py`,
  `src/lucille/mock/runtime/native_toolchain.py`, and
  `src/lucille/mock/runtime/docker_toolchain.py` also pass
  `errors="replace"` (2026-12-14) so non-UTF-8 compiler/gcov bytes degrade
  gracefully instead of crashing.
- **Two layered timeouts**: coreutils `timeout` enforces the limit
  container-side and exits `124` on expiry (`TIMEOUT_EXIT_CODE`, defined in
  `runtime/executor.py` and shared with the report layer's `parse_stdout`);
  the host-side `subprocess.run(..., timeout=timeout_seconds + 15)` is a wider
  belt-and-suspenders guard against `docker exec` itself (not the workload)
  hanging — e.g. a wedged Docker daemon.
- On container-side timeout, `stderr` is annotated with a domain-specific
  hint: *"a mocked CALL may have removed a loop's terminating condition,
  producing an infinite loop"* — this is the most common real-world cause in
  this codebase (a mock body that never sets the EOF flag a `PERFORM UNTIL`
  depends on). The CLI's `run` prints `executed.stderr` (so this hint
  actually reaches users) and frames exit 124 as a timeout rather than a
  generic crash — see [cli](cli.md).
- **A traced run writes its trace inside the container, capped**
  (2026-11-26). With `trace_path`, `COB_TRACE_FILE` is a FIFO,
  `/tmp/<sandbox>-<name>`, in the container's own file system, and the
  command is `sh -c _TRACED_RUN sh <fifo> <sandbox trace> <cap> timeout -k
  5 ...`. The script keeps the first `TRACE_BYTE_CAP + 1` bytes read from
  the FIFO in a scratch file and drains the rest to `/dev/null` (a closed
  pipe would SIGPIPE a looping case before its timeout), copies the kept
  bytes into the bind-mounted sandbox once the binary is done (also after
  a timeout; no trace, no file), removes its files and exits with the
  binary's status. GnuCOBOL writes the trace a line at a time, and through
  the bind mount every line crossed Docker Desktop's host file share: NIST
  IX106A's 36 MB `--branch-coverage` trace took 210 s that way against
  2.4 s through `/tmp`, so its tests job (which always asks for branch
  coverage) ran past the 30 s timeout on Windows. Through `/tmp` a looping
  case writes about 47 MB/s, so without the cap a `--timeout 90` run wrote
  4 GB, outlasted the host guard in the copy and needed 7 GB to read back;
  capped as it is written, no disk fills and the copy takes seconds. A
  traced run's host guard adds `_TRACE_COPY_SECONDS` (30) for the copy.
  The binary runs as a background job the script `wait`s for, inside a
  group whose stderr is `/dev/null` (its own goes to fd 3 -> stderr):
  dash prints "Segmentation fault" / "Killed" for a foreground job a
  signal killed whatever the redirection, which a direct `timeout` never
  did. Because POSIX non-interactive `sh` redirects a background job's stdin
  to `/dev/null`, `_TRACED_RUN` saves the shell's stdin on fd 5 (`exec 5<&0`)
  and passes `<&5` to `"$@"` (closing `5<&-` in the background FIFO reader,
  child, and parent shell after `wait $!`) so traced brokered runs
  (`docker exec -i` with `--trace` and `USE REAL SQL`/CICS/IMS) deliver
  broker responses to the binary instead of hitting immediate EOF (2026-12-14).
  The scratch name carries the sandbox's because one container
  serves every run at once.
- On host-side hang (`subprocess.TimeoutExpired`), exit code is coerced to the
  same `TIMEOUT_EXIT_CODE = 124` so downstream consumers never need to
  distinguish "container said timeout" from "docker exec itself hung".
- On docker CLI `OSError`, exit code is `NOT_FOUND_EXIT_CODE = 127`.
- `_coerce_output` in `executor.py` normalizes `subprocess.TimeoutExpired`'s
  `.stdout`/`.stderr` (which can be `None` or `bytes`) to `str`, so
  `ExecutionResult` fields stay `str` as documented and `report/results.py`'s
  `parse_stdout` never receives `None`.

`compile_source(..., extra_sources=())` (2026-11-01, USE REAL CALL):
further sources in the same sandbox, compiled into the same executable
(`cobc -x main.cbl real_X.cbl ...`) by both backends; `run` passes the
instrumented real programs only when a suite has some, so a monkeypatched
`compile_source` without the parameter keeps working. In both
`docker_toolchain.py` and `native_toolchain.py`, `_prepared` returns the
combined text of `source_path` and every `extra_sources` file so
`not_reserved_flags` inspects all compiled sources.

# What compiler.py / executor.py still hold

Both modules were reduced to shared types only — the local-subprocess
implementations that used to live there were deleted wholesale, not adapted:

| Module | Contents kept |
|--------|---------------|
| `runtime/compiler.py` | `CompileResult` dataclass: `success: bool`, `binary_path: Path \| None`, `stdout: str`, `stderr: str`, `returncode: int \| None` (cobc's exit status; 137 = SIGKILL, the container's OOM killer) |
| `runtime/executor.py` | `ExecutionResult` dataclass, `TIMEOUT_EXIT_CODE = 124`, `NOT_FOUND_EXIT_CODE = 127`, `_coerce_output()` |
| `runtime/status.py` | The read-only counterpart: `probe() -> ToolchainStatus` (four `Check` records — `daemon`, `image`, `container`, `cobc` — plus the `selection` check naming the backend and why; native: `home`, `cc`, `cobc`, `selection`) mirroring the lifecycle table above using pure reads only. Documented in [dashboard](dashboard.md), not here, because both its consumers (`dashboard`, `doctor`) live there. |

These shapes are a stable contract consumed by `cli/commands/` (run, debug, mutate) and
`report/results.py` — the Docker rewrite deliberately left them unchanged so
nothing downstream of compile/run needed to change.

# CLI mapping

| Command | Behavior |
|---------|----------|
| `lu mock setup [--rebuild]` | Calls `ensure_toolchain(force_rebuild=args.rebuild)` then `cobc_version()` (first line of in-container `cobc --version`). Prints `container lucille-cobc ready (<version>)` and exits 0, or prints the `DockerNotAvailableError` message and exits 1. Optional — `run` brings the container up on its own. `--rebuild` forces a fresh image build *and* container recreation (see **Forced rebuild** above). |
| `lu mock setup --check` / `lu mock dashboard` | Never call `ensure_toolchain()` at all — they report what it *would* find, via `runtime/status.py`'s `probe()`. See [dashboard](dashboard.md). |
| `lu mock debug` | Adds `start_gdb_session(binary_path)`: a long-lived `docker exec -i ... gdb` process the DAP adapter drives over stdin/stdout. Same container, same `/work` mount; see [cli](cli.md)'s `debug` section. |
| `lu mock run <program.cbl> --cut <file.cut>` | Validates that the program and .cut paths exist (cheap, clean per-file error), then calls `ensure_toolchain()` before any parsing or sandbox creation — a down daemon fails fast with just the actionable message, no wasted parse work, and a typo'd path never pays for an image build. Then creates a sandbox under `WORK_ROOT`, writes the instrumented source with `newline="\n"`, and calls `docker_toolchain.compile_source()` / `docker_toolchain.run_binary()`. The binary's stderr and exit code are surfaced: nonzero exit fails the run even if all case markers passed. |

`cobc_version()` itself runs `docker exec <CONTAINER> cobc --version` and
raises `DockerNotAvailableError` if that exec fails (e.g. container up but
`cobc` broken inside the image).

# Sandbox model

`runtime/sandbox.py` has two context managers. `sandbox_dir(root=None)`
yields a temp directory removed on exit (`shutil.rmtree(...,
ignore_errors=True)`). `sandbox_dir_maybe_kept(root, keep)` is what the
CLI's `run` actually uses: with `keep=True` the directory is **left on
disk** — `--keep-sandbox` keeps it unconditionally (and prints its path);
`--verbose` keeps it through the context so the instrumented-source path
printed on compile failure still exists, but `_cmd_run` removes it
afterwards when `--keep-sandbox` was not also given. A compile failure's
own `return 1` deliberately skips that removal (the path it just printed
must still resolve — that survival is itself covered by
`tests/mock/integration/test_cli.py`). What used to leak permanently was the
*next* phase: `run_binary`/`run_gcov` raising, which prints no path
pointing at the sandbox at all. That phase's removal now lives in its own
`try/finally` (fixed 2026-08-10, audit finding F10) instead of a bare
statement after the `with` block, which only ran on that phase's normal
completion.
So sandboxes are *not* always removed on exit. Their only Docker-specific
feature:
when `root` is given, the temp dir is created *under* that directory (creating
`root` first if missing) via `tempfile.mkdtemp(prefix="lucille-mock-", dir=root)`.
The Docker toolchain always calls it as `sandbox_dir(root=docker_toolchain.WORK_ROOT)`
— this is what makes the sandbox visible to `docker exec` at all; a sandbox
created with no `root` (system temp) would compile/run against a path the
container has never heard of and `to_container_path` would reject it.

# Gotchas

**Silent phantom-success trap:** `compile_source` treats
`returncode == 0 and binary_path.exists()` as the success condition, not
returncode alone. This exists specifically to guard against a stale or
half-mounted `/work` making `cobc` appear to succeed on the container side
while the host never sees the binary.

**CRLF corrupts compiles silently on Windows:** any code path that writes the
instrumented `.cbl` without `newline="\n"` will produce a source file with CRLF
line endings; GnuCOBOL inside the Linux container does not normalize these,
and `cobc -free` can misparse or fail in ways that look like ordinary syntax
errors rather than an encoding bug. Both the CLI's `_cmd_run` and the
integration fixtures write source with explicit `newline="\n"` for this reason.

**Two timeouts, same exit code:** a genuine in-container infinite loop and a
wedged `docker exec` call both surface as `exit_code == 124` to callers. The
`stderr` text is the only way to distinguish "your mocked CALL created an
infinite loop" from "the docker daemon may be wedged" — don't rely on exit
code alone when debugging a timeout report.

# See Also

- [splicer](splicer.md) — produces the instrumented `.cbl` source that gets
  written into the Docker sandbox and compiled.
- [cli](cli.md) — `setup`/`run` command wiring that drives `ensure_toolchain`,
  `compile_source`, and `run_binary`.
- [coverage](coverage.md) — `compile_source(..., coverage=True)` and `run_gcov`
  build on this module's existing Docker toolchain.
- [dashboard](dashboard.md) — `runtime/status.py`'s read-only `probe()`, the
  one place that inspects this toolchain without mutating it.


# Native toolchain

`src/lucille/mock/runtime/native_toolchain.py` has the same module-level interface
as `docker_toolchain.py` (`ensure_toolchain`, `compile_source`, `run_binary`,
`run_gcov`, `start_gdb_session`, `cobc_version`, `toolchain_failure`,
`container_identity`, `docker_failure_line`, `WORK_ROOT`, `CONTAINER`,
`ToolchainNotAvailableError`). `runtime/toolchain.py` picks one:

| `LUCILLE_MOCK_TOOLCHAIN` | Backend |
|-----------------------|---------|
| unset / `auto` | native whenever a GnuCOBOL is found or this lucille can download one for the platform, else Docker when a `docker` program is on PATH, else native so the error says what to install (2026-11-30; before, Docker). A `cobc` on PATH counts only if it is GnuCOBOL 3.2 or later. The downloaded (or downloadable) tree counts only with a C compiler on PATH (`COB_CC`, else `gcc`; Windows' tree carries its own): without one and with Docker there, `auto` is Docker (`toolchain._tree_selection`, reason `... but no C compiler is on PATH for it`), so a Docker user with no gcc is never moved onto a tree that cannot compile |
| `docker` | Docker, even with a GnuCOBOL home set |
| `native` | native; a `cobc` on PATH older than 3.2 is refused with an error naming its version (unless a home or downloaded tree is there) |

**Version gate (2026-11-20).** `native_toolchain.path_cobc()` runs `cobc
--version` on the PATH cobc (10 s timeout; never downloads). A successful
line is cached in `_VERSION_CACHE` by binary path, mtime and size, so it
runs once per process. A failure is remembered in `_VERSION_FAILURES`
for `_VERSION_FAILURE_TTL` (60 s) under the same key: a broken or hanging
cobc on PATH then costs one probe a minute instead of one per compile, run
and `decision()` (10 s each when it hangs), while a probe that timed out
once (an antivirus scanning a fresh cobc.exe) is retried soon, and a new
binary (another mtime or size) at once.
`_parse_version` is anchored on the product name, `(GnuCOBOL) X.Y[.Z[.W]]`
(or `(OpenCOBOL)`; Ubuntu prints four parts, `3.1.2.0`), so no other `X.Y`
on the line is taken; `_is_prerelease` flags a `-` suffix after the
numbers (`3.2-dev.0`, `3.2-rc1`, `3.2.0-dev`, `4.0-early-dev.0`); `+build`
metadata or punctuation is not a pre-release. It qualifies at
`MIN_PATH_VERSION = (3, 2)` or later **and** not a pre-release: 3.2 trunk
snapshots (common in old MinGW builds) predate much of what the gate is
for, and 4.0-early-dev is a separate unreleased branch. An older cobc
(Ubuntu's 3.1.2, 2.2), a pre-release, or one whose `--version` fails or
carries no version, is ignored:
under `auto` the machine stays on Docker unless this lucille can download its
own 3.2, so nobody who relied on the hardened container is silently moved
onto an older host compiler. Under an explicit `native` with nothing else
to run, `_missing_message()` names the cobc and its version and says to
upgrade it, set `LUCILLE_MOCK_GNUCOBOL_HOME`, or set
`LUCILLE_MOCK_TOOLCHAIN=docker`. `toolchain.decision()` returns the backend
with a one-line reason (`auto: cobc (GnuCOBOL) 3.2.0 at /usr/bin/cobc`,
`auto: no usable GnuCOBOL found; ignored cobc (GnuCOBOL)
3.1.2 at /usr/bin/cobc, older than GnuCOBOL 3.2`, `LUCILLE_MOCK_TOOLCHAIN=docker`);
`selected()` is its backend. `status.probe()` appends it to either
backend's checks as an always-`ok` `selection` check ("Toolchain"), which
is how `doctor` and the dashboard show the decision. The `HOME_ENV` tree is
not gated (it is an explicit choice), nor the downloaded tree (pinned 3.2).

**Trees to publish (2026-12-16).** Release `gnucobol-3.2-1` is to carry
the trees for `linux-x64`, `linux-arm64` and `win32-x64`. Not yet: the
release has not been built, so every `ASSETS` hash is still empty and
`RELEASE_PUBLISHED = False`, and nothing downloads. Once a commit pins the
hashes from the release's SHA256SUMS and sets `RELEASE_PUBLISHED = True`, on
those machines a
missing GnuCOBOL means `lu mock setup` (or the first compiling command)
downloads one: `gnucobol_download.download_hint()` is the instruction and
`setup_hint()` falls back to `install_guide.install_hint()` elsewhere
(macOS). `install_hint` itself stays per platform and pure (no import of
`gnucobol_download`, which would be an import cycle). The Linux tree's
`cobc`, `cobcrun` and `libcob` carry an `$ORIGIN` RUNPATH (`patchelf` in
`build-linux.sh`), so `<tree>/bin/cobc --help` works without the loader
path (the integration tests' coverage probe runs it bare);
`scripts/mock/gnucobol/smoke-test.sh` compiles and runs a packed-decimal,
indexed-file program with `--coverage` from a copy of the tree before
the workflow packs it.

**No GnuCOBOL: say what to install (2026-11-30).** Before the trees were
published, lucille downloaded nothing. `runtime/install_guide.py` holds the
one instruction per platform (`install_hint()`): Windows, SuperBOL's
"GnuCOBOL 4.0 All-in-One for Windows" (`WINDOWS_AIO_URL`, one .msi with
GnuCOBOL 4.0, MinGW gcc and gdb, no gcov; `cobc --version` says `4.0+svn`,
which the gate accepts as it has no `-` suffix); macOS, `brew install
gnucobol`; Linux, the distribution's 3.2 package or a build from source
(`docs/mock/install-gnucobol.md`). `_missing_message()`,
`gnucobol_download.unsupported_reason()` and, through `setup_hint()`,
`docker_toolchain._DAEMON_HINT` and doctor's `Docker daemon` fix line use it. Under `auto` with no
GnuCOBOL, `decision()` picks Docker only when a `docker` program is on
PATH; otherwise native, so the error is the install instruction and not
"Docker is required". On Windows `native_toolchain._installer_home()`
looks in the installer's folders (`%LOCALAPPDATA%\Programs\GnuCOBOL*`,
then `GnuCOBOL*` under Program Files; highest numeric version first) when no
qualifying cobc is on PATH, because a terminal open during the install keeps
its old PATH (or may still point at an older cobc); `home_source` then says
`installed, not on PATH in this terminal`. The Program Files location is a
guess: only the per-user folder was seen.

"Can download" means `gnucobol_download.asset()` is not None: a tree with a
pinned hash exists for this platform. So a lucille whose `ASSETS` hashes are
still empty (before the release is cut) never points at a download that cannot
succeed: under `auto` it uses Docker when a `docker` program is on PATH and
otherwise picks native so the error carries `install_guide`'s instruction.
With `native` forced and no GnuCOBOL, the backend fails loudly with that
install instruction (and notes Docker / `LUCILLE_MOCK_GNUCOBOL_HOME` as
alternatives). `RELEASE_PUBLISHED = True`, set in the commit that pins a
release's hashes, makes a test fail on any empty hash.
Downloading needs Python 3.11.4+ (tarfile's `data` filter); on older 3.11
`install` refuses with a `DownloadError` instead of unpacking unchecked. Any other value raises `ToolchainNotAvailableError`. Both backends raise
that one class (`DockerNotAvailableError` is the same object), so every
`except` keeps working.

**Where the GnuCOBOL comes from** (`gnucobol_home()`, read-only):

1. `LUCILLE_MOCK_GNUCOBOL_HOME`, a tree (the VS Code extension's).
2. The prefix of a GnuCOBOL 3.2+ `cobc` on PATH (`<prefix>/bin/cobc`,
   symlinks resolved): Homebrew on macOS, which has no tree, a distribution
   package or a hand build. An older one is skipped (version gate above).
3. The tree `runtime/gnucobol_download.py` installed in
   `<toolchains>/gnucobol/<RELEASE_TAG>/gnucobol` (`lu cache info` shows `<toolchains>`): GnuCOBOL 3.2 for
   `linux-x64` and `linux-arm64` (built from source in Debian 11, glibc
   2.31+, about 2.3 MB) and `win32-x64` (the Chocolatey MinGW build above,
   gcc included; it runs on every 64-bit Windows). `ASSETS` is keyed by
   `platform_key()` (`<os>-<arch>`: `win32`/`darwin`/`linux`,
   `x64`/`arm64`), so a macOS build is one more entry. Each asset's SHA-256 is pinned in `ASSETS`; an
   empty pin means "not downloadable" and a mismatch is refused, so the
   pin, not the release page, is the trust anchor. The archive is unpacked
   with tarfile's `data` filter next to the final folder and moved into
   place last (see **Installing safely** below). `.github/workflows/gnucobol-trees.yml` builds the trees from
   `scripts/mock/gnucobol/` (ported from the extension) onto a
   `gnucobol-<version>-<build>` release; a new build means a new tag and
   new pins, never a re-run of a pinned tag (the Linux build is not
   bit-reproducible). The workflow enforces it: SHA256SUMS is uploaded
   last, on its own, and a run against a release that already has it
   fails before uploading anything.

The user's own cobc (2) wins over the downloaded tree (3), a 2026-11-20
reversal of the first order: installing GnuCOBOL is a deliberate act, it is
the compiler the user's own `cobc -x` runs, and it means a working install
never costs a download, nor fails every run offline, behind a proxy
or on an air-gapped box because that download could not happen. A tree
downloaded before cobc was installed stays as the fallback if cobc is later
removed or downgraded. Someone who wants the pinned tree anyway points
`LUCILLE_MOCK_GNUCOBOL_HOME` at it.

`ensure_toolchain` calls `install()` first. It returns at once for (1) or a
qualifying (2), so nothing is downloaded while a GnuCOBOL 3.2+ is on PATH
(`--rebuild` then only logs `nothing to download`). Otherwise it downloads
(3) when this platform has a pinned tree and none is installed yet, logging
to stderr; `--rebuild` downloads again. A `DownloadError` becomes
`ToolchainNotAvailableError`, naming the too-old PATH cobc when there is
one. Then `check_toolchain()` checks it.
`toolchain_failure()` and `status.probe()` use `check_toolchain()` only and
never download, keeping the dashboard and `doctor` read-only. The probe's
`home` check says which of the three it found (`home_source`), the
`cobc` check its `--version` line, and the `selection` check why this
backend was chosen.

**Installing safely** (`gnucobol_download.install`, 2026-11-20). Two
processes can install at once (an editor and a terminal on first use,
`mutate --jobs`, CI shards sharing HOME) and `setup --rebuild` can run
while another command compiles. So `install`:

1. takes an exclusive OS lock on `<install_root>/.install.lock`
   (`msvcrt.locking` on Windows, `fcntl.flock` elsewhere; the OS drops it
   when the process dies, so there is no stale-lock handling; a test kills
   a holder subprocess to pin that). Only contention errnos mean "busy"
   (`_BUSY_ERRNOS`: EACCES/EAGAIN/EWOULDBLOCK, msvcrt's EDEADLOCK); any
   other (ENOLCK or EOPNOTSUPP on an NFS home without lockd) fails at once
   with a `DownloadError` saying the file system cannot lock and pointing
   at `LUCILLE_MOCK_GNUCOBOL_HOME`, instead of waiting out the timeout. The
   holder writes its pid to `.install.owner`; a waiter logs at once that it
   waits for that pid, the lock path, and that stopping a stuck holder
   frees it (when the holder is the waiter's own process, another thread
   of an MCP server or the dashboard, it says so and does not suggest
   stopping it), then `still waiting (Ns of Ts)` every 30 s, up to
   `LOCK_TIMEOUT` (15 min; a slow-line download plus unpack takes a few)
   before a `DownloadError`. A holder whose download trickles below about
   110 KB/s legitimately takes longer: its waiter then times out while it
   succeeds, and running the command again works (accepted; the download
   itself has only a per-socket-operation timeout). Releasing never raises, so a failed unlock
   cannot replace the install's own result;
2. recovers from a crash inside `_swap_in` (`_restore_aside`): with a
   `gnucobol/` that has no marker but carries `.lucille-verified` naming the
   pinned sha256 (a crash between the rename-in and the marker write) it
   writes the marker and drops the sentinel; otherwise, with no usable
   `gnucobol/` (none, or one lacking its marker or `bin/cobc`) but a
   `.old-*` holding `bin/cobc` (a crash between the two renames below, or
   a double fault while putting the old tree back) it sets the unusable
   one aside as `.stale-*`, marks, then moves the newest `.old-*` back
   (marker before that rename: a crash in between leaves a marker with no
   tree and the `.old-*` to restore next time, never a whole tree without
   a marker). So none of these downloads again, offline included, and a
   whole `.old-*` is never cleared (step 3) while no usable tree is in
   place. The `.stale-*` it set aside is deleted right after the restore
   (best effort): `install` returns the restored tree without reaching
   step 3. A sentinel next to a marker is only deleted.
   Then it re-checks `installed_home()`: a loser of the race returns the
   winner's tree without downloading, and `force` does too when the marker
   changed while it waited (someone else just rebuilt), but not when that
   change was this recovery, so `setup --rebuild` after a crash still
   rebuilds;
3. clears leftovers of crashed installs (`.download-*`, `.old-*`,
   `.stale-*`) through `_discard`, which renames an `.old-*` to `.stale-*`
   (one atomic rename) **before** any `rmtree`: a deletion interrupted by
   Ctrl-C, a crash or a file held open leaves a half-deleted `.stale-*`,
   never a half-deleted `.old-*` that step 2 would restore and trust;
4. downloads (`_fetch` refuses a body over `MAX_DOWNLOAD_BYTES`, 512 MiB,
   from its Content-Length or as it streams, so a replaced asset cannot
   fill the disk before the hash check), verifies the sha256 *before* unpacking, unpacks into a
   `.download-*` dir in the same folder, then `_swap_in`: renames the old
   tree aside, to `.old-<id>` when it was complete (so step 2 can restore
   it) or `.stale-<id>` when not (never restored); a rename happens or
   not (on Windows it fails while a cobc.exe or DLL in it is in use,
   leaving the old tree intact, where an `rmtree` could stop halfway).
   It writes `.lucille-verified` (the sha256) into the new tree before
   anything moves (so failing to write it, a full disk, leaves the old tree
   installed), renames the old tree aside and the new tree in (if that
   fails, `_put_back` rewrites the old marker and then moves the old tree
   back; when the marker cannot be written, or could not be read before
   the swap, a whole tree stays `.old-*` for step 2), writes the `gnucobol.complete` marker
   **last**, deletes `.lucille-verified` right after it, and deletes the
   aside copy best-effort through `_discard`.

The sentinel is trusted only on a tree with no marker: it means "a crash
stopped this verified install between the rename-in and the marker", not
"this tree was verified once". It can outlive that window: a crash between
the marker write and its deletion, an unlink blocked by an antivirus scan
or an indexer, or a tree installed between 95b189e and b717451 (which never
deleted it). Any sentinel next to a marker is therefore stale, and is
deleted (best effort, never fatal) by every install, under the lock:
`_restore_aside` does it, and so does the no-op return of `install` for a
tree in place (`_drop_stale_sentinel`), which `native_toolchain.install`
(so `lu mock setup` and every `ensure_toolchain`) always passes
through. That return takes the lock only when a sentinel is there, never
waits for it (a holder is installing, and drops it itself), and checks
the marker again once it holds it, so it can never delete the sentinel of
a tree a forced install has just moved in. `installed_home()`, which the
`doctor` and dashboard probe reach through `gnucobol_home()`, writes
nothing: it ignores the sentinel. A completed tree whose marker goes later (an
`rm -rf` or an Explorer delete stopped halfway, marker first, leaving
`bin/cobc` without `lib/`) thus carries no sentinel once any install
has seen it, so step 2 never adopts it, and it is set aside as
`.stale-*` (a whole `.old-*` beside it is restored instead) or downloaded
again. The one residual: an unlink that keeps failing on every install,
or a tree only ever probed (`doctor`, the dashboard) and never installed
over since b717451, followed by that half-delete.
`installed_home()` requires both the marker and `bin/cobc`, so a tree from
an interrupted swap or a half-deleted rebuild is never used. Every
`OSError` comes out as a `DownloadError`, which `native_toolchain.install`
turns into `ToolchainNotAvailableError`, so no raw traceback reaches the
user; an access-denied one (WinError 5, EACCES, EPERM) adds a hint to close
whatever uses that folder (a running `lu mock` command, a VS Code test
run, an antivirus scan). A compile running *without* the lock during a
POSIX `setup --rebuild` can still miss cobc for the milliseconds between
the two renames and fail that one compile. Tests pin the race, the swap failures, the marker, and hostile
archives (escaping or absolute symlinks, escaping hardlinks, absolute
member paths, and a bad hash proving extraction never starts).

**Relocation.** cobc and libcob bake absolute install paths in at build time.
`_env(home)` overrides every one from the tree's location: `COB_CONFIG_DIR`,
`COB_COPY_DIR`, `COB_CFLAGS` (`-I<home>/include`, which carries `gmp.h`),
`COB_LDFLAGS`, `COB_LIBS`, `COB_LIBRARY_PATH`, plus `PATH` and the loader
path (`LD_LIBRARY_PATH` / `DYLD_LIBRARY_PATH`; on Windows `PATH` covers
DLLs). A variable the user already exported wins (`setdefault`). A `cobc`
found on PATH outside Windows is *not* relocated (`_relocated`): an
installed package's baked paths are right, and overriding them breaks
Homebrew, whose `gmp.h` lives outside GnuCOBOL's prefix. Only the C
compiler check runs for it (no `default.conf` check).

**C compiler.** cobc translates to C and calls the system compiler. A Linux
or macOS tree does not carry one: `ensure_toolchain` reads `COB_CC` (env,
else `cobc --info`, cached per process) and fails with what to install when
it is not on `PATH`. `COB_CC` may carry flags and may be a path with spaces,
quoted or not (the Windows installers set an unquoted
`...\GnuCOBOL 4.0\mingw64\bin\gcc.exe`, which cobc runs as it is):
`_compiler_program` takes the shortest leading part that names a program. A Windows tree is expected to be a MinGW build with gcc
in `bin/`. gcov (`LUCILLE_MOCK_GCOV`, default `gcov`) and gdb are resolved to a
full path on the child environment's `PATH` (`_resolve`) before they are
spawned: Windows' CreateProcess looks a bare name up on the *parent's* `PATH`
and ignores `env=`, so the tree's own `gcov.exe` / `gdb.exe` were not found
(`[WinError 2]`). cobc is always spawned by full path.

**No current-folder lookup.** Every program lookup here (`_path_home`'s
`cobc`, the C compiler check, `_resolve`, `runner/logs.py`'s
`_cobc_version`) goes through `lucille.core.paths.find_executable`, never
`shutil.which`: on Windows `shutil.which` searches the current folder before
`PATH`, even with `path=`, so a `cobc.cmd` or `gcov.cmd` in the project
`lu mock` runs from would run. A gcov that is not found is a failed
`run_gcov` ("gcov is not on PATH"), not a bare `gcov` spawn, which
CreateProcess would also look up in the current folder.

**git, docker and taskkill by absolute path (#482).** The other programs
lu mock starts are spawned by full path too: `docker_toolchain._docker_program`
(every `docker` command: `_docker`, compile, run, gcov, gdb) and git in
`project/affected.py` and `jobstream/app_diff.py` (`_git_program`) through
`find_executable` (git with its working folder excluded), `taskkill` from
System32 (`lucille.core.paths.windows_system_program`). A bare name handed to
`subprocess` is looked up in the current folder (CreateProcess on Windows)
and in `.`, empty or relative PATH entries everywhere, so a `git.exe` or
`docker.exe` in the checkout would run. Not found is what a missing program
already was for each caller: `affected` gets None, `app_diff` a
FileNotFoundError, `_docker` and `start_gdb_session` raise
DockerNotAvailableError, compile / run / gcov return a failed result ("docker
is not on PATH").

**Windows tree.** Verified 2026-10-25 with the build the Chocolatey
`gnucobol` package (3.2.0.20240515) downloads: Arnold Trembley's 32-bit MinGW
GC32-BDB (gcc 9.2, gcov, gdb, BDB, GMP, cJSON; no libxml2). It keeps
`config/`, `copy/`, `extras/` at the root (no `share/`); `_tree_dir` finds
both layouts. Smart App Control did not block compiled binaries there.

**Behaviour kept from the container.** Same cobc flags (`-free -std=mvs
-fno-arithmetic-osvs`, `--coverage`, `-ftraceall`, `-g`; until 2026-11-29 the
native compile left `-fno-arithmetic-osvs` out, so `P * (1 - D)` with `D` zero
gave 0 there and `test_osvs_arithmetic` failed on a native compiler); the compiler runs from the sandbox
directory (gcov bakes the `.gcno` path in from the compiler's CWD) with
`TMPDIR` pointed at the sandbox; timeouts exit 124 and kill the binary's
whole **process group** (`start_new_session`, `killpg`; `taskkill /T` on
Windows) the way `timeout -k` does in the container; a signal death is
reported as `128 + signal` (so the SIGKILL check in `mutate` still reads 137).
`container_identity()` is always None (no restarts to detect).

**Child environment (2026-12-15).** `runtime/_proc.py` holds
`SENSITIVE_ENV_RE` and `scrubbed_env(**extra)`: the environment without
runner and service credentials (names with `TOKEN`, `SECRET`, `PASSWORD`,
`PASSWD`, `API_KEY`, `PRIVATE_KEY`, `ACCESS_KEY`, `CREDENTIAL`, or starting
`RUNNER_` / `LEGACYLENS_`). The MCP tools' children (`agent.py`) and the
runner's suite children (`runner/jobs.py`, which held the pattern before)
both use it.

**Bounded output capture (2026-11-05).** `run_binary` reads the binary's
pipes through `_run_capped` (`runtime/_proc.py`, shared by both toolchains
since 2026-11-09, with the child registry, `kill_tree` and the termination
handler), not `communicate`: stdout is kept as printed
up to `STDOUT_CAPTURE_BYTES` (64 MiB), then only its `__LUCILLE__` marker
lines, up to `MARKER_CAPTURE_BYTES` (16 MiB) more (`_CappedStdout`); stderr
up to `STDERR_CAPTURE_BYTES` (4 MiB). The bytes not kept are reported on
stderr (`_not_kept_note`). A case looping over a DISPLAY until the timeout
printed ~160 MB in 5 seconds and `communicate` held it several times over
(730 MB; about a GB of output by the default 30 s), enough to take the
runner image, which runs this backend, down. The Docker backend's
`run_binary` reads `docker exec` the same way (`_exec_binary`, 2026-11-05:
400 MB of output had peaked at 1.2 GB through `subprocess.run`).
The timeout also bounds the reads (#219): a child the binary left
running with its stdout (`CALL "SYSTEM" USING "cmd &"`) holds the pipes
open after the binary exits, so at the deadline the group is killed and
the case times out. On Windows such a child survives `taskkill /T` (its
parent is gone) and keeps running until it ends; the runner no longer
waits for it.

**Capped trace (#559).** A traced native run (`--trace`,
`--branch-coverage`) keeps `TRACE_BYTE_CAP + 1` bytes of its trace, as the
container's `_TRACED_RUN` does, so `read_trace` sees the cut and
`traceCut` is set (#520). Before, `COB_TRACE_FILE` was the sandbox file
itself: a case looping until its timeout wrote about 47 MB a second to
disk, of which the host reads 128 MiB. `run_binary` takes the trace
environment from `_trace_target(trace_path)`:
- **POSIX**: `COB_TRACE_FILE` is a FIFO, `<sandbox trace>.fifo`
  (`runtime/_trace_fifo.py`, `CappedTraceFifo`). A reader thread writes the
  first bytes to the sandbox trace and reads and drops the rest, so the
  binary never meets a closed pipe (SIGPIPE would end a looping case
  before its timeout) and the run ends as it would. The read end is opened
  first without blocking, then a write end the reader holds until the
  binary is done: neither open waits for the binary, and the reader meets
  end of file only once the binary's end is closed too (exit or kill), or
  5 s after for a writer that outlived it. No trace, no file; the FIFO is
  removed. A reader failure is never silent (`CappedTraceFifo.error`, and
  one more stderr line from `run_binary`): when the head cannot be written
  (a full disk, which may show only when the head is closed) the reader
  goes on draining, so the run is unchanged; when reading fails it removes
  the FIFO, then closes the read end, so the binary meets a closed pipe
  (or, not yet opened, writes a plain file that is removed after the run)
  instead of blocking on a full pipe, or on an open no reader answers,
  until its timeout. That plain file is why the FIFO path is watched with
  `file_cap=(fifo, TRACE_DISK_LIMIT)` too, as below. A failure does not
  set `traceCut` (that comes from the file's size alone); the stderr line
  says the trace kept may be incomplete.
- **Windows** (no FIFOs, or a file system where `mkfifo` fails): the trace
  goes to the file and the run goes on as on POSIX, so a
  `--branch-coverage` run without `--case` (the whole suite in one binary)
  still reports every case. Once the run is over (exit, timeout or kill)
  `_trace_target` cuts the file back to `TRACE_BYTE_CAP + 1` bytes, so
  `traceCut` is set as elsewhere. Meanwhile `_run_capped(file_cap=(path,
  TRACE_DISK_LIMIT))` looks at its size every 0.1 s (`_wait`): only at
  `TRACE_DISK_LIMIT` (2 GiB, a disk-safety limit about 45 s into a loop,
  past the default 30 s timeout) is the binary's tree killed and
  `FileCapReached` raised; `run_binary` then returns the binary's exit
  status with one more stderr line naming the limit. The worst case on
  disk during a run is about 1.4 GB per looping case at the 30 s timeout,
  so some 11 GB with eight cases at once (`-n 8`).

**Not kept.** The container's hardening (`_HARDENING_FLAGS`: no network,
pids/memory limits, dropped capabilities) has no equivalent: tests run as the
user on the host. Windows Smart App Control / WDAC, one of the two reasons for
going Docker-only, can still refuse freshly compiled binaries there.

**Coverage numbers move with the host gcc.** gcov's executable-line count
depends on the C compiler version: ACCTPRG's own lines were 97 under the
image's gcc 14 and 110 under gcc 13. The integration tests that pin exact
figures assert them only when the Docker backend is selected
(`tests/mock/integration/_docker.py`'s `pinned_coverage_toolchain()`). The image
itself is not frozen: `FROM debian:trixie-slim` is a moving tag, and a fresh
build (every CI run builds one) takes whatever trixie ships that day. On
2026-11-14 the same instrumented ACCTPRG source went from 86/97 to 98/109
own lines (DEPTIMSM 108/108 to 112/112) between two nightly builds; the pins
were moved. A long-cached local image can still report the old figures.

`runtime/status.py`'s `probe()` reports three checks for this backend
(`home`, `cc`, `cobc`; `container` is `"native"`, `image` the home path), so
the dashboard, `doctor` and `init`'s run gate work unchanged.

# Fixed test clock

Every test binary runs with `COB_CURRENT_DATE` set
(`runtime/executor.py` `fixed_clock_env()`, used by both toolchains'
`run_binary`): GnuCOBOL answers `FUNCTION CURRENT-DATE` and `ACCEPT ... FROM
DATE / DAY / TIME / DAY-OF-WEEK` with it. Default `2026/01/15 10:30:00.00`
(`DEFAULT_CURRENT_DATE`); `LUCILLE_MOCK_CURRENT_DATE` picks another instant,
`real` keeps the wall clock, and a `COB_CURRENT_DATE` already exported wins.
Without it a program that DISPLAYs or writes the date failed every recorded
expectation and every oracle compare.

The emulated CICS session (ASKTIME, FORMATTIME, the EIB), IMS session
(`ImsSession.clock = executor.fixed_now`), and DB2's `CURRENT DATE/TIME/TIMESTAMP`
read the same instant through `executor.fixed_now(given, hour=...)`: their own
`current_date` when given, else `COB_CURRENT_DATE`, else
`LUCILLE_MOCK_CURRENT_DATE`, else the default.
Before 2026-12-05 they answered 2026-01-01, so a CICS program that stamped a
record with FORMATTIME and showed it next to a `CURRENT-DATE` disagreed with
itself (found on CardDemo's bill payment).

# Children killed on termination

The native toolchain runs cobc and the test binary in their own sessions
(so a timeout kills the whole tree), which also means a signal to lu mock
never reaches them. `native_toolchain._ACTIVE` tracks the running children;
the real command line (`main(argv=None)`) installs
`install_termination_handler()`, so SIGTERM / SIGHUP kills their trees and
exits 128+signal (`lucille.core.interrupt.Stopped`). Ctrl+C never reaches
those sessions either: `_run` and `_run_capped` kill the child's tree on
`KeyboardInterrupt` / `SystemExit` before re-raising (`_run_capped` through
`_abandon`, shared with its timeout: readers still blocked by a surviving
grandchild get their pipes left to them, so the context exit cannot hang), and `run_command_line`
(with `prepare_process`) kills every child in `_ACTIVE` on Ctrl+C, since
the worker threads of parallel suites and `mutate --jobs` never see it
(2026-12-14; before, a looping test binary kept running after Ctrl+C, on
Windows too, where `CREATE_NEW_PROCESS_GROUP` keeps Ctrl+C from the
child). The oracle runner (`runner/jobs.py` `_stop`) stops a
timed-out suite with SIGTERM to its process group, waits
`TERMINATE_GRACE_SECONDS`, then SIGKILL. Before this, a timed-out HUGE01
suite left cobc and gcc running for 20 minutes with 9 GB of memory.

# The manifest's generate command

A suite with no `.cut` in a job pack names a `lu mock generate ...`
command; `runner/jobs._generate_args` passes on only what it whitelists:
`--scenarios happy|branches|all`, `--real-files` (`_GENERATE_SWITCHES`),
`--real PATH` (`_GENERATE_PATH_FLAGS`, the path checked to stay inside the
pack) and, since 2026-11-26, `--real-file FILE` (`_GENERATE_NAME_FLAGS`,
repeatable; an FD name, so no path check), which `lu mock dependencies`
prints. Anything else is a `JobPackError`.

# Oracle runner: what a pack may name

The runner (`runner/jobs.py`) runs packs the backend sends over the network,
so it treats the manifest as untrusted and keeps every write inside the
unpacked pack. In the Docker toolchain this is the only way out, since the
COBOL itself runs sandboxed.

* `src/lucille/mock/runner/client.py` defines the canonical `MAX_PACK_BYTES`
  (200 MiB) and streams pack downloads in 64 KiB chunks (`_read_response`):
  an oversized `Content-Length` is rejected before reading the body, chunked
  or lying responses abort as soon as cumulative bytes exceed the limit,
  premature EOF on `Content-Length` responses (remaining unread bytes in
  `response.length`) raises `RunnerClientError`, `HTTPError` error bodies are
  bounded to 2 KiB, and `http.client.HTTPException` converts to
  `RunnerClientError` (2026-12-14).
* `src/lucille/mock/runner/jobs.py` (`_run_step_timed`) opens binary pipes and
  drains child stdout and stderr concurrently on daemon threads into bounded
  `_TailBuffer` ring buffers capped at `MAX_LOG_CHARS`, using `read1` plus
  incremental UTF-8 (`errors="replace"`) and universal-newline decoding. This
  preserves exact `(stdout + stderr)[-MAX_LOG_CHARS:]` tail semantics and
  process-group timeout termination (`_stop`, which escalates `SIGKILL` to the
  process group even after `proc` itself exits so `SIGTERM`-ignoring
  grandchildren holding pipes are cleaned up) while bounding RAM and preventing
  stdout/stderr pipe deadlocks (2026-12-14).
* `extract_pack` refuses an entry that leaves the work folder, a symbolic
  link, or a pack over `MAX_PACK_BYTES`.
* Every path the manifest names (`program`, `cut`, `baseline`,
  `copybook_path`, `source_path`, `proclib_path`, a job's `jcl` / `data` /
  `expected`, and the paths in `generate`) goes through `_inside(pack, ...)`:
  an absolute path or one that resolves outside the pack is a `JobPackError`,
  reported as that suite's or job's `error` ("... leaves the pack: X").
* A suite's `entry` and a job's `name` are not paths: they name the result
  files under `.oracle-results/` (`E.json`, `E.report.json`,
  `E.coverage.json`, `job-NAME.json`), which the runner deletes and the
  `lu mock run` / `lu mock job` child then writes. `_result_name` takes
  only a plain file name (`[A-Za-z0-9@#$._-]+`, not `.` or `..`); anything
  else is the suite's or job's `error` ("entry is not a plain name: X",
  "job name is not a plain name: X") and nothing runs. `_result_file` also
  builds each result path through `_inside(results, ...)` as a second guard.
  Before #443 an `entry` of `../../victim` or an absolute path deleted and
  overwrote a `.json` file outside the pack, with no error on the suite.

# Unified COBOL<->Python runtime broker (2026-12-03, hardened 2026-12-14)

`src/lucille/mock/runtime/broker.py` provides a zero-dependency, cross-platform
line-framed IPC bridge over binary piped stdin/stdout (`Popen[bytes]`,
guaranteeing LF-only splitting on stdout so lone CR bytes in COBOL DISPLAY
output are preserved, and raw LF writes on stdin on every OS including
Windows): `__LUCILLE_REQ__|<seq>|<cat>|<key>|k=v...` ->
`__LUCILLE_RES__|<seq>|<status>|k=v...`, percent-escaping `%`, `|`, `=`, CR, LF.
Multi-part requests (`__LUCILLE_REQ_PART__|`, `__LUCILLE_REQ_END__|`) and
opt-in chunked responses (`__RES_CHUNK` request field ->
`__LUCILLE_RES_PART__|0000|<payload>` / `__LUCILLE_RES_LAST__|0000|<payload>`,
via `format_response_chunks` / `parse_response_chunks`, accounting for the
26-byte `_RES_FRAME_OVERHEAD` so every emitted line stays within
`min(chunk_size, _MAX_RES_CHUNK)` and stripping `__RES_CHUNK` before handlers)
lift fixed 4 KiB COBOL buffer limits while staying backward compatible with
single-line framing.

`RouterBrokerHandler` routes by `(category, key)` or `category` (returning `ERR`
for unhandled requests), `RecordingBrokerHandler` captures every request/response
as `RecordedEvent` JSON (`write_json` / `load_recording`) with strictly monotonic
`seq` and optional `pass_id`, and `ReplayBrokerHandler` replays recorded events
per `(category, key)` using `collections.deque.popleft()` (O(1)).
`run_brokered_process` registers the child in `_proc._ACTIVE` (using shared
`_proc._session_kwargs()` for Windows `CREATE_NEW_PROCESS_GROUP` vs POSIX
`start_new_session=True`), handles broker request lines > 64 KiB up to
`MAX_REQUEST_BYTES` (4 MiB) without truncation or stdout tail leak (draining
non-request lines > 64 KiB in bounded 64 KiB chunks), drains `proc.stdout` on
`BrokenPipeError`/`OSError` before `proc.wait()` to avoid deadlocks, and keeps
stdout/stderr within `_proc`'s caps plus `file_cap` (`_watch_file_cap`). A
handler that raises kills and reaps the child before the error leaves. Both
`native_toolchain.run_binary(..., broker_handler=)` (via `_finalize_brokered`)
and `docker_toolchain.run_binary(..., broker_handler=)` (via `_finalize_execution`)
apply the same post-processing as non-brokered runs: `_LIBXML_VERSION_WARNING_RE`
stripping, exit-124 timeout hints, and `_shell_exit()` normalization on native.


## USE REAL SQL: VARCHAR and empty INSERT (2026-12-07)

A host variable that is a group of two level-49 items (a binary length, then
the text) is a VARCHAR (`DataLayout.varchars`): the broker sends the text up
to its length and receives the length into the first item and the text into
the second (`__VARCHAR` names them; the handler adds `NAME#L`). An
`INSERT ... SELECT` inserting no rows sets SQLCODE +100, as DB2 does.
`--record-expectations` replaces a stub it can never record (an address,
a P-scaled number, bytes that are not UTF-8 text, as packed or binary data
print) with `*> NOT RECORDABLE NAME -- reason` and no longer asks for
another recording run for it; a value with control bytes (LOW-VALUES in a
field not yet filled) leaves the stub to be recorded by a later run, except
LOW-VALUES throughout an `X`/`A`/`N`/`G` item, recorded as `TO BE
LOW-VALUES` (2026-12-16).

# Compiled-binary cache (2026-12-03, v2 2026-12-14)

`src/lucille/mock/runtime/binary_cache.py` (`CACHE_SCHEMA_VERSION = "2"`)
caches compiled host-native and Docker-container binaries under
`_state.binaries_cache_dir()` (`<state>/cache/binaries`, override via
`LUCILLE_MOCK_BINARY_CACHE_DIR`, disable via `LUCILLE_MOCK_NO_CACHE=1`).
`native_toolchain.compile_source` (with `target="native"`, `env=_env(home)`,
and `_VERSION_CACHE`-cached `cobc_version()`) and
`docker_toolchain.compile_source` (with `compiler_version=IMAGE`,
`target=f"docker:{IMAGE}"`, `env={}`, resolving `_docker_program()` first)
hash `(schema version, sys.platform, platform.machine(), target, compiler
version, COB_CC/COB_CFLAGS/COB_LDFLAGS/COB_LIBS, compile flags, primary source
bytes, extra source names + bytes)` via `compute_cache_key`, return
`CompileResult(..., cached=True)` on `lookup_binary` hit, and atomically
populate the slot (rejecting 0-byte binaries) with cross-thread and
cross-process locked LRU eviction (`_eviction_lock`, `DEFAULT_MAX_ENTRIES = 64`,
never evicting `keep_key`) on miss. Caching is skipped automatically for
`coverage=True` (gcov `.gcno` sidecars) and `debug=True` (DWARF sandbox paths).
`lu mock clean --cache` (or `--all`) clears cached slots via
`clear_binary_cache`.

A cached binary is run as it is found, so the cache is used only when it is
this user's alone (`cache_is_private`: the root, the slot and the binary owned
by the user and writable by no group or other; directories are made `0o700`).
A source that still has a live `COPY` (including mid-line and quoted `COPY
"BOOK"`, while ignoring fixed col-7 `*`/`/` comments, inline `*>` comments,
string literals, and hyphenated identifiers like `WS-COPY`) is compiled every
time (`reads_copybooks`, checked in both toolchains' `_cache_key_for`): the
key covers source bytes, not a copybook `cobc` reads beside them.
`lookup_binary` treats a binary removed between its checks as a miss.
`clear_binary_cache` returns `(removed, failed)`, and `lu mock clean --cache`
names the slots it could not remove and exits with findings.

# Stateful boundary emulators (2026-12-03)

* **SQLite DB2 (`runtime/db2_sqlite.py`)**: `Db2SqliteEngine` (also a context
  manager via `__enter__`/`__exit__` with idempotent `close()`) loads DB2 DDL
  via `lucille.defs.api.parse_ddl` into an isolated stdlib `sqlite3` database
  (`PRAGMA foreign_keys = ON`), registers DB2 scalar/clock UDFs (`VALUE`,
  `DIGITS`, `STRIP`, `LOCATE`, `UCASE`, `LCASE`, `LEFT`, `RIGHT`, `CHAR`,
  `CURRENT DATE/TIME/TIMESTAMP` honoring `LUCILLE_MOCK_CURRENT_DATE`), seeds
  rows from dicts/CSV/JSON (`seed_rows` commits immediately even when called
  inside an open transaction, rolling back only a failing batch via a savepoint
  without closing open cursors), and translates the DB2 SQL core—including
  `WITH` and `WITH RECURSIVE` CTEs (`SELECT`, `SELECT ... INTO`, `INSERT`,
  `UPDATE`, `DELETE`, and cursor `DECLARE ... FOR WITH ... SELECT`, with `SELECT
  changes()` fallback for CTE DML `SQLERRD(3)` / `SQLCODE 100`)—with authentic
  `SQLCODE` (`0`, `100`, `-181`, `-182`, `-204`, `-206`, `-302`, `-304`, `-305`,
  `-404`, `-406`, `-407`, `-501`, `-502`, `-504`, `-530`, `-532`, `-802`,
  `-803`, `-811`, `-901`), `SQLERRD(3)`, null indicators, and `WITH HOLD`
  cursor / `COMMIT` / `ROLLBACK` semantics (parameterised cursors re-translate
  against live `OPEN` host variables via `_resolve_cursor_sql`). `validate_db2_sql`
  fails closed on untranslatable DB2 constructs (including malformed CTEs or
  disallowed CTE main verbs); `DECLARE ... CURSOR FOR ...` strips trailing
  cursor clauses (`WITH UR`/`CS`/`RS`/`RR`, `FOR READ ONLY`, `FOR UPDATE [OF ...]`)
  outside quoted identifiers before unwrapping balanced outer parentheses (both
  during validation and translation) and accepts only `SELECT`, `VALUES`, or
  `WITH ... SELECT`/`VALUES` (rejecting direct or parenthesized DML/DDL).
  `Db2SqliteBrokerHandler` connects it to `runtime/broker.py`.
  Details that hold since the fourth review of PR 86 (and 2026-12-14 M2a):
  - Text inside string literals (`_MASK_RE`) and double-quoted identifiers
    (`_QIDENT_MASK_RE`) is protected during comment stripping, clause stripping,
    special-register rewriting, syntax rewriting, schema mapping, and
    host-variable substitution so quoted columns such as `"WITH UR"`,
    `"FOR READ ONLY"`, `"CURRENT DATE"`, `"A--B"` or `"FOR UPDATE"` are never
    corrupted or split at comment markers. Comment stripping scans comments
    before quoted tokens, so an apostrophe or quote inside a comment cannot
    pair with one in another comment and mask the SQL between them.
  - `DECIMAL(p,0)` up to 18 digits is INTEGER and `DECIMAL(p,s)` up to 15
    digits REAL; a wider one raises `UnsupportedDdl`
    (`REAL_SQL_DDL_UNSUPPORTED`) and is never rounded silently. Date, time and
    timestamp defaults read the pinned clock.
  - SQLite computes in binary floating point and Db2 does not, so arithmetic
    is taken out of SQLite's hands (`runtime/db2_exact.py`, issue 102). The
    stored numbers are sound (a binary64 number gives back any decimal of 15
    significant digits, all a fixed-point column here holds, and `DECIMAL(p,0)`
    keeps 16–18 digit values exact as SQLite `INTEGER`); only the arithmetic
    was not. `rewrite_arithmetic` runs in `_rewrite_db2_idioms`, on the copy
    with literals masked and host variables already `?`, and turns each `+`,
    `-`, `*`, `/` between two values into `__LU_ADD` / `__LU_SUB` / `__LU_MUL`
    / `__LU_DIV` / `__LU_DDIV` by SQL's precedence (`A - B * C` is
    `__LU_SUB(A, __LU_MUL(B, C))`; operands keep their order, so the `?` do
    too). Bottom-up recursive query-block rewriting (`_rewrite_query_block`)
    propagates decimal and datetime column metadata per query block—across
    depth-0 `FROM`/`JOIN` (including parenthesized `JOIN` groups and
    double-parenthesized aliased derived tables)/`UPDATE` tables (exposing only
    the alias when a table is aliased so outer correlation aliases are not
    shadowed), derived tables, `WITH` CTEs at any depth—including `VALUES (...)`
    CTE blocks and recursive anchors, positional preservation of unnamed
    projections and self-join `SELECT *` expansion, depth-0
    `UNION`/`EXCEPT`/`INTERSECT` positional widening, and explicit column lists
    over `SELECT *`—and multi-level correlated/scalar subqueries with
    quote-aware `?` parameter-offset accounting across masked child subqueries—
    alongside `DECIMAL`/`DEC`/`CAST(... AS DEC[IMAL]|NUM[ERIC])` and
    `CAST(... AS DATE|TIME|TIMESTAMP)` calls, decimal literals, and
    decimal-preserving functions/CASE branches so division with any decimal
    operand emits `__LU_DDIV` (exact decimal division even on `DECIMAL(p,0)`
    SQLite integers, preserving exact 16–18 digit integral quotients) while true
    binary integers (`SMALLINT`/`INTEGER`/`BIGINT` and integer literals) keep
    `__LU_DIV` integer truncation toward zero. Those functions read each
    operand as the decimal it stands for, compute with `decimal`, and hand back
    the nearest binary64 number: 9438.38 - 7588.91 is 1849.47 and `WHERE BAL -
    :AMT = 0` finds a paid-off balance. A null operand gives null; division by
    zero sets thread-local divide-error state (`clear_divide_error` /
    `take_divide_error`) and maps to `SQLCODE -802` (`SQLSTATE 22012`); a text
    operand counts by its numeric prefix. `SUM` and `AVG` are replaced by exact
    aggregates. The rewriter knows values (names, numbers, `?`, calls,
    parentheses, `CASE ... END`, `||`) and passes every other token through as
    written; `_KEYWORDS` lists the words that are not a value, so `SELECT *`,
    `COUNT(*)`, `T.*` and `THEN -1` are left alone. A statement it cannot
    tokenize, whose parentheses do not pair, or that nests too deep to follow
    is left to SQLite's floating point as before. A sign binds tighter than
    `||`, and a `||` with no value on its right is not read at all, so nothing
    around it is regrouped. A whole number in text past the 64-bit range is
    read as a decimal, not an integer, and text past binary64's range
    (`1e999999999`, or an exponent `decimal` itself refuses) as infinity or an
    exact decimal zero; in `SUM` and `AVG` an infinity stands whatever the
    finite total. What remains inexact: a result of more than 15 significant
    digits (a long product) is rounded to the nearest binary64 number before a
    column cuts it, and a quotient is cut at 31 digits.
  - Every value written to a `CHAR`/`VARCHAR` or fixed-point column is
    normalized by at most two consolidated triggers per table (`_table_triggers`
    + `_column_norm_rule`: one `AFTER INSERT` and one `AFTER UPDATE OF ...`, or
    zero triggers when the table has no such columns), normalizing all managed
    columns in a single `UPDATE` (`__LU_TO_SCALE` for `DECIMAL`, blank-padding
    for `CHAR`, trailing-blank trimming for `VARCHAR`). Decimals past the scale
    are cut as Db2 does (`BAL * 1.1` has three), after rounding where noise
    would start for a column of that precision, which still matters for what
    SQLite computes itself (a column of 14 or 15 digits has no spare digit, so
    the value's own size decides: 1000000000000.059 is cut to 1000000000000.05,
    and the literal 1000000000000.0599, the same stored number as
    1000000000000.06, is kept as 1000000000000.06). The triggers name their row
    by the first of `rowid` / `_rowid_` / `oid` no column hides, and a CHECK
    refuses more whole digits than the column has (SQLCODE `-406`, SQLSTATE
    `22003`). A value read into a host variable loses floating-point noise and
    is never in exponent form (`_format_cell`; a whole number is read back with
    the digits it was written with, so 1e23 is 1 and 23 zeros).
  - A quoted DDL default is emitted as a quoted, escaped literal
    (`DdlColumn.default_is_string`): `'007'` is not 7 and `' '` loads.
  - Two schemas with one table name get distinct SQLite names, and an
    unqualified reference to a renamed table is rewritten too.
  - A NULL fetched into a host variable with no indicator is `-305`; with one,
    the indicator is `-1` and the host variable is left alone. A SELECT INTO
    reads at most two rows to tell `-811`. `ROLLBACK TO SAVEPOINT` is refused.
  - The handler answers with `SQLSTATE` and `SQLERRD3` beside `SQLCODE`,
    converts fields marked `NAME#N` to numbers, and drops `__`-prefixed fields
    (`__CASE`, the routing key). `declared_cursors` maps each cursor to its
    DECLARE text so OPEN can send that statement's host variables;
    `real_sql_text(site)` is the statement as written (the site's match text
    is upper-cased, literals included).
* **Stateful CICS (`runtime/cics_session.py`)**: `CicsSession` loads CSD
  (`parse_csd`) and BMS (`parse_bms`) definitions, models `COMMAREA`,
  `CHANNEL`/`CONTAINER`, `TSQ`/`TDQ`, `ASSIGN`, `ASKTIME`/`FORMATTIME`, BMS
  `SEND MAP`/`RECEIVE MAP` (24x80 grids + symbolic `<FIELD>I`/`<FIELD>L`),
  `XCTL`/`LINK`/`RETURN TRANSID`/`ABEND`/`SYNCPOINT`, and optional VSAM file
  control. `CicsBrokerHandler` plugs into the broker and `CicsChainRunner`
  steps scripted multi-turn user scenarios across chained CICS programs while
  recording `RecordedEvent` traces.
  A LINK runs the callee's XCTL chain to its end before the caller resumes
  (`max_link_hops`); a chain past its hop limit with an XCTL still pending
  abends `AICA` instead of stopping quietly. The program is validated before
  the COMMAREA or channel is replaced. ENDBR of a browse that is not open is
  INVREQ and touches no file; a non-integer `REQID` on browse commands answers
  `INVREQ` instead of raising `ValueError`; REWRITE on a missing queue is
  QIDERR; a bad ITEM is ITEMERR and a bad ABSTIME is ERROR, never a Python
  exception. `CicsSession` accepts `termid=` (default `"T001"`, reflected in
  `EIBTRMID` and `ASSIGN FACILITY`) and allocates monotonic `EIBTASKN` via
  `next_task_number()` (preserved across LINK levels). `commit()` and
  `backout()` invoke `_on_syncpoint` / `_on_rollback` hooks idempotently across
  `SYNCPOINT`, `ABEND`, `AICA` hop-limit abends, top-level `RETURN`, and
  program exits without `RETURN` (guarded by `_task_ended` so `CicsChainRunner`
  never double-fires hooks).
* **VSAM KSDS & duplicate-key AIX (`runtime/vsam_store.py`)**: `VsamStore`
  provides SQLite-backed KSDS and unique/non-unique AIX storage (`stage_from_file`,
  `unload_to_file`, `open`/`close`/`write`/`read_key`/`start`/`read_next`/
  `read_previous`/`rewrite`/`delete`/`delete_generic`/`end_browse`) with
  context-manager support (`__enter__`/`__exit__`), shared EBCDIC table
  (`runtime._ebcdic.EBCDIC_TABLE`), and authentic two-character `FILE STATUS`
  codes including `"02"` (duplicate alternate key) and `"22"` (duplicate primary
  or unique AIX key), exposed to the broker via `VsamBrokerHandler`.
  Both `vsam_records` and `vsam_aix` persist an indexed `order_key BLOB NOT NULL`
  column (`idx_vsam_records_order`, `idx_vsam_aix_order`, plus `idx_vsam_aix_pk`
  for `(file, pk)` AIX deletes; `order_key` is round-tripped by
  `save_rows`/`restore_rows`) so `read_key`, `start`, `read_next`,
  `read_previous`, `delete_generic`, and `unload_records` seek via SQLite
  indexes instead of full-table scans or Python sorts.
  The browse position is logical (`_CursorPos`: key, value, inclusive), not a
  row number, so a record written or deleted during a browse does not shift
  what READ NEXT returns. There is one position per (file, `browse`):
  `read_key`, `start`, `start_at_end`, `read_next`, `read_previous`, and
  `end_browse` take `browse=`, and `CicsSession._run_vsam_for_cics` passes the
  CICS file, so a base cluster and a path over it (one store file) browse apart,
  and ENDBR releases only that CICS file's cursor (`_browsing` holds CICS files).
  `delete(file, key, key_name=)` finds the record by that key (`_pk_by_key`):
  a DELETE through a path deletes the record its alternate key names; by a
  non-unique key the first, with status `02` (CICS DUPKEY) when another of
  that key follows (CodeRabbit on PR 120). With no key, `delete(..., browse=)`
  takes the record last read through that CICS file (`_last_pk` is per (file,
  browse) as well); a delete clears that record from every browse's `_last_pk`,
  so a new record reusing its key is never taken by a keyless DELETE. `stage_records` loads in primary-key order; under a
  non-unique alternate key, records written later come after the staged ones
  with the same key value.

# Shop compiler dialect parity (`src/lucille/mock/runtime/dialect.py`) (2026-12-03, updated 2026-12-14)

`DialectConfig` validates `[mock.dialect]` (`trunc`, `collating`, `signs`,
`codepage`, `arith`), validating and normalizing `codepage` through
`src/lucille/mock/runtime/_ebcdic.py` (`validate_codepage`, cached
`ebcdic_table`, `ebcdic_order`, `gnucobol_ebcdic_table`). It emits matching
GnuCOBOL flags (`-fbinary-truncate` / `-fno-binary-truncate`,
`-fdefault-colseq=EBCDIC` with `-febcdic-table=<table_name>` mapping `cp037`
-> `default`, `cp500` -> `ebcdic500_latin1`, and other validated EBCDIC
codepages safely to `default`, plus `-fsign=EBCDIC`) wired into both
`native_toolchain.py` and `docker_toolchain.py` (`_compile_flags` /
`compile_source`, folded into the binary cache key). `arith = "COMPAT"` no
longer emits `-farithmetic-osvs` — IBM `ARITH(COMPAT)` selects 18-digit decimal
precision rather than OS/VS arithmetic, and both toolchains unconditionally
keep `-fno-arithmetic-osvs` so GnuCOBOL 3.2's broken `COMPUTE X = P * (1 - D)`
-> 0 bug stays off while `INTERMEDIATE_PRECISION` remains in
`UNNEUTRALIZABLE_RISK_CODES`. `DialectConfig.ebcdic_table()` and
`DialectConfig.ebcdic_order()` expose the configured codepage's collation table.

## Language Environment services (`runtime/le/`, 2026-12-06)

COBOL programs that do what an LE callable service does, linked into a `lu
mock screens` program that CALLs one (`engine/screen_chain.LE_SERVICES`).
`CEEDAYS.cbl`: VSTRING date and picture (halfword length; trailing blanks or
LOW-VALUES not read), picture runs of Y (2 or 4), M (2), D (2) or DDD with
YYYY/YY, any other non-letter a one-character separator, a letter (month
names, eras) message 2518, and so is any other run (MMM included), checked before its place in the date is read (`CEE-CHECK-RUN`); YY in the default window (80 years back). Lilian =
`INTEGER-OF-DATE` + 6653 (a year before 1601 shifted 400 years). Feedback:
LOW-VALUES, else severity 3 (BINARY, big-endian as the caller's), the message
number, X'59' and "CEE" in EBCDIC (X'C3C5C5'), so CardDemo CSUTLDTC's hex 88
levels match: 2507 date shorter than picture, 2508 day, 2513 before
1582-10-15, 2517 month, 2518 picture, 2520 not a digit.

## CICS session tasks (`runtime/cics_wire.py`, 2026-12-05)

`CicsTask(session, program, journal, layout=, program_known=)` is the broker
handler of one compiled program running as one task of a `CicsSession`
(`lu mock screens`). The program was spliced by `splicer/cics_wire.py`; the
wire is a few requests per command, category `CICS`:

* `TASK`: the task starts. Then `GETN` EIBCALEN / EIBDATE / EIBTIME /
  EIBTASKN and `GET` EIBAID / EIBTRNID / EIBTRMID / COMMAREA.
* `PUT N=<option> X=<hex>` (in pieces, appended) or `V=<number>`: one operand
  the next command reads.
* the command: key = the verb, `LINE=<source line>`, `HANDLED=1` when it has
  RESP or NOHANDLE, each literal operand and flag, and `OPTION@=<data name>`
  for each data operand. The response status is the RESP. A request with
  `LINE` is always a command, which is what tells `EXEC CICS PUT / GET
  CONTAINER` from the wire's own PUT and GET.
* `GET N=<option> O=<offset> M=<item length>` -> `T=<total>` and `X=` 1,000
  bytes of hex; `GETN N=<option>` -> `V=`. Status 1 when the command wrote no
  such operand.

Bytes travel as hex, so a COMMAREA or record arrives as it is in storage. A
map is the one operand read by field: `layout(name)` gives the (field,
offset, length) triples of the group the program names in FROM / INTO
(`engine.screen_chain._group_layouts`); SEND MAP sends each `...O` field that
is not LOW-VALUES, RECEIVE MAP fills the `...I` fields and their `...L`
halfwords (`_map_area`). Emulated: SEND MAP / TEXT, RECEIVE MAP, RETURN, XCTL,
ABEND, SYNCPOINT, ASSIGN, ASKTIME, FORMATTIME, PUT / GET / DELETE
CONTAINER, the file commands (through the session's `VsamStore`; READNEXT /
READPREV also return the record's key in RIDFLD, `CicsSession.record_key`:
the alternate key for a file in `file_key_names`, a path from a TESTDATA
folder, whose file commands get that `KEY_NAME` in `_file_op`; else
`VsamStore.key_of`), WRITEQ /
READQ / DELETEQ TS and TD, INQUIRE PROGRAM; HANDLE, IGNORE, PUSH and POP are
accepted and change nothing. `CicsJournal` keeps every command with its RESP
and the problems: a command not emulated (answered INVREQ), a map area with no layout, a file command on a
file the scenario does not give (no store, or FILENOTFOUND), a failed command
with no RESP or NOHANDLE, an ABEND while a HANDLE ABEND LABEL / PROGRAM is in
effect (PUSH HANDLE sets the handler aside, POP HANDLE brings it back), a
task started with a
COMMAREA the program never asks for (it declares no DFHCOMMAREA; checked
before each command and by `CicsTask.ended()` when the program ends), and an
operand over 32,767 bytes (`PUT ... L=1` from the spliced program, or more
pieces than that for one operand, which `_put` drops). A
scenario with a problem fails. FORMATTIME reads ABSTIME, DATESEP and TIMESEP
(a separator held in a data item arrives as bytes) and writes the rest.

LINK (2026-12-06, `CicsTask._link`): with no runner (`session.can_link`
false: no chain runner) it is not emulated; an unknown program is PGMIDERR.
Otherwise `session.execute_command("LINK")` runs the program through
`_link_runner` (`CicsChainRunner._run_linked`, which also lists it among the
turn's programs) at `session.link_depth` + 1, the caller's `session.commarea`
and `current_channel` saved and restored around it (containers the linked
program put in the passed channel stay). The linked task starts with `LINKED` = 1
(GETN; the spliced `UT-CICS-TASK-START` reads it into `UT-CICS-LINKED`), so
its RETURN first sends its DFHCOMMAREA as the `LINKAREA` operand
(`UT-CICS-RETURN-AREA`, `splicer.cics_wire.LINK_AREA`); `_linked_return`
keeps it in `session.link_return` and answers RETURN TRANSID or COMMAREA at a
linked level INVREQ, as CICS does. The caller GETs back the first
len(passed) bytes of it (the rest of what it passed when it sent less). A
linked level that XCTLed (`session.link_hops` > 1) with a COMMAREA is a
problem and the COMMAREA goes back as sent; so does a linked program that
ended with a COMMAREA but without EXEC CICS RETURN (GOBACK, the end of the
program: `link_return` stays None; a RETURN with no LINKAREA sets ""). Each
`_link` saves the slot and puts it back when its LINK returns, so a RETURN
two levels down never answers for a program that ended with GOBACK. A linked abend raises
`TaskAbended` from the caller's handler: `run_brokered_process` kills the
caller's binary and re-raises, `TaskExecutor` returns, and the session's
ABEND transition ends the turn (a linked level keeps its caller's EIBTASKN,
`session.task_number`; with a HANDLE ABEND in effect in the caller,
also a problem).

Backout (2026-12-06, `runtime/cics_recovery.py`): `Recoverable.read_csd`
(from `load_csd`) takes FILE `RECOVERY(BACKOUTONLY|ALL)`, every TSMODEL by
name with its prefix (PREFIX, or XPREFIX decoded as cp037 hex; names, prefixes and queue names upper-case only a-z, `ascii_upper`, so ß never turns into SS) and RECOVERY
(`ts_models`, so a redefined model drops its old prefix; `+` any character, trailing `+`
ignored; `ts_queue` asks the most specific matching model: most exact
characters, then longest) and TDQUEUE `RECOVSTATUS(LOGICAL)`; a later
definition replaces an earlier one, recoverable or not; CICS's defaults (and CardDemo's CSD) recover
nothing. `CicsSession.execute_command` calls `_before_change` for WRITE /
REWRITE / DELETE / WRITEQ / DELETEQ / READQ TD: a recoverable resource is
copied into `UnitOfWork` the first time the unit changes it (`_change`; a refused change, any RESP but NORMAL or DUPKEY, drops the copy it took, `forget_since`) (a file through
`VsamStore.save_rows`, records and alternate index rows, so the order under a
non-unique key comes back; a data set is recoverable when any CICS file over
it is). `backout()` (SYNCPOINT ROLLBACK, ABEND, `AICA` hop-limit abends, and
`CicsChainRunner` when a turn ends in an abend, a linked one included) puts the
copies back via `UnitOfWork.backout(store, ts_queues, td_queues, ts_positions=)`
(`restore_rows`, in one SQLite transaction, so a failure leaves the file as it
was; `UnitOfWork.backout` owns restoring `ts_positions` when passed, removing
positions for queues restored to before they existed; the session's browses of a
put-back data set end, so ENDBR answers INVREQ) and invokes `_on_rollback`;
`commit()` (SYNCPOINT, RETURN at link depth 0, or a turn ending without RETURN)
drops them and invokes `_on_syncpoint`. Neither is a problem any more: what is
not recoverable keeps its change, as under CICS.

`CicsSession` gained `send_text` (the screen a SEND TEXT leaves), `clock()`
(the session's fixed date and time, for the EIB) and the FORMATTIME forms
MMDDYYYY, DDMMYYYY and YYMMDD.

RECEIVE MAP returns every field whose modified tag is on, not only what the
user typed: a field the map defines FSET comes back with what the screen
shows (its INITIAL when nothing was sent), and an attribute byte the program
moved into `<field>A` before SEND MAP (`CicsTask._attributes`, read from the
input structure the output one redefines) replaces the map's own attributes,
its low bit in code page 037 being the tag. A field the user typed in comes
back even when the map defines it protected (the program may unprotect it
through its attribute byte). CardDemo's lists read the row key beside an `S`
this way, and its update screens keep unchanged fields this way.
STARTBR with a key of all X'FF' (HIGH-VALUES) that finds nothing
starts the browse at the end of the file (`VsamStore.start_at_end`), so a
READPREV returns the last record, as CICS does; with EQUAL it is NOTFND.
A field the map defines DRK, or whose attribute byte is nondisplay
(intensity bits X'0C', as DFHBMDAR), is blank on the rendered screen
(`_dark`), so `EXPECT SCREEN` never finds a password or hidden key there; its
value still travels in the map.
A map that is not on the screen returns no INITIAL for its FSET fields, and
what the user typed becomes what the screen shows (`_keep_typed`), so a later
RECEIVE with nothing typed returns it. STARTBR with HIGH-VALUES on an empty
file stays NOTFND (`VsamStore.has_records`). A SEND MAP without ERASE keeps
what the screen holds only when the same mapset and map are on it
(`_overlay`), and a field the program names again replaces what was typed
there, whichever key (`NAME` or `NAMEO`) it uses (`_owner` gives `NAMEO` to
NAME when the map has a field NAME). A map found without an explicit MAPSET is
on the screen under the mapset it was found in; an explicitly supplied MAPSET
matches exactly (unknown `OTHER(LISTA)` is INVREQ, not the `LIST` map) and
omitting MAPSET keeps the map-name fallback, and CLEAR forgets the screen.


### CICS file and screen rules (2026-12-07 bug hunt)

- `READ` / `STARTBR` take `GTEQ` and `GENERIC KEYLENGTH(n)`
  (`VsamStore.read_key(gteq=, generic=)`, `start(generic=)`: a prefix
  compare of the first *n* key bytes; `KEYLENGTH(0)` with `GTEQ` finds the
  first record).
- `READ UPDATE` holds the record for that CICS file (`CicsSession._held`):
  `REWRITE` without a hold, or one changing the key, is `INVREQ`; `DELETE`
  with no `RIDFLD` deletes the held record (`INVREQ` with none); `UNLOCK`,
  `SYNCPOINT` and a backout release it. A keyless `DELETE` after a plain
  `READ` moved the current record (or a plain `READ` found nothing) still
  deletes the held one. A hold is the key and `VsamStore.generation` (how
  often that key was deleted): once any CICS file over the store deletes the
  record, `REWRITE` is `INVREQ` and a keyless `DELETE` `NOTFND`, even after a
  new record reuses the key.
- `READPREV` right after `READNEXT` (or the other way) first turns the browse
  (`VsamStore.turn`), so the record just read is read again, as CICS does.
  `READ PREVIOUS` before any record read (OPEN or after the first record) is
  AT END (`10`), not the first record.
- `READ INTO` with a `LENGTH` shorter than the record is `LENGERR`: the area
  gets what fits and `LENGTH` the record's length (a `READNEXT` / `READPREV`
  still moves `RIDFLD`); a record returned with `DUPKEY` is cut the same way
  and keeps `DUPKEY`.
- `RECEIVE MAP` with no field sent (ENTER on an untouched screen) is
  `MAPFAIL` (`_sends_data`); an unknown map/mapset is `INVREQ` with
  `UNKNOWN MAP` `MAPSET(MAP)`, and the wire task journals a problem. A MAPSET
  named by the command must match that mapset exactly; only an omitted MAPSET
  falls back by map name.
- `RETURN`, `XCTL` and an `ABEND` no `HANDLE ABEND` takes end the task
  (`CicsTask._end`): a later command is ignored with a journal problem, so a
  second `RETURN` cannot change the COMMAREA (a `RETURN TRANSID` with none
  gives the next task `EIBCALEN` 0).

## IMS session tasks (`runtime/wire_task.py`, `ims_wire.py`, `ims_session.py`, `dli_store.py`, 2026-12-07)

`wire_task.WireTask(program, journal)` is the wire both session tasks share
(split out of `cics_wire.py`, which re-exports `CicsJournal`, `GET_CHUNK`,
`MAX_OPERAND`, `TASK_KEY`): `handle` reads PUT/PUTN/GET/command requests,
and the hooks `_start`, `_execute`, `_finish`, `_taken` are what a
subclass answers. `_get` clamps negative offsets to `0`; `_put` records a
journal problem and returns status `"1"` on invalid hexadecimal payloads or
operand overflow beyond `MAX_OPERAND`; `CicsTask._container` clamps negative
`INTOLEN` to `0`. `CicsTask` keeps its own `ended()` and COMMAREA check.

`ims_wire.ImsTask(run, program, journal, using=)` answers one compiled IMS
program scheduled by `ImsSession`. The splicer (`splicer/dli_wire.py`)
sends `DLI|LINE=|IFACE=|ARGS=|A1..An` (an argument with `A{i}@=<dataname>`
went by PUT; a literal travels as text, a numeric item by PUTN) and GETs
args 2..n back. `using` is the program's `ENTRY 'DLITCBL' USING` (else
PROCEDURE DIVISION USING) names (`engine.screen_chain.ims_entry_using`):
the first is the I/O PCB, the rest follow the PSB's PCBs in order (TP PCB
-> `AltPcb`, DB PCB -> `dli_store.DliPcb`); a PCB argument is found by its
data name. Answer 99 (`ENDED`) stops the program (abend, ROLL). `CEE3ABD`
/ `ILBOABN0` decode numeric wire arguments, ASCII DISPLAY numeric bytes (e.g.
`b"0100"` -> `U0100`), or binary COMP integers (distinguishing NUL-prefixed
binary values such as `b"\x00\x00\x000"` = `U0048`) and abend the run with
`U<code>`. LINKAGE items fold into
WORKING-STORAGE, so a PCB mask has storage and the session writes the
mask back into it: DB PCB dbd/level/status/procopt/segname/keyfb length/
nsenseg/keyfb; I/O PCB LTERM, status, packed date `0CYYDDDF` and time,
sequence, MID name; ALT PCB destination and status. The I/O area is
written at the front of the original area (the rest is left alone).

`ims_session.ImsSession` holds the transactions (`load_stage1` via
`lucille.defs.api.parse_ims_transactions`, or TRANSACTION lines), MFS
formats/messages, PSBs, DBDs, `DliDatabase`s, the screen, the queue, the
conversation `(code, spa)` and the terminal queue. `run_turn` builds the
input message from the screen's MID (`_formatted_input`: MFLD literal, PFK
literal, `(dfld,'default')`, system literals, JUST=R fill; a field counts
when typed, `ATTR=MOD`, or its dynamic attribute bytes set MDT 0x01; 0x0C
is dark), then schedules (`_schedule`, at most `MAX_SCHEDULES` = 50) the
program of each queued message. `ImsRun` is one scheduling: database snapshots are lazy copy-on-write
(`snapshot_before_write` triggered on the first `ISRT`/`REPL`/`DLET` per
database per unit of work), `next_message` is a sync point (commit outputs,
pending (PURGed) messages before the ones still building, and clear
`snapshots`), and `backout` restores snapshotted databases and clears
`snapshots`. An abend backs out,
takes the message if never read (else the loop re-runs it), ends the
conversation and shows `DFS555I` in the format's SYSMSG field; S806 not
loaded, U4038 runtime error, U0778 ROLL. The SPA is LL(2), 4 reserved, the
trancode (8), data; a new one is binary zeros; the first ISRT of a
conversational cycle is the SPA; a blank trancode ends the conversation, a
different one is a deferred switch. `_deliver` shows the first committed
output of the turn (before any abend message); PA1 shows the next one.

`dli_store.DliDatabase.from_dbd` keeps segment types (parent, length,
fields with offset/length/type, sequence field); `load_segments` reads
`<segname 8><data>` lines in preorder. `DliPcb.call` answers GU/GN/GNP/GH*,
ISRT (by SSA path or position; II, AM, AJ), REPL/DLET (need a hold: DJ; REPL
checks key immutability: DA) with `parse_ssa` (8-char name, `*codes`,
`(field op value)` with `*`/`&`/`#` AND and `+`/`|` OR). Command codes `*F`
(rewinds `GN`/`GNP`/`GHN`/`GHNP` to the first occurrence of the segment type
under its current parent, preserving `GU` `*F` and leaf-segment parentage) and
`*L` are honoured; `*D` and others give an `AJ` with `DliCall.emulation_gap=True`.
P/Z/F/H fields compare numerically.

Review round 1 (2026-12-07): command codes are checked in `call` before
any dispatch (`_refused_codes`: get calls take F and L, ISRT/REPL/DLET none),
so an unsupported code never changes the database. `DliPcb(...,
segment_options=)` holds each SENSEG's own PROCOPT (`options(segment)`);
reads need one of G/R/D/A (`_may_read`, else AM), ISRT needs I/A, REPL R/A,
DLET D/A, all per target segment. L is applied at the level of its SSA
(`_search`: an SSA without L moves on to the next occurrence when nothing
below qualifies; over a level no SSA names, L looks only under its first
occurrence that holds a match; an SSA above the last looks only at the
candidates and the occurrences they are in, so a GNP stays under its
parentage). An unqualified get through a PCB that can read no sensitive
segment is AM. `restore` installs a deep copy, so the
snapshot survives a second backout. `DliDatabase.pcbs` (a WeakSet) lets a
DLET move another PCB's resume point (`_move_others_past`); another PCB
positioned on or holding the removed segment (or a dependent) loses its
position and hold as after its own DLET, so its next REPL/DLET is DJ. Native zoned
negatives are `p`..`y`. `ImsTask` resets every DB PCB at an I/O GU (sync
point) and after ROLB; PURG/CHNG on an alternate PCB clear its SPA marker.
All `DliCall.problem` diagnostics are recorded in `journal.problems`;
`DliCall.emulation_gap` distinguishes unemulated calls/command codes from
handled runtime status diagnostics (`AM`/`AC`/`AJ`/`AK`), so `ImsTask.ended`
only sets `ImsRun.failed` (rolling back the run) on emulation gaps. A DB PCB with
no SENSEG is a problem and an AD placeholder (never every segment). An
abend ends the terminal's conversation only when the run took a message
typed at the terminal (`ImsMessage.from_terminal`), not one queued through
an alternate PCB for the same transaction.
`ImsSession.run_turn` reports the conversation still on after any key
(CLEAR, PA1); an abend ends the terminal conversation only when the
abended transaction owns it; a system message keeps the screen's dark and
modified fields.

## DB2 emulator: durations, overflow, functions

`db2_functions.py` rewrites labeled durations (`CURRENT DATE - 30 DAYS`,
`+ 1 MONTH`, nested parenthesized counts like `D + (1 + (2 * 3)) DAYS`, and
column-name counts like `DT + N DAYS` when the left operand is a datetime
expression) into `__LU_ADD_DURATION`—scanning quoted identifiers cleanly
(including spaces, `)`, `-`, and qualified names) and skipping bare column
aliases in top-level `SELECT` projection lists (such as `SELECT AMT - 1 DAY
FROM T` or `SELECT A + B DAY FROM T`) when the left operand is not a datetime
expression, DDL `DATE`/`TIME`/`TIMESTAMP` column, or datetime host variable—
rewrites `CONCAT` into `||`, `CAST(x AS DECIMAL|NUMERIC)` into `DECIMAL(x, p, s)`
and `CAST(x AS DATE|TIME|TIMESTAMP)` into `DATE(x)`/`TIME(x)`/`TIMESTAMP(x)`,
drops `FOR UPDATE [OF col, ...]` using a bounded multi-part column-list regex
(`_FOR_UPDATE_RE`, running before `_FETCH_FIRST_RE` so `FOR UPDATE [OF ...]
FETCH FIRST N ROWS ONLY` preserves `LIMIT N`), and registers YEAR, MONTH, DAY,
DAYS, DATE, TIMESTAMP, CHAR(date, ISO), DECIMAL(x, p, s), HEX/TRANSLATE
(sharing `runtime/_ebcdic.py`'s `EBCDIC_TABLE` alongside
`db2_sqlite._ebcdic_collation`), and DIGITS padded to
the host variable's precision. `add_duration` validates units against the operand type (`YEAR`/`MONTH`/`DAY`
for `date`, `HOUR`/`MINUTE`/`SECOND` for `time`, all 7 units for `timestamp`)
and rejects unknown units, invalid unit/type pairs, invalid calendar
dates/times, non-finite/out-of-range
amounts, or calendar overflow with `ValueError` mapped via thread-local
duration-error state to `SQLCODE -182` (`SQLSTATE 42816`). `db2_sqlite.py`
reads the `__SHAPES` field: a value too big for its host variable gives SQLCODE
-304, a truncated string sets its indicator and SQLWARN1/SQLWARN0.
`SYSIBM.SYSDUMMY1` holds one row, and `SET :hv = expr` is supported. VARCHAR
keeps no trailing blanks on purpose (blank-padded compares depend on it).

## CICS: PGMIDERR, LENGERR, skip-sequential, DELETE GENERIC

`cics_wire._control` answers PGMIDERR for an XCTL (as for a LINK) to a program the
run does not know, instead of abending. READQ TS/TD with an item longer than
LENGTH fills the area, sets LENGTH to the item's length and answers LENGERR.
A READNEXT after the program changed RIDFLD repositions to the record at or
after it (ENDFILE when none); `cics_session._browse_read` does this.
`DELETE ... GENERIC KEYLENGTH(n)` deletes every record with the key prefix
and returns NUMREC.
DECIMAL(x, p, s) with more whole digits than `p - s` answers -406, division by
zero answers -802, invalid duration arithmetic answers -182, and an invalid ISO
calendar date/time in a datetime scalar function answers -181 (`SQLSTATE 22007`):
all four UDF error flags live in per-thread `threading.local()` state in
`db2_functions.py` and `db2_exact.py` and are cleared before every
`Db2SqliteEngine` statement execution via `_exec()` / `_clear_udf_errors()`.
A non-finite value (`1e999`) fits no numeric host variable (-304). DIGITS of
`:host` takes the host variable's picture, of `TABLE.COL` that column's, of a
bare column name only when every table declares it alike; a decimal literal,
`CAST(... AS DECIMAL(p,s))` or `DECIMAL(x,p,s)` call carries its own precision
and scale (`DIGITS(5.00)` is `500`, `DIGITS(CAST(5 AS DECIMAL(5,0)))` is
`00005`), nested `DIGITS` arguments are rewritten recursively, and the
unknown-shape fallback no longer turns `5.0` into `50`. `DIGITS` precision is
bounded to Db2's 31 digits in both the translator and the registered
functions, and `digits()` quantizes in a local decimal context whose precision
is at least the declared precision (preserving larger existing contexts) so
31-digit values do not raise `InvalidOperation`. A
duration after a spaced function call (`DATE ('2026-01-01') + 1 DAY`) takes the
call.
DELETE GENERIC deletes matching records via `VsamStore.delete_generic` in one
indexed query/transaction without leaking scan cursors (the program's browse
keeps its place) and returns a failed DELETE's status (NOTOPEN). A
RIDFLD is compared blank-padded: a NUL byte is part of the key.

Host-variable shapes are looked up qualified first (`db2_sqlite._host_shape`: `A.V`, then `V`), and the splice sends a qualified one under its qualified name.

2026-12-09 (bug hunt 1209):

- USE REAL SQL writes a host structure in an INTO list out as its columns and an indicator array as its elements (`db2_sqlite`); character columns compare and sort in EBCDIC 037 order.
- IMS: an output MFLD with a system literal (DATE2, TIME...) or a literal reads nothing of the program's message; an input `FILL=NULL` field is compressed out.
- CICS (`cics_session`, `cics_wire`): IGNORE CONDITION codes reach the wire per command (`IGNORED`); HANDLE AID is emulated (`AIDS`, `UT-CICS-AIDGO`); an unknown map on SEND MAP or RECEIVE MAP is INVREQ plus a problem; CLEAR/PA keys give MAPFAIL; DATAONLY over another map keeps that map's constants and name; a WRITE/REWRITE past the record length is LENGERR; a second STARTBR, or READNEXT/READPREV with no STARTBR, is INVREQ (`_browse_command`; browses end at each task); INVOKINGPROG is set on XCTL; GET CONTAINER INTO shorter than the data is LENGERR.

2026-12-09 (bug hunt 1209; updated 2026-12-14): `docker_toolchain.compile_source` takes `dialect=` like the native compile and adds the same `DialectConfig.cobc_flags()` (keeping `-fno-arithmetic-osvs` unconditionally even when `arith = "COMPAT"`). Before, the container compile ignored `[mock.dialect]`, so EBCDIC collating held only on a native GnuCOBOL.

CodeRabbit on PR 140 (2026-12-09): `expand_host_structures` writes nested groups out to their elementary items and finds the INTO list with literals masked. A RECEIVE's AIDS list marks a cancelled key `-PF10`: no label and no ANYKEY fallback. HANDLE AID on the wire adds labelled keys and removes bare (cancelled) ones. SEND MAP paints the whole field length (DATAONLY over another map leaves blanks after shorter text).

CodeRabbit on PR 140, second review (2026-12-09): `expand_host_structures` treats a member as VARCHAR when its bare or group-qualified name is a declared VARCHAR (nested groups).

## Db2 text semantics in USE REAL SQL (2026-12-09; updated 2026-12-14)

`Db2SqliteEngine` registers `like` (2 and 3 arguments, `_db2_like`): Db2
matches case as written, SQLite's own LIKE ignores ASCII case. The EBCDIC
collation (`_ebcdic_collation`, backed by `runtime/_ebcdic.EBCDIC_TABLE`)
compares blank-padded (trailing blanks dropped), as Db2 compares CHAR.
`_rewrite_db2_idioms` adds `COLLATE EBCDIC` via `_ebcdic_compares` for
right-hand and left-hand literals or host variables, on the LHS of every
`[NOT] BETWEEN <lo> AND <hi>` predicate (`_ebcdic_between_bounds`, covering
literal, host-variable, `CASE ... END`, parenthesized, and scalar-subquery
bounds while skipping row-value tuples and leaving numeric comparisons
unaffected), for `[NOT] IN (...)` value lists (attached to the LHS expression,
skipping subqueries, numeric-only lists, and row-value tuples with quote-aware
scanning), across `WITH` CTE prefixes, and for `UPDATE` statements using a
depth-0 `WHERE` split so top-level `SET` assignments stay untouched while
nested `SET` subqueries and `CASE ... END` expressions still compare in EBCDIC;
`_ebcdic_order_by` skips quoted identifiers/literals and adds `COLLATE EBCDIC`
to every ORDER BY term so expressions (`SUBSTR`, `UPPER`) and quoted columns
containing `,`, `)`, or clause keywords keep EBCDIC order.
`expand_host_structures` also writes out a host structure in an INSERT's VALUES
list.

## lu mock screens: 3270 and CICS details (2026-12-09)

- Modified tags: `CicsSession._typed_mdt` holds the fields the user typed
  in; the terminal sends them on every later RECEIVE MAP until a SEND MAP
  erases or replaces the screen, says FRSET, or sends that field an
  attribute byte (`_reset_typed_mdt`).
- A SEND MAP with no ERASE over another map paints the new map over the old
  screen (`_render_bms_grid(base=..., data_only=False)`).
- RECEIVE MAP applies `JUSTIFY` (`_justified`) and notes what a terminal
  could not send in `scenario_warnings` (typing into a protected field,
  more characters than the field holds), which the wire task reports as
  problems.
- Channels live as long as their task: a top-level RETURN keeps only the
  channel it passes on (`_end_task_channels`). GET / DELETE CONTAINER with
  no CHANNEL and no current channel is INVREQ RESP2 4 (PUT still uses
  DFHDEFAULT).
- `CicsSession.last_resp2` is the command's RESP2 when known (11 LENGERR,
  33 / 34 a browse out of order, 4 no channel); the wire task returns it
  as RESP2 and the splice moves it to EIBRESP2 and the RESP2 item.
- Container, channel and TS queue names are still upper-cased: whether
  CICS folds case was not confirmed.

CodeRabbit on PR 142 (2026-12-09): USE REAL SQL LIKE is matched by a linear wildcard matcher (`_like_tokens`/`_like_match`), not a regex (exponential on many `%`). A LIKE pattern from a fixed-length host variable keeps its trailing blanks, as in Db2 (`like_pattern_vars`; the splice sends it untrimmed). A CICS task resets RESP2 before each command; SEND MAP FRSET reaches the session; a space attribute byte (DFHBMUNP) unprotects.

2026-12-10 (bug hunt 1210): `runtime/db2_sqlite.py` strips only balanced outer parentheses in `VALUES ... INTO`, binds signed-zero integers in `_host_value` while returning structured `SQLCODE_NUMERIC_RANGE` (-406) on >64-bit integer overflow instead of silently rounding to float, and reads seed CSVs with `utf-8-sig` to strip BOMs; `runtime/db2_functions.py` wraps `TIME` duration arithmetic modulo 24h without underflowing `datetime.MINYEAR` and flags non-finite/quantize-overflow `DECIMAL(x, p, s)` inputs as `-406`; `runtime/dli_store.py` handles empty packed bytes and trailing signs/spaces in zoned decimals (`_zoned_number`) and evaluates SSA boolean qualifications with AND binding tighter than OR; `runtime/cics_session.py` (`CicsBrokerHandler`) forwards `session.last_resp2` as `EIBRESP2` for non-normal responses and returns `"0"` when `resp == RESP_NORMAL` (clearing `last_resp2` on normal `_do_link`).

2026-12-12 (bug hunt 1212): real SQL enforces CHAR/VARCHAR lengths (-302 for a host variable, -404 for a literal), SMALLINT/INTEGER/BIGINT ranges (-302 / -406) and valid DATE/TIME/TIMESTAMP (-181) through triggers; CHAR(n) is stored blank-padded (LENGTH, ||, LIKE as on Db2; blanks past n are cut); ORDER BY puts NULLs last ascending and first descending; AVG of an integer column drops the fraction; `seed_rows` raises `SeedError` naming the row and SQLCODE. The CICS file store (`vsam_store.ebcdic_order`) and the DL/I store order and compare character keys in EBCDIC (cp037); a key that is not all printable keeps its bytes. A GU that ends GE with more than one SSA sets the PCB level, segment and key feedback to the lowest level it satisfied. EXEC CICS RESETBR is emulated (INVREQ RESP2 35 with no browse).

2026-12-13 (PR 152 review): AVG is cut to an integer only outside string literals, and a bare column name only when no table holds it as a non-integer. The CICS file store orders keys by `_order_key` (EBCDIC order, then the raw bytes: text `A` and a staged X'C1' stay two keys), finds AIX keys by raw bytes, and compares a generic prefix as the EBCDIC order of the stored key's first bytes. The DL/I store orders only character sequence keys in EBCDIC (binary and packed keys by their bytes) and the GE feedback follows command code L. USA times check minutes and seconds; -181/-302/-404 have SQLSTATEs 22007/22001/22001; a seed that is no list of row objects raises `SeedError`.

2026-12-13 (PR 152 review, third round): `SqlExecResult.sqlstate`: a binary-integer limit failure (-302 from a host variable) reports 22003, a string 22001 (`_limit_sqlstate`). DL/I character compares tie-break on raw bytes (`A` is not `\\xC1`). VSAM unload sorts by `_order_key`, as a browse does.

2026-12-13 (PR 152 review, fourth round): Seed errors name the SQLCODE and the column, never the row values. AVG of an integer column is resolved through FROM/JOIN aliases (`_from_tables`). VSAM staging, generic START keys and start positions all compare with `_order_key`.

2026-12-13 (bug hunt 1213): `vsam_store` orders keys with its own EBCDIC table, where HIGH-VALUES (X'FF') sorts last (Python's cp037 maps U+00FF to X'DF'); mixed text and LOW/HIGH-VALUES keys order in EBCDIC too (CICS file and DL/I). Real SQL: divide by zero is SQLCODE -802 (`db2_exact.take_divide_error`), not NULL; `ROUND`/`TRUNCATE` are exact half-up decimals; a `NOT NULL WITH DEFAULT` DATE/TIME/TIMESTAMP column defaults to the current value; `TIME(ts)`, `DAYOFWEEK`, `LAST_DAY`, `POSSTR`, `TRANSLATE`, `HEX`, `VARCHAR_FORMAT` and `CAST(... AS DECIMAL(p,s))` exist; the clauses that only tune Db2 (`FOR READ/FETCH ONLY`, `OPTIMIZE FOR n ROWS`, `QUERYNO n`, `SKIP LOCKED DATA`) are stripped, and a multi-row `FETCH ... ROWSET` is refused by name ("multi-row FETCH (ROWSET)"). CICS: each browse is its own by REQID; LINK with `COMMAREA LENGTH(n)` writes back only n bytes.

CodeRabbit on PR 154 (2026-12-13): a rollback ends a REQID browse of the file (`cics_session._browse_dataset`). Real SQL: `CAST(... AS DECIMAL(p,s))` matches balanced parentheses (`_rewrite_cast_decimal`), `LAST_DAY` keeps a timestamp's time, two-argument `TRANSLATE` uses the EBCDIC default table, `VARCHAR_FORMAT` HH is 12-hour, ROUND/TRUNCATE leave a value that already fits untouched. `vsam_store.ebcdic_order(key, text=False)` reads a key as text only when it is printable bytes then at most one trailing run of LOW or HIGH-VALUES; a binary key with X'00' inside keeps its bytes. DL/I character keys pass `text=True`.

CodeRabbit round 2 on PR 154 (2026-12-13): the DECIMAL cast rewrite resumes past a non-decimal CAST it already rewrote inside, so nested casts take linear time instead of 2**n.

2026-12-13 (PR 155, CodeRabbit's last review of PR 152): AVG integer types are keyed by SQLite table name only (S1.T and S2.T stay apart). DL/I insertion orders character keys by `(ebcdic_order, raw)`, as qualifications compare.

2026-12-14 (bug hunt 1214): `runtime._proc` (`run_child`, `stop_child`) stops a child on a stop or time limit with a signal it can clean up on, so a stopped `lu mock` leaves no test program running; real SQL compares DATE and TIME given in any DB2 format (USA, EUR, ISO, JIS) and stores a USA date as ISO, integer overflow is SQLCODE -802, DECIMAL arithmetic keeps its scale (`5.00`), midnight seconds and decimal text fixed (`db2_functions`, `db2_sqlite`, `db2_exact`); `sandbox` sweeps a dead run's sandbox and keeps a live one's; `binary_cache` writes atomically.

CodeRabbit on PR 192 (2026-12-15): real SQL rewrites USA/EUR/JIS literals compared with a DATE/TIME/TIMESTAMP column to ISO (`_iso_literals`, also after `COLLATE EBCDIC` in BETWEEN); a column renamed with AS is not taken for the INTEGER column; `text_decimal_items` leaves a query alone when it orders, groups or compares rows; `_fit` checks digits of text numbers (-304); INSERT placeholders map to their own VALUES column. The sandbox marks a kept run before it marks the owner.

CodeRabbit on PR 192, follow-up (2026-12-15): `mark_integer_arithmetic` leaves a statement with a derived table or a CTE (`FROM (SELECT BIG CNT ...) Q`, `WITH`) unmarked: which physical column a name stands for is not proven there, so its arithmetic stays exact instead of 32-bit.

2026-12-15 (PR 192 review): `_iso_literals` takes a second literal for a column only after `BETWEEN` (`D = '...' AND '...' = C` leaves C's literal to C), and leaves alone a literal compared with a name the statement defines itself (`C AS D`, `C D` in a derived table; `_defined_names`, using `db2_exact.derives_columns`).

2026-12-15 (PR 192 review, round 3): `text_decimal_items` searches for clauses with literals blanked, formats DECIMAL items as text under DISTINCT, GROUP BY and UNION too (equal values give equal text), and rewrites `ORDER BY n` naming one to the numeric call (`_numeric_order`); a compound query with ORDER BY keeps the items numeric.

2026-12-15 (PR 192 review, round 4): `_defined_names` takes a name right after SELECT / DISTINCT / ALL as the column, not an implicit alias (`_starts_item`), and adds the names of a CTE column list (`WITH R (D) AS (`).

2026-12-15 (PR 195 review): a CTE column-list name counts as derived only when it renames its select item (`_renamed_cte_columns`): `R (ID, D) AS (SELECT ID, D ...)` keeps the DATE column D, so a predicate inside the body is still normalised. Names are still not resolved per query scope.

2026-12-15 (PR 195 review 2): the CTE pairing reads delimited names as one name (`_flat_name`: `"a,b"` is `"a_b"`), so a comma, blank or dot inside one splits nothing.

2026-12-15 (PR 195 review 3): `_defined_names` maps each derived name to the spans where it is still the physical column: a CTE column-list name is derived only outside its own body, so `WITH R (D) AS (SELECT C FROM T WHERE D = ...)` normalises the inner literal and keeps the outer one (`_derived_at`). AS and implicit aliases are still statement-wide.

2026-12-15 (PR 195 review 4): the select-list scan of the CTE pairing skips delimited names, so `"FROM".D` does not end the list (`_ITEM_TOKEN`).

2026-12-15 (PR 195 review 5): every CTE body defining a name keeps that name physical (not only the first), a body holding a nested CTE that defines the same name keeps none (`_outermost_free`), and delimited names flatten to `~` so `"D.D"` never equals `D_D`.

2026-12-15 (PR 195 review 6): a CTE body keeps a renamed name physical only when it reads (FROM, JOIN, a FROM list) no other CTE that renames the same name (`_reads_only_physical`); this replaces the nested-CTE rule, so a nested CTE no longer hides `T.D` in the outer body.

2026-12-15 (PR 195 review 7): a comma counts as a read of a renaming CTE only inside a FROM list (`_reads_table`: the last clause word before it is FROM or JOIN), so `SELECT ID,C` beside a CTE named C keeps T.D physical.

2026-12-17 (bug hunt 1217): `vsam_store` steps READ PREVIOUS before the first record to AT END (status 10) instead of returning the first record; CICS `RECEIVE MAP` of an unknown map/mapset is INVREQ (`UNKNOWN MAP`) in both the session and the wire, which journals the problem; invalid ISO calendar dates in DB2 datetime scalar functions answer SQLCODE -181 / SQLSTATE 22007 via a datetime-error flag (`db2_functions`, `db2_sqlite`); `_strip_sql_comments` masks double-quoted identifiers (including `""` escapes) as well as string literals, so `"A--B"` and `"C/*D*/E"` survive comments intact; DIGITS keeps the precision/scale of decimal literals, CAST to DECIMAL and DECIMAL calls (`DIGITS(5.00)` is `500`, `DIGITS(CAST(5 AS DECIMAL(5,0)))` is `00005`) and the fallback does not concatenate a float zero (`5.0` is `5`, not `50`).
