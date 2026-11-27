"""Finding source files under the paths a command was given.

The language says which suffixes are its sources; this module only walks.
The result is sorted and has no duplicates, so two runs over the same tree
list the same files in the same order.
"""

from __future__ import annotations

import fnmatch
import os
from collections.abc import Iterable, Sequence
from pathlib import Path

__all__ = ["iter_sources"]


def _matches(name: str, suffixes: frozenset[str] | None, globs: Sequence[str]) -> bool:
    if globs and any(fnmatch.fnmatchcase(name, g) for g in globs):
        return True
    if suffixes is None:
        return not globs
    return os.path.splitext(name)[1].lower() in suffixes


def _excluded(relative: str, exclude: Sequence[str]) -> bool:
    name = relative.rsplit("/", 1)[-1]
    return any(
        fnmatch.fnmatchcase(relative, pattern) or fnmatch.fnmatchcase(name, pattern)
        for pattern in exclude
    )


def _walk(directory: Path, recursive: bool) -> Iterable[tuple[Path, str]]:
    """Every file under *directory* that is not hidden and does not sit in a
    hidden directory, with its path relative to *directory*."""
    for root, dirs, files in os.walk(directory):
        dirs[:] = [] if not recursive else [d for d in dirs if not d.startswith(".")]
        base = Path(root)
        for name in files:
            if name.startswith("."):
                continue
            path = base / name
            yield path, path.relative_to(directory).as_posix()


def iter_sources(
    paths: Iterable[str | Path],
    suffixes: Iterable[str] | None = None,
    globs: Sequence[str] = (),
    exclude: Sequence[str] = (),
    recursive: bool = True,
) -> list[Path]:
    """The source files *paths* name.

    A file is taken as given, whatever its name. A directory contributes the
    files under it (only its own files when *recursive* is false) whose
    suffix is one of *suffixes* (any case) or whose name matches one of
    *globs*; with neither, every file. Hidden files and directories are
    skipped, and so is a file whose path relative to the directory, or name,
    matches an *exclude* pattern.
    """
    wanted = None if suffixes is None else frozenset(s.lower() for s in suffixes)
    # Keyed on the resolved path, so a file named twice (``a.cbl`` and
    # ``./a.cbl``, or a file and the directory holding it) is listed once,
    # under the spelling first seen.
    found: dict[Path, Path] = {}

    def add(path: Path) -> None:
        try:
            key = path.resolve()
        except (OSError, RuntimeError):
            # Python 3.11 / 3.12 raise RuntimeError for a symlink loop (3.13
            # returns the path): key it unresolved and list it as 3.13 does,
            # rather than abort the whole walk over one bad entry.
            key = Path(os.path.abspath(path))
        found.setdefault(key, path)

    for given in paths:
        path = Path(given)
        if not path.is_dir():
            add(path)
            continue
        for candidate, relative in _walk(path, recursive):
            if _matches(candidate.name, wanted, globs) and not _excluded(
                relative, exclude
            ):
                add(candidate)
    # Path ordering ignores case on Windows; the string keeps it the same
    # on every platform.
    return sorted(found.values(), key=lambda p: p.as_posix())
