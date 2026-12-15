"""Database dialect, URL resolution, and connection adapters for scan databases.

SQLite (standard library ``sqlite3``) is the default backend. PostgreSQL is
supported via the optional ``lucille[postgres]`` extra (``psycopg``). This
module itself uses only the standard library so ``lucille.core`` remains free
of optional dependencies; drivers that open PostgreSQL connections wrap the
raw DB-API connection in :class:`PostgresConnection`.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, overload
from urllib.parse import unquote

from lucille.core import workdir
from lucille.core.config import ConfigError, find_config, read_config

__all__ = [
    "DB_ERRORS",
    "DB_URL_ENV",
    "POSTGRES",
    "POSTGRES_INSTALL_HINT",
    "SCHEMA_META_TABLE",
    "SQLITE",
    "DatabaseError",
    "DbConnection",
    "DbRow",
    "PostgresConnection",
    "PostgresCursor",
    "PostgresUnavailableError",
    "configured_db",
    "db_url_secrets",
    "dialect_of",
    "exec_script",
    "get_schema_version",
    "has_table",
    "insert_returning_id",
    "guarded_read",
    "is_postgres",
    "is_postgres_url",
    "list_relations",
    "list_tables",
    "quote_ident",
    "open_postgres",
    "read_snapshot",
    "redact_db_url",
    "scrub_secrets",
    "split_db_password",
    "resolve_db",
    "set_schema_version",
    "split_sql_statements",
    "sync_identity",
    "table_columns",
    "translate_ddl",
    "translate_sql",
    "upsert_file_results",
]

logger = logging.getLogger(__name__)

SQLITE = "sqlite"
POSTGRES = "postgres"

#: Environment variable naming a scan database (file path or PostgreSQL URL).
DB_URL_ENV = "LUCILLE_DB_URL"

#: Metadata table holding ``user_version`` on PostgreSQL (matching SQLite's
#: ``PRAGMA user_version``).
SCHEMA_META_TABLE = "schema_meta"

POSTGRES_INSTALL_HINT = (
    "PostgreSQL support requires the optional 'postgres' extra. "
    "Install it with: pip install 'lucille[postgres]'"
)

_PG_PREFIXES = ("postgresql://", "postgres://")
_INSERT_OR_IGNORE = re.compile(r"^(\s*)INSERT\s+OR\s+IGNORE\s+INTO\b", re.IGNORECASE)
_ID_PK = re.compile(r"\bid\s+INTEGER\s+PRIMARY\s+KEY\b", re.IGNORECASE)
_BLOB_TYPE = re.compile(r"\bBLOB\b", re.IGNORECASE)
_INTEGER_TYPE = re.compile(r"\bINTEGER\b", re.IGNORECASE)
_REAL_TYPE = re.compile(r"\bREAL\b", re.IGNORECASE)
_COL_IS_COL = re.compile(
    r"\b([A-Za-z_]\w*\.[A-Za-z_]\w*)\s+IS\s+([A-Za-z_]\w*\.[A-Za-z_]\w*)\b",
    re.IGNORECASE,
)
_FILE_RESULTS_TABLE = re.compile(
    r"(CREATE\s+TABLE(?:\s+IF\s+NOT\s+EXISTS)?\s+file_results\s*\()(.*?)(\))",
    re.IGNORECASE | re.DOTALL,
)
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class DatabaseError(Exception):
    """Error raised when opening, reading, or writing a scan database."""


class PostgresUnavailableError(DatabaseError):
    """Raised when a PostgreSQL URL is used without ``lucille[postgres]``."""


#: Exception tuple caught by scan database readers and writers for both
#: SQLite and PostgreSQL backends.
DB_ERRORS: tuple[type[Exception], ...] = (sqlite3.Error, DatabaseError)


def is_postgres_url(target: str | Path | None) -> bool:
    """Whether *target* is a PostgreSQL connection URL (``postgresql://`` or
    ``postgres://``)."""
    if target is None or isinstance(target, Path):
        return False
    lower = target.strip().lower()
    return lower.startswith(_PG_PREFIXES)


#: URL query parameters that carry a secret (libpq connection parameters).
_SECRET_PARAMS = frozenset({"password", "sslpassword"})


def _split_authority(rest: str) -> tuple[str, str]:
    """The authority of a URL after ``scheme://`` and what follows it. The
    authority ends at the first ``/``, ``?`` or ``#``; a libpq host list
    (``h1:5432,h2:5432``) stays whole."""
    end = len(rest)
    for mark in "/?#":
        found = rest.find(mark)
        if found != -1:
            end = min(end, found)
    return rest[:end], rest[end:]


def _redact_query(tail: str) -> str:
    path, sep, query = tail.partition("?")
    if not sep:
        return tail
    query, hash_sep, fragment = query.partition("#")
    items = []
    for item in query.split("&"):
        key, eq, _value = item.partition("=")
        if eq and unquote(key).strip().lower() in _SECRET_PARAMS:
            item = f"{key}=***"
        items.append(item)
    return f"{path}?{'&'.join(items)}{hash_sep}{fragment}"


def redact_db_url(target: str | Path) -> str:
    """Return *target* as a display string with any PostgreSQL password
    masked: the userinfo's and a ``password`` / ``sslpassword`` query
    parameter's. Hosts are not parsed, so a libpq host list
    (``h1:5432,h2:5432``) and IPv6 hosts are kept as written."""
    if not is_postgres_url(target):
        return str(target)
    raw = str(target).strip()
    scheme, _, rest = raw.partition("://")
    authority, tail = _split_authority(rest)
    if "@" in authority:
        userinfo, host = authority.rsplit("@", 1)
        if ":" in userinfo:
            authority = f"{userinfo.split(':', 1)[0]}:***@{host}"
    return f"{scheme}://{authority}{_redact_query(tail)}"


def split_db_password(target: str) -> tuple[str, str | None]:
    """*target* (a PostgreSQL URL) without its password, and the password
    (percent-decoded; None when it has none). libpq reads the password from
    ``PGPASSWORD`` when the URL has none, so a command line or a file can
    name the database without the secret."""
    if not is_postgres_url(target):
        return target, None
    raw = target.strip()
    scheme, _, rest = raw.partition("://")
    authority, tail = _split_authority(rest)
    password: str | None = None
    if "@" in authority:
        userinfo, host = authority.rsplit("@", 1)
        if ":" in userinfo:
            user, secret = userinfo.split(":", 1)
            password = unquote(secret)
            authority = f"{user}@{host}" if user else host
    path, sep, query = tail.partition("?")
    if sep:
        query, hash_sep, fragment = query.partition("#")
        kept = []
        for item in query.split("&"):
            key, eq, value = item.partition("=")
            if eq and unquote(key).strip().lower() == "password":
                password = unquote(value)
                continue
            kept.append(item)
        tail = path + (f"?{'&'.join(kept)}" if kept else "") + hash_sep + fragment
    return f"{scheme}://{authority}{tail}", password


def db_url_secrets(target: str | Path) -> list[str]:
    """The secret parts of a PostgreSQL URL (its password, as written and
    percent-decoded, and the raw userinfo), longest first: what must not
    appear in a message about it."""
    if not is_postgres_url(target):
        return []
    raw = str(target).strip()
    _, _, rest = raw.partition("://")
    authority, tail = _split_authority(rest)
    found: set[str] = set()
    if "@" in authority:
        userinfo = authority.rsplit("@", 1)[0]
        if ":" in userinfo:
            found.add(userinfo)
            found.add(userinfo.split(":", 1)[1])
    query = tail.partition("?")[2].partition("#")[0]
    for item in query.split("&"):
        key, eq, value = item.partition("=")
        if eq and unquote(key).strip().lower() in _SECRET_PARAMS:
            found.add(item)
            found.add(value)
    for value in list(found):
        found.add(unquote(value))
    return sorted((v for v in found if v), key=len, reverse=True)


def scrub_secrets(text: str, target: str | Path) -> str:
    """*text* (a driver's error message about *target*) with *target*'s
    secrets masked."""
    for secret in db_url_secrets(target):
        text = text.replace(secret, "***")
    return text


def open_postgres(
    psycopg: Any, dsn: str, *, readonly: bool = False, timeout: float = 30.0
) -> PostgresConnection:
    """Connect with the *psycopg* module the caller imported (``lucille.core``
    imports no optional dependency). Connection setup and lock waits are both
    bounded by *timeout*, as SQLite's busy timeout bounds a reader's wait. A
    failure is a :class:`DatabaseError` whose message names the URL with its
    password masked and the driver's reason with the URL's secrets masked; the
    driver's exception is not chained, since libpq quotes a malformed URL's
    parts (the password among them) in its text."""
    clean = dsn.strip()
    try:
        raw = psycopg.connect(
            clean, autocommit=readonly, connect_timeout=max(1, int(timeout))
        )
    except Exception as exc:
        reason = scrub_secrets(str(exc).strip(), clean) or type(exc).__name__
        raise DatabaseError(
            f"cannot connect to {redact_db_url(clean)}: {reason}"
        ) from None
    con = PostgresConnection(raw)
    try:
        con.execute(f"SET lock_timeout = {max(1, int(timeout * 1000))}")
        if readonly:
            con.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        else:
            con.commit()
    except DatabaseError:
        con.close()
        raise
    return con


@contextmanager
def read_snapshot(con: DbConnection) -> Iterator[None]:
    """Run the reads inside one snapshot: a PostgreSQL read-only connection
    (autocommit) reads every table of one scan, never ``files`` from one
    and ``connections`` from the next. A SQLite reader already reads one
    file, which a scan replaces whole, so nothing is done there."""
    if getattr(con, "dialect", SQLITE) != POSTGRES or con.in_transaction:
        yield
        return
    con.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
    try:
        yield
    finally:
        con.execute("COMMIT")


@contextmanager
def guarded_read(con: DbConnection, name: str = "guarded_read") -> Iterator[None]:
    """Run an optional read whose caller catches its database error: inside
    a PostgreSQL transaction (:func:`read_snapshot`) a failed statement
    would end every later read, so the read runs in a savepoint that a
    failure is rolled back to before the error goes on to the caller.
    Nothing is done on SQLite or outside a transaction."""
    if getattr(con, "dialect", SQLITE) != POSTGRES or not con.in_transaction:
        yield
        return
    con.execute(f"SAVEPOINT {name}")
    try:
        yield
    except DB_ERRORS:
        con.execute(f"ROLLBACK TO SAVEPOINT {name}")
        con.execute(f"RELEASE SAVEPOINT {name}")
        raise
    con.execute(f"RELEASE SAVEPOINT {name}")


def configured_db(root: str | Path = ".") -> str | None:
    """Scan database target configured via ``LUCILLE_DB_URL`` or ``[scan].db``
    in ``lucille.toml`` / ``[tool.lucille.scan].db`` in ``pyproject.toml``
    (a relative path there is relative to that file's folder).

    Returns ``None`` when neither is configured.
    """
    env_url = os.environ.get(DB_URL_ENV, "").strip()
    if env_url:
        return env_url
    try:
        found = find_config(Path(root))
        if found is None:
            return None
        table = read_config(found).table("scan")
    except ConfigError:
        logger.debug("scan config not read from %s", root, exc_info=True)
        return None
    if table is None:
        return None
    value = table.get("db")
    if isinstance(value, str) and value.strip():
        value = value.strip()
        if is_postgres_url(value) or Path(value).expanduser().is_absolute():
            return value
        # relative to the lucille.toml naming it, as copybook paths are,
        # not to the folder a command runs from
        return str(Path(found).parent / Path(value).expanduser())
    return None


def resolve_db(
    db: str | Path | None = None,
    root: str | Path = ".",
    *,
    migrate: bool = True,
    default_dir: str | Path | None = None,
) -> str | Path:
    """Resolve the scan database target with precedence:

    1. Explicit *db* argument (CLI ``--db``)
    2. ``LUCILLE_DB_URL`` environment variable
    3. ``[scan] db`` in ``lucille.toml`` (or ``[tool.lucille.scan]``)
    4. Default SQLite file under *default_dir* (or *root*): ``.lucille/lucille-connections.db``
    """
    if db is not None:
        return str(db).strip() if is_postgres_url(db) else Path(db)
    configured = configured_db(root)
    if configured is not None:
        return configured if is_postgres_url(configured) else Path(configured)
    base = default_dir if default_dir is not None else root
    return workdir.default_db(base, migrate=migrate)


def quote_ident(name: str) -> str:
    """Double-quote a SQL identifier, escaping embedded double quotes."""
    return '"' + name.replace('"', '""') + '"'


class DbRow:
    """Row wrapper providing both integer/slice indexing and column-name access
    (compatible with :class:`sqlite3.Row`)."""

    __slots__ = ("_columns", "_index", "_values")

    def __init__(self, columns: tuple[str, ...], values: tuple[Any, ...]) -> None:
        self._columns = columns
        self._values = values
        self._index = {col: i for i, col in enumerate(columns)}

    @overload
    def __getitem__(self, key: int) -> Any: ...

    @overload
    def __getitem__(self, key: slice) -> tuple[Any, ...]: ...

    @overload
    def __getitem__(self, key: str) -> Any: ...

    def __getitem__(self, key: int | slice | str) -> Any:
        if isinstance(key, str):
            try:
                return self._values[self._index[key]]
            except KeyError:
                raise IndexError(f"No item with that key: {key!r}") from None
        return self._values[key]

    def keys(self) -> list[str]:
        return list(self._columns)

    def __len__(self) -> int:
        return len(self._values)

    def __iter__(self) -> Iterator[Any]:
        return iter(self._values)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, DbRow):
            return self._values == other._values
        if isinstance(other, tuple):
            return self._values == other
        return NotImplemented

    def __repr__(self) -> str:
        pairs = ", ".join(
            f"{c}={v!r}" for c, v in zip(self._columns, self._values, strict=True)
        )
        return f"DbRow({pairs})"


def _normalize_row(row: Any) -> tuple[Any, ...]:
    """Convert any ``memoryview`` values (e.g. BYTEA) in *row* to ``bytes``."""
    return tuple(bytes(v) if isinstance(v, memoryview) else v for v in row)


def _advance_sql_token(sql: str, pos: int) -> tuple[str, int, bool]:
    """Read one SQL lexeme starting at *pos*.

    Returns ``(chunk, next_pos, is_code)`` where *is_code* is False for quoted
    strings, quoted identifiers, and SQL comments.
    """
    ch = sql[pos]
    n = len(sql)
    if ch in ("'", '"'):
        return _read_quoted(sql, pos, ch)
    if ch == "-" and pos + 1 < n and sql[pos + 1] == "-":
        end = sql.find("\n", pos + 2)
        nxt = n if end == -1 else end + 1
        return sql[pos:nxt], nxt, False
    if ch == "/" and pos + 1 < n and sql[pos + 1] == "*":
        end = sql.find("*/", pos + 2)
        nxt = n if end == -1 else end + 2
        return sql[pos:nxt], nxt, False
    return ch, pos + 1, True


def _read_quoted(sql: str, pos: int, quote: str) -> tuple[str, int, bool]:
    n = len(sql)
    i = pos + 1
    while i < n:
        if sql[i] == quote:
            if i + 1 < n and sql[i + 1] == quote:
                i += 2
                continue
            return sql[pos : i + 1], i + 1, False
        i += 1
    return sql[pos:], n, False


def split_sql_statements(script: str) -> list[str]:
    """Split a SQL script on top-level semicolons, ignoring semicolons inside
    quotes or comments."""
    statements: list[str] = []
    buf: list[str] = []
    has_code = False
    pos = 0
    n = len(script)
    while pos < n:
        chunk, pos, is_code = _advance_sql_token(script, pos)
        if is_code and chunk == ";":
            stmt = "".join(buf).strip()
            if stmt and has_code:
                statements.append(stmt)
            buf.clear()
            has_code = False
            continue
        if is_code and not chunk.isspace():
            has_code = True
        buf.append(chunk)
    tail = "".join(buf).strip()
    if tail and has_code:
        statements.append(tail)
    return statements


def _rewrite_insert_or_ignore(sql: str) -> str:
    match = _INSERT_OR_IGNORE.match(sql)
    if match is None:
        return sql
    rewritten = f"{match.group(1)}INSERT INTO{sql[match.end() :]}"
    stripped = rewritten.rstrip()
    if stripped.endswith(";"):
        return stripped[:-1].rstrip() + " ON CONFLICT DO NOTHING;"
    return stripped + " ON CONFLICT DO NOTHING"


def translate_sql(sql: str, dialect: str, *, has_params: bool = False) -> str:
    """Translate a SQLite-style SQL statement for *dialect*.

    For PostgreSQL:
    - Rewrites ``INSERT OR IGNORE INTO ...`` to ``INSERT INTO ... ON CONFLICT DO NOTHING``.
    - When *has_params* is True, replaces unquoted ``?`` placeholders with ``%s``
      and escapes literal ``%`` characters as ``%%`` for psycopg's parameter binder.
    """
    if dialect != POSTGRES:
        return sql
    sql = _rewrite_insert_or_ignore(sql)
    if not has_params:
        return sql
    out: list[str] = []
    pos = 0
    n = len(sql)
    while pos < n:
        chunk, pos, is_code = _advance_sql_token(sql, pos)
        if is_code and chunk == "?":
            out.append("%s")
        else:
            out.append(chunk.replace("%", "%%"))
    return "".join(out)


def _add_file_results_seq(match: re.Match[str]) -> str:
    head, body, tail = match.group(1), match.group(2), match.group(3)
    if re.search(r"\bseq\b", body, re.IGNORECASE):
        return match.group(0)
    return f"{head}{body.rstrip()},\n    seq BIGINT GENERATED BY DEFAULT AS IDENTITY\n{tail}"


def translate_ddl(ddl: str, dialect: str) -> str:
    """Translate SQLite DDL statements into PostgreSQL-compatible DDL."""
    if dialect != POSTGRES:
        return ddl
    out = _ID_PK.sub("id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY", ddl)
    # SQLite's INTEGER is 64-bit, PostgreSQL's 32: an OCCURS 1 TO 99999999
    # table's length (or a large file's bytes) overflowed and lost the
    # whole results write
    out = _INTEGER_TYPE.sub("BIGINT", out)
    out = _BLOB_TYPE.sub("BYTEA", out)
    out = _REAL_TYPE.sub("DOUBLE PRECISION", out)
    out = _COL_IS_COL.sub(r"\1 IS NOT DISTINCT FROM \2", out)
    out = _FILE_RESULTS_TABLE.sub(_add_file_results_seq, out)
    return out


class PostgresCursor:
    """Cursor adapter over a psycopg cursor matching the ``sqlite3.Cursor``
    surface Lucille uses."""

    def __init__(self, raw_cursor: Any, row_factory: Any = None) -> None:
        self._cur = raw_cursor
        self._row_factory = row_factory
        self._lastrowid: int | None = None

    @property
    def description(self) -> Any:
        return self._cur.description

    @property
    def rowcount(self) -> int:
        return int(getattr(self._cur, "rowcount", -1))

    @property
    def lastrowid(self) -> int | None:
        return self._lastrowid

    def _wrap(self, raw_row: Any) -> Any:
        if raw_row is None:
            return None
        values = _normalize_row(raw_row)
        factory = self._row_factory
        if factory is None:
            return values
        cols = tuple(col[0] for col in (self._cur.description or ()))
        if factory is sqlite3.Row or factory is DbRow:
            return DbRow(cols, values)
        return factory(self, values)

    def fetchone(self) -> Any:
        try:
            row = self._cur.fetchone()
        except Exception as exc:
            raise _wrap_error(exc) from exc
        return self._wrap(row)

    def fetchall(self) -> list[Any]:
        try:
            rows = self._cur.fetchall()
        except Exception as exc:
            raise _wrap_error(exc) from exc
        return [self._wrap(row) for row in rows]

    def fetchmany(self, size: int = 1) -> list[Any]:
        try:
            rows = self._cur.fetchmany(size)
        except Exception as exc:
            raise _wrap_error(exc) from exc
        return [self._wrap(row) for row in rows]

    def __iter__(self) -> Iterator[Any]:
        return iter(self.fetchall())

    def close(self) -> None:
        try:
            self._cur.close()
        except Exception as exc:
            raise _wrap_error(exc) from exc


def _wrap_error(exc: Exception) -> DatabaseError:
    if isinstance(exc, DatabaseError):
        return exc
    return DatabaseError(str(exc))


class PostgresConnection:
    """Connection adapter wrapping a psycopg connection behind the
    ``sqlite3.Connection`` interface Lucille's readers and writers expect."""

    dialect: str = POSTGRES

    def __init__(self, raw_connection: Any) -> None:
        self._raw = raw_connection
        self.row_factory: Any = None

    @property
    def in_transaction(self) -> bool:
        info = getattr(self._raw, "info", None)
        if info is not None and hasattr(info, "transaction_status"):
            # libpq PQTRANS_IDLE == 0; INTRANS == 2, INERROR == 3
            return int(info.transaction_status) != 0
        return not bool(getattr(self._raw, "autocommit", False))

    def execute(self, sql: str, parameters: Sequence[Any] = ()) -> PostgresCursor:
        params = tuple(parameters)
        translated = translate_sql(sql, POSTGRES, has_params=bool(params))
        try:
            cur = self._raw.cursor()
            if params:
                cur.execute(translated, params)
            else:
                cur.execute(translated)
        except Exception as exc:
            raise _wrap_error(exc) from exc
        return PostgresCursor(cur, self.row_factory)

    def executemany(
        self, sql: str, seq_of_parameters: Iterable[Sequence[Any]]
    ) -> PostgresCursor:
        rows = [tuple(row) for row in seq_of_parameters]
        try:
            cur = self._raw.cursor()
            if rows:
                translated = translate_sql(sql, POSTGRES, has_params=True)
                cur.executemany(translated, rows)
        except Exception as exc:
            raise _wrap_error(exc) from exc
        return PostgresCursor(cur, self.row_factory)

    def executescript(self, script: str) -> None:
        translated = translate_ddl(script, POSTGRES)
        for stmt in split_sql_statements(translated):
            self.execute(stmt)

    def commit(self) -> None:
        try:
            self._raw.commit()
        except Exception as exc:
            raise _wrap_error(exc) from exc

    def rollback(self) -> None:
        try:
            self._raw.rollback()
        except Exception as exc:
            raise _wrap_error(exc) from exc

    def close(self) -> None:
        try:
            self._raw.close()
        except Exception as exc:
            raise _wrap_error(exc) from exc

    def __enter__(self) -> PostgresConnection:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, _exc: BaseException | None, _tb: Any
    ) -> None:
        if exc_type is None:
            self.commit()
        else:
            self.rollback()


#: Connection accepted by all scan database readers and writers.
DbConnection = sqlite3.Connection | PostgresConnection


def dialect_of(con: Any) -> str:
    """Return ``'postgres'`` for a :class:`PostgresConnection`, else ``'sqlite'``."""
    return POSTGRES if getattr(con, "dialect", SQLITE) == POSTGRES else SQLITE


def is_postgres(con: Any) -> bool:
    """Whether *con* talks to a PostgreSQL database."""
    return dialect_of(con) == POSTGRES


def exec_script(con: DbConnection, script: str) -> None:
    """Execute a multi-statement DDL/SQL script on *con*."""
    if is_postgres(con):
        assert isinstance(con, PostgresConnection)
        con.executescript(script)
    else:
        assert isinstance(con, sqlite3.Connection)
        con.executescript(script)


def _validate_ident(name: str) -> str:
    if not _IDENT_RE.match(name):
        raise DatabaseError(f"invalid SQL identifier: {name!r}")
    return name


def list_tables(con: DbConnection, schema: str | None = None) -> set[str]:
    """All base table names in *schema* (current schema when None)."""
    if is_postgres(con):
        if schema is not None:
            rows = con.execute(
                "SELECT table_name FROM information_schema.tables"
                " WHERE table_schema = ? AND table_type = 'BASE TABLE'",
                (schema,),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT table_name FROM information_schema.tables"
                " WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'"
            ).fetchall()
        return {str(row[0]) for row in rows}
    prefix = f"{_validate_ident(schema)}." if schema else ""
    rows = con.execute(
        f"SELECT name FROM {prefix}sqlite_master WHERE type = 'table'"  # noqa: S608
    ).fetchall()
    return {str(row[0]) for row in rows}


def list_relations(con: DbConnection, schema: str | None = None) -> set[str]:
    """All table and view names in *schema* (current schema when None)."""
    if is_postgres(con):
        if schema is not None:
            rows = con.execute(
                "SELECT table_name FROM information_schema.tables"
                " WHERE table_schema = ? AND table_type IN ('BASE TABLE', 'VIEW')",
                (schema,),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT table_name FROM information_schema.tables"
                " WHERE table_schema = current_schema()"
                " AND table_type IN ('BASE TABLE', 'VIEW')"
            ).fetchall()
        return {str(row[0]) for row in rows}
    prefix = f"{_validate_ident(schema)}." if schema else ""
    rows = con.execute(
        f"SELECT name FROM {prefix}sqlite_master WHERE type IN ('table', 'view')"  # noqa: S608
    ).fetchall()
    return {str(row[0]) for row in rows}


def has_table(con: DbConnection, table: str, schema: str | None = None) -> bool:
    """Whether base table *table* exists in *schema* (current schema when None)."""
    if is_postgres(con):
        if schema is not None:
            row = con.execute(
                "SELECT 1 FROM information_schema.tables"
                " WHERE table_schema = ? AND table_type = 'BASE TABLE'"
                " AND table_name = ?",
                (schema, table),
            ).fetchone()
        else:
            row = con.execute(
                "SELECT 1 FROM information_schema.tables"
                " WHERE table_schema = current_schema()"
                " AND table_type = 'BASE TABLE' AND table_name = ?",
                (table,),
            ).fetchone()
        return row is not None
    prefix = f"{_validate_ident(schema)}." if schema else ""
    row = con.execute(
        f"SELECT 1 FROM {prefix}sqlite_master WHERE type = 'table' AND name = ?",  # noqa: S608
        (table,),
    ).fetchone()
    return row is not None


def table_columns(
    con: DbConnection, table: str, schema: str | None = None
) -> list[str]:
    """Column names of *table* (or view) in ordinal order."""
    if is_postgres(con):
        if schema is not None:
            rows = con.execute(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_schema = ? AND table_name = ?"
                " ORDER BY ordinal_position",
                (schema, table),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_schema = current_schema() AND table_name = ?"
                " ORDER BY ordinal_position",
                (table,),
            ).fetchall()
        return [str(row[0]) for row in rows]
    prefix = f"{_validate_ident(schema)}." if schema else ""
    safe_table = _validate_ident(table)
    rows = con.execute(f"PRAGMA {prefix}table_info({safe_table})").fetchall()
    return [str(row[1]) for row in rows]


def get_schema_version(con: DbConnection) -> int:
    """Return the database schema version (``PRAGMA user_version`` on SQLite,
    ``schema_meta`` on PostgreSQL; ``0`` when absent)."""
    if is_postgres(con):
        if not has_table(con, SCHEMA_META_TABLE):
            return 0
        row = con.execute(
            f"SELECT value FROM {SCHEMA_META_TABLE} WHERE key = 'user_version'"  # noqa: S608
        ).fetchone()
        if row is None:
            return 0
        try:
            return int(row[0])
        except (TypeError, ValueError):
            return 0
    row = con.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row is not None else 0


def set_schema_version(con: DbConnection, version: int) -> None:
    """Persist the database schema version."""
    if is_postgres(con):
        con.execute(
            f"CREATE TABLE IF NOT EXISTS {SCHEMA_META_TABLE}"  # noqa: S608
            " (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        con.execute(
            f"INSERT INTO {SCHEMA_META_TABLE} (key, value) VALUES ('user_version', ?)"  # noqa: S608
            " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            (str(int(version)),),
        )
        return
    con.execute(f"PRAGMA user_version = {int(version)}")


def insert_returning_id(con: DbConnection, sql: str, params: Sequence[Any] = ()) -> int:
    """Execute an ``INSERT`` statement and return the generated ``id``."""
    if is_postgres(con):
        stmt = sql.rstrip().rstrip(";")
        if "RETURNING" not in stmt.upper():
            stmt += " RETURNING id"
        row = con.execute(stmt, params).fetchone()
        if row is None:
            raise DatabaseError("INSERT ... RETURNING id yielded no row")
        return int(row[0])
    cur = con.execute(sql, params)
    if cur.lastrowid is None:
        raise DatabaseError("INSERT yielded no lastrowid")
    return int(cur.lastrowid)


def sync_identity(con: DbConnection, table: str, column: str = "id") -> None:
    """Advance a PostgreSQL identity/serial sequence past the table's current
    maximum value (no-op on SQLite)."""
    if not is_postgres(con):
        return
    safe_table = _validate_ident(table)
    safe_col = _validate_ident(column)
    con.execute(
        "SELECT setval("
        f"pg_get_serial_sequence('{safe_table}', '{safe_col}'),"  # noqa: S608
        f" COALESCE((SELECT MAX({safe_col}) FROM {safe_table}), 1),"
        f" (SELECT MAX({safe_col}) IS NOT NULL FROM {safe_table}))"
    )


def upsert_file_results(
    con: DbConnection,
    digest: str,
    namespace: str,
    path: str,
    stamps: str,
    facts: bytes,
) -> None:
    """Insert or update one row in ``file_results`` on either dialect."""
    if is_postgres(con):
        has_seq = "seq" in table_columns(con, "file_results")
        seq_update = ", seq = DEFAULT" if has_seq else ""
        con.execute(
            "INSERT INTO file_results (digest, namespace, path, stamps, facts)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT (digest) DO UPDATE SET"
            " namespace = EXCLUDED.namespace,"
            " path = EXCLUDED.path,"
            " stamps = EXCLUDED.stamps,"
            f" facts = EXCLUDED.facts{seq_update}",
            (digest, namespace, path, stamps, facts),
        )
        return
    con.execute(
        "INSERT OR REPLACE INTO file_results"
        " (digest, namespace, path, stamps, facts) VALUES (?, ?, ?, ?, ?)",
        (digest, namespace, path, stamps, facts),
    )
