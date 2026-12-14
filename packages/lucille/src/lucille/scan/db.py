"""Scan database connection factory supporting SQLite and PostgreSQL.

SQLite (standard library ``sqlite3``) is opened directly with zero overhead.
PostgreSQL URLs (``postgresql://...`` / ``postgres://...``) lazily import
``psycopg`` (from the optional ``lucille[postgres]`` extra) and wrap the
connection in :class:`lucille.core.db.PostgresConnection`.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any

from lucille.core.db import (
    DB_ERRORS,
    POSTGRES_INSTALL_HINT,
    DatabaseError,
    DbConnection,
    PostgresConnection,
    PostgresUnavailableError,
    has_table,
    is_postgres_url,
    redact_db_url,
)

__all__ = [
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
    psycopg = _import_psycopg()
    clean = dsn.strip()
    try:
        raw = psycopg.connect(
            clean,
            autocommit=readonly,
            connect_timeout=max(1, int(timeout)),
        )
    except Exception as exc:
        raise DatabaseError(f"cannot connect to {redact_db_url(clean)}: {exc}") from exc
    con = PostgresConnection(raw)
    if readonly:
        try:
            con.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        except DatabaseError:
            con.close()
            raise
    return con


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
