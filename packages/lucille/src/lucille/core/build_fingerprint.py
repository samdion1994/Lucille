"""One fingerprint of the lucille code that is running, for cache keys (#61).

``__version__`` stays ``1.0.0`` between releases and users run lucille from a
git checkout, so a cache keyed on the version kept serving facts computed
by older analyzer code. Every on-disk cache keys on :func:`build_fingerprint`
instead:

* a wheel, sdist build or the Nuitka binary carries ``lucille/_build_info.py``
  with ``BUILD_FINGERPRINT``, a hash of the source files' contents written
  at build time (``hatch_build.py``, ``scripts/build_executable.sh``);
* a source install (an editable checkout) hashes the package's ``.py``
  files' paths, sizes and modification times once per process, a few
  milliseconds: any edit or pull starts the caches afresh.
"""

from __future__ import annotations

import hashlib
import importlib
from functools import cache
from pathlib import Path

#: The ``lucille`` package folder.
PACKAGE_DIR = Path(__file__).resolve().parent.parent


def source_files(package: Path = PACKAGE_DIR) -> list[Path]:
    """The package's source and data files (a copybook stand-in the
    analyzers read counts as much as a module), sorted; bytecode and
    ``__pycache__`` are left out."""
    return sorted(
        p
        for p in package.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
    )


def content_fingerprint(package: Path = PACKAGE_DIR) -> str:
    """A hash of every source file's path and bytes (what a build bakes)."""
    digest = hashlib.sha256()
    for path in source_files(package):
        if path.name == "_build_info.py":
            continue
        digest.update(path.relative_to(package).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()[:20]


def stat_fingerprint(package: Path = PACKAGE_DIR) -> str:
    """A hash of every source file's path, size and modification time:
    cheap enough to compute at start-up in a checkout."""
    digest = hashlib.sha256()
    for path in source_files(package):
        info = path.stat()
        rel = path.relative_to(package).as_posix()
        digest.update(f"{rel}\0{info.st_size}\0{info.st_mtime_ns}\0".encode())
    return digest.hexdigest()[:20]


def baked_fingerprint() -> str | None:
    """``BUILD_FINGERPRINT`` from ``lucille/_build_info.py``, or None in a
    source install."""
    try:
        module = importlib.import_module("lucille._build_info")
    except ImportError:
        return None
    value = getattr(module, "BUILD_FINGERPRINT", None)
    return str(value) if value else None


@cache
def build_fingerprint() -> str:
    """The fingerprint of the running code: the baked one, else the
    checkout's (see the module docstring)."""
    return baked_fingerprint() or "src-" + stat_fingerprint()


def build_info_source(fingerprint: str) -> str:
    """The text of a ``_build_info.py`` that bakes *fingerprint*."""
    return (
        '"""Written at build time (lucille.core.build_fingerprint); not in git."""\n'
        "\n"
        f'BUILD_FINGERPRINT = "{fingerprint}"\n'
    )


def main() -> int:
    """Print a ``_build_info.py`` for the source tree (the Nuitka script
    writes it into ``src/lucille`` before compiling)."""
    print(build_info_source("build-" + content_fingerprint()), end="")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
