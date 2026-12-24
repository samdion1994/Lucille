"""Shared skip-guard: integration tests need a working GnuCOBOL toolchain --
the native backend with a GnuCOBOL it can find (the default, see
src/lucille/mock/runtime/toolchain.py), or, with LUCILLE_MOCK_TOOLCHAIN=docker
(CI), a reachable Docker daemon.

Without one these tests skip, and a run still looks green. Set
LUCILLE_REQUIRE_TOOLCHAIN=1 (CI does) to make a missing toolchain fail them
instead: a run that is meant to prove a change compiles and runs then cannot
pass without doing so."""

from __future__ import annotations

import functools
import shutil
import subprocess

from tests.mock.integration._require import REQUIRE_ENV, _guard

__all__ = ["REQUIRE_ENV", "requires_coverage", "requires_docker"]


@functools.lru_cache(maxsize=1)
def docker_available() -> bool:
    from lucille.mock.runtime.toolchain import selected

    if selected() == "native":
        from lucille.mock.runtime.native_toolchain import gnucobol_home

        return gnucobol_home() is not None
    if shutil.which("docker") is None:
        return False
    try:
        return (
            subprocess.run(
                ["docker", "info"], capture_output=True, timeout=30, check=False
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


def _unavailable_reason() -> str:
    from lucille.mock.runtime.toolchain import selected

    if selected() == "native":
        return (
            "no toolchain: native GnuCOBOL not installed "
            "(run `lu mock setup` or set LUCILLE_MOCK_TOOLCHAIN=docker)"
        )
    return "no toolchain: Docker daemon not reachable"


requires_docker = _guard(
    docker_available(),
    _unavailable_reason(),
    "missing_toolchain",
)


def pinned_coverage_toolchain() -> bool:
    """Whether exact `--coverage` line counts can be asserted. They are
    pinned against the Docker image's gcc: gcov's idea of which lines are
    executable moves with the C compiler's version (gcc 13 counts 110
    own lines of ACCTPRG.cbl where the image's gcc 14 counts 97), and the
    native toolchain compiles with whatever gcc the host has."""
    from lucille.mock.runtime.toolchain import selected

    return selected() == "docker"


@functools.lru_cache(maxsize=1)
def coverage_toolchain() -> bool:
    """Whether the toolchain's cobc takes `--coverage` (GnuCOBOL 3.2 or
    later): the Docker image does; a native GnuCOBOL 3.1 (Debian / Ubuntu's
    package) does not, and `run --coverage` then stops with "this GnuCOBOL
    does not support --coverage" by design."""
    from lucille.mock.runtime.toolchain import selected

    if selected() == "docker":
        return docker_available()

    from lucille.mock.runtime.native_toolchain import gnucobol_home

    home = gnucobol_home()
    cobc = shutil.which("cobc", path=str(home / "bin")) if home else None
    cobc = cobc or shutil.which("cobc")
    if cobc is None:
        return False
    try:
        result = subprocess.run(
            [cobc, "--help"], capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "--coverage" in result.stdout


requires_coverage = _guard(
    coverage_toolchain(),
    "the toolchain's cobc has no --coverage (needs GnuCOBOL 3.2 or later)",
    "missing_coverage_toolchain",
)
