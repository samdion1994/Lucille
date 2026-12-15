"""Host-native GnuCOBOL toolchain, the default backend.

`runtime/toolchain.py` selects it unless `LUCILLE_MOCK_TOOLCHAIN=docker`
asks for the hardened container (`docker_toolchain.py`); no command
imports it directly. The GnuCOBOL it runs is, in order:

1. the tree named by `LUCILLE_MOCK_GNUCOBOL_HOME` (the lu mock VS Code
   extension points it at the tree it bundles);
2. a `cobc` on PATH (the Windows all-in-one installer, Homebrew, a
   distribution package, a hand build), used as installed -- but only a
   GnuCOBOL 3.2 or later release (`MIN_PATH_VERSION`): an older one, a
   pre-release (`3.2-dev`), or one whose `--version` cannot be read, is
   ignored. On Windows, with no cobc on PATH, the installer's own folder is
   looked in too (`_installer_home`);
3. the tree `lu mock setup` downloaded (`gnucobol_download.py`). No tree is
   published, so today nothing is downloaded: a machine with no GnuCOBOL
   gets `install_guide`'s instruction for its platform instead.

The user's own GnuCOBOL (2) wins over the downloaded one (3): installing
it is a deliberate act, it is the compiler their own `cobc -x` uses, and
it means a working install never costs a ~100 MB download (or fails a run
offline because one could not happen). A tree downloaded before cobc was
installed stays on disk as the fallback for a cobc later removed or
downgraded. To force the pinned tree, point `LUCILLE_MOCK_GNUCOBOL_HOME` at
it (`<toolchains>/gnucobol/<release>/gnucobol`; `lu cache info` shows
where the toolchains folder is).

A tree (1 and 3) is laid out like an installed GnuCOBOL prefix:

    <home>/bin/cobc[.exe]           the compiler (and, on Windows, gcc too)
    <home>/lib/libcob.*             libcob and the GMP it links
    <home>/include/libcob.h, gmp.h  what the generated C includes
    <home>/share/gnucobol/config    the -std=... dialect files
    <home>/share/gnucobol/copy      the bundled copybooks

cobc bakes absolute paths for every one of those in at build time, which is
exactly the "COB_CONFIG_DIR issues" the Docker-only decision (2026-07-04)
was about. Every one of them has an environment override, and `_env()` sets
them all from the tree's own location, so the tree works wherever it was
unpacked. A `cobc` found on PATH outside Windows (2) is left to the paths it
was built with, which are right for an installed package: Homebrew's, for
one, keeps gmp.h outside GnuCOBOL's own prefix. On Windows the MinGW builds
need the overrides wherever they come from.

What this does *not* bundle is a C compiler on Linux and macOS: cobc
transpiles COBOL to C and calls the system one (`gcc` / Xcode's `clang`).
`ensure_toolchain` checks for it up front and says what to install. A
Windows tree is expected to be one of the MinGW GnuCOBOL distributions,
which carry their own gcc in `bin/`.

Threat model, compared to the container: compiled tests run as the user,
on the host, with the user's network and files. Native became the default
on 2026-11-20 because Docker is the larger obstacle for most users (a big
install, admin rights, a licence at larger companies); the container stays
one variable away for CI and for suites from someone else's repository. The container's hardening
flags (`docker_toolchain._HARDENING_FLAGS`) have no equivalent here; the
only guard kept is the timeout, which kills the binary's whole process
group. That is the same trust a developer extends to `cobc -x && ./prog`
on their own program, which is what the extension's users are doing.
The MCP server's runners use the same default (decided on 2026-11-21,
#62): an agent served by `lu mcp` in a checkout can compile and run
that checkout's COBOL natively, and the README's "Any MCP client" section
says so and names `LUCILLE_MOCK_TOOLCHAIN=docker` for untrusted repositories.
"""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lucille.core.paths import find_executable
from lucille.mock._state import toolchains_dir
from lucille.mock.runtime._proc import (
    _ACTIVE as _ACTIVE,
)
from lucille.mock.runtime._proc import (
    MARKER_CAPTURE_BYTES as MARKER_CAPTURE_BYTES,
)
from lucille.mock.runtime._proc import (
    STDERR_CAPTURE_BYTES as STDERR_CAPTURE_BYTES,
)
from lucille.mock.runtime._proc import (  # noqa: F401 -- re-exported
    STDOUT_CAPTURE_BYTES as STDOUT_CAPTURE_BYTES,
)
from lucille.mock.runtime._proc import (
    FileCapReached as FileCapReached,
)
from lucille.mock.runtime._proc import (
    _CappedStdout as _CappedStdout,
)
from lucille.mock.runtime._proc import (
    _drain as _drain,
)
from lucille.mock.runtime._proc import (
    _not_kept_note as _not_kept_note,
)
from lucille.mock.runtime._proc import (
    _run as _run,
)
from lucille.mock.runtime._proc import (
    _run_capped as _run_capped,
)
from lucille.mock.runtime._proc import (
    install_termination_handler as install_termination_handler,
)
from lucille.mock.runtime._proc import (
    kill_active_children as kill_active_children,
)
from lucille.mock.runtime._proc import (
    kill_tree as kill_tree,
)
from lucille.mock.runtime.compiler import CompileResult
from lucille.mock.runtime.docker_toolchain import (
    _LIBXML_VERSION_WARNING_RE,
    MAINFRAME_SIGN_FLAG,
    DockerNotAvailableError,
    GcovResult,
)
from lucille.mock.runtime.executor import (
    NOT_FOUND_EXIT_CODE,
    TIMEOUT_EXIT_CODE,
    TRACE_BYTE_CAP,
    ExecutionResult,
    _coerce_output,
    binary_run_env,
)
from lucille.mock.runtime.reserved_words import not_reserved_flags, prepare_free_source

if TYPE_CHECKING:
    from lucille.mock.runtime._trace_fifo import CappedTraceFifo

#: The one name every command catches; the Docker module defines it, and
#: both backends raise it, so callers stay backend-agnostic.
ToolchainNotAvailableError = DockerNotAvailableError

HOME_ENV = "LUCILLE_MOCK_GNUCOBOL_HOME"

#: Shown where the Docker backend shows its container name.
CONTAINER = "native"
WORK_ROOT = toolchains_dir() / "work"

_EXE = ".exe" if sys.platform == "win32" else ""

# Same flags as the container compile; see docker_toolchain.compile_source.
# `-fno-arithmetic-osvs`: -std=mvs turns on an OS/VS arithmetic emulation
# that GnuCOBOL 3.2 gets wrong (see docker_toolchain.compile_source).
_COBC_DIALECT_FLAGS: tuple[str, ...] = ("-free", "-std=mvs", "-fno-arithmetic-osvs")

#: stderr text this module writes when the toolchain, not the program,
#: failed -- read by `mutate` the way it reads docker's own errors.
NATIVE_FAILURE_MARKERS: tuple[str, ...] = (
    "lu mock: could not run cobc",
    "lu mock: cobc timed out",
    "GnuCOBOL toolchain missing",
)


def _path_home() -> Path | None:
    """The prefix of the `cobc` on PATH (`<prefix>/bin/cobc`), or None.
    Never one in the current folder (`find_executable`), which Windows'
    lookup would search first."""
    found = find_executable(f"cobc{_EXE}")
    return Path(found).resolve().parent.parent if found else None


#: Where the Windows installers put GnuCOBOL (`install_guide`): the user
#: install is `%LOCALAPPDATA%\Programs\GnuCOBOL 4.0`, the machine one a
#: `GnuCOBOL*` folder under Program Files.
_WINDOWS_INSTALL_PARENTS = (
    ("LOCALAPPDATA", "Programs"),
    ("ProgramW6432", ""),
    ("ProgramFiles", ""),
)


def _on_windows() -> bool:
    """A call, so mypy checks `_installer_home` on every platform."""
    return sys.platform == "win32"


def _folder_version_key(path: Path) -> tuple[tuple[int, ...], str]:
    """Sort `GnuCOBOL 10.0` ahead of `GnuCOBOL 9.0` (numbers numerically,
    then folder name as a tie-breaker)."""
    nums = tuple(int(part) for part in re.findall(r"\d+", path.name))
    return (nums, path.name)


def _installer_home() -> Path | None:
    """A GnuCOBOL the Windows installer put in its usual folder, the highest
    version first, or None (always None outside Windows). The installer
    adds cobc to PATH, but a terminal, an editor or an agent that was open
    during the install keeps its old PATH; looking here means the install
    is found without restarting them."""
    if not _on_windows():
        return None
    for variable, child in _WINDOWS_INSTALL_PARENTS:
        value = os.environ.get(variable, "").strip()
        if not value:
            continue
        try:
            homes = sorted(
                Path(value, child).glob("GnuCOBOL*"),
                key=_folder_version_key,
                reverse=True,
            )
        except OSError:
            continue
        for home in homes:
            if (home / "bin" / "cobc.exe").is_file():
                return home
    return None


def _found_home() -> Path | None:
    """The prefix of the cobc on PATH, else the Windows installer's."""
    return _path_home() or _installer_home()


#: The oldest GnuCOBOL accepted from PATH: the pinned trees are 3.2, and
#: 3.1 / 2.2 (still what some distributions ship) differ in dialect support
#: and coverage output.
MIN_PATH_VERSION: tuple[int, ...] = (3, 2)
MIN_PATH_VERSION_TEXT = ".".join(map(str, MIN_PATH_VERSION))
_VERSION_PROBE_TIMEOUT = 10


#: `cobc (GnuCOBOL) 3.2.0` (Ubuntu prints four parts, `3.1.2.0`), and the
#: old name `cobc (OpenCOBOL) 1.1.0`. Anchored on the product name, so no
#: other `X.Y` on the line is taken for the version. The last group is
#: whatever follows the numbers: `-dev.0`, `-rc1`, `-early-dev.0`.
_VERSION_RE = re.compile(
    r"\((?:GnuCOBOL|OpenCOBOL)\)\s+(\d+)\.(\d+)(?:\.(\d+))?(?:\.(\d+))?(\S*)"
)


def _parse_version(line: str) -> tuple[int, ...] | None:
    """`(3, 2, 0)` from `cobc (GnuCOBOL) 3.2.0`, or None when the line is
    not a GnuCOBOL/OpenCOBOL version line."""
    match = _VERSION_RE.search(line)
    if match is None:
        return None
    return tuple(int(part) for part in match.groups()[:4] if part is not None)


def _is_prerelease(line: str) -> bool:
    """Whether the version carries a `-` suffix (`3.2-dev.0`, `3.2-rc1`,
    `4.0-early-dev.0`). Pre-releases never qualify: 3.2 trunk snapshots
    predate much of what the gate is for, and 4.0-early-dev is a separate,
    unreleased branch. Other trailing text (`+build` metadata, a comma) is
    not a pre-release."""
    match = _VERSION_RE.search(line)
    return match is not None and match.group(5).startswith("-")


#: Successful `cobc --version` lines by (path, mtime_ns, size), kept for
#: the life of the process.
_VERSION_CACHE: dict[tuple[str, int, int], str] = {}
#: When a `cobc --version` failed, by the same key: a failure is reused for
#: `_VERSION_FAILURE_TTL` seconds only. Long enough that a broken or
#: hanging cobc on PATH costs one probe per minute, not one per compile and
#: per run (a 10 s timeout each); short enough that a probe which timed out
#: once (an antivirus scanning a fresh cobc.exe) is retried soon. A new
#: binary (another mtime or size) is probed at once.
_VERSION_FAILURES: dict[tuple[str, int, int], float] = {}
_VERSION_FAILURE_TTL = 60.0


def _version_line(cobc: str, stamp: tuple[int, int]) -> str:
    """The first line of `cobc --version`, run once per binary per process
    when it succeeds and at most once a minute while it fails (`stamp`, the
    file's mtime and size, notices a reinstall); "" when it cannot run. One
    short subprocess; never downloads anything."""
    key = (cobc, *stamp)
    cached = _VERSION_CACHE.get(key)
    if cached is not None:
        return cached
    failed_at = _VERSION_FAILURES.get(key)
    if failed_at is not None and time.monotonic() - failed_at < _VERSION_FAILURE_TTL:
        return ""
    line = _run_version(cobc)
    if line:
        _VERSION_CACHE[key] = line
        _VERSION_FAILURES.pop(key, None)
    else:
        _VERSION_FAILURES[key] = time.monotonic()
    return line


def _run_version(cobc: str) -> str:
    try:
        result = subprocess.run(
            [cobc, "--version"],
            env=_env(Path(cobc).parent.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_VERSION_PROBE_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if result.returncode != 0 or not result.stdout.strip():
        return ""
    return result.stdout.strip().splitlines()[0].strip()


def _cobc_cache_key(cobc: Path) -> tuple[str, int, int] | None:
    try:
        info = cobc.stat()
    except OSError:
        return None
    return (str(cobc), info.st_mtime_ns, info.st_size)


def _path_cobc_version(home: Path) -> str:
    """`cobc --version`'s first line for the cobc under `home`, or ""."""
    cobc = home / "bin" / f"cobc{_EXE}"
    cache_key = _cobc_cache_key(cobc)
    if cache_key is None:
        return ""
    return _version_line(cache_key[0], (cache_key[1], cache_key[2]))


@dataclass(frozen=True)
class PathCobc:
    """The `cobc` on PATH and whether it is new enough to use."""

    home: Path
    version: str
    parsed: tuple[int, ...] | None
    prerelease: bool = False

    @property
    def qualifies(self) -> bool:
        return (
            self.parsed is not None
            and not self.prerelease
            and self.parsed >= MIN_PATH_VERSION
        )

    def shortfall(self) -> str:
        """`, older than GnuCOBOL 3.2` / `, a pre-release`, or "" when the
        version could not be read (`describe` says so)."""
        if self.parsed is None:
            return ""
        if self.prerelease:
            return f", a pre-release, not GnuCOBOL {MIN_PATH_VERSION_TEXT} or later"
        return f", older than GnuCOBOL {MIN_PATH_VERSION_TEXT}"

    @property
    def cobc(self) -> Path:
        return self.home / "bin" / f"cobc{_EXE}"

    def describe(self) -> str:
        """`cobc (GnuCOBOL) 3.1.2 at /usr/bin/cobc`, for a message."""
        if not self.version:
            return f"{self.cobc} (its --version could not be read)"
        if self.parsed is None:
            return f"{self.cobc} (unrecognized version {self.version!r})"
        return f"{self.version} at {self.cobc}"

    def rejection(self) -> str:
        """Why this cobc is not used, and how to fix that."""
        return (
            f"the cobc on PATH is {self.describe()}, but lu mock needs "
            f"GnuCOBOL {MIN_PATH_VERSION_TEXT} or later: upgrade it, set "
            f"{HOME_ENV} to a GnuCOBOL {MIN_PATH_VERSION_TEXT} tree, or set "
            f"LUCILLE_MOCK_TOOLCHAIN=docker"
        )


def _probe_home(home: Path) -> PathCobc:
    line = _path_cobc_version(home)
    return PathCobc(
        home=home,
        version=line,
        parsed=_parse_version(line),
        prerelease=_is_prerelease(line),
    )


def path_cobc() -> PathCobc | None:
    """The `cobc` on PATH (or in the Windows installer's folder) with its
    version, or None when there is none. If PATH has an older or unreadable
    cobc and the Windows installer has a qualifying one, the installer wins.
    Runs `cobc --version` at most once per process; never downloads."""
    on_path = _path_home()
    installer = _installer_home()
    if on_path is not None:
        probed = _probe_home(on_path)
        if probed.qualifies or installer is None or installer == on_path:
            return probed
        alt = _probe_home(installer)
        return alt if alt.qualifies else probed
    if installer is None:
        return None
    return _probe_home(installer)


def gnucobol_home() -> Path | None:
    """The GnuCOBOL this backend runs, or None when there is none: the
    `LUCILLE_MOCK_GNUCOBOL_HOME` tree, else the prefix of a GnuCOBOL 3.2+
    `cobc` on PATH, else the downloaded tree (the module docstring says why
    the user's own install wins). Read-only: never downloads, never
    writes (`doctor` and the dashboard probe rely on it)."""
    from lucille.mock.runtime import gnucobol_download

    value = os.environ.get(HOME_ENV, "").strip()
    if value:
        return Path(value).expanduser()
    found = path_cobc()
    if found is not None and found.qualifies:
        return found.home
    return gnucobol_download.installed_home()


def home_source(home: Path) -> str:
    """Where `home` came from, for setup and doctor to say."""
    from lucille.mock.runtime import gnucobol_download

    if os.environ.get(HOME_ENV, "").strip():
        return HOME_ENV
    if home == gnucobol_download.installed_home():
        return "downloaded by lu mock setup"
    if home == _installer_home() and home != _path_home():
        return "installed, not on PATH in this terminal"
    return "cobc on PATH"


def _relocated(home: Path) -> bool:
    """Whether `_env` points cobc's baked-in paths into `home`: always for
    a tree, never for an installed `cobc` on PATH outside Windows."""
    from lucille.mock.runtime import gnucobol_download

    if sys.platform == "win32" or os.environ.get(HOME_ENV, "").strip():
        return True
    return home != _found_home() or home == gnucobol_download.installed_home()


def _rejected_path_cobc() -> PathCobc | None:
    """The cobc on PATH when there is one too old (or unreadable) to use."""
    found = path_cobc()
    return found if found is not None and not found.qualifies else None


def _missing_message() -> str:
    """No GnuCOBOL: what was looked for, then the one thing to install on
    this platform (`install_guide`)."""
    from lucille.mock.runtime import gnucobol_download, install_guide

    if gnucobol_download.asset() is not None:
        how = "run `lu mock setup` to download GnuCOBOL"
    else:
        how = install_guide.missing_help()
    docker = (
        "Docker works too: start it and set LUCILLE_MOCK_TOOLCHAIN=docker; or "
        f"point {HOME_ENV} at a GnuCOBOL you unpacked yourself"
    )
    rejected = _rejected_path_cobc()
    if rejected is not None:
        where = home_source(rejected.home)
        return (
            f"GnuCOBOL toolchain missing: {where} is {rejected.describe()}, "
            f"but lu mock needs GnuCOBOL {MIN_PATH_VERSION_TEXT} or later. "
            f"To fix: {how}. {docker}"
        )
    return (
        f"GnuCOBOL toolchain missing: no cobc on PATH and no {HOME_ENV}. To "
        f"fix: {how}. {docker}"
    )


def _require_home() -> Path:
    home = gnucobol_home()
    if home is None:
        raise ToolchainNotAvailableError(_missing_message())
    cobc = home / "bin" / f"cobc{_EXE}"
    if not cobc.is_file():
        raise ToolchainNotAvailableError(
            f"GnuCOBOL toolchain missing: no {cobc} ({home_source(home)})"
        )
    return home


def install(force: bool = False) -> Path:
    """Make sure a GnuCOBOL is there, downloading the pinned tree when this
    platform has one and nothing else qualifies (or, for the downloaded
    tree, when `force`). A GnuCOBOL 3.2+ cobc on PATH is used as it is and
    nothing is downloaded, so an offline machine with its own cobc never
    fails here. Progress goes to stderr, so a command's own output stays
    parseable."""
    from lucille.mock.runtime import gnucobol_download

    def log(line: str) -> None:
        print(f"lu mock: {line}", file=sys.stderr, flush=True)

    if os.environ.get(HOME_ENV, "").strip():
        return _require_home()
    found = path_cobc()
    if found is not None and found.qualifies:
        if force:
            log(f"using {found.describe()}; nothing to download")
        return _require_home()
    if gnucobol_download.asset() is None:
        return _require_home()
    # A tree in place goes through `install` too: it returns at once, and
    # deletes a stale `.lucille-verified` (the read-only probe never does).
    try:
        gnucobol_download.install(force=force, log=log)
    except gnucobol_download.DownloadError as exc:
        note = f" ({found.rejection()})" if found is not None else ""
        raise ToolchainNotAvailableError(
            f"GnuCOBOL toolchain missing: {exc}{note}"
        ) from exc
    return _require_home()


def _path_prepend(var: str, *entries: Path) -> str:
    current = os.environ.get(var, "")
    parts = [str(entry) for entry in entries]
    if current:
        parts.append(current)
    return os.pathsep.join(parts)


def _tree_dir(home: Path, name: str) -> Path:
    """`<home>/share/gnucobol/<name>`, an installed prefix's layout, or
    `<home>/<name>` when only that exists: the Windows MinGW distributions
    (Arnold Trembley's) keep `config/` and `copy/` at the root, with the
    runtime modules in `extras/`."""
    installed = home / "share" / "gnucobol" / name
    flat = home / name
    return flat if not installed.is_dir() and flat.is_dir() else installed


def _env(home: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    """The process environment with every path cobc and libcob baked in at
    build time pointed back into `home`. A variable the user already set
    wins, so a hand-tuned COB_CFLAGS (say) is never silently replaced."""
    env = dict(os.environ)
    if not _relocated(home):
        if extra:
            env.update(extra)
        return env
    bin_dir, lib_dir = home / "bin", home / "lib"
    include_dir = home / "include"
    env["PATH"] = (
        _path_prepend("PATH", bin_dir, lib_dir)
        if sys.platform == "win32"
        else (_path_prepend("PATH", bin_dir))
    )
    if sys.platform == "darwin":
        env["DYLD_LIBRARY_PATH"] = _path_prepend("DYLD_LIBRARY_PATH", lib_dir)
    elif sys.platform != "win32":
        env["LD_LIBRARY_PATH"] = _path_prepend("LD_LIBRARY_PATH", lib_dir)
    defaults = {
        "COB_CONFIG_DIR": str(_tree_dir(home, "config")),
        "COB_COPY_DIR": str(_tree_dir(home, "copy")),
        "COB_CFLAGS": (
            f'-pipe -I"{include_dir}" -Wno-unused -fsigned-char -Wno-pointer-sign'
        ),
        "COB_LDFLAGS": f'-L"{lib_dir}"',
        "COB_LIBS": f'-L"{lib_dir}" -lcob',
        "COB_LIBRARY_PATH": str(
            home / "extras" if (home / "extras").is_dir() else lib_dir / "gnucobol"
        ),
    }
    for name, value in defaults.items():
        env.setdefault(name, value)
    if extra:
        env.update(extra)
    return env


@cache
def _cobc_info(home: Path) -> dict[str, str]:
    """`cobc --info`'s KEY : value lines, once per process."""
    result = subprocess.run(
        [str(home / "bin" / f"cobc{_EXE}"), "--info"],
        env=_env(home),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        raise ToolchainNotAvailableError(
            f"lu mock: could not run cobc --info:\n{result.stderr.strip()}"
        )
    info: dict[str, str] = {}
    for line in result.stdout.splitlines():
        key, sep, value = line.partition(":")
        if sep and re.fullmatch(r"[A-Z_]+", key.strip()):
            info.setdefault(key.strip(), value.strip())
    return info


def _c_compiler_hint() -> str:
    if sys.platform == "darwin":
        return "run `xcode-select --install` for Apple's command line tools"
    if sys.platform == "win32":
        return "the GnuCOBOL tree should carry MinGW's gcc in its bin directory"
    return (
        "install gcc (`sudo apt install gcc` / `sudo dnf install gcc` / "
        "`sudo pacman -S gcc`)"
    )


def ensure_toolchain(force_rebuild: bool = False) -> None:
    """Make sure a GnuCOBOL is there (`install`: the first call downloads
    the pinned tree; `force_rebuild` downloads it again), then check it."""
    install(force=force_rebuild)
    check_toolchain()


def check_toolchain() -> None:
    """Check the GnuCOBOL is there and cobc can reach a C compiler. Never
    downloads: the read-only probe in `runtime/status.py` calls this."""
    home = _require_home()
    if _relocated(home):
        config_dir = Path(_env(home)["COB_CONFIG_DIR"])
        if not (config_dir / "default.conf").is_file():
            raise ToolchainNotAvailableError(
                f"GnuCOBOL toolchain missing its dialect files: no default.conf "
                f"in {config_dir} (set COB_CONFIG_DIR to the tree's config folder)"
            )
    _check_c_compiler(home)


def _compiler_program(compiler: str, search: str) -> str:
    """The program in a `COB_CC` value, which may carry flags after it
    (`gcc -m64`) and may be a path with spaces in it, quoted or not: the
    Windows installers set `COB_CC` to an unquoted path to gcc.exe under
    `GnuCOBOL 4.0`, which cobc runs as it is. So the shortest leading part that names a program on `search` wins
    (what CreateProcess does with an unquoted command line), and the first
    word is the answer when none does."""
    text = compiler.strip()
    if text[:1] in ('"', "'"):
        end = text.find(text[0], 1)
        if end > 0:
            return text[1:end]
    for gap in re.finditer(r"\s+|$", text):
        candidate = text[: gap.start()]
        if candidate and find_executable(candidate, search) is not None:
            return candidate
    words = text.split()
    return words[0] if words else text


def _check_c_compiler(home: Path) -> None:
    info = _cobc_info(home)
    compiler = os.environ.get("COB_CC") or info.get("COB_CC") or "gcc"
    search = _env(home)["PATH"]
    program = _compiler_program(compiler, search)
    if find_executable(program, search) is None:
        raise ToolchainNotAvailableError(
            f"GnuCOBOL toolchain missing a C compiler: cobc "
            f"compiles through `{program}`, which is not on PATH -- "
            f"{_c_compiler_hint()}"
        )


def cobc_version(timeout: int = 30) -> str:
    home = _require_home()
    cobc = home / "bin" / f"cobc{_EXE}"
    cache_key = _cobc_cache_key(cobc)
    if cache_key is not None:
        cached = _VERSION_CACHE.get(cache_key)
        if cached is not None:
            return cached
    try:
        result = subprocess.run(
            [str(cobc), "--version"],
            env=_env(home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ToolchainNotAvailableError(f"lu mock: could not run cobc: {exc}") from exc
    if result.returncode != 0:
        raise ToolchainNotAvailableError(
            f"lu mock: could not run cobc --version:\n{result.stderr.strip()}"
        )
    stripped = result.stdout.strip()
    version = stripped.splitlines()[0].strip() if stripped else "unknown"
    if cache_key is not None and stripped:
        _VERSION_CACHE[cache_key] = version
        _VERSION_FAILURES.pop(cache_key, None)
    return version


def docker_failure_line(stderr: str) -> str | None:
    """The first stderr line that says the toolchain failed, or None."""
    for line in stderr.splitlines():
        if any(marker in line for marker in NATIVE_FAILURE_MARKERS):
            return line.strip()
    return None


def toolchain_failure(timeout: int = 30) -> str | None:
    """Why the toolchain cannot run anything right now, or None."""
    del timeout
    try:
        _require_home()
    except ToolchainNotAvailableError as exc:
        return str(exc).splitlines()[0]
    return None


def container_identity(timeout: int = 30) -> str | None:
    """No container restarts under a native run, so there is nothing to
    tell apart; None makes `mutate` skip the restart check."""
    del timeout
    return None


def _cache_key_for(
    source_path: Path,
    extra_sources: Sequence[Path],
    cmd_flags: Sequence[str],
    *,
    home: Path,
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
        # A COPY left for cobc reads a file the key does not cover: a
        # changed copybook would run the old binary.
        if reads_copybooks([source_path, *extra_sources]):
            return None
        version = cobc_version()
        return compute_cache_key(
            source_path,
            extra_sources,
            compiler_version=version,
            flags=cmd_flags,
            target="native",
            env=_env(home),
        )
    except (OSError, ToolchainNotAvailableError):
        return None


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
        *_COBC_DIALECT_FLAGS,
        *not_reserved_flags(_prepared(source_path, extra_sources)),
    ]
    if dialect is not None:
        for flag in dialect.cobc_flags():
            if flag not in flags:
                flags.append(flag)
    if coverage:
        flags.append("--coverage")
    if trace:
        flags.append("-ftraceall")
    if debug:
        flags.append("-g")
    if mainframe_signs and MAINFRAME_SIGN_FLAG not in flags:
        flags.append(MAINFRAME_SIGN_FLAG)
    return flags


def compile_source(
    source_path: Path,
    coverage: bool = False,
    trace: bool = False,
    debug: bool = False,
    extra_sources: Sequence[Path] = (),
    mainframe_signs: bool = False,
    dialect: Any | None = None,
) -> CompileResult:
    """Compile a free-form COBOL source file next to itself, with the same
    flags as the container compile. The compiler runs from the source's
    own directory for the same reason the container one uses `-w`: gcov
    bakes the `.gcno` path in from the compiler's working directory.
    `mainframe_signs`: see `docker_toolchain.MAINFRAME_SIGN_FLAG`."""
    from lucille.mock.runtime.binary_cache import lookup_binary, store_binary

    binary_path = source_path.with_suffix(_EXE)
    try:
        home = _require_home()
    except ToolchainNotAvailableError as exc:
        return CompileResult(False, None, "", f"{exc}\n")
    flags = _compile_flags(
        source_path,
        extra_sources,
        coverage=coverage,
        trace=trace,
        debug=debug,
        mainframe_signs=mainframe_signs,
        dialect=dialect,
    )
    cache_key = _cache_key_for(
        source_path, extra_sources, flags, home=home, coverage=coverage, debug=debug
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
    # `extra_sources`: the instrumented USE REAL CALL subprograms, linked
    # into the same executable (they live in the same sandbox directory).
    cmd = [
        str(home / "bin" / f"cobc{_EXE}"),
        *flags,
        "-x",
        source_path.name,
        *(str(extra.relative_to(source_path.parent)) for extra in extra_sources),
        "-o",
        binary_path.name,
    ]
    # cobc's intermediate C goes to TMPDIR; keep it in the sandbox so
    # nothing a run writes outlives the sandbox's cleanup.
    env = _env(home, {"TMPDIR": str(source_path.parent)})
    if sys.platform == "win32":
        env["TEMP"] = env["TMP"] = str(source_path.parent)
    try:
        result = _run(cmd, cwd=source_path.parent, env=env, timeout=600, text=True)
    except subprocess.TimeoutExpired:
        return CompileResult(False, None, "", "lu mock: cobc timed out after 600s\n")
    except OSError as exc:
        return CompileResult(False, None, "", f"lu mock: could not run cobc: {exc}\n")
    success = result.returncode == 0 and binary_path.exists()
    if success and cache_key is not None:
        store_binary(cache_key, binary_path)
    return CompileResult(
        success=success,
        returncode=result.returncode,
        binary_path=binary_path if success else None,
        stdout=result.stdout,
        stderr=result.stderr,
    )


def _finalize_brokered(
    result: ExecutionResult, timeout_seconds: int
) -> ExecutionResult:
    exit_code = _shell_exit(result.exit_code)
    stderr = _LIBXML_VERSION_WARNING_RE.sub("", result.stderr)
    if exit_code == TIMEOUT_EXIT_CODE:
        stderr += (
            f"lu mock: binary timed out after {timeout_seconds}s "
            f"(a mocked CALL may have removed a loop's terminating "
            f"condition, producing an infinite loop)\n"
        )
    return ExecutionResult(exit_code=exit_code, stdout=result.stdout, stderr=stderr)


def run_binary(
    binary_path: Path,
    timeout_seconds: int = 30,
    trace_path: Path | None = None,
    broker_handler: Any | None = None,
) -> ExecutionResult:
    """Run a compiled binary from its own sandbox directory, killing its
    process group once `timeout_seconds` pass (exit 124, as in the
    container). When *broker_handler* is provided, live ``__LUCILLE_REQ__``
    lines are dispatched through :func:`lucille.mock.runtime.broker.run_brokered_process`."""
    timeout_seconds = max(1, int(timeout_seconds))
    try:
        home = _require_home()
    except ToolchainNotAvailableError as exc:
        return ExecutionResult(NOT_FOUND_EXIT_CODE, "", f"{exc}\n")
    with _trace_target(trace_path) as target:
        env = _env(home, binary_run_env() | target.env)
        if broker_handler is not None:
            from lucille.mock.runtime.broker import run_brokered_process

            result, _ = run_brokered_process(
                [str(binary_path)],
                cwd=binary_path.parent,
                env=env,
                handler=broker_handler,
                timeout_seconds=timeout_seconds,
                # The trace's disk limit holds here as in `_run_capped`.
                file_cap=target.file_cap,
                file_cap_note=_trace_cap_note(),
            )
            result = _finalize_brokered(result, timeout_seconds)
        else:
            result = _run_traced(
                binary_path,
                env,
                timeout_seconds,
                target.file_cap,
            )
    if not target.notes:
        return result
    return ExecutionResult(
        result.exit_code, result.stdout, result.stderr + "".join(target.notes)
    )


#: Whether a trace can be capped as it is written (a FIFO, POSIX); on
#: Windows `_run_capped` watches the trace file's size instead.
_TRACE_FIFO = hasattr(os, "mkfifo")

#: Where a trace cannot be cut as it is written (Windows), the bytes of
#: trace the file may reach before the binary is stopped: a disk-safety
#: limit, not the cap. Below it the run goes on, as on POSIX and in the
#: container, and the file is cut back to `TRACE_BYTE_CAP + 1` after it, so
#: every case still reports and only the trace is cut (`traceCut`). At
#: about 47 MB a second a looping case reaches it in some 45 s, past the
#: default 30 s timeout, so the worst case on disk during a run is about
#: 1.4 GB per looping case at that timeout (times the cases run at once).
TRACE_DISK_LIMIT = 2 * 1024 * 1024 * 1024


@dataclass
class _TraceTarget:
    """A run's trace environment, its `_run_capped` file cap, and the
    stderr notes the trace's capture left once the run is over."""

    env: dict[str, str] = field(default_factory=dict)
    file_cap: tuple[Path, int] | None = None
    notes: list[str] = field(default_factory=list)


@contextlib.contextmanager
def _trace_target(trace_path: Path | None) -> Iterator[_TraceTarget]:
    """The trace environment for a run, and what to do with the trace.

    GnuCOBOL writes the trace a line at a time, about 47 MB a second for a
    case that loops until its timeout, and the host reads back only
    `TRACE_BYTE_CAP` bytes: `TRACE_BYTE_CAP + 1` are kept, so `read_trace`
    sees it was cut (`traceCut`), as the Docker toolchain keeps. On POSIX
    the trace goes through a FIFO whose reader keeps them and drains the
    rest (`CappedTraceFifo`). On Windows the file is cut back to them once
    the run is over. A file the binary writes (on Windows, or once a failed
    FIFO reader removed the FIFO) stops it only at `TRACE_DISK_LIMIT`.
    Either way the run itself goes on as it would."""
    target = _TraceTarget()
    if trace_path is None:
        yield target
        return
    keep = TRACE_BYTE_CAP + 1
    target.env = {"COB_SET_TRACE": "yes", "COB_TRACE_FORMAT": "%P|%S|%L"}
    fifo = _open_fifo(trace_path, keep)
    if fifo is not None:
        target.env["COB_TRACE_FILE"] = str(fifo.fifo)
        # Watched too: once a failed reader removes the FIFO, the binary
        # may write a plain file there.
        target.file_cap = (fifo.fifo, TRACE_DISK_LIMIT)
        try:
            yield target
        finally:
            fifo.__exit__(None, None, None)
            if fifo.error is not None:
                target.notes.append(
                    f"lu mock: {fifo.error}; the trace kept may be incomplete\n"
                )
        return
    target.env["COB_TRACE_FILE"] = str(trace_path)
    target.file_cap = (trace_path, TRACE_DISK_LIMIT)
    try:
        yield target
    finally:
        _cut_back(trace_path, keep)


def _open_fifo(trace_path: Path, keep: int) -> CappedTraceFifo | None:
    """A started `CappedTraceFifo` for `trace_path`, or None where no FIFO
    can be made (Windows, or a file system without them)."""
    if not _TRACE_FIFO:
        return None
    from lucille.mock.runtime._trace_fifo import CappedTraceFifo

    fifo = CappedTraceFifo(trace_path, keep)
    try:
        fifo.__enter__()
    except OSError:
        return None
    return fifo


def _cut_back(path: Path, keep: int) -> None:
    """Cut the trace at `path` back to its first `keep` bytes."""
    with contextlib.suppress(OSError):
        if path.stat().st_size > keep:
            os.truncate(path, keep)


def _trace_cap_note() -> str:
    return (
        f"lu mock: the execution trace passed "
        f"{TRACE_DISK_LIMIT // (1024 * 1024 * 1024)} GiB on disk, so the "
        f"binary was stopped there (the trace could not be cut as it was "
        f"written; only its first {TRACE_BYTE_CAP // (1024 * 1024)} MiB are "
        f"read)\n"
    )


def _shell_exit(code: int) -> int:
    """A signal's death (`-N`) as a shell, and so the container's `docker
    exec`, reports it: 128 + N."""
    return 128 - code if code < 0 else code


def _run_traced(
    binary_path: Path,
    env: dict[str, str],
    timeout_seconds: int,
    file_cap: tuple[Path, int] | None,
) -> ExecutionResult:
    """`run_binary` once its environment is set."""
    try:
        exit_code, stdout, stderr, dropped = _run_capped(
            [str(binary_path)],
            cwd=binary_path.parent,
            env=env,
            timeout=timeout_seconds,
            file_cap=file_cap,
        )
    except FileCapReached as exc:
        return ExecutionResult(
            exit_code=_shell_exit(exc.returncode),
            stdout=_coerce_output(exc.stdout),
            stderr=_coerce_output(exc.stderr)
            + _not_kept_note(exc.not_kept)
            + _trace_cap_note(),
        )
    except subprocess.TimeoutExpired as exc:
        return ExecutionResult(
            exit_code=TIMEOUT_EXIT_CODE,
            stdout=_coerce_output(exc.stdout),
            stderr=(
                _coerce_output(exc.stderr)
                + _not_kept_note(getattr(exc, "not_kept", 0))
                + f"lu mock: binary timed out after {timeout_seconds}s "
                f"(a mocked CALL may have removed a loop's terminating "
                f"condition, producing an infinite loop)\n"
            ),
        )
    except OSError as exc:
        return ExecutionResult(
            NOT_FOUND_EXIT_CODE,
            "",
            f"lu mock: could not run {binary_path}: {exc}\n",
        )
    return ExecutionResult(
        exit_code=_shell_exit(exit_code),
        stdout=_coerce_output(stdout),
        stderr=_LIBXML_VERSION_WARNING_RE.sub("", _coerce_output(stderr))
        + _not_kept_note(dropped),
    )


def _resolve(program: str, env: dict[str, str]) -> str | None:
    """`program` looked up on the PATH of `env`, the one the child gets.
    Windows' CreateProcess searches the *parent's* PATH for a bare name and
    ignores `env=`, so the tree's own gcov/gdb are only found this way.
    Never the current folder: `shutil.which` searches it first on Windows,
    even with `path=`, so a gcov.cmd in the project would run."""
    return find_executable(program, env["PATH"])


def _gcov_program(env: dict[str, str]) -> str | None:
    """No bare-name fallback: CreateProcess would search the current folder
    for a `gcov.exe`."""
    program = os.environ.get("LUCILLE_MOCK_GCOV") or "gcov"
    return _resolve(program, env)


def run_gcov(source_path: Path) -> GcovResult:
    """gcov over the `.gcda` a `--coverage` binary wrote; see the Docker
    module's `run_gcov` for why a missing `.gcda` is reported up front."""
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
    try:
        env = _env(_require_home())
        gcov = _gcov_program(env)
        if gcov is None:
            raise ToolchainNotAvailableError("gcov is not on PATH")
        result = _run(
            [gcov, gcda_path.name],
            cwd=source_path.parent,
            env=env,
            timeout=60,
            text=True,
        )
    except (OSError, subprocess.TimeoutExpired, ToolchainNotAvailableError) as exc:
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
    """`gdb --interpreter=mi2` on the host, the same MI session the
    container one gives `debug/gdb_session.py`. Needs gdb on PATH (macOS
    ships lldb, not gdb, so debugging there needs `brew install gdb`)."""
    home = _require_home()
    env = _env(home)
    gdb = _resolve("gdb", env)
    if gdb is None:
        raise ToolchainNotAvailableError(
            "GnuCOBOL toolchain missing gdb: the debugger drives "
            "gdb, which is not on PATH"
        )
    return subprocess.Popen(
        [gdb, "-q", "--interpreter=mi2", str(binary_path)],
        cwd=binary_path.parent,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )


@dataclass(frozen=True)
class NativeFacts:
    """What `runtime/status.py` reports for this backend."""

    home: Path | None
    c_compiler: str | None


def facts() -> NativeFacts:
    home = gnucobol_home()
    compiler = None
    if home is not None and (home / "bin" / f"cobc{_EXE}").is_file():
        try:
            compiler = os.environ.get("COB_CC") or _cobc_info(home).get("COB_CC")
        except (ToolchainNotAvailableError, OSError, subprocess.TimeoutExpired):
            compiler = None
    return NativeFacts(home=home, c_compiler=compiler)


def _prepared(source_path: Path, extra_sources: Sequence[Path]) -> str:
    """Prepare every source cobc compiles (`prepare_free_source`) and return
    their combined text so `not_reserved_flags` inspects all compiled sources."""
    texts = [prepare_free_source(source_path)]
    texts.extend(prepare_free_source(extra) for extra in extra_sources)
    return "\n".join(texts)
