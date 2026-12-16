"""Temporary sandbox directories for compiling and running COBOL programs.

Each sandbox holds an owner mark (:data:`OWNER_MARK`, the pid of the `lu
mock` that made it), and a kept one (``--keep-sandbox``) a kept mark too.
A sandbox the run could not remove (SIGKILL, a power cut, a closed Windows
console) is removed by the next `lu mock` that makes one under the same
root, once its owner is gone (:func:`sweep_dead_sandboxes`); a kept one,
or one from a lucille that wrote no mark, is never touched.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger(__name__)

PREFIX = "lucille-mock-"
#: The file naming the pid of the `lu mock` that made the sandbox.
OWNER_MARK = ".lucille-owner"
#: The file that marks a sandbox kept on purpose (``--keep-sandbox``).
KEPT_MARK = ".lucille-kept"


def _make(root: Path | None, *, kept: bool) -> Path:
    if root is not None:
        root.mkdir(parents=True, exist_ok=True)
        sweep_dead_sandboxes(root)
    path = Path(tempfile.mkdtemp(prefix=PREFIX, dir=root))
    try:
        # kept first: a sandbox with an owner mark and no kept mark is swept
        # once its owner is gone, so a failed second write must not be that
        if kept:
            (path / KEPT_MARK).write_text("--keep-sandbox\n", encoding="ascii")
        (path / OWNER_MARK).write_text(str(os.getpid()), encoding="ascii")
    except OSError:
        logger.debug("cannot mark sandbox %s", path, exc_info=True)
    return path


@contextmanager
def sandbox_dir(root: Path | None = None) -> Iterator[Path]:
    """Yield a fresh temp directory, removed on exit.

    With `root`, the sandbox is created under that directory (created if
    missing). The Docker toolchain requires this: only paths under its
    bind-mounted work root are visible inside the container."""
    path = _make(root, kept=False)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@contextmanager
def sandbox_dir_maybe_kept(root: Path | None, keep: bool) -> Iterator[Path]:
    """Like `sandbox_dir`, but when `keep` is True the directory is left on
    disk (and never deleted) instead of being cleaned up on exit."""
    if not keep:
        with sandbox_dir(root=root) as path:
            yield path
        return
    yield _make(root, kept=True)


def sweep_dead_sandboxes(root: Path) -> list[Path]:
    """Remove the sandboxes under *root* whose owner `lu mock` is no longer
    running and that were not kept on purpose; returns the ones removed."""
    removed: list[Path] = []
    try:
        candidates = [p for p in root.iterdir() if p.name.startswith(PREFIX)]
    except OSError:
        return removed
    for path in candidates:
        try:
            if (path / KEPT_MARK).exists():
                continue
            owner = (path / OWNER_MARK).read_text(encoding="ascii").strip()
        except OSError:
            continue  # no mark: an older lucille's, or not a sandbox at all
        if not owner.isdigit() or _alive(int(owner)):
            continue
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            removed.append(path)
    return removed


def _alive(pid: int) -> bool:
    """Whether a process *pid* is running (a pid it cannot ask about is
    taken to be)."""
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        return _alive_windows(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _alive_windows(pid: int) -> bool:  # pragma: no cover - Windows only
    import ctypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return bool(kernel32.GetLastError() == 5)  # access denied: it exists
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return bool(code.value == 259)  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)
