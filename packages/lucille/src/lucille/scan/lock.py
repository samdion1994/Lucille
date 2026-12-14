"""One scan of a database at a time, and what a killed scan left removed.

A scan writes its database beside the old one (``<db>.<random>.tmp``) and
renames it into place when complete (``lucille.scan.store``). A scan stopped
by Ctrl+C or SIGTERM deletes that temporary on the way out
(``lucille.core.interrupt``), but SIGKILL, a power cut or a closed console
window on Windows leaves it, with SQLite's ``-journal`` beside it: on a large
checkout that is hundreds of megabytes nothing would ever remove.

:func:`held` takes an exclusive lock on ``<db>.lock`` for the whole scan:
``lu scan``, the floorplan's live refresh and ``lu mock``'s linked inputs all
scan through ``lucille.scan.runner.scan_repository``, so two of them on the
same database take turns instead of racing (the second waits, saying so once
on stderr) and neither throws away what the other stored meanwhile. The
operating system releases the lock when its holder dies, however it dies, so
a killed scan never blocks the next one. While the lock is held no other scan
of that database is running, so every temporary matching the scan's own
naming is a dead scan's and is deleted.

The lock file itself stays (deleting it would let a waiting scan lock a file
no newer scan can see). Where the file system has no locks (some network
mounts) the scan runs unlocked, as before, and removes nothing.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

__all__ = ["held", "leftovers", "lock_path"]

log = logging.getLogger(__name__)

#: How often a waiting scan tries the lock again.
_POLL_SECONDS = 0.2

#: The databases whose lock a thread of this process holds, with that thread
#: (a nested scan of the same database in that thread goes ahead instead of
#: waiting for itself; another thread waits like another process).
_HELD: set[tuple[str, int]] = set()

#: errno values that mean "another process holds it" (msvcrt reports EACCES
#: or EDEADLOCK, flock EWOULDBLOCK / EAGAIN).
_BUSY = {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, getattr(errno, "EDEADLK", -1)}


def lock_path(db: Path) -> Path:
    """The lock file of the database at *db*: ``<db>.lock`` beside it."""
    return db.with_name(db.name + ".lock")


def leftovers(db: Path) -> list[Path]:
    """The temporaries a scan of *db* writes (``tempfile.mkstemp``'s
    ``<db>.<8 characters>.tmp``) and SQLite's files beside them, present
    now."""
    shape = re.compile(
        re.escape(db.name) + r"\.[A-Za-z0-9_]{8}\.tmp(?:-journal|-wal|-shm)?"
    )
    try:
        names = os.listdir(db.parent)
    except OSError:
        return []
    return sorted(db.parent / name for name in names if shape.fullmatch(name))


def _try_lock(fd: int) -> bool | None:
    """True: locked. False: another process holds it. None: this file
    system cannot lock."""
    try:
        if sys.platform == "win32":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in _BUSY:
            return False
        log.debug("cannot lock the scan lock file", exc_info=True)
        return None
    return True


def _unlock(fd: int) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        # closing the file releases it anyway
        log.debug("cannot unlock the scan lock file", exc_info=True)


def _say(text: str) -> None:
    try:
        print(text, file=sys.stderr, flush=True)
    except (OSError, ValueError, AttributeError):
        log.debug("cannot write to stderr", exc_info=True)


def _remove_leftovers(db: Path) -> None:
    for path in leftovers(db):
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        except OSError:
            log.warning("could not remove %s, left by an earlier scan", path)
        else:
            log.debug("removed %s, left by an earlier scan", path)


#: The descriptors of the lock files this process holds. A forked child (a
#: scan worker under the fork start method) gets copies that share the lock:
#: they are closed in the child, so a parent killed with SIGKILL frees the
#: lock at once instead of when its last worker ends. Closing a copy never
#: unlocks the parent's.
_FDS: set[int] = set()

#: Lock files being opened right now, by path: a fork between ``os.open``
#: and the descriptor reaching :data:`_FDS` cannot hand the child a copy
#: :func:`_close_in_child` misses (it finds such a copy by the file's
#: identity). No lock is taken around a fork, so nothing there can swallow a
#: Ctrl+C or block a forking thread.
_OPENING: list[str] = []


def _open(db: Path) -> int:
    path = str(lock_path(db))
    _OPENING.append(path)
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
        _FDS.add(fd)
        return fd
    finally:
        _OPENING.remove(path)


def _close_in_child() -> None:
    for fd in list(_FDS) + _untracked(_OPENING):
        try:
            os.close(fd)
        except OSError:
            log.debug("lock descriptor %s already closed", fd, exc_info=True)
    _FDS.clear()
    _OPENING.clear()
    _HELD.clear()


def _untracked(paths: list[str]) -> list[int]:
    """The open descriptors (``/dev/fd``) of the files at *paths* that are
    not in :data:`_FDS`: those a fork caught part way through :func:`_open`."""
    files = set()
    for path in paths:
        try:
            st = os.stat(path)
        except OSError:
            continue  # not created yet: nothing of it was inherited
        files.add((st.st_dev, st.st_ino))
    if not files:
        return []
    found = []
    for fd in _open_descriptors():
        try:
            st = os.fstat(fd)
        except OSError:
            continue
        if fd not in _FDS and (st.st_dev, st.st_ino) in files:
            found.append(fd)
    return found


#: Descriptors tried where ``/dev/fd`` cannot be listed (at most).
_MAX_DESCRIPTORS = 65536


def _open_descriptors() -> list[int]:
    """This process's descriptors: ``/dev/fd``, else every number up to the
    descriptor limit (capped at :data:`_MAX_DESCRIPTORS`), which
    :func:`_untracked` then checks one by one."""
    try:
        return [int(name) for name in os.listdir("/dev/fd") if name.isdigit()]
    except OSError:
        log.debug("cannot list /dev/fd", exc_info=True)
    try:
        limit = os.sysconf("SC_OPEN_MAX")
    except (AttributeError, ValueError, OSError):
        limit = -1
    if limit <= 0:
        limit = 1024
    return list(range(min(limit, _MAX_DESCRIPTORS)))


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_close_in_child)


def _acquire(db: Path, say: Callable[[str], None]) -> tuple[int, bool | None]:
    """Open and lock *db*'s lock file, waiting while another process holds
    it (telling *say* once). A lock file renamed over or deleted while this
    one waited is opened again: a lock on a file no longer at that name
    would not keep out a scan that opens the new one. Returns the
    descriptor and :func:`_try_lock`'s answer (True or None)."""
    told = False
    while True:
        fd = _open(db)
        try:
            state = _try_lock(fd)
            while state is False:
                if not told:
                    say(f"lu scan: waiting for another scan of {db} to finish")
                    told = True
                time.sleep(_POLL_SECONDS)
                state = _try_lock(fd)
            if state is None or _still_named(fd, lock_path(db)):
                return fd, state
            _unlock(fd)
        except BaseException:
            _FDS.discard(fd)
            os.close(fd)
            raise
        _FDS.discard(fd)
        os.close(fd)


def _still_named(fd: int, path: Path) -> bool:
    """True when *path* still names the file open at *fd*."""
    try:
        here, there = os.fstat(fd), os.stat(path)
    except OSError:
        return False
    return (here.st_dev, here.st_ino) == (there.st_dev, there.st_ino)


@contextmanager
def held(db: Path, say: Callable[[str], None] = _say) -> Iterator[None]:
    """Hold the scan lock of *db* (waiting for another scan of it to end,
    telling *say* once) and remove what dead scans left beside it."""
    key = (os.path.normcase(str(db)), threading.get_ident())
    if key in _HELD:
        yield
        return
    if db.name.endswith(".lock"):
        # it would be written over another database's lock file, and a scan
        # of that database could then run beside one still holding the old
        raise OSError(
            errno.EINVAL, "a scan database's name cannot end in .lock", str(db)
        )
    db.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd, state = _acquire(db, say)
    except OSError:
        log.debug("no scan lock for %s", db, exc_info=True)
        yield
        return
    try:
        if state is None:
            yield
            return
        _HELD.add(key)
        try:
            _remove_leftovers(db)
            yield
        finally:
            _HELD.discard(key)
            _unlock(fd)
    finally:
        _FDS.discard(fd)
        os.close(fd)
