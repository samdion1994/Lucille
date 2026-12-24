"""Docker-backed GnuCOBOL toolchain.

Hardened container backend selected by ``runtime/toolchain.py`` when
``LUCILLE_MOCK_TOOLCHAIN=docker`` (or automatically when no host GnuCOBOL 3.2+
is available and Docker is reachable; host-native execution in
``runtime/native_toolchain.py`` is the default). Compilation and execution
happen inside a persistent ``lucille-cobc-<tag>`` container so that a
correctly configured ``cobc`` is guaranteed (no ``COB_CONFIG_DIR`` issues)
and compiled binaries never execute on the host (no Windows Smart App Control
/ WDAC interference). Within this backend, an unreachable daemon fails loudly.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lucille.core.paths import find_executable
from lucille.mock._state import toolchains_dir
from lucille.mock.runtime.compiler import CompileResult
from lucille.mock.runtime.executor import (
    NOT_FOUND_EXIT_CODE,
    TIMEOUT_EXIT_CODE,
    TRACE_BYTE_CAP,
    ExecutionResult,
    _coerce_output,
    binary_run_env,
)
from lucille.mock.runtime.reserved_words import not_reserved_flags, prepare_free_source

# Bundled under the package itself (not the repo-root docker/) so it ships
# inside the wheel and is found under any install mode -- editable sibling
# checkout or a real `uv tool install` with no repo present at all.
_DOCKER_CONTEXT = Path(__file__).resolve().parent / "docker"

# Container hardening (2026-07-07 audit finding 4.3). The container compiles
# and *runs untrusted COBOL*: a hostile `.cbl` -- or a MOCK body, which the
# splicer injects verbatim -- can `CALL "SYSTEM"` and run arbitrary shell
# inside the container. There is no host escape, but an unhardened container
# lets that shell exfiltrate over the network, fork-bomb, or exhaust memory,
# and tamper with other concurrent runs' sandboxes under the shared /work
# mount. These `docker run` flags defang it with controls that are portable
# across the Linux and Windows Docker Desktop hosts lu mock targets:
#
#   --network none                    no outbound network -> no exfiltration
#   --pids-limit <n>                  fork-bomb ceiling
#   --memory / --memory-swap <limit>  memory ceiling; swap pinned to the same
#                                     value so the limit actually bites
#   --cap-drop ALL + --cap-add DAC_OVERRIDE  drop every Linux capability except
#                                     the one root needs for the bind mount
#   --security-opt no-new-privileges  setuid binaries cannot escalate
#   --init                            Docker's init is PID 1 and reaps
#                                     orphans; with `sleep infinity` as
#                                     PID 1 nothing did, so every process
#                                     `timeout -k` killed or a binary left
#                                     behind stayed a zombie, holding one
#                                     of the --pids-limit slots for the
#                                     container's life (issue #519)
#
# The container still runs as root: the bind-mounted work root is owned by the
# host user, whose uid is not portable across machines and is absent on
# Windows, so a fixed non-root uid would break cobc's write of the compiled
# binary into /work. Root is *neutralized* by the controls above (network,
# pids, memory, capabilities, privilege escalation) rather than dropped. See
# `.okf/mock/runtime.md` (Threat model) for the full rationale and residual risk.
#
# Why DAC_OVERRIDE is added back: sandboxes are created host-side by
# `tempfile.mkdtemp` (mode 0700, owned by the host uid) and bind-mounted in.
# Container-root reads the .cbl and writes the compiled binary through that
# mount purely via CAP_DAC_OVERRIDE -- the capability that lets root bypass
# file permission bits -- so `--cap-drop ALL` alone makes cobc fail with
# "Permission denied" on host-owned files. DAC_OVERRIDE only bypasses DAC
# checks on the already-isolated /work mount; the caps that matter for
# container escape (SYS_ADMIN, NET_RAW, SETUID/SETGID, MKNOD, ...) stay dropped.
PIDS_LIMIT = 512
MEMORY_LIMIT = "1g"

_HARDENING_FLAGS: tuple[str, ...] = (
    "--network",
    "none",
    "--pids-limit",
    str(PIDS_LIMIT),
    "--memory",
    MEMORY_LIMIT,
    "--memory-swap",
    MEMORY_LIMIT,
    "--cap-drop",
    "ALL",
    "--cap-add",
    "DAC_OVERRIDE",
    "--security-opt",
    "no-new-privileges",
    "--init",
)


def _image_tag(
    dockerfile_text: str | None = None,
    hardening_flags: tuple[str, ...] | None = None,
    work_root: Path | None = None,
) -> str:
    """8-char content hash of docker/Dockerfile PLUS the hardening flags
    `docker run` applies at container-creation time, used as the image
    tag so that editing EITHER changes the tag, `docker image inspect`
    misses, and `ensure_toolchain` rebuilds/recreates instead of silently
    reusing a stale image or a running container whose hardening no
    longer matches what's in source. The flags are never baked into the
    Dockerfile itself, so without folding them in here, editing
    _HARDENING_FLAGS alone left IMAGE -- and therefore
    ensure_toolchain's only recreate signal -- unchanged: an
    already-running container would silently keep whatever hardening it
    started with (audit finding F2).

    The work root, the container's one bind mount, is folded in too
    (#66): when it moves (the per-user state layout), the tag changes, the
    image is re-tagged from the build cache and the container recreated
    with the new mount, instead of a container still mounting the old
    folder."""
    if dockerfile_text is None:
        dockerfile_text = (_DOCKER_CONTEXT / "Dockerfile").read_text(encoding="utf-8")
    if hardening_flags is None:
        hardening_flags = _HARDENING_FLAGS
    if work_root is None:
        work_root = WORK_ROOT
    digest_input = (
        dockerfile_text
        + "\x00"
        + "\x00".join(hardening_flags)
        + "\x00"
        + work_root.as_posix()
    )
    return hashlib.sha256(digest_input.encode()).hexdigest()[:8]


WORK_ROOT = toolchains_dir() / "work"
#: `compile_source(mainframe_signs=True)` (`lu mock run --signs mainframe`):
#: a signed DISPLAY field keeps its sign the way z/OS does once the file is
#: transcoded to ASCII (`{` and A to I for a positive last digit, `}` and J
#: to R for a negative one), so data taken off a mainframe is read as it
#: is and the files the program writes carry the same characters. Without
#: it GnuCOBOL uses its own ASCII form (a plain digit, `p` to `y`).
MAINFRAME_SIGN_FLAG = "-fsign=EBCDIC"
_TAG = _image_tag()
IMAGE = f"lucille-gnucobol:{_TAG}"
# One container per tag (issue #523): with one shared name, two lucille versions
# on one machine (or every xdist worker after a tag change) removed each
# other's container as "stale" while its `docker exec` calls were in flight.
CONTAINER = f"lucille-cobc-{_TAG}"
#: Older lucille versions' container names: `lucille-cobc` (before #523) and
#: `lucille-cobc-<tag>`.
_CONTAINER_NAME_RE = re.compile(r"lucille-cobc(-[0-9a-f]{8})?")


class DockerNotAvailableError(RuntimeError):
    """Raised when the Docker daemon (or CLI) cannot be reached or the
    toolchain image/container cannot be brought up."""


#: The backend-neutral name `runtime/toolchain.py` documents; the native
#: backend raises the same class.
ToolchainNotAvailableError = DockerNotAvailableError


def to_container_path(host_path: Path, work_root: Path = WORK_ROOT) -> str:
    """Map a host path under `work_root` to its /work path inside the
    container. The bind mount is `work_root -> /work`, established once at
    container creation, so only paths under the work root are visible to
    `docker exec`."""
    try:
        rel = host_path.resolve().relative_to(work_root.resolve())
    except ValueError:
        raise ValueError(
            f"{host_path} is not under the Docker work root {work_root}; "
            f"only files inside the work root are visible to the container"
        ) from None
    return "/work/" + rel.as_posix()


def _daemon_hint() -> str:
    """Guidance appended to Docker-unavailable errors; evaluated lazily so
    importing this module does not probe the platform or freeze the hint."""
    from lucille.mock.runtime.gnucobol_download import setup_hint

    return (
        "Docker is required: lu mock compiles and runs COBOL inside a "
        "GnuCOBOL container. Start Docker Desktop (or the docker service) "
        "and re-run. No Docker? Compile with GnuCOBOL on this machine instead: "
        f"{setup_hint()}, and leave LUCILLE_MOCK_TOOLCHAIN unset (or point "
        "LUCILLE_MOCK_GNUCOBOL_HOME at a GnuCOBOL you unpacked yourself). "
        "'lu mock setup --check' checks either setup."
    )


def _docker_program() -> str:
    """The absolute path of the docker CLI, found on PATH outside the
    current folder: a bare "docker" is also looked up in the current folder
    (CreateProcess on Windows) and in empty or relative PATH entries, so a
    docker.exe in the project lu mock runs from would run."""
    docker = find_executable("docker")
    if docker is None:
        raise DockerNotAvailableError(f"{_daemon_hint()} (docker is not on PATH)")
    return docker


def _docker(*args: str, timeout: int = 600) -> subprocess.CompletedProcess[Any]:
    """Run a docker CLI command, translating a missing/broken CLI into
    DockerNotAvailableError."""
    try:
        return subprocess.run(
            [_docker_program(), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DockerNotAvailableError(f"{_daemon_hint()} ({exc})") from exc


# One docker inspect yields both facts ensure_toolchain needs about the
# container: whether it is running, and which image it was created from.
_CONTAINER_INSPECT_FORMAT = "{{.State.Running}} {{.Config.Image}}"


def _inspect_container(timeout: int = 30) -> tuple[bool, str] | None:
    """Return (running, image) for the toolchain container, or None if no
    container with that name exists. `timeout` is overridable so the
    dashboard's read-only probe can enforce its own shorter PROBE_TIMEOUT
    (2026-08-12 audit Finding 18)."""
    state = _docker(
        "inspect", "-f", _CONTAINER_INSPECT_FORMAT, CONTAINER, timeout=timeout
    )
    if state.returncode != 0:
        return None
    running, _, image = state.stdout.strip().partition(" ")
    return running == "true", image


def _start_container() -> None:
    start = _docker("start", CONTAINER, timeout=60)
    if start.returncode != 0:
        raise DockerNotAvailableError(
            f"failed to start container {CONTAINER}:\n{start.stderr.strip()}"
        )


#: How often, and how far apart, the loser of a `docker run --name` race
#: inspects for the winner's container. Docker takes the name before the
#: container can be inspected, so with eight xdist workers starting at once
#: a single inspect found nothing and the loser failed its whole session.
_RACE_INSPECTS = 10
_RACE_INSPECT_DELAY = 0.5


def _inspect_race_winner() -> tuple[bool, str] | None:
    """The race winner's container as `_inspect_container` reports it, or
    None if none appears within `_RACE_INSPECTS` inspects."""
    for attempt in range(_RACE_INSPECTS):
        found = _inspect_container()
        if found is not None:
            return found
        if attempt + 1 < _RACE_INSPECTS:
            time.sleep(_RACE_INSPECT_DELAY)
    return None


def _adopt_race_winner(running: bool, image: str, recreate_on_stale: bool) -> None:
    """Use the container that won a `docker run --name` race: as it is if
    running, started if stopped, recreated if made from another image."""
    if image != IMAGE:
        # The race winner made it from another image (another version shares
        # no name since #523, so something else did). Adopting it would
        # bypass the stale-image safeguard ensure_toolchain's main path
        # enforces (2026-08-12 audit Finding 17) -- remove and recreate
        # once, same as that path.
        if not recreate_on_stale:
            raise DockerNotAvailableError(
                f"container {CONTAINER} keeps reappearing with "
                f"image {image!r} (expected {IMAGE}) -- something "
                f"else keeps creating it; retry when it is done"
            )
        rm = _docker("rm", "-f", CONTAINER, timeout=60)
        if rm.returncode != 0 and "no such container" not in rm.stderr.lower():
            raise DockerNotAvailableError(
                f"container {CONTAINER} was created from image "
                f"{image!r} (expected {IMAGE}) and could not be "
                f"removed for recreation:\n{rm.stderr.strip()}"
            )
        _create_container(_recreate_on_stale=False, _rerun_if_none_appears=False)
        return
    if not running:
        _start_container()


def _create_container(
    _recreate_on_stale: bool = True, _rerun_if_none_appears: bool = True
) -> None:
    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    run = _docker(
        "run",
        "-d",
        "--name",
        CONTAINER,
        *_HARDENING_FLAGS,
        "-v",
        f"{WORK_ROOT.as_posix()}:/work",
        IMAGE,
        "sleep",
        "infinity",
    )
    if run.returncode == 0:
        return
    # Concurrent first invocations race on `docker run --name`: the loser
    # gets "name already in use" even though the winner's container is
    # perfectly usable. Re-check instead of failing.
    if "already in use" in run.stderr:
        found = _inspect_race_winner()
        if found is not None:
            _adopt_race_winner(*found, _recreate_on_stale)
            return
        if _rerun_if_none_appears:
            # The name was taken but no container ever showed up: the
            # winner's own create failed after reserving it, which frees the
            # name again. Run once more rather than fail this process.
            _create_container(_recreate_on_stale, _rerun_if_none_appears=False)
            return
    raise DockerNotAvailableError(
        f"failed to start container {CONTAINER}:\n{run.stderr.strip()}"
    )


def ensure_toolchain(force_rebuild: bool = False) -> None:
    """Bring the toolchain up: daemon reachable, image built, container
    running *and created from the current image*. Idempotent; called by
    both `lu mock setup` and every `lu mock run` (so the container is
    restarted if it died, and recreated if docker/Dockerfile changed --
    the content-hash tag in IMAGE only helps if a stale container is not
    silently reused).

    `force_rebuild` (only ever passed by `lu mock setup --rebuild`,
    never by the implicit per-run call) rebuilds even when an image
    already exists for the current content-hash tag, with `--no-cache
    --pull` so a change in the *base* image (not just this repo's
    Dockerfile, which the content hash already catches) is picked up
    too."""
    info = _docker("info", timeout=30)
    if info.returncode != 0:
        raise DockerNotAvailableError(f"{_daemon_hint()}\n{info.stderr.strip()}")

    image = _docker("image", "inspect", IMAGE, timeout=30)
    if image.returncode != 0 or force_rebuild:
        build_args = ["build", "-t", IMAGE]
        if force_rebuild:
            build_args += ["--no-cache", "--pull"]
        build_args.append(str(_DOCKER_CONTEXT))
        build = _docker(*build_args)
        if build.returncode != 0:
            raise DockerNotAvailableError(
                f"failed to build image {IMAGE}:\n{build.stderr.strip()}"
            )
        if force_rebuild:
            # `docker build -t IMAGE` re-tags the same content-hash tag
            # onto the *new* image ID, so the stale-image check below
            # (which compares tag strings) would keep a container created
            # from the old image -- and every subsequent compile would
            # still run in the toolchain the user just asked to replace.
            # Drop the container unconditionally so it is recreated from
            # the freshly built image.
            rm = _docker("rm", "-f", CONTAINER, timeout=60)
            if rm.returncode != 0 and "no such container" not in rm.stderr.lower():
                raise DockerNotAvailableError(
                    f"image {IMAGE} was rebuilt but container {CONTAINER} "
                    f"could not be removed for recreation:\n{rm.stderr.strip()}"
                )

    found = _inspect_container()
    if found is None:
        _create_container()
        return
    running, container_image = found
    if container_image != IMAGE:
        # A container under this version's name but from another image (one
        # created by hand, say). Reusing it would defeat the content-hash
        # tag entirely: every compile would keep running in a toolchain this
        # version did not build. Remove and recreate. Another version's
        # container has another name and is never removed (issue #523).
        rm = _docker("rm", "-f", CONTAINER, timeout=60)
        if rm.returncode != 0 and "no such container" not in rm.stderr.lower():
            raise DockerNotAvailableError(
                f"container {CONTAINER} was created from image "
                f"{container_image!r} (expected {IMAGE}) and could not be "
                f"removed for recreation:\n{rm.stderr.strip()}"
            )
        # "No such container" means a concurrent invocation racing on the
        # same stale-image check already removed it -- same race as the
        # "already in use" recovery below, just on the other end of the
        # remove-then-recreate sequence. Proceed to create/adopt either way.
        _create_container()
        return
    if not running:
        _start_container()


def other_containers(timeout: int = 30) -> list[str]:
    """The toolchain containers other lucille versions created, sorted, or none
    when Docker cannot list them. Nothing here removes them: another
    version's run may be using one right now (issue #523)."""
    try:
        listed = _docker(
            "ps",
            "-a",
            "--filter",
            "name=lucille-cobc",
            "--format",
            "{{.Names}}",
            timeout=timeout,
        )
    except DockerNotAvailableError:
        return []
    if listed.returncode != 0:
        return []
    return sorted(
        name
        for name in listed.stdout.split()
        if name != CONTAINER and _CONTAINER_NAME_RE.fullmatch(name)
    )


#: Text the docker CLI (or this module, on its own client-side failures)
#: writes to stderr when the toolchain itself failed rather than the COBOL
#: it was asked to compile or run. A compile or run carrying one of these
#: says nothing about the program, so a caller that scores verdicts
#: (`lu mock mutate`) must not read it as one (issue #347).
DOCKER_FAILURE_MARKERS: tuple[str, ...] = (
    "Error response from daemon",
    "Cannot connect to the Docker daemon",
    "No such container",
    "lu mock: could not run docker exec",
    "the docker daemon may be wedged",
)


def docker_failure_line(stderr: str) -> str | None:
    """The first stderr line that says the toolchain failed, or None."""
    for line in stderr.splitlines():
        if any(marker in line for marker in DOCKER_FAILURE_MARKERS):
            return line.strip()
    return None


def toolchain_failure(timeout: int = 30) -> str | None:
    """Why the toolchain container cannot run anything right now, or None
    when it is up. Read-only: unlike `ensure_toolchain` it never starts,
    builds or recreates anything, so it is cheap enough to ask after every
    compile or run whose outcome could have been the container dying under
    it rather than the program's own doing."""
    try:
        found = _inspect_container(timeout=timeout)
    except DockerNotAvailableError as exc:
        return str(exc).splitlines()[0]
    if found is None:
        return f"container {CONTAINER} no longer exists"
    running, _ = found
    if not running:
        return f"container {CONTAINER} stopped"
    return None


def container_identity(timeout: int = 30) -> str | None:
    """The toolchain container's ID and start time, or None when it cannot
    be inspected. Two reads around a compile+run that differ mean the
    container was restarted in between -- by another `mutate --jobs`
    worker, typically -- so the run was cut off even though the container
    is up again by the time anyone asks `toolchain_failure()`."""
    state = _docker(
        "inspect", "-f", "{{.Id}} {{.State.StartedAt}}", CONTAINER, timeout=timeout
    )
    if state.returncode != 0:
        return None
    return state.stdout.strip() or None


def cobc_version(timeout: int = 30) -> str:
    """First line of `cobc --version` from inside the container.
    `timeout` is overridable for the dashboard probe (Finding 18)."""
    result = _docker("exec", CONTAINER, "cobc", "--version", timeout=timeout)
    if result.returncode != 0:
        raise DockerNotAvailableError(
            f"could not query cobc inside {CONTAINER}:\n{result.stderr.strip()}"
        )
    return result.stdout.splitlines()[0] if result.stdout else "unknown"


def _compile_flags(
    source_path: Path,
    extra_sources: Sequence[Path],
    *,
    coverage: bool,
    trace: bool,
    debug: bool,
    mainframe_signs: bool,
    dialect: Any | None = None,
) -> list[str]:
    flags: list[str] = [
        "-free",
        # GnuCOBOL's default dialect doesn't implement the IBM
        # compiler-directing statements (EJECT, SKIP1/SKIP2/SKIP3) that
        # real z/OS mainframe sources use between paragraphs/sections --
        # `-std=mvs` is what makes those compile instead of erroring out.
        "-std=mvs",
        # ...but -std=mvs also turns on `arithmetic-osvs`, GnuCOBOL's OS/VS
        # intermediate-result emulation, and GnuCOBOL 3.2's implementation
        # of it is wrong: `COMPUTE X = P * (1 - D)` gives 0 whenever D is
        # zero (also `P * (1 + D)`, `(1 - D) * P`, `P * (ONE - D)`). A
        # differential run of 2,283 random +, - and * expressions got 393
        # wrong with it on and none with it off. Enterprise COBOL does not
        # use the OS/VS rules anyway, and divisions come out the same both
        # ways, so the setting buys nothing and costs false failures.
        "-fno-arithmetic-osvs",
        *not_reserved_flags(_prepared(source_path, extra_sources)),
    ]
    if coverage:
        flags.append("--coverage")
    if trace:
        # -ftraceall only *generates* the trace hooks. It emits nothing on
        # its own -- COB_SET_TRACE at run time is what actually turns
        # tracing on (see run_binary's trace_path).
        flags.append("-ftraceall")
    if debug:
        flags.append("-g")
    if mainframe_signs:
        flags.append(MAINFRAME_SIGN_FLAG)
    if dialect is not None:
        # [mock.dialect] (collating sequence, TRUNC, signs), the same
        # flags the native compile adds.
        for flag in dialect.cobc_flags():
            if flag not in flags:
                flags.append(flag)
    return flags


def _cache_key_for(
    source_path: Path,
    extra_sources: Sequence[Path],
    cmd_flags: Sequence[str],
    *,
    coverage: bool,
    debug: bool,
) -> str | None:
    from lucille.mock.runtime.binary_cache import (
        cache_enabled,
        compute_cache_key,
        reads_copybooks,
    )

    if coverage or debug or not cache_enabled():
        return None
    try:
        if reads_copybooks([source_path, *extra_sources]):
            return None
        return compute_cache_key(
            source_path,
            extra_sources,
            compiler_version=IMAGE,
            flags=cmd_flags,
            target=f"docker:{IMAGE}",
            env={},
        )
    except OSError:
        return None


def compile_source(
    source_path: Path,
    coverage: bool = False,
    trace: bool = False,
    debug: bool = False,
    extra_sources: Sequence[Path] = (),
    mainframe_signs: bool = False,
    dialect: Any | None = None,
) -> CompileResult:
    """Compile a free-form COBOL source file (which must live under
    WORK_ROOT) inside the container. The binary is written next to the
    source with no suffix -- it is a Linux ELF that only ever executes
    inside the container.

    `coverage=True` adds GnuCOBOL's own `--coverage` flag, which builds on
    gcc's gcov machinery (cobc transpiles COBOL to C): the resulting
    binary, once executed, writes a `.gcda` file next to itself that
    `run_gcov` (below) turns into a per-COBOL-line report. See
    design/mock/2026-07-17-coverage-reporting-design.md.

    `debug=True` adds `-g`, enabling gdb to set breakpoints directly
    against the compiled `.cbl` (verified empirically -- see
    design/mock/2026-07-22-dap-debugger-design.md's Empirical basis). This also
    causes cobc to emit a sibling `<name>.c.l.h` header with a COBOL-name
    comment on every generated local variable declaration, which
    `src/lucille/mock/debug/variable_map.py` parses. Orthogonal to `coverage` and
    `trace`; a debug session needs neither.

    `-w container_dir` pins the compiler process's working directory to
    the source's own per-run sandbox, mirroring `run_binary` below. This
    matters specifically for `coverage=True`: gcov's machinery bakes the
    `.gcno` path into the compiled binary based on the *compiler's* CWD
    at compile time, not the absolute `-x`/`-o` paths passed on the
    command line. Without `-w`, cobc compiles with the container's
    default `WORKDIR /work` (see src/lucille/mock/runtime/docker/Dockerfile) as
    its CWD, so the `.gcno`/`.gcda` pair silently lands at the shared
    `/work` root instead of next to the sandboxed source -- `run_gcov`
    then never finds it there and always reports "no coverage data
    produced", even though the binary ran and exited normally.
    """
    from lucille.mock.runtime.binary_cache import lookup_binary, store_binary

    container_source = to_container_path(source_path, WORK_ROOT)
    binary_path = source_path.with_suffix("")
    container_binary = to_container_path(binary_path, WORK_ROOT)
    container_dir = container_source.rsplit("/", 1)[0]
    flags = _compile_flags(
        source_path,
        extra_sources,
        coverage=coverage,
        trace=trace,
        debug=debug,
        mainframe_signs=mainframe_signs,
        dialect=dialect,
    )
    try:
        docker_prog = _docker_program()
    except DockerNotAvailableError as exc:
        return CompileResult(
            success=False,
            binary_path=None,
            stdout="",
            stderr=f"lu mock: could not run docker exec: {exc}\n",
        )
    cache_key = _cache_key_for(
        source_path, extra_sources, flags, coverage=coverage, debug=debug
    )
    if cache_key is not None and lookup_binary(cache_key, binary_path):
        return CompileResult(
            success=True,
            returncode=0,
            binary_path=binary_path,
            stdout="",
            stderr="",
            cached=True,
        )
    # Wrapped in the same in-container `timeout -k` run_binary uses for
    # the execute phase: without it, the host-side subprocess.run(timeout=)
    # below only kills the LOCAL `docker exec` client on expiry -- a
    # pathological source that makes cobc hang leaves it orphaned inside
    # the shared, long-lived container, burning CPU/PIDS_LIMIT against
    # every other run sharing it (audit finding F1). 585s leaves a 15s
    # margin under the host-side 600s guard, the same ratio run_binary
    # uses between its container and host timeouts.
    # `extra_sources` (USE REAL CALL, design/mock/2026-11-01-real-call-integration-
    # design.md): the instrumented real subprograms, compiled into the same
    # executable so the program's CALL resolves to them.
    cmd = [
        "exec",
        "-w",
        container_dir,
        CONTAINER,
        "timeout",
        "-k",
        "5",
        "585",
        "cobc",
        *flags,
        "-x",
        container_source,
        *(to_container_path(extra, WORK_ROOT) for extra in extra_sources),
        "-o",
        container_binary,
    ]
    try:
        result = subprocess.run(
            [docker_prog, *cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return CompileResult(
            success=False,
            binary_path=None,
            stdout="",
            stderr=(
                f"lu mock: docker exec cobc timed out after 600s "
                f"(the docker daemon may be wedged): {exc}\n"
            ),
        )
    except OSError as exc:
        return CompileResult(
            success=False,
            binary_path=None,
            stdout="",
            stderr=f"lu mock: could not run docker exec: {exc}\n",
        )
    success = result.returncode == 0 and binary_path.exists()
    if success and cache_key is not None:
        store_binary(cache_key, binary_path)
    return CompileResult(
        success=success,
        returncode=result.returncode,
        binary_path=binary_path if success else None,
        stdout=result.stdout,
        # cobc links the same libxml2, so the warning run_binary drops can
        # reach the console from the compile too.
        stderr=_LIBXML_VERSION_WARNING_RE.sub("", result.stderr or ""),
    )


#: libxml2's own startup check, printed by every binary the image's Debian
#: GnuCOBOL build links (`Warning: program compiled against libxml 212
#: using older 209`). Harmless -- libcob runs fine against the older
#: library -- but it reached the console on every run, passing ones
#: included, and read as something broken.
_LIBXML_VERSION_WARNING_RE = re.compile(
    r"^Warning: program compiled against libxml \d+ using older \d+\r?\n?",
    re.MULTILINE,
)


def _exec_binary(
    argv: list[str], *, timeout: float
) -> subprocess.CompletedProcess[Any]:
    """Run `docker exec` of a test binary with its output read in bounded
    memory, through the native backend's capped reader.

    It used `subprocess.run(capture_output=True)`: a case looping over a
    DISPLAY printed ~160 MB in 5 seconds and all of it was held, several
    times over (400 MB of output peaked at 1.2 GB), enough to take a runner
    down (2026-11-05; the native backend was fixed earlier the same day).
    Raises `subprocess.TimeoutExpired` (with `not_kept`) and `OSError` like
    `subprocess.run`."""
    import os

    from lucille.mock.runtime._proc import _not_kept_note, _run_capped

    returncode, stdout, stderr, dropped = _run_capped(
        argv, cwd=Path.cwd(), env=dict(os.environ), timeout=timeout
    )
    return subprocess.CompletedProcess(
        argv, returncode, stdout, stderr + _not_kept_note(dropped).encode()
    )


#: Runs a traced binary (`"$@"`, its `timeout` command) with its trace file
#: (`$1`) a FIFO in the container's own file system: the first `$3` bytes
#: read from it are kept and copied into the sandbox (`$2`) once the binary
#: is done, the rest is read and dropped, and the script exits with the
#: binary's status.
#:
#: GnuCOBOL writes the trace a line at a time; written straight into the
#: bind mount, every line crossed Docker Desktop's host file share: NIST
#: IX106A's 36 MB trace took 210 s that way and 2.4 s through /tmp, so its
#: tests job ran past the 30 s timeout on Windows (2026-11-26). Through
#: /tmp a looping case writes about 1.4 GB in 30 s, hence the cap
#: (`TRACE_BYTE_CAP`, all the host reads) applied as it is written, not
#: after: no disk fills, and the copy stays within `_TRACE_COPY_SECONDS`.
#: The rest is drained rather than refused so the binary never meets a
#: closed pipe (SIGPIPE would end a looping case before its timeout).
#:
#: fd 4 holds the FIFO open read-write, so neither side's open blocks on
#: the other (a binary that dies before tracing never opens it); closing it
#: once the binary is done is the reader's end of file. A timed-out run
#: keeps the trace it wrote; a run that traced nothing leaves no file. The
#: binary runs as a job waited for with the shell's stderr sent to
#: /dev/null, its own on fd 3 -> stderr: dash reports a foreground job a
#: signal killed ("Segmentation fault", "Killed") on its stderr whatever
#: the redirection, which a direct `timeout` never printed. fd 5 saves the
#: shell's own stdin across the background job so a traced brokered run
#: (`docker exec -i`) delivers broker responses to `"$@"`, while a non-brokered
#: run still sees /dev/null; the background FIFO reader and parent shell close
#: fd 5 (`5<&-`) so the stdin pipe never stays open past the binary's exit.
_TRACED_RUN = (
    'src=$1 dst=$2 cap=$3; shift 3; mkfifo "$src"; exec 4<>"$src"; exec 5<&0; '
    '{ head -c "$cap" > "$src.head"; cat > /dev/null; } < "$src" 4>&- 5<&- & '
    '{ "$@" <&5 2>&3 4>&- 5<&- & wait $!; rc=$?; } 3>&2 2>/dev/null; '
    "exec 4>&- 5<&-; wait; "
    'if [ -s "$src.head" ]; then cat "$src.head" > "$dst"; fi; '
    'rm -f "$src" "$src.head"; exit $rc'
)

#: Extra host-side seconds a traced run gets for the copy above:
#: TRACE_BYTE_CAP through Docker Desktop's file share takes a few seconds.
_TRACE_COPY_SECONDS = 30


def _trace_scratch(container_dir: str, trace_path: Path) -> tuple[str, str]:
    """Where a traced run writes its trace inside the container, and where
    the host reads it back (inside the bind-mounted sandbox). The scratch
    name carries the sandbox's, which is unique per run, because the one
    container serves every run at once (`mutate --jobs`, parallel suites)."""
    sandbox = container_dir.rsplit("/", 1)[-1]
    scratch = f"/tmp/{sandbox}-{trace_path.name}"
    return scratch, to_container_path(trace_path, WORK_ROOT)


def _finalize_execution(
    exit_code: int, stdout: str, stderr: str, timeout_seconds: int
) -> ExecutionResult:
    cleaned_stderr = _LIBXML_VERSION_WARNING_RE.sub("", stderr)
    if exit_code == TIMEOUT_EXIT_CODE:
        cleaned_stderr += (
            f"lu mock: binary timed out after {timeout_seconds}s "
            f"(a mocked CALL may have removed a loop's terminating "
            f"condition, producing an infinite loop)\n"
        )
    return ExecutionResult(
        exit_code=exit_code,
        stdout=stdout,
        stderr=cleaned_stderr,
    )


def run_binary(
    binary_path: Path,
    timeout_seconds: int = 30,
    trace_path: Path | None = None,
    broker_handler: Any | None = None,
) -> ExecutionResult:
    """Run a compiled binary inside the container, from its own sandbox
    directory. coreutils `timeout` enforces the limit container-side and
    exits 124 on expiry, matching TIMEOUT_EXIT_CODE; `-k 5` escalates to
    SIGKILL five seconds later so a binary that ignores SIGTERM cannot
    keep burning CPU as an orphan in the persistent container. The
    host-side subprocess timeout is a wider guard against `docker exec`
    itself hanging."""
    # `timeout 0` disables the container-side kill (issue #306): no caller
    # may switch off what keeps a hung binary from becoming an orphan.
    timeout_seconds = max(1, int(timeout_seconds))
    container_binary = to_container_path(binary_path, WORK_ROOT)
    container_dir = container_binary.rsplit("/", 1)[0]
    trace_env: list[str] = [
        arg
        for name, value in binary_run_env().items()
        for arg in ("-e", f"{name}={value}")
    ]
    timed = ["timeout", "-k", "5", str(timeout_seconds), container_binary]
    command = timed
    if trace_path is not None:
        # COB_TRACE_FILE is always set explicitly: left unset, GnuCOBOL can
        # spill trace onto stderr and pollute the run's diagnostics. Trace
        # never reaches stdout, so the __LUCILLE__ protocol stays parseable
        # either way.
        scratch, container_trace = _trace_scratch(container_dir, trace_path)
        trace_env += [
            "-e",
            "COB_SET_TRACE=yes",
            "-e",
            f"COB_TRACE_FILE={scratch}",
            "-e",
            "COB_TRACE_FORMAT=%P|%S|%L",
        ]
        command = [
            "sh",
            "-c",
            _TRACED_RUN,
            "sh",
            scratch,
            container_trace,
            str(TRACE_BYTE_CAP + 1),
            *timed,
        ]
    host_timeout = timeout_seconds + 15
    if trace_path is not None:
        host_timeout += _TRACE_COPY_SECONDS
    if broker_handler is not None:
        # `USE REAL SQL`: the binary's requests are answered over the
        # `docker exec -i` pipes, as the native toolchain answers them.
        from lucille.mock.runtime.broker import run_brokered_process

        try:
            brokered, _ = run_brokered_process(
                [
                    _docker_program(),
                    "exec",
                    "-i",
                    "-w",
                    container_dir,
                    *trace_env,
                    CONTAINER,
                    *command,
                ],
                cwd=Path.cwd(),
                handler=broker_handler,
                timeout_seconds=int(host_timeout),
            )
        except DockerNotAvailableError as exc:
            return ExecutionResult(NOT_FOUND_EXIT_CODE, "", f"{exc}\n")
        return _finalize_execution(
            brokered.exit_code, brokered.stdout, brokered.stderr, timeout_seconds
        )
    try:
        result = _exec_binary(
            [
                _docker_program(),
                "exec",
                "-w",
                container_dir,
                *trace_env,
                CONTAINER,
                *command,
            ],
            # Bytes, decoded below -- not text=True. Text mode decodes
            # strictly, so one DISPLAY of a field holding a non-UTF-8 byte
            # (HIGH-VALUES, a COMP field, an EBCDIC-ish literal) raised
            # UnicodeDecodeError out of the whole run; and its universal
            # newlines turned a lone CR inside a DISPLAYed value into LF,
            # cutting a __LUCILLE__ FAIL/RECORD marker in two before
            # parse_stdout's LF-only split ever saw it.
            timeout=host_timeout,
        )
    except subprocess.TimeoutExpired as exc:
        from lucille.mock.runtime._proc import _not_kept_note

        return ExecutionResult(
            exit_code=TIMEOUT_EXIT_CODE,
            stdout=_coerce_output(exc.stdout),
            stderr=(
                _coerce_output(exc.stderr)
                + _not_kept_note(getattr(exc, "not_kept", 0))
                + f"lu mock: docker exec did not return within "
                f"{host_timeout}s (container-side timeout is "
                f"{timeout_seconds}s; the docker daemon may be wedged)\n"
            ),
        )
    except (OSError, DockerNotAvailableError) as exc:
        return ExecutionResult(
            exit_code=NOT_FOUND_EXIT_CODE,
            stdout="",
            stderr=f"lu mock: could not run docker exec: {exc}\n",
        )
    return _finalize_execution(
        result.returncode,
        _coerce_output(result.stdout),
        _coerce_output(result.stderr),
        timeout_seconds,
    )


@dataclass
class GcovResult:
    success: bool
    gcov_text: str
    stderr: str


def run_gcov(source_path: Path) -> GcovResult:
    """Run gcov against the .gcda file a --coverage-compiled binary
    (compile_source(..., coverage=True)) writes once it has executed,
    returning the resulting <name>.cbl.gcov text -- a per-COBOL-line
    report `report/coverage.py`'s `parse_gcov` can turn into a
    CoverageReport.

    The .gcda file is only written by the C runtime's coverage-dump
    handler on normal process exit; a binary killed by run_binary's
    timeout SIGKILL never reaches it, so that case is detected up front
    and reported as a clean, explanatory failure rather than a confusing
    gcov error about a missing file."""
    gcda_path = source_path.with_suffix(".gcda")
    if not gcda_path.exists():
        return GcovResult(
            success=False,
            gcov_text="",
            stderr=(
                "lu mock: no coverage data produced (the binary did not "
                "exit normally, so its coverage-dump handler never ran)\n"
            ),
        )
    container_source = to_container_path(source_path, WORK_ROOT)
    container_dir = container_source.rsplit("/", 1)[0]
    try:
        result = subprocess.run(
            [
                _docker_program(),
                "exec",
                "-w",
                container_dir,
                CONTAINER,
                "timeout",
                "-k",
                "5",
                "50",
                "gcov",
                gcda_path.name,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired, DockerNotAvailableError) as exc:
        return GcovResult(
            success=False, gcov_text="", stderr=f"lu mock: gcov failed: {exc}\n"
        )
    if result.returncode != 0:
        return GcovResult(success=False, gcov_text="", stderr=result.stderr)
    gcov_path = source_path.parent / (source_path.name + ".gcov")
    if not gcov_path.exists():
        return GcovResult(
            success=False,
            gcov_text="",
            stderr=f"lu mock: gcov did not produce {gcov_path.name}\n",
        )
    return GcovResult(
        success=True,
        gcov_text=gcov_path.read_text(encoding="utf-8", errors="replace"),
        stderr="",
    )


def start_gdb_session(binary_path: Path) -> subprocess.Popen[Any]:
    """Spawn a long-lived `gdb --interpreter=mi2` process attached to a
    `debug=True`-compiled binary inside the container, returning a live
    handle instead of a completed result -- the first function in this
    module that does not follow the "run to completion" pattern every
    other function here uses (compile_source/run_binary/run_gcov all
    invoke `docker exec`, wait, and return).

    Verified empirically (design/mock/2026-07-22-dap-debugger-design.md): MI over
    `docker exec -i` works with no TTY and no `gdbserver`/`target remote`
    transport needed, and ptrace works under the container's existing
    hardening flags (gdb tracing its own forked child does not need
    CAP_SYS_PTRACE). The caller (`src/lucille/mock/debug/gdb_session.py`) owns
    reading/writing this process's stdio and closing it.
    """
    container_binary = to_container_path(binary_path, WORK_ROOT)
    container_dir = container_binary.rsplit("/", 1)[0]
    return subprocess.Popen(
        [
            _docker_program(),
            "exec",
            "-i",
            "-w",
            container_dir,
            CONTAINER,
            "gdb",
            "-q",
            "--interpreter=mi2",
            container_binary,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        # A DISPLAY of an uninitialized/garbage alphanumeric field -- the
        # exact thing someone debugging a data bug would inspect -- can
        # contain a byte that isn't valid in the default strict decoding,
        # which raised an uncaught UnicodeDecodeError deep inside
        # GdbSession.readline() and killed the whole session (audit
        # finding F5). errors="replace" degrades that one line instead of
        # crashing, matching runtime/executor.py's existing convention
        # for decoding subprocess output that may contain garbage bytes.
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )


def _prepared(source_path: Path, extra_sources: Sequence[Path]) -> str:
    """Prepare every source cobc compiles (`prepare_free_source`) and return
    their combined text so `not_reserved_flags` inspects all compiled sources."""
    texts = [prepare_free_source(source_path)]
    texts.extend(prepare_free_source(extra) for extra in extra_sources)
    return "\n".join(texts)
