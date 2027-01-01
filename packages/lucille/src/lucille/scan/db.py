"""Scan database connection factory supporting SQLite and PostgreSQL.

SQLite (standard library ``sqlite3``) is opened directly with zero overhead.
PostgreSQL URLs (``postgresql://...`` / ``postgres://...``) lazily import
``psycopg`` (from the optional ``lucille[postgres]`` extra) and wrap the
connection in :class:`lucille.core.db.PostgresConnection`.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from lucille.core.db import (
    DB_ERRORS,
    POSTGRES_INSTALL_HINT,
    DbConnection,
    PostgresConnection,
    PostgresUnavailableError,
    has_table,
    is_postgres,
    is_postgres_url,
    open_postgres,
    redact_db_url,
)

__all__ = [
    "bulk_cache",
    "connect",
    "db_exists",
]

logger = logging.getLogger(__name__)


def _import_psycopg() -> Any:
    try:
        import psycopg
    except ImportError as exc:
        raise PostgresUnavailableError(POSTGRES_INSTALL_HINT) from exc
    return psycopg


def _connect_postgres(
    dsn: str, *, readonly: bool = False, timeout: float = 30.0
) -> PostgresConnection:
    return open_postgres(_import_psycopg(), dsn, readonly=readonly, timeout=timeout)


def connect(
    target: str | Path,
    *,
    readonly: bool = False,
    timeout: float = 30.0,
    check_same_thread: bool = True,
) -> DbConnection:
    """Open a connection to a SQLite file or PostgreSQL URL."""
    if is_postgres_url(target):
        return _connect_postgres(str(target), readonly=readonly, timeout=timeout)
    path = Path(target)
    if readonly:
        # as_uri() percent-encodes '#', '?' and '%' so they are read as path.
        return sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro",
            uri=True,
            timeout=timeout,
            check_same_thread=check_same_thread,
        )
    return sqlite3.connect(path, timeout=timeout, check_same_thread=check_same_thread)


#: SQLite cache for a bulk insert and deferred-index build: the default
#: 2 MiB spills the table b-tree constantly. Pages are only allocated on
#: demand, so the cap costs nothing on small databases.
_BULK_CACHE_SIZE = -262144  # 256 MiB, in KiB


@contextmanager
def bulk_cache(con: DbConnection) -> Iterator[None]:
    """A larger SQLite page cache for the bulk insert and index build,
    restored after. PostgreSQL takes no such pragma."""
    if is_postgres(con):
        yield
        return
    previous = con.execute("PRAGMA cache_size").fetchone()[0]
    con.execute(f"PRAGMA cache_size = {_BULK_CACHE_SIZE}")
    try:
        yield
    finally:
        con.execute(f"PRAGMA cache_size = {previous}")


def db_exists(target: str | Path) -> bool:
    """Whether *target* already holds a scan database.

    For SQLite: ``Path(target).is_file()``.
    For PostgreSQL: connects read-only and checks whether the ``files`` table
    exists (re-raises :class:`PostgresUnavailableError` when the extra is not
    installed).
    """
    if not is_postgres_url(target):
        return Path(target).is_file()
    try:
        con = connect(target, readonly=True)
    except PostgresUnavailableError:
        raise
    except DB_ERRORS:
        logger.debug(
            "postgres target %s not reachable", redact_db_url(target), exc_info=True
        )
        return False
    try:
        return has_table(con, "files")
    except DB_ERRORS:
        logger.debug(
            "postgres target %s table probe failed",
            redact_db_url(target),
            exc_info=True,
        )
        return False
    finally:
        con.close()
