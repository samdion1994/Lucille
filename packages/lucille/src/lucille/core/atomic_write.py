"""Replace a file whole or not at all.

``Path.write_text`` truncates the file first and writes after: a command
stopped in between (SIGKILL, a power cut, a full disk) leaves the person's
file empty or cut short. :func:`write_text` writes a temporary beside the file
and renames it over the old one, so the file holds either its old content or
the new, never part of either. It is for files lucille rewrites that a person
owns or edits (``CLAUDE.md``, ``lucille.toml``, a test suite, a baseline);
files lucille can regenerate do not need it.

A symbolic link is followed (the file it names is replaced, the link stays)
and the file keeps its permission bits. A temporary left by a process killed
before the rename is named ``.<name>.<random>.tmp``.
"""

from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path

__all__ = ["write_bytes", "write_text"]


def write_bytes(path: Path | str, data: bytes) -> None:
    """Replace *path*'s content with *data* in one rename."""
    target = Path(os.path.realpath(path))
    try:
        mode: int | None = stat.S_IMODE(target.stat().st_mode)
    except FileNotFoundError:
        mode = None
    temporary = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    # a new file gets what a plain open() would give it (0o666 less the umask)
    handle = os.open(temporary, flags, 0o600 if mode is not None else 0o666)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        if mode is not None:
            os.chmod(temporary, mode)
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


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
