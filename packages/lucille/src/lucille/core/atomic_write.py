"""Replace a file whole or not at all.

``Path.write_text`` truncates the file first and writes after: a command
stopped in between (SIGKILL, a power cut, a full disk) leaves the person's
file empty or cut short. :func:`write_text` writes a temporary beside the file
and renames it over the old one, so the file holds either its old content or
the new, never part of either. It is for files lucille rewrites that a person
owns or edits (``CLAUDE.md``, ``lucille.toml``, a test suite, a baseline);
files lucille can regenerate do not need it.

The temporary's data is synced to disk before the rename, and on POSIX the
folder after it, so a power cut also leaves the old file or the new one. That
last part holds only where the folder can be synced: Windows has no folder
sync, and a file system that refuses one (``EINVAL``, ``ENOTSUP`` and the
like) is left at that, so there a power cut just after the rename may bring
back the old file (never an empty or partial one). A file
the writer may not write is refused (``PermissionError``) as an in-place
write would be, though the folder would let it be renamed over. A symbolic
link is followed (the file it names is replaced, the link stays). The file
keeps who may read and write it: permission bits, flags and extended
attributes (``shutil.copystat``: a POSIX ACL is one), owner and group, copied
again if its owner changes them meanwhile; on Windows ``ReplaceFileW`` keeps
its DACL and owner. Where that cannot be done (another user's file, an ACL
that will not copy) the file is written in place instead, as
``Path.write_bytes`` would, giving up only the all-or-nothing part. A
temporary left by a process killed before the rename is named
``.lucille-<random>.tmp``.
"""

from __future__ import annotations

import errno
import logging
import os
import secrets
import shutil
import stat
import sys
from pathlib import Path

__all__ = ["write_bytes", "write_text"]

log = logging.getLogger(__name__)


def write_bytes(path: Path | str, data: bytes) -> None:
    """Replace *path*'s content with *data* in one rename (or, where the
    replacement could not get the old file's owner, group or ACL, write it
    in place as ``Path.write_bytes`` would)."""
    target = Path(os.path.realpath(path))
    existed = target.exists()
    if existed and not os.access(target, os.W_OK):
        # a rename needs only the folder's write right: keep the file's own
        # refusal, as an in-place write would
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(target))
    # A short name of its own: one built from the target's could pass the
    # file system's name limit where the target's does not.
    temporary = target.with_name(f".lucille-{secrets.token_hex(6)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    # a new file gets what a plain open() would give it (0o666 less the umask)
    handle = os.open(temporary, flags, 0o600 if existed else 0o666)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            kept = not existed or _keep_access(target, temporary, out.fileno())
            # data and the attributes just copied, both before the rename
            os.fsync(out.fileno())
        if kept:
            _replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    if not kept:
        temporary.unlink(missing_ok=True)
        _write_in_place(target, data)
        return
    _sync_folder(target.parent)


#: Tries at copying the old file's attributes while its owner changes them.
_COPY_TRIES = 3


def _keep_access(old: Path, new: Path, fd: int) -> bool:
    """Give *new* (open at *fd*) what *old* has besides its bytes: mode,
    flags and extended attributes (``shutil.copystat``), owner and group,
    then today's times. Copied again when *old* changed meanwhile (its
    ctime moved). False when *new* would not grant the same access: owner
    or group cannot be set, or the POSIX ACL did not come across."""
    for _ in range(_COPY_TRIES):
        seen = os.stat(old)
        shutil.copystat(old, new)
        if not _keep_owner(fd, seen) or not _same_acl(old, new):
            return False
        os.utime(new)
        if os.stat(old).st_ctime_ns == seen.st_ctime_ns:
            return True
    return False


def _keep_owner(fd: int, seen: os.stat_result) -> bool:
    """Give the file at *fd* *seen*'s owner and group (POSIX), and its mode
    again (a chown clears set-user-ID and set-group-ID). False when that is
    not allowed."""
    if sys.platform == "win32":
        return True
    mine = os.fstat(fd)
    if (mine.st_uid, mine.st_gid) == (seen.st_uid, seen.st_gid):
        return True
    try:
        os.fchown(fd, seen.st_uid, seen.st_gid)
        os.fchmod(fd, stat.S_IMODE(seen.st_mode))
    except OSError:
        log.debug("cannot give the replacement %s's owner", fd, exc_info=True)
        return False
    return True


#: The extended attribute holding a file's POSIX access ACL (Linux).
_ACL = "system.posix_acl_access"


def _same_acl(old: Path, new: Path) -> bool:
    """True when *new* has *old*'s POSIX access ACL (or neither has one, or
    the platform has none)."""
    if not hasattr(os, "getxattr"):
        return True
    return _acl(old) == _acl(new)


def _acl(path: Path) -> bytes | None:
    try:
        return os.getxattr(path, _ACL)
    except OSError:
        return None  # none set, or no ACLs here


def _write_in_place(target: Path, data: bytes) -> None:
    """Overwrite *target*'s own bytes: it keeps every attribute, but a
    command stopped part way leaves it part written, as before
    :func:`write_bytes` existed."""
    log.debug("%s written in place to keep its access", target)
    with open(target, "r+b") as out:
        out.write(data)
        out.truncate()
        out.flush()
        os.fsync(out.fileno())


#: ``ReplaceFileW`` error: the replaced file is gone and the replacement was
#: not renamed (no backup asked): renaming it is all that is left.
_UNABLE_TO_MOVE_REPLACEMENT = 1176


def _replace(temporary: Path, target: Path) -> None:
    """Rename *temporary* over *target*. On Windows an existing *target* is
    replaced with ``ReplaceFileW``, which keeps its DACL, owner and other
    attributes (``os.replace`` would give the new file the folder's)."""
    if sys.platform == "win32" and target.exists():
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        if kernel32.ReplaceFileW(str(target), str(temporary), None, 0, None, None):
            return
        code = ctypes.get_last_error()
        if code != _UNABLE_TO_MOVE_REPLACEMENT:
            raise ctypes.WinError(code)
    os.replace(temporary, target)


#: Why a folder cannot be opened or synced where that is no failure: no
#: right to open it read-only, or a file system without folder fsync.
_NO_FOLDER_SYNC = {
    errno.EACCES,
    errno.EPERM,
    errno.EINVAL,
    errno.EISDIR,
    getattr(errno, "ENOTSUP", errno.EINVAL),
    getattr(errno, "EOPNOTSUPP", errno.EINVAL),
}


def _sync_folder(folder: Path) -> None:
    """Make the rename itself durable (POSIX; Windows cannot open a folder).
    A file system that cannot is left at that; any other error (``EIO``)
    propagates: the new content is in place, but may not survive a crash."""
    if sys.platform == "win32":
        return
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError as exc:
        if exc.errno in _NO_FOLDER_SYNC:
            return
        raise
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in _NO_FOLDER_SYNC:
            raise
    finally:
        os.close(fd)


def write_text(
    path: Path | str,
    text: str,
    *,
    encoding: str = "utf-8",
    newline: str | None = None,
) -> None:
    """Replace *path*'s content with *text*, encoded as ``Path.write_text``
    would (*newline* None: ``\\n`` becomes the platform's line end; ``""``:
    written as is)."""
    if newline is None:
        newline = os.linesep
    if newline:
        text = text.replace("\n", newline)
    write_bytes(path, text.encode(encoding))
