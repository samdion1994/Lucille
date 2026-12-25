"""Download the pinned GnuCOBOL tree the native toolchain runs.

`lu mock setup` (and the first command that needs a compiler) fetches a
relocatable GnuCOBOL tree for this platform from a lucille GitHub release,
checks its SHA-256 against the value pinned here, and unpacks it into
`<toolchains>/gnucobol/<release>/gnucobol` (:mod:`lucille.core.state`, #66).
`native_toolchain` then finds
it there with no environment variable set.

The trees are built by `.github/workflows/gnucobol-trees.yml` from
`scripts/mock/gnucobol/` (the same trees the mocky-mock VS Code extension
bundles): Linux x64 and arm64 built from source in Debian 11 (glibc 2.31 or
newer, about 2.3 MB; cobc and libcob find their libraries through an
`$ORIGIN` RUNPATH), Windows the MinGW build Chocolatey installs, which
carries its own gcc. macOS and other machines have no tree; they use a
GnuCOBOL on PATH (Homebrew's `gnucobol`) or Docker.

The pin is the trust anchor: a tree whose hash differs is refused, so a
replaced release asset cannot reach a user. Moving to a new build means a
new release tag and new hashes here, in the same lucille release.

Installing is safe to race: two processes on first use (an editor and a
terminal, parallel CI shards sharing HOME) or a `setup --rebuild` while
another command runs. `install` takes an OS lock on
`<install_root>/.install.lock` (released by the OS if the process dies, so
there is no stale lock to clean), re-checks for a tree once it holds it (a
loser reuses the winner's tree), swaps a new tree in by renaming the old
one aside first, and writes the `gnucobol.complete` marker last; only a
tree with that marker counts as installed. Every OSError comes out as a
`DownloadError`.
"""

from __future__ import annotations

import errno
import hashlib
import os
import platform
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from lucille.mock._state import toolchains_dir

GNUCOBOL_VERSION = "3.2"

#: The release the pinned trees come from (gnucobol-<version>-<build>).
RELEASE_TAG = "gnucobol-3.2-1"
RELEASE_URL = f"https://github.com/samdion1994/Lucille/releases/download/{RELEASE_TAG}"

#: Set to True in the commit that pins the hashes of a published release:
#: from then on tests/mock/unit/test_gnucobol_download.py fails if any entry
#: in `ASSETS` has no hash. While False, entries may still be unpinned (and
#: are then not downloadable: `asset()` is None).
RELEASE_PUBLISHED = True

_EXE = ".exe" if sys.platform == "win32" else ""
_CHUNK = 1 << 20

#: Written into `install_root()` after a tree is in place; a tree without
#: it (an interrupted swap, a half-deleted rebuild) is not installed.
MARKER = "gnucobol.complete"
_LOCK = ".install.lock"
#: Who holds the lock (pid), for a waiting process to say.
_OWNER = ".install.owner"
#: How long an install waits for another process's install to finish: a
#: ~100 MB download plus unpacking takes a few minutes on a slow line, and
#: a waiter says it is waiting (and for whom) from the first second.
LOCK_TIMEOUT = 900.0
_LOCK_POLL_SECONDS = 0.2
#: How often a waiting install says it is still waiting.
_LOCK_PROGRESS_SECONDS = 30.0

#: The errnos a non-blocking lock attempt fails with when another process
#: holds the lock: flock's EWOULDBLOCK/EAGAIN (EACCES on some systems),
#: msvcrt.locking's EACCES / EDEADLOCK (lock violation). Anything else
#: (ENOLCK or EOPNOTSUPP on an NFS home without lockd, EBADF) means the
#: lock cannot work here, and waiting would only hang.
_BUSY_ERRNOS = frozenset(
    {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}
    | ({errno.EDEADLOCK} if hasattr(errno, "EDEADLOCK") else set())
)


@dataclass(frozen=True)
class Asset:
    """One platform's tree on the release."""

    platform: str
    filename: str
    sha256: str

    @property
    def url(self) -> str:
        return f"{RELEASE_URL}/{self.filename}"


#: Every platform with a tree, keyed by `platform_key()` (`<os>-<arch>`:
#: os `win32` / `darwin` / `linux`, arch `x64` / `arm64`). A new platform is
#: one more entry here (e.g. `darwin-arm64`), named
#: `gnucobol-<version>-<key>.tar.gz` on the release. The hashes come from
#: the release's SHA256SUMS; an empty hash means "not downloadable yet".
ASSETS: dict[str, Asset] = {
    "linux-x64": Asset(
        "linux-x64",
        f"gnucobol-{GNUCOBOL_VERSION}-linux-x64.tar.gz",
        sha256="ec04ae3b221f912ce07345d29ba5400de5a660b9d7b57894e0d747697894f0fe",
    ),
    "linux-arm64": Asset(
        "linux-arm64",
        f"gnucobol-{GNUCOBOL_VERSION}-linux-arm64.tar.gz",
        sha256="baa0994f1ed358ec9cd1f048578b0a9ecd72ec1136ab8ccce78debefdc278b2e",
    ),
    "win32-x64": Asset(
        "win32-x64",
        f"gnucobol-{GNUCOBOL_VERSION}-win32-x64.tar.gz",
        sha256="5d1f376eb8d20cf910f2398ac9f8c44bafbcd3324e83fb5926327e40aa08d5d3",
    ),
}


class DownloadError(Exception):
    """The tree could not be fetched, verified or unpacked."""


_OS = {"win32": "win32", "darwin": "darwin", "linux": "linux"}
_ARCH = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64"}


def platform_key() -> str | None:
    """This machine's `ASSETS` key (`win32-x64`, `darwin-arm64`,
    `linux-x64`, ...), or None for an OS or CPU no tree could serve.

    Every Windows maps to `win32-x64`: the Windows tree is a 32-bit MinGW
    build, which runs on every 64-bit Windows (Arm64 under emulation)."""
    os_name = _OS.get("linux" if sys.platform.startswith("linux") else sys.platform)
    if os_name == "win32":
        return "win32-x64"
    arch = _ARCH.get(platform.machine().lower())
    return f"{os_name}-{arch}" if os_name and arch else None


def asset() -> Asset | None:
    """This platform's pinned tree, or None when there is none to download
    (no build for this platform, or this lucille has no hash pinned yet)."""
    key = platform_key()
    found = ASSETS.get(key) if key is not None else None
    return found if found is not None and found.sha256 else None


def install_root() -> Path:
    """`<toolchains>/gnucobol/<release>` (not created)."""
    return toolchains_dir() / "gnucobol" / RELEASE_TAG


def installed_home() -> Path | None:
    """The downloaded tree, when it is there and complete: its marker
    (written last by `install`) and its cobc both exist.

    Read-only: `doctor` and the dashboard probe call it (through
    `native_toolchain.gnucobol_home`). A `_VERIFIED` sentinel next to the
    marker is stale and simply not looked at here; `install` deletes it."""
    root = install_root()
    home = root / "gnucobol"
    complete = (root / MARKER).is_file() and (home / "bin" / f"cobc{_EXE}").is_file()
    return home if complete else None


def unsupported_reason() -> str:
    """Why `install` cannot download a tree here, and what to install
    instead (`install_guide`), for an error message."""
    from lucille.mock.runtime.install_guide import install_hint

    key = platform_key()
    if key is not None and key in ASSETS:
        why = (
            f"this lucille cannot download GnuCOBOL for {key} (no GnuCOBOL tree pinned)"
        )
    elif sys.platform == "darwin":
        why = "there is no downloadable GnuCOBOL for macOS"
    else:
        why = (
            f"there is no downloadable GnuCOBOL for {sys.platform} {platform.machine()}"
        )
    return f"{why}: {install_hint()}"


def download_hint() -> str | None:
    """`lu mock setup` as the thing to do, when this lucille can download a
    tree for this machine (`asset()`); else None. A clause that reads after
    "to fix:", like `install_guide.install_hint`."""
    found = asset()
    if found is None:
        return None
    extra = "" if found.platform.startswith("win32") else " but gcc"
    return (
        f"run `lu mock setup`: it downloads GnuCOBOL {GNUCOBOL_VERSION} for "
        "this machine into lucille's own folder (no admin rights, nothing "
        f"else to install{extra})"
    )


def setup_hint() -> str:
    """What to do on this machine with no GnuCOBOL: `download_hint` where a
    tree can be downloaded, else `install_guide.install_hint`."""
    from lucille.mock.runtime.install_guide import install_hint

    return download_hint() or install_hint()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


#: The most `_fetch` writes. The pinned hash already refuses a wrong file,
#: but only once it is all on disk: a replaced asset (or a redirect to an
#: endless stream) must not fill the disk first. Every tree is far smaller
#: (Linux ~2.3 MB, Windows ~100 MB).
MAX_DOWNLOAD_BYTES = 512 << 20


def _fetch(
    url: str, target: Path, timeout: int, limit: int = MAX_DOWNLOAD_BYTES
) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "lucille"})
    try:
        with (
            urllib.request.urlopen(request, timeout=timeout) as response,
            target.open("wb") as out,
        ):
            _copy_capped(response, out, url, limit)
    except (urllib.error.URLError, OSError) as exc:
        raise DownloadError(f"could not download {url}: {exc}") from exc


def _copy_capped(response: Any, out: IO[bytes], url: str, limit: int) -> None:
    """Copy `response` into `out`, refusing a body over `limit` bytes,
    whether its Content-Length says so up front or it only runs long."""
    headers = getattr(response, "headers", None)
    length = str(headers.get("Content-Length") or "") if headers is not None else ""
    if length.strip().isdigit() and int(length) > limit:
        raise DownloadError(
            f"could not download {url}: it is {int(length)} bytes, more than "
            f"the {limit} a GnuCOBOL tree can be -- refusing it"
        )
    total = 0
    while chunk := response.read(_CHUNK):
        total += len(chunk)
        if total > limit:
            raise DownloadError(
                f"could not download {url}: more than {limit} bytes, more "
                f"than a GnuCOBOL tree can be -- refusing it"
            )
        out.write(chunk)


def _extract(archive: Path, target: Path) -> None:
    """Unpack with tarfile's `data` filter: no absolute paths, no member or
    link leaving `target`, no device files. Python 3.11.0-3.11.3 predate the
    filter (backported in 3.11.4); unpacking without it is refused rather
    than done unchecked."""
    if not hasattr(tarfile, "data_filter"):
        raise DownloadError(
            f"could not unpack {archive.name}: this Python "
            f"({platform.python_version()}) has no safe tar extraction; "
            f"upgrade to Python 3.11.4 or later"
        )
    try:
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(target, filter="data")
    except (tarfile.TarError, OSError) as exc:
        raise DownloadError(f"could not unpack {archive.name}: {exc}") from exc


def _lock_nb(fd: int) -> None:
    """One non-blocking attempt at the exclusive lock; raises OSError."""
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _try_lock(fd: int) -> bool:
    """Take the exclusive install lock on `fd` without waiting: False when
    another process holds it. Any other failure is raised: the filesystem
    cannot lock, and waiting for a lock that can never be taken would
    hang until the timeout."""
    try:
        _lock_nb(fd)
    except OSError as exc:
        if exc.errno in _BUSY_ERRNOS:
            return False
        raise
    return True


def _unlock(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


def _lock_owner(root: Path) -> str | None:
    """The pid the current lock holder wrote, or None."""
    try:
        owner = (root / _OWNER).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return owner or None


def _waiting_message(root: Path) -> str:
    owner = _lock_owner(root)
    if owner == str(os.getpid()):
        return (
            f"waiting for another install in this process (pid {owner}) to "
            f"finish installing GnuCOBOL (lock {root / _LOCK})"
        )
    who = f"another lucille (pid {owner})" if owner else "another lucille"
    return (
        f"waiting for {who} to finish installing GnuCOBOL (lock "
        f"{root / _LOCK}). The lock is released when that process exits; if "
        f"it is stuck, stop it and this install continues"
    )


def _acquire(
    fd: int, root: Path, timeout: float, log: Callable[[str], None] | None
) -> None:
    """Poll for the lock, saying once that this install waits (and for
    whom), then every `_LOCK_PROGRESS_SECONDS`, until `timeout`."""
    path = root / _LOCK
    try:
        if _try_lock(fd):
            return
    except OSError as exc:
        raise DownloadError(
            f"cannot lock {path}: {exc}. The file system holding "
            f"{root} does not support file locks (an NFS home without lockd?): "
            f"{_HOME_HINT}"
        ) from exc
    start = time.monotonic()
    if log is not None:
        log(_waiting_message(root))
    next_note = start + _LOCK_PROGRESS_SECONDS
    while True:
        now = time.monotonic()
        if now - start >= timeout:
            raise DownloadError(
                f"timed out after {timeout:g}s {_waiting_message(root)}"
            )
        if log is not None and now >= next_note:
            log(
                f"still waiting for the GnuCOBOL install lock "
                f"({now - start:.0f}s of {timeout:g}s)"
            )
            next_note = now + _LOCK_PROGRESS_SECONDS
        time.sleep(_LOCK_POLL_SECONDS)
        try:
            if _try_lock(fd):
                return
        except OSError as exc:
            raise DownloadError(f"cannot lock {path}: {exc}") from exc


@contextmanager
def _install_lock(
    root: Path, timeout: float, log: Callable[[str], None] | None = None
) -> Iterator[None]:
    """Hold `<root>/.install.lock` exclusively (msvcrt / flock: the OS drops
    it when the process exits, so a crash leaves no stale lock). Waits up
    to `timeout` seconds for another install to finish, logging that it
    waits. The holder writes its pid to `.install.owner` for waiters to
    name. Releasing never raises: a failed unlock must not replace the
    outcome of the install it guarded (closing the file drops it anyway)."""
    path = root / _LOCK
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        _acquire(fd, root, timeout, log)
        with suppress(OSError):
            (root / _OWNER).write_text(str(os.getpid()), encoding="utf-8")
        try:
            yield
        finally:
            with suppress(OSError):
                (root / _OWNER).unlink(missing_ok=True)
            with suppress(OSError):
                _unlock(fd)
    finally:
        os.close(fd)


def _marker_token(root: Path) -> str | None:
    """The current marker's contents (unique per install), or None."""
    try:
        return (root / MARKER).read_text(encoding="utf-8")
    except OSError:
        return None


#: Written inside a tree once it is unpacked and its archive verified,
#: before it is renamed into place, and deleted once the root marker is
#: written. Only a tree with no marker may carry it, so one carrying it (with
#: this asset's hash) is one a crash stopped right after the rename-in, still
#: whole. A sentinel seen next to a marker is stale and only ever deleted,
#: under the lock (`_restore_aside`, `_drop_stale_sentinel`), so a completed
#: tree whose marker went later (a half-finished delete) carries none and is
#: never adopted.
_VERIFIED = ".lucille-verified"


def _drop_sentinel(home: Path) -> None:
    """Delete `_VERIFIED` once the marker is written, best effort and never
    fatal: if that fails, the next install tries again."""
    with suppress(OSError):
        (home / _VERIFIED).unlink(missing_ok=True)


def _drop_stale_sentinel(root: Path) -> None:
    """Delete a stale `_VERIFIED` from the installed tree, for `install`'s
    no-op return. Rare (a crash or a blocked unlink right after the marker
    write, a tree installed before sentinels were dropped), so the lock is
    taken only when one is there, and never waited for: a holder is
    installing and drops it itself. Under the lock the marker is checked
    again, so this can never delete the sentinel of a tree a forced install
    just moved in. Best effort, never fatal."""
    home = root / "gnucobol"
    if not (home / _VERIFIED).exists():
        return
    # timeout=0: one attempt, then DownloadError when another install holds it.
    with suppress(OSError, DownloadError), _install_lock(root, timeout=0):
        if (root / MARKER).is_file():
            _drop_sentinel(home)


def _restore_aside(root: Path) -> bool:
    """Recover from a crash inside `_swap_in`, under the lock; True when it
    changed what is installed.

    * A tree in place carrying the `_VERIFIED` sentinel but no marker (a
      crash between the rename-in and the marker write): write the marker
      instead of downloading it again, then drop the sentinel as
      `_swap_in` would have. A sentinel next to a marker is stale: it is
      deleted, never trusted.
    * Otherwise, no usable tree in place (none, or one without its marker
      or cobc) but a complete one renamed aside (`.old-*`: a crash between
      the two renames, or after the rename-in of a tree that cannot be
      adopted): set the unusable one aside as `.stale-*`, mark, then move
      the newest `.old-*` back, so a working install survives even offline
      and is never cleared before a download that may fail. The marker
      goes before the last rename: a crash in between leaves a marker with
      no tree and the `.old-*` still there, restored next time, never a
      whole tree without a marker. The `.stale-*` is deleted once the
      restore is done, best effort.

    An `.old-*` is always whole: nothing is ever deleted under that name
    (`_discard` renames it `.stale-*` first), so a half-deleted tree can
    never be restored."""
    home = root / "gnucobol"
    marker = root / MARKER
    in_place = home.exists() or home.is_symlink()
    if in_place and marker.is_file():
        _drop_sentinel(home)
        if (home / "bin" / f"cobc{_EXE}").is_file():
            return False
    elif in_place and _adopt(home, marker):
        return True
    candidates = [
        aside
        for aside in root.glob(".old-*")
        if (aside / "bin" / f"cobc{_EXE}").is_file()
    ]
    if not candidates:
        return False
    newest = max(candidates, key=lambda aside: aside.stat().st_mtime_ns)
    stale: Path | None = None
    if in_place:
        stale = root / f".stale-{uuid.uuid4().hex[:12]}"
        home.rename(stale)
    marker.write_text(f"restored\n{uuid.uuid4().hex}\n", encoding="utf-8")
    newest.rename(home)
    # `install` returns the restored tree without reaching `_clear_leftovers`,
    # and later runs return before the lock, so nothing else would delete it.
    if stale is not None:
        _discard(stale, root)
    return True


def _adopt(home: Path, marker: Path) -> bool:
    """Mark a tree in place with no marker when it carries the `_VERIFIED`
    sentinel naming the pinned hash (and its cobc): True when adopted."""
    if not (home / "bin" / f"cobc{_EXE}").is_file():
        return False
    try:
        verified = (home / _VERIFIED).read_text(encoding="utf-8").strip()
    except OSError:
        return False
    pinned = asset()
    if pinned is None or verified != pinned.sha256:
        return False
    marker.write_text(f"{verified}\n{uuid.uuid4().hex}\n", encoding="utf-8")
    _drop_sentinel(home)
    return True


def _put_back(aside: Path, root: Path, previous: str | None) -> None:
    """Move back the tree a failed `_swap_in` set aside, best effort. Its
    marker is rewritten first: if that fails the tree stays `.old-*` for
    `_restore_aside`, since a whole tree in place with no marker would be
    downloaded again. A crash in between leaves a marker with no tree,
    which `_restore_aside` repairs too. A whole (`.old-*`) tree whose
    marker could not be read before the swap stays aside the same way:
    `_restore_aside` marks it and moves it back."""
    if previous is None:
        if aside.name.startswith(".old-"):
            return
    else:
        try:
            (root / MARKER).write_text(previous, encoding="utf-8")
        except OSError:
            return
    with suppress(OSError):
        aside.rename(root / "gnucobol")


def _discard(tree: Path, root: Path) -> None:
    """Delete a tree set aside, best effort. An `.old-*` one is first
    renamed `.stale-*` (one atomic rename), so an rmtree interrupted by
    Ctrl-C, a crash or a file held open can never leave a half-deleted
    tree still named `.old-*` for `_restore_aside` to trust. If even the
    rename fails, the tree stays whole under its old name."""
    target = tree
    if tree.name.startswith(".old-"):
        target = root / f".stale-{uuid.uuid4().hex[:12]}"
        try:
            tree.rename(target)
        except OSError:
            return
    shutil.rmtree(target, ignore_errors=True)


def _clear_leftovers(root: Path) -> None:
    """Remove what a crashed install left: `.download-*` work dirs, `.old-*`
    trees renamed aside (after `_restore_aside` had its chance) and
    `.stale-*` incomplete or half-deleted trees. Only called under the
    lock."""
    for pattern in (".download-*", ".old-*", ".stale-*"):
        for leftover in root.glob(pattern):
            _discard(leftover, root)


def _swap_in(tree: Path, root: Path, sha256: str) -> Path:
    """Move `tree` into `<root>/gnucobol`, then write the marker.

    The old tree is renamed aside first rather than deleted in place: a
    rename either happens or not (on Windows it fails while a cobc.exe or
    DLL in it is in use, leaving the old tree untouched), where an rmtree
    can stop halfway. If moving the new tree in fails, the old one is moved
    back. The aside copy is deleted last, best effort. The `_VERIFIED`
    sentinel is written before anything moves (failing to write it changes
    nothing) and deleted right after the marker."""
    home = root / "gnucobol"
    marker = root / MARKER
    previous = _marker_token(root)
    (tree / _VERIFIED).write_text(sha256, encoding="utf-8")
    aside: Path | None = None
    if home.exists() or home.is_symlink():
        # `.old-*` only for a complete tree: `_restore_aside` may bring it
        # back after a crash. An incomplete one is `.stale-*`, never restored.
        kind = ".old-" if installed_home() is not None else ".stale-"
        aside = root / f"{kind}{uuid.uuid4().hex[:12]}"
        home.rename(aside)
    try:
        marker.unlink(missing_ok=True)
        tree.rename(home)
    except OSError:
        if aside is not None:
            _put_back(aside, root, previous)
        raise
    marker.write_text(f"{sha256}\n{uuid.uuid4().hex}\n", encoding="utf-8")
    _drop_sentinel(home)
    if aside is not None:
        _discard(aside, root)
    return home


def _download_tree(
    pinned: Asset, root: Path, timeout: int, log: Callable[[str], None] | None
) -> Path:
    if log is not None:
        log(
            f"downloading GnuCOBOL {GNUCOBOL_VERSION} ({pinned.platform}) from {pinned.url}"
        )
    with tempfile.TemporaryDirectory(
        dir=root, prefix=".download-", ignore_cleanup_errors=True
    ) as tmp:
        work = Path(tmp)
        archive = work / pinned.filename
        _fetch(pinned.url, archive, timeout)
        actual = _sha256(archive)
        if actual != pinned.sha256:
            raise DownloadError(
                f"{pinned.filename}: sha256 {actual}, expected {pinned.sha256} "
                f"-- refusing to install it"
            )
        unpacked = work / "unpacked"
        _extract(archive, unpacked)
        tree = unpacked / "gnucobol"
        if not (tree / "bin" / f"cobc{_EXE}").is_file():
            raise DownloadError(f"{pinned.filename} has no gnucobol/bin/cobc{_EXE}")
        return _swap_in(tree, root, pinned.sha256)


_HOME_HINT = (
    "set LUCILLE_MOCK_GNUCOBOL_HOME to a GnuCOBOL 3.2 tree you unpacked yourself"
)


def _os_error_message(root: Path, exc: OSError) -> str:
    message = f"could not install GnuCOBOL in {root}: {exc}"
    if exc.errno in (errno.EACCES, errno.EPERM) or getattr(exc, "winerror", None) == 5:
        message += (
            " -- something is using files in that folder (a running `lu "
            "mock` command, a VS Code test run, an antivirus scan): close it "
            "and retry"
        )
    return message


def install(
    force: bool = False,
    timeout: int = 600,
    log: Callable[[str], None] | None = None,
    lock_timeout: float = LOCK_TIMEOUT,
) -> Path:
    """Download, verify and unpack this platform's tree; return its home.

    A tree already in place is kept unless `force`. Concurrent installs
    are serialized by a lock; one that waited on another reuses the tree
    that one installed (with `force` too, when that tree is newer than the
    one this call set out to replace). The archive is unpacked next to the
    final directory and swapped in last (`_swap_in`), so an interrupted or
    failed install never leaves a tree `installed_home()` would accept.
    Filesystem errors are `DownloadError`s like every other failure."""
    pinned = asset()
    if pinned is None:
        raise DownloadError(unsupported_reason())
    existing = installed_home()
    root = install_root()
    if existing is not None and not force:
        _drop_stale_sentinel(root)
        return existing
    try:
        root.mkdir(parents=True, exist_ok=True)
        seen = _marker_token(root)
        with _install_lock(root, lock_timeout, log):
            # A forced install that only recovered a crashed swap still
            # rebuilds: recovery is not someone else's fresh rebuild.
            recovered = _restore_aside(root)
            existing = installed_home()
            rebuilt = not recovered and _marker_token(root) != seen
            if existing is not None and (not force or rebuilt):
                if log is not None:
                    log(f"GnuCOBOL {GNUCOBOL_VERSION} was installed in {existing}")
                return existing
            _clear_leftovers(root)
            home = _download_tree(pinned, root, timeout, log)
    except OSError as exc:
        raise DownloadError(_os_error_message(root, exc)) from exc
    if log is not None:
        log(f"GnuCOBOL {GNUCOBOL_VERSION} installed in {home}")
    return home
