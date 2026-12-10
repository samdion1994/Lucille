"""Path checks the source loaders share, and the program lookup that
never searches the current folder."""

from __future__ import annotations

import functools
import ntpath
import os
import shutil
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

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


def _resolve_dir(path: Path) -> Path | None:
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return None


def _is_skipped_location(found: str, cwd: Path | None, skipped: list[Path]) -> bool:
    """True when *found* (or the target it links to) sits in *cwd* or an
    excluded folder, or cannot be resolved."""
    parent = _resolve_dir(Path(found).parent)
    target = _resolve_dir(Path(found))
    if parent is None or target is None:
        return True
    for where in (parent, target.parent):
        if where == cwd or any(where.is_relative_to(s) for s in skipped):
            return True
    return False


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
    except (OSError, RuntimeError):  # the current folder was deleted
        cwd = None
    skipped = [
        resolved for folder in exclude if (resolved := _resolve_dir(folder)) is not None
    ]
    search = os.environ.get("PATH", os.defpath) if path is None else path
    for entry in search.split(os.pathsep):
        folder = entry.strip().strip('"')
        if not folder or not os.path.isabs(folder):
            continue
        # a folder part keeps which() from searching the current folder
        found = shutil.which(os.path.join(folder, name))
        if found is None:
            continue
        if not _is_skipped_location(found, cwd, skipped):
            return os.path.abspath(found)
    return None


def windows_system_program(name: str) -> str:
    """The absolute path of the Windows program *name* (``taskkill``) in the
    System32 folder, never looked up on PATH: a bare name handed to
    ``subprocess`` would also be searched for in the current folder (by
    CreateProcess) and in empty or relative PATH entries.

    The folder is the one Windows reports (``GetSystemDirectoryW``), not
    ``%SystemRoot%``: that variable comes with the caller's environment, and
    ``.``, a relative path or the checkout's own folder would name a copy
    in the checkout. Without the call (not Windows, or it fails),
    ``%SystemRoot%`` counts only as an absolute path with a drive outside
    the current folder, else ``C:\\Windows``.
    """
    folder = _system_directory() or _system_root_fallback()
    return ntpath.join(folder, f"{name}.exe")


@functools.lru_cache(maxsize=1)
def _system_directory() -> str | None:
    return _get_system_directory() if sys.platform == "win32" else None


def _get_system_directory() -> str | None:
    import ctypes

    # Typed Any: WinDLL exists only in the Windows stubs, and mypy must pass
    # on every OS.
    windows_ctypes: Any = ctypes
    try:
        get = windows_ctypes.WinDLL("kernel32").GetSystemDirectoryW
    except (OSError, AttributeError):
        return None
    get.argtypes = (ctypes.c_wchar_p, ctypes.c_uint)
    get.restype = ctypes.c_uint
    buffer = ctypes.create_unicode_buffer(32768)
    size: int = get(buffer, len(buffer))
    return buffer.value if 0 < size < len(buffer) else None


def _system_root_fallback() -> str:
    root = os.environ.get("SystemRoot", "").strip()
    drive, _ = ntpath.splitdrive(root)
    if drive and ntpath.isabs(root) and not _inside_current_folder(root):
        return ntpath.join(ntpath.normpath(root), "System32")
    return r"C:\Windows\System32"


def _inside_current_folder(path: str) -> bool:
    try:
        cwd = os.getcwd()
    except OSError:  # the current folder was deleted
        return False
    if sys.platform == "win32":  # junctions and symlinks
        cwd, path = os.path.realpath(cwd), os.path.realpath(path)
    here = ntpath.normcase(ntpath.normpath(cwd)).rstrip("\\")
    there = ntpath.normcase(ntpath.normpath(path))
    return there == here or there.startswith(here + "\\")
