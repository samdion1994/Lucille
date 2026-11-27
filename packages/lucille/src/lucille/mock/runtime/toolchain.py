"""Which GnuCOBOL toolchain a command compiles and runs with.

Two backends share one module-level interface (`ensure_toolchain`,
`compile_source`, `run_binary`, `run_gcov`, `start_gdb_session`,
`cobc_version`, `toolchain_failure`, `container_identity`,
`docker_failure_line`, `WORK_ROOT`, `CONTAINER`,
`ToolchainNotAvailableError`):

* `native_toolchain` -- GnuCOBOL on the host, the default: the tree in
  `LUCILLE_MOCK_GNUCOBOL_HOME`, else a GnuCOBOL 3.2+ `cobc` on PATH, else
  the one `lucille mock setup` downloads;
* `docker_toolchain` -- the hardened `lucille-cobc-<tag>` container (one per
  lucille version).

`LUCILLE_MOCK_TOOLCHAIN` picks one: `native`, `docker`, or `auto` (the
default). `auto` is native whenever the native backend can work here: a
GnuCOBOL is found (`LUCILLE_MOCK_GNUCOBOL_HOME`, a GnuCOBOL 3.2+ `cobc` on
PATH, or the downloaded tree) or this lucille pins a tree it can download for
this platform (`gnucobol_download.asset()`). A cobc on PATH older than 3.2
does not count. `decision()` also says why, for `lucille mock doctor`.
Only otherwise is it Docker, as it was for everyone before 2026-11-20; so
a lucille with no pinned hashes behaves exactly like the old default instead
of pointing at a download that cannot succeed. Commands call `active()` at run time
and use the module it returns, so a test that monkeypatches
`docker_toolchain.compile_source` still reaches the patched function.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from types import ModuleType

from lucille.mock.runtime.docker_toolchain import DockerNotAvailableError

TOOLCHAIN_ENV = "LUCILLE_MOCK_TOOLCHAIN"
CHOICES = ("auto", "docker", "native")

#: Both backends raise this one class.
ToolchainNotAvailableError = DockerNotAvailableError


@dataclass(frozen=True)
class Selection:
    """The backend the environment selects, and why (for doctor/status)."""

    backend: str
    reason: str


def decision() -> Selection:
    """`docker` or `native`, resolved from the environment, with the reason.

    Under `auto` a `cobc` on PATH counts only when it is GnuCOBOL 3.2 or
    later (`native_toolchain.path_cobc`, one cheap `cobc --version`); an
    older one is ignored, so a machine with a distribution's 3.1.2 stays on
    Docker unless this lucille can download its own 3.2. Never downloads."""
    from lucille.mock._state import ensure_migrated

    ensure_migrated()

    choice = os.environ.get(TOOLCHAIN_ENV, "auto").strip().lower() or "auto"
    if choice not in CHOICES:
        raise ToolchainNotAvailableError(
            f"{TOOLCHAIN_ENV}={choice!r} is not one of {', '.join(CHOICES)}"
        )
    if choice != "auto":
        return Selection(choice, f"{TOOLCHAIN_ENV}={choice}")
    from lucille.mock.runtime import gnucobol_download, native_toolchain

    if os.environ.get(native_toolchain.HOME_ENV, "").strip():
        return Selection("native", f"auto: {native_toolchain.HOME_ENV} is set")
    found = native_toolchain.path_cobc()
    if found is not None and found.qualifies:
        return Selection("native", f"auto: {found.describe()}")
    ignored = ""
    if found is not None:
        ignored = f"; ignored {found.describe()}{found.shortfall()}"
    if gnucobol_download.installed_home() is not None:
        return Selection(
            "native", f"auto: GnuCOBOL downloaded by lucille mock setup{ignored}"
        )
    if gnucobol_download.asset() is not None:
        return Selection(
            "native",
            f"auto: GnuCOBOL {gnucobol_download.GNUCOBOL_VERSION} can be "
            f"downloaded{ignored}",
        )
    return Selection(
        "docker", f"auto: no usable GnuCOBOL and none to download{ignored}"
    )


def selected() -> str:
    """`docker` or `native`, resolved from the environment."""
    return decision().backend


def active() -> ModuleType:
    """The backend module the current environment selects."""
    if selected() == "native":
        from lucille.mock.runtime import native_toolchain

        return native_toolchain
    from lucille.mock.runtime import docker_toolchain

    return docker_toolchain
