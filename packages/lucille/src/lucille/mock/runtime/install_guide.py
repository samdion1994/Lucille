"""What to do when there is no GnuCOBOL, said the same way everywhere.

Where this lucille pins a GnuCOBOL tree for the machine
(`gnucobol_download.asset()`: Linux x64 and arm64, Windows), the one thing
to do is `lu mock setup`, which downloads it (the first command that needs
a compiler downloads it too); `gnucobol_download.setup_hint` says so.
Everywhere else, and as the way to use a GnuCOBOL of one's own, the
instruction is per platform, from here. It is said by the
error of the first command that needs a compiler, by `lu mock setup` and by
`lu mock setup --check`:

* Windows: SuperBOL's "GnuCOBOL 4.0-alpha All-in-One for Windows", one .msi
  that carries GnuCOBOL, MinGW gcc and gdb and puts cobc on PATH
  (`native_toolchain` also looks in the folders it installs to, for a
  terminal opened before the install);
* macOS: Homebrew's `gnucobol`;
* Linux: the distribution's package where it is 3.2 or later, else a build
  from source (`docs/mock/install-gnucobol.md` has the commands).

No function here touches the machine: they only return text.
"""

from __future__ import annotations

import sys

#: The page of the Windows installer (publisher: SuperBOL / OCamlPro). The
#: page, not the .msi: it always lists the current build.
WINDOWS_AIO_URL = "https://superbol.eu/en/resources/windows-aio-40/"
WINDOWS_AIO_NAME = "GnuCOBOL 4.0 All-in-One for Windows"

#: Where the build-from-source commands and the per-platform notes live.
GUIDE_URL = (
    "https://github.com/samdion1994/Lucille/blob/main/"
    "packages/lucille/docs/mock/install-gnucobol.md"
)

_WINDOWS = (
    f"install the {WINDOWS_AIO_NAME} from {WINDOWS_AIO_URL} (one .msi with "
    "GnuCOBOL and its C compiler; it puts cobc on PATH), then open a new "
    "terminal"
)
_MACOS = (
    "run `brew install gnucobol` (and `xcode-select --install` once for the C compiler)"
)
_LINUX = (
    "install GnuCOBOL 3.2 or later and gcc: `sudo apt install gnucobol3 gcc` "
    "(Debian 13 or later; Ubuntu 24.04's 3.1.2 is refused), `sudo dnf install "
    f"gnucobol gcc` (Fedora), or build it from source: {GUIDE_URL}"
)


def install_hint(platform: str | None = None) -> str:
    """The one instruction for this platform (`sys.platform` by default),
    a clause that reads after "to fix:" and ends without a full stop.
    Where this lucille can download a tree, `gnucobol_download.setup_hint`
    says `lu mock setup` instead."""
    name = sys.platform if platform is None else platform
    if name == "win32":
        return _WINDOWS
    if name == "darwin":
        return _MACOS
    return _LINUX


def missing_help(platform: str | None = None) -> str:
    """`install_hint` plus the way to check, for an error message."""
    return (
        f"{install_hint(platform)}. `lu mock setup --check` then says whether "
        "it was found"
    )
