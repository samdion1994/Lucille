"""Secure, execution-scoped storage for preprocessor results."""

from __future__ import annotations

import logging
import os
import sqlite3
import stat
import threading
from pathlib import Path
from urllib.parse import quote

log = logging.getLogger(__name__)

_APPLICATION_ID = 0x4C554331
_MARKER = "lucille.preprocessor-cache.v1"
_META_SQL = "CREATE TABLE preprocessor_cache_meta (marker TEXT NOT NULL PRIMARY KEY)"
_RESULTS_SQL = (
    "CREATE TABLE preprocessor_results "
    "(path TEXT NOT NULL PRIMARY KEY, cache_key TEXT NOT NULL, result TEXT NOT NULL)"
)
_UPSERT_SQL = (
    "INSERT INTO preprocessor_results(path, cache_key, result) VALUES (?, ?, ?) "
    "ON CONFLICT(path) DO UPDATE SET "
    "cache_key = excluded.cache_key, result = excluded.result"
)
_INHERITED_CONNECTIONS: list[sqlite3.Connection] = []


class _UnsafeCache(RuntimeError):
    """A cache path must not be modified."""


class CacheStore:
    """One connection and buffered path-upserts for a cache execution."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.pid = os.getpid()
        self.connection: sqlite3.Connection | None = None
        self.identity: tuple[int, int] | None = None
        self.pending: dict[str, tuple[str, str]] = {}
        self.lock = threading.RLock()
        self.failed = False
        self.closed = False
        self._build_fingerprint: str | None = None

    def build_fingerprint(self) -> str:
        """Resolve the running build once for this cache scope."""
        self._check_process()
        with self.lock:
            if self._build_fingerprint is None:
                from lucille.core.build_fingerprint import build_fingerprint

                self._build_fingerprint = build_fingerprint()
            return self._build_fingerprint

    def get(self, path: str, key: str) -> str | None:
        """Read a matching stored or buffered result."""
        self._check_process()
        with self.lock:
            if self.failed or self.closed:
                return None
            buffered = self.pending.get(path)
            if buffered is not None and buffered[0] == key:
                return buffered[1]
            try:
                connection = self._connection()
                if connection is None:
                    return None
                self._verify_identity()
                row = connection.execute(
                    "SELECT result FROM preprocessor_results "
                    "WHERE path = ? AND cache_key = ?",
                    (path, key),
                ).fetchone()
                return None if row is None else str(row[0])
            except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
                self._disable(exc)
                return None

    def put(self, path: str, key: str, result: str) -> None:
        """Buffer one replacement for *path* until the scope closes."""
        self._check_process()
        with self.lock:
            if not self.failed and not self.closed:
                self.pending[path] = (key, result)

    def close(self) -> None:
        """Flush buffered results in one transaction and close the connection."""
        self._check_process()
        with self.lock:
            if self.closed:
                return
            self.closed = True
            if self.failed or self.connection is None or not self.pending:
                self._close_connection()
                return
            try:
                self._verify_identity()
                self.connection.execute("BEGIN IMMEDIATE")
                self.connection.executemany(
                    _UPSERT_SQL,
                    (
                        (path, key, result)
                        for path, (key, result) in self.pending.items()
                    ),
                )
                self.connection.commit()
            except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
                try:
                    self.connection.rollback()
                except sqlite3.Error as rollback_error:
                    log.debug(
                        "preprocessor result cache rollback failed (%s)",
                        type(rollback_error).__name__,
                    )
                self._disable(exc)
            finally:
                self.pending.clear()
                self._close_connection()

    def _check_process(self) -> None:
        """Drop inherited state without touching a connection after fork."""
        current_pid = os.getpid()
        if self.pid == current_pid:
            return
        if self.connection is not None:
            _INHERITED_CONNECTIONS.append(self.connection)
        self.connection = None
        self.identity = None
        self.pending.clear()
        self.lock = threading.RLock()
        self.pid = current_pid
        self.failed = False
        self.closed = False
        self._build_fingerprint = None

    def _connection(self) -> sqlite3.Connection | None:
        if self.connection is not None:
            return self.connection
        if not _private_cache_supported():
            raise _UnsafeCache("private cache permissions cannot be verified")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        identity, created = _secure_file(self.path)
        try:
            return self._open_connection(identity, created)
        except (OSError, sqlite3.Error, RuntimeError, ValueError):
            if created:
                _remove_empty_cache(self.path, identity)
            raise

    def _open_connection(
        self, identity: tuple[int, int], created: bool
    ) -> sqlite3.Connection:
        if not created:
            read_only = sqlite3.connect(
                _file_uri(self.path, "ro"),
                uri=True,
                timeout=5,
                isolation_level=None,
                check_same_thread=False,
            )
            try:
                _verify_path_identity(self.path, identity)
                if not _is_our_database(read_only):
                    raise _UnsafeCache("refusing to write an unrelated SQLite database")
            finally:
                read_only.close()
        connection = sqlite3.connect(
            _file_uri(self.path, "rw"),
            uri=True,
            timeout=5,
            isolation_level=None,
            check_same_thread=False,
        )
        try:
            self.identity = identity
            self._verify_identity()
            connection.execute("PRAGMA trusted_schema = OFF")
            connection.execute("PRAGMA query_only = ON")
            if not _is_our_database(connection):
                if not created:
                    raise _UnsafeCache("refusing to write an unrelated SQLite database")
                _initialize_empty_database(connection)
            connection.execute("PRAGMA query_only = OFF")
            self.connection = connection
            return connection
        except (OSError, sqlite3.Error, RuntimeError, ValueError):
            connection.close()
            self.identity = None
            raise

    def _verify_identity(self) -> None:
        if self.identity is None:
            raise _UnsafeCache("cache file identity was not established")
        current = _safe_file_stat(self.path)
        if (current.st_dev, current.st_ino) != self.identity:
            raise _UnsafeCache("cache file was replaced while in use")

    def _disable(self, exc: BaseException) -> None:
        if self.failed:
            return
        self.failed = True
        self.pending.clear()
        reason = str(exc) if isinstance(exc, _UnsafeCache) else type(exc).__name__
        log.warning("preprocessor result cache disabled (%s)", reason)
        self._close_connection()

    def _close_connection(self) -> None:
        connection, self.connection = self.connection, None
        if connection is not None:
            try:
                connection.close()
            except sqlite3.Error as exc:
                log.debug(
                    "preprocessor result cache close failed (%s)", type(exc).__name__
                )


def _secure_file(path: Path) -> tuple[tuple[int, int], bool]:
    """Create a private cache or verify an existing owner-only regular file."""
    flags = (
        os.O_RDWR
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    created = False
    try:
        descriptor = os.open(path, flags, 0o600)
        created = True
    except FileExistsError:
        descriptor = os.open(
            path,
            os.O_RDWR
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_CLOEXEC", 0),
        )
    try:
        identity = _verify_open_file(path, descriptor, created)
        return identity, created
    except (OSError, RuntimeError):
        if created:
            _remove_new_file(path, descriptor)
        raise
    finally:
        os.close(descriptor)


def _verify_open_file(path: Path, descriptor: int, created: bool) -> tuple[int, int]:
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode):
        raise _UnsafeCache("cache target is not a regular file")
    if info.st_nlink != 1:
        raise _UnsafeCache("cache target has multiple hard links")
    uid = getattr(os, "getuid", None)
    if uid is not None and info.st_uid != uid():
        raise _UnsafeCache("cache target is not owned by this user")
    if created:
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o600)
        elif os.name != "nt":
            os.chmod(path, 0o600)
        info = os.fstat(descriptor)
    elif not _owner_only(info):
        raise _UnsafeCache("cache target is accessible by other users")
    current = path.lstat()
    if not stat.S_ISREG(current.st_mode) or (current.st_dev, current.st_ino) != (
        info.st_dev,
        info.st_ino,
    ):
        raise _UnsafeCache("cache target changed while opening")
    return info.st_dev, info.st_ino


def _remove_new_file(path: Path, descriptor: int) -> None:
    try:
        info = os.fstat(descriptor)
        current = path.lstat()
        if (info.st_dev, info.st_ino) == (current.st_dev, current.st_ino):
            os.unlink(path)
    except OSError as exc:
        log.debug("failed cache-file cleanup (%s)", type(exc).__name__)


def _remove_empty_cache(path: Path, identity: tuple[int, int]) -> None:
    try:
        info = path.lstat()
        if (
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_size == 0
            and (info.st_dev, info.st_ino) == identity
        ):
            path.unlink()
    except FileNotFoundError:
        return
    except OSError as exc:
        log.debug("failed cache-file cleanup (%s)", type(exc).__name__)


def _file_uri(path: Path, mode: str) -> str:
    return f"file:{quote(str(path), safe='/')}?mode={mode}"


def _verify_path_identity(path: Path, identity: tuple[int, int]) -> None:
    current = _safe_file_stat(path)
    if (current.st_dev, current.st_ino) != identity:
        raise _UnsafeCache("cache file was replaced while opening")


def _schema_objects(connection: sqlite3.Connection) -> list[tuple[str, str | None]]:
    return connection.execute(
        "SELECT name, sql FROM sqlite_master "
        "WHERE name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()


def _is_our_database(connection: sqlite3.Connection) -> bool:
    application_id = connection.execute("PRAGMA application_id").fetchone()[0]
    if application_id != _APPLICATION_ID:
        return False
    if _schema_objects(connection) != [
        ("preprocessor_cache_meta", _META_SQL),
        ("preprocessor_results", _RESULTS_SQL),
    ]:
        raise _UnsafeCache("cache database schema is not recognized")
    marker = connection.execute("SELECT marker FROM preprocessor_cache_meta").fetchall()
    if marker != [(_MARKER,)]:
        raise _UnsafeCache("cache database marker is not recognized")
    return True


def _initialize_empty_database(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA query_only = OFF")
    connection.execute("BEGIN IMMEDIATE")
    try:
        application_id = connection.execute("PRAGMA application_id").fetchone()[0]
        objects = _schema_objects(connection)
        if application_id == _APPLICATION_ID:
            if not _is_our_database(connection):
                raise _UnsafeCache("cache database schema is not recognized")
        elif application_id == 0 and not objects:
            connection.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
            connection.execute(_META_SQL)
            connection.execute(_RESULTS_SQL)
            connection.execute(
                "INSERT INTO preprocessor_cache_meta(marker) VALUES (?)", (_MARKER,)
            )
        else:
            raise _UnsafeCache("refusing to write an unrelated SQLite database")
        connection.commit()
    except (sqlite3.Error, RuntimeError, ValueError):
        connection.rollback()
        raise


def _safe_file_stat(path: Path) -> os.stat_result:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise _UnsafeCache("cache target is not a regular file")
    if info.st_nlink != 1:
        raise _UnsafeCache("cache target has multiple hard links")
    uid = getattr(os, "getuid", None)
    if uid is not None and info.st_uid != uid():
        raise _UnsafeCache("cache target is not owned by this user")
    if not _owner_only(info):
        raise _UnsafeCache("cache target is accessible by other users")
    return info


def _owner_only(info: os.stat_result) -> bool:
    return os.name == "nt" or not stat.S_IMODE(info.st_mode) & 0o077


def _private_cache_supported() -> bool:
    return os.name != "nt"
