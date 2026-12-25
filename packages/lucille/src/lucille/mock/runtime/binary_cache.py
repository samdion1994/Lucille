"""Content-addressed cache for compiled host-native and Docker-container
GnuCOBOL test binaries.

Speeds up repeated `lu mock run`, `lu mock affected`, `lu mock job`, and
`lu mock app` runs by skipping `cobc` when the instrumented COBOL source,
linked real-program sources, compiler flags, and `cobc` version are unchanged.

Disabled automatically for `--coverage` (gcov requires `.gcno` sidecars in the
sandbox) and `--debug` (DWARF paths point into the sandbox), or whenever
``LUCILLE_MOCK_NO_CACHE=1`` is set. Cache location defaults to
:func:`lucille.mock._state.binaries_cache_dir` and can be overridden via
``LUCILLE_MOCK_BINARY_CACHE_DIR``.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import platform
import re
import shutil
import sys
import tempfile
import threading
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path

from lucille.mock._state import binaries_cache_dir

logger = logging.getLogger(__name__)

CACHE_SCHEMA_VERSION = "2"
NO_CACHE_ENV = "LUCILLE_MOCK_NO_CACHE"
CACHE_DIR_ENV = "LUCILLE_MOCK_BINARY_CACHE_DIR"
DEFAULT_MAX_ENTRIES = 64

_COMPILER_ENV_VARS: tuple[str, ...] = (
    "COB_CC",
    "COB_CFLAGS",
    "COB_LDFLAGS",
    "COB_LIBS",
)
_EVICT_LOCK = threading.Lock()
_EVICT_LOCK_NAME = ".evict.lock"

_EXE = ".exe" if sys.platform == "win32" else ""
_BIN_NAME = f"prog{_EXE}"


def cache_enabled() -> bool:
    """Return False when ``LUCILLE_MOCK_NO_CACHE`` explicitly disables caching."""
    val = os.environ.get(NO_CACHE_ENV, "").strip().lower()
    return val not in ("1", "true", "yes", "on")


def resolve_cache_dir(cache_dir: Path | None = None) -> Path:
    """Return the active compiled-binary cache directory."""
    if cache_dir is not None:
        return cache_dir
    override = os.environ.get(CACHE_DIR_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    return binaries_cache_dir()


def _private_to_user(path: Path) -> bool:
    """Whether only this user can have written *path*: theirs, and writable
    by no group or other. A cached binary is run as it is found, so one
    another account could have put there is not a cache hit. (Windows has
    no such mode bits to read; the per-user default location stands.)"""
    if not hasattr(os, "getuid"):
        return True
    info = path.stat()
    return info.st_uid == os.getuid() and not info.st_mode & 0o022


def cache_is_private(root: Path, key: str | None = None) -> bool:
    """Whether the cache at *root* (and the slot of *key*) can be trusted
    with binaries this user will run: see `_private_to_user`. A directory
    that does not exist yet is fine: it is made private."""
    paths = [root] + ([root / key, root / key / _BIN_NAME] if key else [])
    try:
        return all(_private_to_user(path) for path in paths if path.exists())
    except OSError:
        logger.debug("binary cache ownership check failed", exc_info=True)
        return False


_COPY_STMT_RE = re.compile(
    r"(?<![A-Za-z0-9-])COPY(?:\s+[A-Za-z0-9_]|\s*(?:\"\"|''))",
    re.IGNORECASE,
)
_LINE_SPLIT_RE = re.compile(r"\r\n|\r|\n")


def _is_fixed_comment_line(line: str) -> bool:
    """True for fixed-format column-7 ``*`` or ``/`` comment lines."""
    if len(line) < 7 or line[6] not in ("*", "/"):
        return False
    seq = line[:6]
    return seq == "      " or seq.isalnum()


def _mask_cobol_line(line: str) -> str:
    """Strip fixed col-7 comments, inline ``*>`` comments, and string literal
    interiors (preserving empty ``''`` / ``""`` tokens so ``COPY "BOOK"``
    remains detectable while ``DISPLAY "COPY BOOK"`` does not)."""
    if _is_fixed_comment_line(line):
        return ""
    out: list[str] = []
    quote: str | None = None
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if quote is not None:
            if ch == quote:
                if i + 1 < n and line[i + 1] == quote:
                    i += 2
                    continue
                quote = None
                out.append(ch)
            i += 1
            continue
        if ch == "*" and i + 1 < n and line[i + 1] == ">":
            break
        if ch in ('"', "'"):
            quote = ch
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _source_has_copy(path: Path) -> bool:
    text = path.read_bytes().decode("latin-1")
    masked = "\n".join(_mask_cobol_line(line) for line in _LINE_SPLIT_RE.split(text))
    return _COPY_STMT_RE.search(masked) is not None


def reads_copybooks(sources: Sequence[Path]) -> bool:
    """Whether a source still has a COPY the compiler will resolve. The
    cache key covers the bytes of the sources, not of a copybook `cobc`
    reads beside them, so such a source is compiled every time (lu mock
    expands the copybooks it knows before compiling; this is what is left)."""
    return any(_source_has_copy(path) for path in sources)


def compute_cache_key(
    source_path: Path,
    extra_sources: Sequence[Path],
    *,
    compiler_version: str,
    flags: Sequence[str],
    target: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """SHA-256 digest covering source bytes, linked subprogram bytes,
    target/architecture, compiler version, ``COB_*`` env vars, and flags."""
    active_env: Mapping[str, str] = os.environ if env is None else env
    joined_flags = "\0".join(flags)
    h = hashlib.sha256()
    h.update(f"v={CACHE_SCHEMA_VERSION}\0".encode())
    h.update(f"platform={sys.platform}\0".encode())
    h.update(f"machine={platform.machine()}\0".encode())
    if target is not None:
        h.update(f"target={target}\0".encode())
    h.update(f"cobc={compiler_version}\0".encode())
    for var in _COMPILER_ENV_VARS:
        h.update(f"env:{var}={active_env.get(var, '')}\0".encode())
    h.update(f"flags={joined_flags}\0".encode())
    h.update(b"main\0")
    h.update(source_path.read_bytes())
    for extra in sorted(extra_sources, key=lambda p: p.name):
        h.update(f"\0extra={extra.name}\0".encode())
        h.update(extra.read_bytes())
    return h.hexdigest()


def lookup_binary(key: str, dest: Path, *, cache_dir: Path | None = None) -> bool:
    """Copy the cached binary for *key* into *dest* and refresh its mtime.

    Returns ``True`` on cache hit, ``False`` on miss or I/O error.
    """
    root = resolve_cache_dir(cache_dir)
    cached = root / key / _BIN_NAME
    # All of it inside the handler: an eviction or a `clean --cache`
    # between two of these steps is a miss, not an error.
    try:
        if not cached.is_file() or cached.stat().st_size == 0:
            return False
        if not cache_is_private(root, key):
            logger.warning(
                "binary cache %s is writable by another account; not used", root
            )
            return False
        shutil.copy2(cached, dest)
        os.utime(cached, None)
        return dest.is_file() and dest.stat().st_size > 0
    except OSError:
        logger.debug("binary cache lookup failed for %s", key, exc_info=True)
        return False


def _lock_fd(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX)


def _unlock_fd(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def _eviction_lock(root: Path) -> Iterator[None]:
    """Serialize cache eviction across threads and processes."""
    with _EVICT_LOCK:
        lock_path = root / _EVICT_LOCK_NAME
        fd: int | None = None
        locked = False
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
            if sys.platform == "win32" and os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            _lock_fd(fd)
            locked = True
        except OSError:
            logger.debug("binary cache eviction lock unavailable", exc_info=True)
        try:
            yield
        finally:
            if fd is not None:
                if locked:
                    with contextlib.suppress(OSError):
                        _unlock_fd(fd)
                with contextlib.suppress(OSError):
                    os.close(fd)


def _collect_cache_entries(root: Path) -> list[tuple[float, Path]]:
    entries: list[tuple[float, Path]] = []
    for child in root.iterdir():
        if not child.is_dir() or child.name.startswith("."):
            continue
        binary = child / _BIN_NAME
        try:
            mtime = (
                binary.stat().st_mtime if binary.is_file() else child.stat().st_mtime
            )
        except OSError:
            continue
        entries.append((mtime, child))
    return entries


def _evict_oldest(
    root: Path,
    max_entries: int,
    *,
    keep_key: str | None = None,
) -> None:
    if max_entries <= 0 or not root.is_dir():
        return
    with _eviction_lock(root):
        entries = _collect_cache_entries(root)
        if len(entries) <= max_entries:
            return
        entries.sort(key=lambda pair: pair[0])
        to_remove = len(entries) - max_entries
        removed = 0
        for _, victim in entries:
            if removed >= to_remove:
                break
            if keep_key is not None and victim.name == keep_key:
                continue
            shutil.rmtree(victim, ignore_errors=True)
            removed += 1


def store_binary(
    key: str,
    binary: Path,
    *,
    cache_dir: Path | None = None,
    max_entries: int = DEFAULT_MAX_ENTRIES,
) -> Path | None:
    """Atomically store compiled *binary* under *key* and evict oldest entries
    beyond *max_entries*. Never raises on filesystem errors."""
    try:
        if not binary.is_file() or binary.stat().st_size == 0:
            return None
    except OSError:
        return None
    root = resolve_cache_dir(cache_dir)
    slot = root / key
    target = slot / _BIN_NAME
    try:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not cache_is_private(root):
            return None  # not a place to keep binaries this user will run
        slot.mkdir(exist_ok=True, mode=0o700)
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(slot))
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            shutil.copy2(binary, tmp_path)
            if hasattr(os, "getuid"):
                os.chmod(tmp_path, (binary.stat().st_mode & 0o755) | 0o700)
            os.replace(tmp_path, target)
            os.utime(target, None)
        except BaseException:
            # Ctrl+C or a stop signal too: no .tmp- left in the slot
            tmp_path.unlink(missing_ok=True)
            raise
        _evict_oldest(root, max_entries, keep_key=key)
    except OSError:
        logger.debug("binary cache store failed for %s", key, exc_info=True)
        return None
    return target


def clear_binary_cache(cache_dir: Path | None = None) -> tuple[int, list[Path]]:
    """Delete all cached binary slots. Returns how many were removed and
    the slots that could not be (a permission, a file in use): those are
    still there, so they are not counted as removed."""
    root = resolve_cache_dir(cache_dir)
    if not root.is_dir():
        return 0, []
    removed = 0
    failed: list[Path] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        shutil.rmtree(child, ignore_errors=True)
        if child.exists():
            failed.append(child)
        else:
            removed += 1
    return removed, failed
