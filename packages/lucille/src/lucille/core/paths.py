"""Path checks the source loaders share, and the program lookup that
never searches the current folder."""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterable
from pathlib import Path

__all__ = [
    "find_executable",
    "is_within_directory",
    "library_dir_within",
    "windows_system_program",
]


def is_within_directory(path: Path, anchor: Path) -> bool:
    """True when *path* resolves to a location inside *anchor*.

    The path-traversal guard for member loaders, so a crafted member name
    (``../../secret``) or a symlink cannot escape its library directory. Any
    resolution failure counts as "not contained". That includes the
    RuntimeError that Python 3.11 and 3.12 raise for a symlink loop.
    """
    try:
        return path.resolve().is_relative_to(anchor.resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def library_dir_within(directory: Path, base: Path) -> bool:
    """True when the library *directory* (``base / library``, the library
    named by the JCL) stays inside *base* without resolving symlinks.

    Checked lexically, so a library the operator symlinked into *base* is
    searched; an absolute library, or one with a ``..`` segment, is refused.
    ``..`` must be refused before any lexical check: ``LINKED/..`` cleans to
    *base* on paper, but the OS resolves it to the parent of the symlink's
    target, outside *base*.
    """
    if not Path(os.path.abspath(directory)).is_relative_to(os.path.abspath(base)):
        return False
    n = len(base.parts)
    tail = directory.parts[n:] if directory.parts[:n] == base.parts else directory.parts
    return ".." not in tail


def find_executable(
    name: str, path: str | None = None, *, exclude: Iterable[Path] = ()
) -> str | None:
    """The absolute path of the program *name* in one of *path*'s folders
    (default: ``$PATH``), or None: ``shutil.which(name, path=path)``
    without the current folder.

    On Windows ``shutil.which`` searches the current folder before *path*
    (unless NoDefaultCurrentDirectoryInExePath is set), even when *path* is
    given, so a ``cobc.cmd`` planted in the folder a command runs from
    would win. Here each absolute entry is searched on its own; empty and
    relative entries (which name the current folder too) are skipped, and so
    is a match in the current folder or inside any *exclude* folder. A
    *name* with a folder part is a path the caller chose and is looked up
    as given.
    """
    if os.path.dirname(name):
        return shutil.which(name)
    try:
        cwd: Path | None = Path.cwd().resolve()
    except OSError:  # the current folder was deleted
        cwd = None
    skipped = [folder.resolve() for folder in exclude]
    search = os.environ.get("PATH", os.defpath) if path is None else path
    for entry in search.split(os.pathsep):
        folder = entry.strip().strip('"')
        if not folder or not os.path.isabs(folder):
            continue
        # a folder part keeps which() from searching the current folder
        found = shutil.which(os.path.join(folder, name))
        if found is None:
            continue
        where = Path(found).parent.resolve()
        if where != cwd and not any(where.is_relative_to(s) for s in skipped):
            return os.path.abspath(found)
    return None


def windows_system_program(name: str) -> str:
    """The absolute path of the Windows program *name* (``taskkill``) in
    ``%SystemRoot%\\System32``, never looked up on PATH: a bare name handed
    to ``subprocess`` would also be searched for in the current folder (by
    CreateProcess) and in empty or relative PATH entries."""
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return os.path.join(root, "System32", f"{name}.exe")
