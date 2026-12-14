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
link is followed (the file it names is replaced, the link stays) and the file
keeps its permission bits, flags and extended attributes (``shutil.copystat``:
a POSIX ACL is one). Owner and group are the writer's, as for any new file. A
temporary left by a process killed before the rename is named
``.lucille-<random>.tmp``.
"""

from __future__ import annotations

import errno
import os
import secrets
import shutil
import sys
from pathlib import Path

__all__ = ["write_bytes", "write_text"]


def write_bytes(path: Path | str, data: bytes) -> None:
    """Replace *path*'s content with *data* in one rename."""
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
            if existed:
                _keep_attributes(target, temporary)
            # data and the attributes just copied, both before the rename
            os.fsync(out.fileno())
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    _sync_folder(target.parent)


def _keep_attributes(old: Path, new: Path) -> None:
    """Give *new* what *old* had besides its bytes: permission bits, flags and
    extended attributes (a POSIX ACL is one), then today's times."""
    shutil.copystat(old, new)
    os.utime(new)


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
