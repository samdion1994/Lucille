"""The Nuitka ``--include-data-files`` flags for every package data file.

Nuitka compiles the modules it can import and copies nothing else, so each
file the package reads through ``Path(__file__)`` (the CICS system copybook
stand-ins, lucille mock's Dockerfile and dashboard assets, ...) needs a flag
of its own. ``scripts/build_executable.sh`` takes them from here rather
than from a hand-kept list, which missed both copybook folders (#60).

Run from ``packages/lucille``; prints one flag per line. ``tests/tools/
test_build_data_files.py`` checks that the flags cover every data file.
"""

from __future__ import annotations

import sys
from pathlib import Path

#: Not data: code, typing markers and the agent and reader notes kept
#: beside the code. A license file ships whatever its suffix: vendored code
#: travels with its license (#338).
_SKIPPED_SUFFIXES = {".py", ".pyc", ".pyi", ".md"}
_SKIPPED_NAMES = {"py.typed"}


def data_files(src: Path) -> list[Path]:
    """Every file under *src* (the folder holding the ``lucille`` package)
    that the binary must carry, sorted."""
    found = []
    for path in sorted((src / "lucille").rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        if "LICENSE" in path.name.upper():
            found.append(path)
            continue
        if path.suffix in _SKIPPED_SUFFIXES or path.name in _SKIPPED_NAMES:
            continue
        found.append(path)
    return found


def flags(src: Path) -> list[str]:
    """One ``--include-data-files=SOURCE=TARGET`` per data file, the source
    relative to *src*'s parent and the target its path in the package."""
    base = src.parent
    return [
        f"--include-data-files={p.relative_to(base).as_posix()}="
        f"{p.relative_to(src).as_posix()}"
        for p in data_files(src)
    ]


def main() -> int:
    for flag in flags(Path("src")):
        print(flag)
    return 0


if __name__ == "__main__":
    sys.exit(main())
