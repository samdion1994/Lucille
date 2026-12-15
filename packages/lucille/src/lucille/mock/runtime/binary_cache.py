"""Content-addressed cache for compiled host-native GnuCOBOL test binaries.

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

import hashlib
import logging
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from lucille.mock._state import binaries_cache_dir

logger = logging.getLogger(__name__)

CACHE_SCHEMA_VERSION = "1"
NO_CACHE_ENV = "LUCILLE_MOCK_NO_CACHE"
CACHE_DIR_ENV = "LUCILLE_MOCK_BINARY_CACHE_DIR"
DEFAULT_MAX_ENTRIES = 64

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


_LIVE_COPY_RE = re.compile(rb"^[ \t]*COPY[ \t]+\S", re.IGNORECASE | re.MULTILINE)


def reads_copybooks(sources: Sequence[Path]) -> bool:
    """Whether a source still has a COPY the compiler will resolve. The
    cache key covers the bytes of the sources, not of a copybook `cobc`
    reads beside them, so such a source is compiled every time (lu mock
    expands the copybooks it knows before compiling; this is what is left)."""
    return any(_LIVE_COPY_RE.search(path.read_bytes()) for path in sources)


def compute_cache_key(
    source_path: Path,
    extra_sources: Sequence[Path],
    *,
    compiler_version: str,
    flags: Sequence[str],
) -> str:
    """SHA-256 digest covering source bytes, linked subprogram bytes, compiler
    version, and compilation flags."""
    h = hashlib.sha256()
    h.update(f"v={CACHE_SCHEMA_VERSION}\0".encode())
    h.update(f"platform={sys.platform}\0".encode())
    h.update(f"cobc={compiler_version}\0".encode())
    h.update(f"flags={' '.join(flags)}\0".encode())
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


def _evict_oldest(root: Path, max_entries: int) -> None:
    if max_entries <= 0 or not root.is_dir():
        return
    entries: list[tuple[float, Path]] = []
    for child in root.iterdir():
        if not child.is_dir():
            continue
        binary = child / _BIN_NAME
        try:
            mtime = (
                binary.stat().st_mtime if binary.is_file() else child.stat().st_mtime
            )
        except OSError:
            continue
        entries.append((mtime, child))
    if len(entries) <= max_entries:
        return
    entries.sort(key=lambda pair: pair[0])
    for _, victim in entries[: len(entries) - max_entries]:
        shutil.rmtree(victim, ignore_errors=True)


def store_binary(
    key: str,
    binary: Path,
    *,
    cache_dir: Path | None = None,
    max_entries: int = DEFAULT_MAX_ENTRIES,
) -> Path | None:
    """Atomically store compiled *binary* under *key* and evict oldest entries
    beyond *max_entries*. Never raises on filesystem errors."""
    if not binary.is_file():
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
            os.replace(tmp_path, target)
            os.utime(target, None)
        except BaseException:
            # Ctrl+C or a stop signal too: no .tmp- left in the slot
            tmp_path.unlink(missing_ok=True)
            raise
        _evict_oldest(root, max_entries)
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
        if not child.is_dir():
            continue
        shutil.rmtree(child, ignore_errors=True)
        if child.exists():
            failed.append(child)
        else:
            removed += 1
    return removed, failed
