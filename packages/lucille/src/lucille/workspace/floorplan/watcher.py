"""Native OS file-system watcher with debouncing and polling fallback.

Zero third-party dependencies:

- Linux: ``inotify`` via ``ctypes`` (``libc``), dynamically adding watches for
  newly created subdirectories and falling back to polling if watch limits
  (``ENOSPC`` / ``EMFILE``) are exceeded.
- Windows: ``ReadDirectoryChangesW`` via ``ctypes`` (``kernel32``) with
  overlapped I/O so ``stop()`` cancels cleanly without hanging.
- Other platforms (macOS, BSD) or native failure: debounced directory polling.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import logging
import os
import select
import struct
import sys
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger(__name__)

#: Directory names skipped when watching a repository. Source discovery
#: (``lucille.core.discovery``) skips only hidden directories, so a folder
#: named ``build`` or ``dist`` may hold scanned sources and is watched;
#: ``__pycache__`` holds only ``.pyc`` files, which no scan reads.
IGNORED_DIRS: frozenset[str] = frozenset({"__pycache__"})
_IGNORED_NAMES: frozenset[str] = frozenset({".DS_Store", "Thumbs.db", "4913"})
_IGNORED_SUFFIXES: tuple[str, ...] = ("~", ".swp", ".swo", ".swx", ".tmp", ".bak")

# Linux inotify event masks
IN_MODIFY = 0x00000002
IN_ATTRIB = 0x00000004
IN_CLOSE_WRITE = 0x00000008
IN_MOVED_FROM = 0x00000040
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_Q_OVERFLOW = 0x00004000
IN_IGNORED = 0x00008000
IN_ISDIR = 0x40000000
IN_ONLYDIR = 0x01000000
IN_DONT_FOLLOW = 0x02000000
INOTIFY_WATCH_MASK = (
    IN_CLOSE_WRITE
    | IN_MODIFY
    | IN_CREATE
    | IN_DELETE
    | IN_MOVED_FROM
    | IN_MOVED_TO
    | IN_DELETE_SELF
    | IN_MOVE_SELF
)
_INOTIFY_HEADER = struct.Struct("<iIII")

# Windows ReadDirectoryChangesW constants
FILE_LIST_DIRECTORY = 0x0001
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
FILE_SHARE_DELETE = 0x00000004
OPEN_EXISTING = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_FLAG_OVERLAPPED = 0x40000000
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 0x00000102
ERROR_IO_PENDING = 997
WIN_NOTIFY_FILTER = 0x01 | 0x02 | 0x08 | 0x10 | 0x40
_WIN_NOTIFY_HEADER = struct.Struct("<III")

#: Emitted in place of paths when the watcher may have missed changes (an
#: event queue overflow, or a fall back to polling): the refresh rescans.
RECONCILE = "*"


class WatcherLimitError(OSError):
    """Raised when the OS watch limit (e.g. inotify max_user_watches) is hit."""


def detect_available_backend(platform: str | None = None) -> str:
    """Return the preferred watcher backend name for *platform*."""
    plat = sys.platform if platform is None else platform
    if plat.startswith("linux"):
        return "inotify"
    if plat == "win32":
        return "ReadDirectoryChangesW"
    return "polling"


def _is_under(path: Path, roots: tuple[Path, ...]) -> bool:
    for root in roots:
        if path == root or root in path.parents:
            return True
    return False


def should_ignore_dir(name: str, path: Path, exclude_roots: tuple[Path, ...]) -> bool:
    """Whether directory *name* at *path* should not be watched."""
    if not name or name.startswith(".") or name in IGNORED_DIRS:
        return True
    return _is_under(path, exclude_roots)


def should_ignore_file(name: str) -> bool:
    """Whether a leaf file name is hidden or a temporary editor artifact."""
    if not name or name.startswith(".") or name.startswith("#"):
        return True
    if name in _IGNORED_NAMES:
        return True
    return name.endswith(_IGNORED_SUFFIXES)


def should_ignore_rel(rel_posix: str, exclude_rels: tuple[str, ...]) -> bool:
    """Whether a repo-relative POSIX path should be ignored."""
    cleaned = rel_posix.strip("/")
    if not cleaned:
        return True
    for prefix in exclude_rels:
        if cleaned == prefix or cleaned.startswith(prefix + "/"):
            return True
    parts = cleaned.split("/")
    for part in parts[:-1]:
        if not part or part.startswith(".") or part in IGNORED_DIRS:
            return True
    return should_ignore_file(parts[-1])


def _normalize_excludes(
    root: Path, exclude: Sequence[Path]
) -> tuple[tuple[Path, ...], tuple[str, ...]]:
    resolved_root = root.resolve()
    roots: list[Path] = []
    rels: list[str] = []
    for item in exclude:
        resolved = item.resolve()
        roots.append(resolved)
        try:
            rel = resolved.relative_to(resolved_root).as_posix()
        except ValueError:
            continue
        if rel and rel != ".":
            rels.append(rel.strip("/"))
    return tuple(roots), tuple(rels)


def parse_inotify_events(buf: bytes) -> list[tuple[int, int, int, str]]:
    """Decode raw ``inotify`` read bytes into ``(wd, mask, cookie, name)`` tuples."""
    events: list[tuple[int, int, int, str]] = []
    offset = 0
    total = len(buf)
    header_size = _INOTIFY_HEADER.size
    while offset + header_size <= total:
        wd, mask, cookie, length = _INOTIFY_HEADER.unpack_from(buf, offset)
        offset += header_size
        end = min(offset + length, total)
        raw_name = buf[offset:end].split(b"\x00", 1)[0]
        name = os.fsdecode(raw_name) if raw_name else ""
        events.append((wd, mask, cookie, name))
        offset += length
    return events


def parse_win32_notify_buffer(buf: bytes, size: int) -> list[tuple[int, str]]:
    """Decode Windows ``FILE_NOTIFY_INFORMATION`` buffer into ``(action, rel)``."""
    events: list[tuple[int, str]] = []
    offset = 0
    limit = min(size, len(buf))
    header_size = _WIN_NOTIFY_HEADER.size
    while offset + header_size <= limit:
        next_offset, action, name_len = _WIN_NOTIFY_HEADER.unpack_from(buf, offset)
        start = offset + header_size
        end = min(start + name_len, limit)
        raw = buf[start:end]
        if len(raw) >= 2:
            name = raw[: len(raw) - (len(raw) % 2)].decode("utf-16-le", "replace")
            events.append((action, name.replace("\\", "/")))
        if next_offset <= 0:
            break
        offset += next_offset
    return events


class _Debouncer:
    """Coalesce rapid file-change bursts into one sorted batch callback."""

    def __init__(
        self,
        on_change: Callable[[list[str]], None],
        debounce: float = 0.5,
        max_wait: float = 2.0,
    ) -> None:
        self._on_change = on_change
        self._debounce = max(0.01, debounce)
        self._max_wait = max(self._debounce, max_wait)
        self._cond = threading.Condition()
        self._pending: set[str] = set()
        self._first_at: float = 0.0
        self._last_at: float = 0.0
        self._stopped = False
        self._thread = threading.Thread(
            target=self._loop, name="lucille-watch-debounce", daemon=True
        )
        self._thread.start()

    def push(self, paths: Sequence[str]) -> None:
        if not paths:
            return
        now = time.monotonic()
        with self._cond:
            if self._stopped:
                return
            if not self._pending:
                self._first_at = now
            self._pending.update(paths)
            self._last_at = now
            self._cond.notify()

    def stop(self) -> None:
        with self._cond:
            self._stopped = True
            self._pending.clear()
            self._cond.notify_all()
        self._thread.join(timeout=2.0)

    def _next_batch(self) -> list[str] | None:
        with self._cond:
            while not self._stopped and not self._pending:
                self._cond.wait()
            while not self._stopped and self._pending:
                now = time.monotonic()
                quiet_left = (self._last_at + self._debounce) - now
                cap_left = (self._first_at + self._max_wait) - now
                wait = min(quiet_left, cap_left)
                if wait <= 0:
                    batch = sorted(self._pending)
                    self._pending.clear()
                    self._first_at = 0.0
                    self._last_at = 0.0
                    return batch
                self._cond.wait(timeout=wait)
            return None

    def _loop(self) -> None:
        while True:
            batch = self._next_batch()
            if batch is None:
                return
            try:
                self._on_change(batch)
            except Exception:
                logger.warning("watcher callback failed", exc_info=True)


class _WatchBackend(Protocol):
    name: str

    def run(
        self, stop_event: threading.Event, emit: Callable[[list[str]], None]
    ) -> None: ...

    def wake(self) -> None: ...

    def close(self) -> None: ...


def _load_libc() -> Any:
    lib_name = ctypes.util.find_library("c") or "libc.so.6"
    libc = ctypes.CDLL(lib_name, use_errno=True)
    libc.inotify_init.argtypes = []
    libc.inotify_init.restype = ctypes.c_int
    libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    libc.inotify_add_watch.restype = ctypes.c_int
    libc.inotify_rm_watch.argtypes = [ctypes.c_int, ctypes.c_int]
    libc.inotify_rm_watch.restype = ctypes.c_int
    return libc


class InotifyBackend:
    """Linux ``inotify`` recursive directory watcher via ``ctypes``."""

    name = "inotify"

    def __init__(
        self,
        root: Path,
        exclude_roots: tuple[Path, ...],
        exclude_rels: tuple[str, ...],
        *,
        libc: Any | None = None,
    ) -> None:
        self._root = root.resolve()
        self._exclude_roots = exclude_roots
        self._exclude_rels = exclude_rels
        self._libc = _load_libc() if libc is None else libc
        self._fd: int | None = self._open_stream()
        self._wake_r: int | None = None
        self._wake_w: int | None = None
        self._wd_to_path: dict[int, Path] = {}
        try:
            r_fd, w_fd = os.pipe()
            os.set_blocking(r_fd, False)
            os.set_blocking(w_fd, False)
            self._wake_r, self._wake_w = r_fd, w_fd
            self._add_tree(self._root)
        except BaseException:
            self.close()
            raise

    def _open_stream(self) -> int:
        fd = int(self._libc.inotify_init())
        if fd < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err) if err else "inotify_init failed")
        os.set_blocking(fd, False)
        os.set_inheritable(fd, False)
        return fd

    def _reset_stream(self) -> None:
        """Start a new event stream with a fresh watch set. After an
        overflow the old stream's events may predate the tree as it is now
        (a queued move-out would drop the watch of a directory created in
        its place), so none of them is applied to the new watches."""
        fresh = self._open_stream()
        old, self._fd = self._fd, fresh
        self._wd_to_path = {}
        if old is not None:
            try:
                os.close(old)
            except OSError:
                logger.debug("failed to close watcher fd %s", old, exc_info=True)
        self._add_tree(self._root)

    def _add_watch(self, directory: Path) -> bool:
        """Watch *directory*; False when it is gone or is no directory. Below
        the root a link is never followed: one swapped in for a directory
        after it was listed is refused, not watched where it points."""
        if self._fd is None:
            return False
        mask = INOTIFY_WATCH_MASK
        if directory != self._root:
            mask |= IN_ONLYDIR | IN_DONT_FOLLOW
        wd = int(self._libc.inotify_add_watch(self._fd, os.fsencode(directory), mask))
        if wd < 0:
            err = ctypes.get_errno()
            if err in (errno.ENOSPC, errno.EMFILE):
                raise WatcherLimitError(err, os.strerror(err))
            if err in (errno.ENOENT, errno.ENOTDIR, errno.EACCES):
                return False
            raise OSError(err, os.strerror(err) if err else "inotify_add_watch failed")
        self._wd_to_path[wd] = directory
        return True

    def _add_tree(self, top: Path) -> list[str]:
        """Watch *top* and the directories below it. Each directory is
        watched before it is listed, so a file created in it meanwhile is
        either listed or reported by its watch, never lost between the two."""
        discovered: list[str] = []
        pending = [top]
        while pending:
            base = pending.pop()
            if base != self._root and _is_under(base, self._exclude_roots):
                continue
            if not self._add_watch(base):
                # gone, or a link: list nothing it may point to
                continue
            subdirs, files = _list_dir(base)
            pending.extend(
                base / d
                for d in subdirs
                if not should_ignore_dir(d, base / d, self._exclude_roots)
            )
            if top != self._root:
                for fname in files:
                    rel = self._rel_if_watched(base / fname)
                    if rel:
                        discovered.append(rel)
        return discovered

    def _rel_if_watched(self, path: Path) -> str | None:
        try:
            rel = path.relative_to(self._root).as_posix()
        except ValueError:
            return None
        if should_ignore_rel(rel, self._exclude_rels):
            return None
        return rel

    def _retire_tree(self, top: Path) -> None:
        """Drop the watches on *top* and below: it left the checkout, and a
        watch follows a moved directory to wherever it went."""
        for wd, path in list(self._wd_to_path.items()):
            if path == top or top in path.parents:
                del self._wd_to_path[wd]
                if self._fd is not None:
                    self._libc.inotify_rm_watch(self._fd, wd)

    def _handle_event(self, wd: int, mask: int, name: str) -> list[str]:
        if mask & IN_Q_OVERFLOW:
            # events were lost, a directory's creation or move among them
            # perhaps: a new stream and watch set, then a full rescan
            self._reset_stream()
            return [RECONCILE]
        if mask & IN_IGNORED:
            self._wd_to_path.pop(wd, None)
            return []
        parent = self._wd_to_path.get(wd)
        if parent is None:
            return []
        if not name:
            return []
        target = parent / name
        if mask & IN_ISDIR:
            if (mask & (IN_CREATE | IN_MOVED_TO)) and not should_ignore_dir(
                name, target, self._exclude_roots
            ):
                return self._add_tree(target)
            if mask & (IN_DELETE | IN_MOVED_FROM):
                # the members below went with it; no event names them
                self._retire_tree(target)
                rel = self._rel_if_watched(target)
                return [rel] if rel else []
            return []
        rel = self._rel_if_watched(target)
        return [rel] if rel else []

    def _drain_fd(self) -> bytes:
        if self._fd is None:
            return b""
        chunks: list[bytes] = []
        while True:
            try:
                chunk = os.read(self._fd, 65536)
            except BlockingIOError:
                break
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)

    def run(
        self, stop_event: threading.Event, emit: Callable[[list[str]], None]
    ) -> None:
        while not stop_event.is_set() and self._fd is not None:
            watch_fds = [self._fd]
            if self._wake_r is not None:
                watch_fds.append(self._wake_r)
            try:
                readable, _, _ = select.select(watch_fds, [], [], 1.0)
            except (OSError, ValueError) as exc:
                if stop_event.is_set() or self._fd is None:
                    return  # closed by stop(): an orderly end
                # a failed wait (EBADF, a descriptor past FD_SETSIZE):
                # the watcher falls back to polling and rescans
                raise OSError(f"inotify wait failed: {exc}") from exc
            if self._fd not in readable:
                continue
            buf = self._drain_fd()
            changed: list[str] = []
            for wd, mask, _cookie, name in parse_inotify_events(buf):
                found = self._handle_event(wd, mask, name)
                if found == [RECONCILE]:
                    # the stream was replaced: the rest of this batch
                    # belongs to the old one, and the rescan covers it
                    changed = [RECONCILE]
                    break
                changed.extend(found)
            if changed:
                emit(changed)

    def wake(self) -> None:
        if self._wake_w is not None:
            try:
                os.write(self._wake_w, b"x")
            except OSError:
                return

    def close(self) -> None:
        for attr in ("_fd", "_wake_r", "_wake_w"):
            fd = getattr(self, attr)
            setattr(self, attr, None)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    logger.debug("failed to close watcher fd %s", fd, exc_info=True)
        self._wd_to_path.clear()


class _Overlapped(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_void_p),
        ("InternalHigh", ctypes.c_void_p),
        ("Offset", ctypes.c_uint32),
        ("OffsetHigh", ctypes.c_uint32),
        ("hEvent", ctypes.c_void_p),
    ]


def _load_kernel32() -> Any:
    windows_ctypes: Any = ctypes
    k32 = windows_ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateEventW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_wchar_p,
    ]
    k32.CreateEventW.restype = ctypes.c_void_p
    k32.SetEvent.argtypes = [ctypes.c_void_p]
    k32.SetEvent.restype = ctypes.c_int
    k32.ResetEvent.argtypes = [ctypes.c_void_p]
    k32.ResetEvent.restype = ctypes.c_int
    k32.ReadDirectoryChangesW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    k32.ReadDirectoryChangesW.restype = ctypes.c_int
    k32.WaitForMultipleObjects.argtypes = [
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_uint32,
    ]
    k32.WaitForMultipleObjects.restype = ctypes.c_uint32
    k32.GetOverlappedResult.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    k32.GetOverlappedResult.restype = ctypes.c_int
    k32.CancelIoEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k32.CancelIoEx.restype = ctypes.c_int
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.restype = ctypes.c_int
    return k32


class WindowsBackend:
    """Windows ``ReadDirectoryChangesW`` recursive watcher via ``ctypes``."""

    name = "ReadDirectoryChangesW"

    def __init__(
        self,
        root: Path,
        exclude_rels: tuple[str, ...],
        *,
        kernel32: Any | None = None,
    ) -> None:
        self._root = root.resolve()
        self._exclude_rels = exclude_rels
        self._k32 = _load_kernel32() if kernel32 is None else kernel32
        invalid = ctypes.c_void_p(-1).value
        handle = self._k32.CreateFileW(
            str(self._root),
            FILE_LIST_DIRECTORY,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
            None,
            OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OVERLAPPED,
            None,
        )
        if not handle or handle == invalid:
            raise OSError(f"CreateFileW failed for {self._root}")
        self._handle: Any = handle
        self._io_event: Any = self._k32.CreateEventW(None, True, False, None)
        self._stop_event: Any = self._k32.CreateEventW(None, True, False, None)
        if not self._io_event or not self._stop_event:
            self.close()
            raise OSError("CreateEventW failed for Windows directory watcher")

    def _issue_read(self, buf: Any, ov: _Overlapped) -> None:
        self._k32.ResetEvent(self._io_event)
        ov.Internal = 0
        ov.InternalHigh = 0
        ov.Offset = 0
        ov.OffsetHigh = 0
        ov.hEvent = self._io_event
        ok = self._k32.ReadDirectoryChangesW(
            self._handle,
            buf,
            len(buf),
            1,
            WIN_NOTIFY_FILTER,
            None,
            ctypes.byref(ov),
            None,
        )
        if not ok:
            get_last_error: Any = getattr(ctypes, "get_last_error", None)
            err = int(get_last_error()) if callable(get_last_error) else 0
            if err != ERROR_IO_PENDING:
                raise OSError(err, "ReadDirectoryChangesW failed")

    def _wait(self) -> int:
        """Wait up to a second for the stop event or the pending read."""
        handles = (ctypes.c_void_p * 2)(self._stop_event, self._io_event)
        return int(self._k32.WaitForMultipleObjects(2, handles, 0, 1000))

    def _completed(self, ov: _Overlapped) -> int:
        """The bytes the finished read returned (0: the change list did not
        fit, so changes were lost)."""
        transferred = ctypes.c_uint32(0)
        if not self._k32.GetOverlappedResult(
            self._handle, ctypes.byref(ov), ctypes.byref(transferred), 0
        ):
            get_last_error: Any = getattr(ctypes, "get_last_error", None)
            err = int(get_last_error()) if callable(get_last_error) else 0
            raise OSError(err, "ReadDirectoryChangesW read failed")
        return int(transferred.value)

    def _cancel(self, ov: _Overlapped) -> None:
        """Cancel the pending read and wait until it has completed: until
        then the kernel still owns *ov* and the buffer."""
        self._k32.CancelIoEx(self._handle, ctypes.byref(ov))
        transferred = ctypes.c_uint32(0)
        self._k32.GetOverlappedResult(
            self._handle, ctypes.byref(ov), ctypes.byref(transferred), 1
        )

    def run(
        self, stop_event: threading.Event, emit: Callable[[list[str]], None]
    ) -> None:
        buf = ctypes.create_string_buffer(65536)
        ov = _Overlapped()
        pending = False
        try:
            while not stop_event.is_set() and self._handle:
                if not pending:
                    self._issue_read(buf, ov)
                    pending = True
                res = self._wait()
                if res == WAIT_TIMEOUT:
                    # the read stays pending, with its buffer, across timeouts
                    continue
                if res == WAIT_OBJECT_0:
                    return  # the stop event: an orderly end
                if res != WAIT_OBJECT_0 + 1:
                    # WAIT_FAILED, an abandoned handle: the watcher falls
                    # back to polling and rescans
                    raise OSError(f"ReadDirectoryChangesW wait returned {res:#x}")
                pending = False
                count = self._completed(ov)
                if count <= 0:
                    emit([RECONCILE])
                    continue
                changed = [
                    rel
                    for _action, rel in parse_win32_notify_buffer(buf.raw, count)
                    if not should_ignore_rel(rel, self._exclude_rels)
                ]
                if changed:
                    emit(changed)
        finally:
            if pending and self._handle:
                self._cancel(ov)

    def wake(self) -> None:
        if self._stop_event:
            self._k32.SetEvent(self._stop_event)

    def close(self) -> None:
        for attr in ("_handle", "_io_event", "_stop_event"):
            handle = getattr(self, attr)
            setattr(self, attr, None)
            if handle:
                self._k32.CloseHandle(handle)


#: A polled file's signature: modification time, size, inode and change
#: time, so a same-size replacement that keeps the modification time (a
#: copy with ``-p``, a rename over the file) still counts as a change.
FileSignature = tuple[int, int, int, int]


def _list_dir(directory: Path) -> tuple[list[str], list[str]]:
    """The subdirectory and file names in *directory* (``[]`` when it cannot
    be listed). A link to a directory counts as a directory, as in
    ``os.walk``; the watch refuses to follow it."""
    subdirs: list[str] = []
    files: list[str] = []
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                try:
                    is_dir = entry.is_dir()
                except OSError:
                    is_dir = False
                (subdirs if is_dir else files).append(entry.name)
    except OSError:
        logger.debug("cannot list %s", directory, exc_info=True)
    return subdirs, files


def scan_tree_state(
    root: Path, exclude_roots: tuple[Path, ...]
) -> dict[str, FileSignature]:
    """Snapshot ``{rel_posix: FileSignature}`` of all watched files under *root*."""
    state: dict[str, FileSignature] = {}
    resolved = root.resolve()
    for current, dirs, files in os.walk(resolved):
        base = Path(current)
        if base != resolved and _is_under(base, exclude_roots):
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if not should_ignore_dir(d, base / d, exclude_roots)]
        for name in files:
            if should_ignore_file(name):
                continue
            full = base / name
            if _is_under(full, exclude_roots):
                continue
            try:
                st = full.stat()
            except OSError:
                continue
            rel = full.relative_to(resolved).as_posix()
            state[rel] = (st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns)
    return state


def diff_tree_state(
    before: dict[str, FileSignature], after: dict[str, FileSignature]
) -> list[str]:
    """Return sorted relative paths added, modified, or deleted between snapshots."""
    changed = [p for p, sig in after.items() if before.get(p) != sig]
    changed.extend(p for p in before if p not in after)
    return sorted(changed)


class PollingBackend:
    """Cross-platform directory-polling fallback backend."""

    name = "polling"

    def __init__(
        self,
        root: Path,
        exclude_roots: tuple[Path, ...],
        *,
        interval: float = 1.0,
    ) -> None:
        self._root = root.resolve()
        self._exclude_roots = exclude_roots
        self._interval = max(0.05, interval)
        self._snapshot = scan_tree_state(self._root, self._exclude_roots)

    def run(
        self, stop_event: threading.Event, emit: Callable[[list[str]], None]
    ) -> None:
        while not stop_event.wait(self._interval):
            current = scan_tree_state(self._root, self._exclude_roots)
            changed = diff_tree_state(self._snapshot, current)
            self._snapshot = current
            if changed:
                emit(changed)

    def wake(self) -> None:
        return

    def close(self) -> None:
        return


def _build_backend(
    preferred: str,
    root: Path,
    exclude_roots: tuple[Path, ...],
    exclude_rels: tuple[str, ...],
    poll_interval: float,
) -> tuple[_WatchBackend, str | None]:
    """Instantiate *preferred* backend, falling back to polling on failure."""
    if preferred == "inotify":
        try:
            return InotifyBackend(root, exclude_roots, exclude_rels), None
        except OSError as exc:
            logger.warning(
                "inotify watcher unavailable (%s); falling back to polling", exc
            )
            return (
                PollingBackend(root, exclude_roots, interval=poll_interval),
                f"inotify unavailable ({exc}); using polling fallback",
            )
    if preferred == "ReadDirectoryChangesW":
        try:
            return WindowsBackend(root, exclude_rels), None
        except (OSError, AttributeError) as exc:
            logger.warning(
                "ReadDirectoryChangesW unavailable (%s); falling back to polling", exc
            )
            return (
                PollingBackend(root, exclude_roots, interval=poll_interval),
                f"ReadDirectoryChangesW unavailable ({exc}); using polling fallback",
            )
    return PollingBackend(root, exclude_roots, interval=poll_interval), None


class RepoWatcher:
    """Debounced repository file watcher with automatic platform backend selection."""

    def __init__(
        self,
        root: Path,
        on_change: Callable[[list[str]], None],
        *,
        exclude: Sequence[Path] = (),
        debounce: float = 0.5,
        max_wait: float = 2.0,
        poll_interval: float = 1.0,
        backend: str | None = None,
    ) -> None:
        self._root = root.resolve()
        self._on_change = on_change
        self._exclude_roots, self._exclude_rels = _normalize_excludes(
            self._root, exclude
        )
        self._debounce = debounce
        self._max_wait = max_wait
        self._poll_interval = poll_interval
        self._preferred = backend or detect_available_backend()
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._debouncer: _Debouncer | None = None
        self._backend: _WatchBackend | None = None
        self._thread: threading.Thread | None = None
        self._active_name: str = self._preferred
        self._error: str | None = None

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    @property
    def backend(self) -> str:
        with self._lock:
            return self._active_name

    @property
    def available_backend(self) -> str:
        return self._preferred

    @property
    def error(self) -> str | None:
        with self._lock:
            return self._error

    @property
    def debounce_ms(self) -> int:
        return int(round(self._debounce * 1000))

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event = threading.Event()
            backend, note = _build_backend(
                self._preferred,
                self._root,
                self._exclude_roots,
                self._exclude_rels,
                self._poll_interval,
            )
            debouncer: _Debouncer | None = None
            try:
                debouncer = _Debouncer(
                    self._on_change, debounce=self._debounce, max_wait=self._max_wait
                )
                thread = threading.Thread(
                    target=self._run_loop,
                    args=(backend, debouncer, self._stop_event),
                    name=f"lucille-watch-{backend.name}",
                    daemon=True,
                )
                thread.start()
            except BaseException:
                # nothing half started stays behind: a later start() retries
                backend.close()
                if debouncer is not None:
                    debouncer.stop()
                raise
            self._backend = backend
            self._active_name = backend.name
            self._error = note
            self._debouncer = debouncer
            self._thread = thread

    def _run_loop(
        self,
        backend: _WatchBackend,
        debouncer: _Debouncer,
        stop_event: threading.Event,
    ) -> None:
        try:
            backend.run(stop_event, debouncer.push)
        except OSError as exc:
            if not stop_event.is_set():
                logger.warning(
                    "watcher backend %s failed (%s); falling back to polling",
                    backend.name,
                    exc,
                )
                self._fallback_poll(debouncer, stop_event, str(exc))
        finally:
            backend.close()

    def _fallback_poll(
        self, debouncer: _Debouncer, stop_event: threading.Event, reason: str
    ) -> None:
        poll = PollingBackend(
            self._root, self._exclude_roots, interval=self._poll_interval
        )
        with self._lock:
            self._backend = poll
            self._active_name = poll.name
            self._error = f"watcher fell back to polling ({reason})"
        # what changed while the native watcher failed is already in the
        # polling baseline: rescan once so it is not missed
        debouncer.push([RECONCILE])
        try:
            poll.run(stop_event, debouncer.push)
        finally:
            poll.close()

    def stop(self) -> None:
        with self._lock:
            stop_event = self._stop_event
            backend = self._backend
            debouncer = self._debouncer
            thread = self._thread
            self._backend = None
            self._debouncer = None
            self._thread = None
        stop_event.set()
        if backend is not None:
            backend.wake()
        if thread is not None:
            thread.join(timeout=3.0)
        if debouncer is not None:
            debouncer.stop()
