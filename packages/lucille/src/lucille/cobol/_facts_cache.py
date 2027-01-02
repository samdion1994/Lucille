"""An on-disk cache of per-file analysis facts, for runs over many files.

``scan`` and the MCP server's root-wide indexes parse and analyze every
program under a tree, and most of that work comes out the same as last time:
a shop edits a few programs a day. :class:`FactsCache` keeps what one file
produced (a JSON-serializable value: a scan's per-file report, an index's
per-file facts) next to the stamp of every file and directory that went into
it, and hands it back only while all of those stamps still match.

A file's stamp is ``(content digest, size)``, or None for a path that did not
exist -- the same stamp the MCP server's in-memory caches invalidate on (so an
entry whose file only had its mtime moved, by ``git checkout`` or ``touch``,
still holds; the digest is read once per mtime). The
directories are stamped too: a COPY member that was missing, or one added
earlier on the search path that would now shadow the member used, is a new
directory entry, which changes its directory's mtime even though no file the
parse read did.

The key covers everything else that changes the answer: the package version
(so an upgrade never serves an old analysis), the caller's namespace and
settings (copybook paths, ``>>DEFINE`` symbols, source format, the analyzers
run) and the file's absolute path. Entries are written atomically (a
temporary file renamed over the entry), so worker processes may share one
directory, and a corrupt or unreadable entry is a miss, never an error: the
cache can only ever cost a re-run.

*directory* may instead be a SQLite database (the scan database,
``lucille-connections.db``): the entries are then rows of its
``file_results`` table, which ``lu scan`` fills and carries from one scan
to the next, so a question after a scan parses nothing.
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import logging
import os
import re
import sqlite3
import stat
import tempfile
import threading
import zlib
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from lucille.core import preprocessors
from lucille.core.build_fingerprint import build_fingerprint
from lucille.core.db import (
    POSTGRES_INSTALL_HINT,
    DatabaseError,
    DbConnection,
    PostgresUnavailableError,
    exec_script,
    is_postgres_url,
    open_postgres,
    upsert_file_results,
)

from ._suffixes import head_names_program_id, head_starts_program

#: Bumped when the entry layout changes.
CACHE_FORMAT = 1

Stamp = tuple[int, int] | None

#: The table a database-backed cache keeps its entries in (``facts`` is the
#: JSON value, zlib-compressed: a program's results are a few hundred KB). ``lucille.scan``
#: creates it with the rest of the scan database's schema.
RESULTS_TABLE = """
CREATE TABLE IF NOT EXISTS file_results (
    digest TEXT PRIMARY KEY,
    namespace TEXT NOT NULL,
    path TEXT NOT NULL,
    stamps TEXT NOT NULL,
    facts BLOB NOT NULL
)
"""

_INSERT_ROW = (
    "INSERT OR REPLACE INTO file_results"
    " (digest, namespace, path, stamps, facts) VALUES (?, ?, ?, ?, ?)"
)

#: Seconds a reader or writer waits for another process's write.
_DB_TIMEOUT = 30.0

#: The connections a database-backed cache reuses, per thread, while
#: :func:`reusing_connections` is in force: opening one costs about 50
#: times the lookup it serves (the schema is read again each time), and a
#: write's own connection paid for a full sync on every row. Outside that
#: scope each read and write opens and closes its own connection, so a
#: long-lived process (the MCP server) never holds the database open, which
#: on Windows would stop a scan replacing it.
_HELD = threading.local()


def _held() -> dict[tuple[str, bool], tuple[sqlite3.Connection, tuple[int, int]]]:
    """This thread's reused connections, by (database, write); fresh in a
    forked child, which must not use its parent's."""
    pid = os.getpid()
    if getattr(_HELD, "pid", None) != pid:
        _HELD.pid = pid
        _HELD.depth = 0
        _HELD.connections = {}
        _HELD.pg_connections = {}
    held: dict[tuple[str, bool], tuple[sqlite3.Connection, tuple[int, int]]] = (
        _HELD.connections
    )
    return held


#: Set by ``lu scan`` for the commands it runs to fill the database: the
#: scan holds the database meanwhile, so no other scan replaces it.
FILL_ENV = "LUCILLE_SCAN_FILL"


def _may_hold() -> bool:
    """Whether a connection may stay open across operations: everywhere but
    Windows, where an open database cannot be replaced, so a question held
    open there would make a scan finishing meanwhile fail; there only in a
    scan's own fill."""
    return os.name != "nt" or os.environ.get(FILL_ENV) == "1"


@contextlib.contextmanager
def reusing_connections(*, force: bool = False) -> Iterator[None]:
    """Reuse one read and one write connection per database for the length
    of the block (nested blocks share them); closed when the outermost one
    ends. A database replaced on disk meanwhile (a new scan) is opened
    again, never read through the old file. A no-op where connections may
    not be held (:func:`_may_hold`), unless *force* (a short block)."""
    if not (force or _may_hold()):
        yield
        return
    _held()
    _HELD.depth += 1
    try:
        yield
    finally:
        _HELD.depth -= 1
        if _HELD.depth == 0:
            close_connections()


#: Rows a batch of writes (:func:`batched_writes`) commits at a time: few
#: enough that another process's write never waits long for the lock.
_BATCH_ROWS = 256


@contextlib.contextmanager
def batched_writes() -> Iterator[None]:
    """Write a database cache's rows in transactions of a few hundred rows
    for the length of the block (one commit per row cost more than the
    row), on the reused connections of :func:`reusing_connections`. What
    the block wrote is committed when it ends, whatever ends it."""
    with reusing_connections(force=True):
        _HELD.batching = getattr(_HELD, "batching", 0) + 1
        try:
            yield
        finally:
            _HELD.batching -= 1
            if not _HELD.batching:
                _commit_held()


def _commit_held() -> None:
    _HELD.pending = 0
    held = _held()
    for key, (con, _identity) in list(held.items()):
        if not key[1]:
            continue
        try:
            con.commit()
        except sqlite3.Error:
            logging.getLogger(__name__).debug("cache rows not committed", exc_info=True)
            # an open write transaction would keep the database locked
            try:
                con.rollback()
            except sqlite3.Error:
                logging.getLogger(__name__).debug(
                    "cache rows not rolled back", exc_info=True
                )
                with contextlib.suppress(sqlite3.Error):
                    con.close()
                del held[key]


def reuse_connections_for_process() -> None:
    """Reuse connections until this process ends: for a worker process,
    whose whole life is one batch of files (where connections may be held:
    :func:`_may_hold`)."""
    if not _may_hold():
        return
    _held()
    _HELD.depth += 1


def close_connections() -> None:
    """Close this thread's reused connections."""
    held = _held()
    for con, _identity in held.values():
        with contextlib.suppress(sqlite3.Error):
            con.close()
    held.clear()
    for con in getattr(_HELD, "pg_connections", {}).values():
        with contextlib.suppress(Exception):
            con.close()
    _HELD.pg_connections = {}


def _identity(path: str) -> tuple[int, int]:
    info = os.stat(path)
    return (info.st_dev, info.st_ino)


def _open(database: Path, write: bool) -> sqlite3.Connection:
    if write:
        con = sqlite3.connect(database, timeout=_DB_TIMEOUT)
        # A cache row lost to a power cut is computed again; a sync per row
        # was most of a write's cost.
        con.execute("PRAGMA synchronous = NORMAL")
        con.execute(RESULTS_TABLE)
        con.commit()
        return con
    return sqlite3.connect(
        database.resolve().as_uri() + "?mode=ro", uri=True, timeout=_DB_TIMEOUT
    )


@contextlib.contextmanager
def _connection(database: Path, *, write: bool) -> Iterator[sqlite3.Connection]:
    """A connection to *database*: the reused one while
    :func:`reusing_connections` is in force (opened again when the file on
    disk is another one now), else one of its own, closed after the block."""
    if not getattr(_HELD, "depth", 0) or getattr(_HELD, "pid", None) != os.getpid():
        con = _open(database, write)
        try:
            yield con
        finally:
            con.close()
        return
    path = os.path.abspath(database)
    if write and not os.path.exists(path):
        # the first write creates the database, as an unheld one would
        _open(database, write).close()
    identity = _identity(path)  # a missing database raises, as connect would
    held = _held()
    key = (path, write)
    found = held.get(key)
    if found is not None and found[1] != identity:
        with contextlib.suppress(sqlite3.Error):
            found[0].close()
        found = None
    if found is None:
        found = (_open(database, write), identity)
        held[key] = found
    yield found[0]


@contextlib.contextmanager
def _postgres_connection(target: str, *, write: bool) -> Iterator[DbConnection]:
    """A connection to a PostgreSQL database: the reused one while
    :func:`reusing_connections` is in force, else one of its own, closed
    after the block. Opening one costs about 40ms on the LAN against about
    1ms per query on an open one, so the per-file connections the cache
    used to open paid it for every file."""
    if not getattr(_HELD, "depth", 0) or getattr(_HELD, "pid", None) != os.getpid():
        con = _connect_db(target, readonly=not write)
        try:
            yield con
        finally:
            con.close()
        return
    _held()
    pg: dict[tuple[str, bool], DbConnection] = getattr(_HELD, "pg_connections", {})
    if not pg:
        _HELD.pg_connections = pg = {}
    key = (target, write)
    held: DbConnection | None = pg.get(key)
    if held is None:
        held = _connect_db(target, readonly=not write)
        pg[key] = held
    yield held


def is_database(directory: str | Path) -> bool:
    """Whether *directory* names a SQLite database file or PostgreSQL URL."""
    if is_postgres_url(directory):
        return True
    path = Path(directory)
    return path.suffix == ".db" and not path.is_dir()


def _connect_db(target: Path | str, *, readonly: bool = False) -> DbConnection:
    if is_postgres_url(target):
        try:
            import psycopg
        except ImportError as exc:
            raise PostgresUnavailableError(POSTGRES_INSTALL_HINT) from exc
        # lock waits bounded too: a cache lookup stuck behind a writer is a
        # DatabaseError, so a miss, within _DB_TIMEOUT
        return open_postgres(
            psycopg, str(target), readonly=readonly, timeout=_DB_TIMEOUT
        )
    path = Path(target)
    if readonly:
        return sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro", uri=True, timeout=_DB_TIMEOUT
        )
    return sqlite3.connect(path, timeout=_DB_TIMEOUT)


#: Entries of a directory that lucille itself writes there: the scan's
#: default database (``lucille-connections.db``), the files SQLite keeps
#: beside it, the scan's lock file (``lucille-connections.db.lock``) and its
#: ``lucille-connections.db.<random>.tmp`` (with SQLite's journal) while it
#: writes. A directory's stamp leaves them out, so writing the database into
#: the checkout root (where copybooks may sit) does not make every stored
#: result stale. Only that exact name is left out: the resolver probes an
#: exact file name first, so ``COPY "R.db"``, ``COPY "R.tmp"`` or
#: ``COPY "tmp1.tmp"`` can each be a member and count. A database given
#: another name with ``--db`` costs cache hits, never a stale result. The
#: facts cache's own temporaries are hidden (``.lucille-*.tmp``).
_GENERATED_ENTRY = re.compile(
    r"lucille-connections\.db"
    r"(?:-journal|-wal|-shm|\.lock|\.[^.]+\.tmp(?:-journal|-wal|-shm)?)?",
    re.IGNORECASE,
)

#: The facts cache's own temporaries: never counted, even where hidden
#: entries are (:func:`stamp` with *hidden*).
_OWN_TEMPORARY = re.compile(r"\.lucille-.*\.tmp")

#: Listing stamps by ``(directory, its mtime_ns, hidden)``: the names in a
#: directory change only with its mtime, so a validation pass over thousands
#: of programs sharing one copybook folder lists it once, not once a program.
_LISTINGS: dict[tuple[str, int, bool], Stamp] = {}


def _counted(name: str, hidden: bool) -> bool:
    """Whether the entry *name* is part of a directory's listing stamp."""
    if _GENERATED_ENTRY.fullmatch(name):
        return False
    if name.startswith("."):
        return hidden and not _OWN_TEMPORARY.fullmatch(name)
    return True


#: Every regular file's role is part of a listing stamp: a ``.cbl`` /
#: ``.cob`` / ``.cobol`` file with a PROGRAM-ID is a program and never a
#: COPY member (``path_resolver.is_program_source``), and
#: ``lucille.workspace`` takes a member with no suffix, or with any
#: configured program extension (``.cpy`` included), for a program when it
#: names one. So a copybook replaced by a program under the same name (or
#: the other way round) changes the stamp.
_PROGRAM_ID_BYTES = re.compile(rb"\bPROGRAM-ID\b", re.IGNORECASE)
#: Each role by ``(path, mtime_ns, size, inode)``.
_ROLES: dict[tuple[str, int, int, int], str] = {}
_ROLES_LOCK = threading.Lock()
#: Opening never follows a link (a link's role is its target, recorded as
#: text) and never waits on a FIFO swapped in after the listing.
_SNIFF_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def _role(path: str) -> str:
    """What the regular file *path* is to discovery and COPY resolution:
    ``"r"`` with a raw PROGRAM-ID in its first 64 KiB (the workspace's
    sniff), ``"p"`` and ``"i"`` for the resolver's two program tests
    (a PROGRAM-ID in code, an ``IDENTIFICATION DIVISION`` header), ``"-"`` for
    neither, ``"?"`` when it cannot be read as a regular file; read once
    per ``(mtime, size, inode)``."""
    try:
        fd = os.open(path, _SNIFF_FLAGS)
    except OSError:
        return "?"
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return "?"
        key = (path, info.st_mtime_ns, info.st_size, info.st_ino)
        with _ROLES_LOCK:
            found = _ROLES.get(key)
        if found is not None:
            return found
        head = os.read(fd, 65536)
    except OSError:
        return "?"
    finally:
        os.close(fd)
    role = "r" if _PROGRAM_ID_BYTES.search(head) else ""
    if head_names_program_id(head):
        role += "p"  # what ``path_resolver.is_program_source`` skips
    if head_starts_program(head):
        role += "i"  # what ``path_resolver._is_program_source`` skips
    role = role or "-"
    with _ROLES_LOCK:
        if len(_ROLES) > 200_000:
            _ROLES.clear()
        _ROLES[key] = role
    return role


def _target_identity(path: str) -> bytes:
    """Who a symbolic link's target is, from its metadata alone (never
    opened: it may lie outside the workspace): ``(inode, mtime_ns, size)``,
    so a target replaced under its name (which may turn a skipped program
    into a COPY member) changes the stamp."""
    try:
        info = os.stat(path)
    except OSError:
        return b"\0dangling"
    return f"\0@{info.st_ino}:{info.st_mtime_ns}:{info.st_size}".encode("ascii")


def _entry_key(entry: os.DirEntry[str]) -> bytes:
    """One entry of a listing stamp: its name (as the file system's bytes,
    so a name that is not UTF-8 counts too), its kind (``/`` a directory,
    ``s`` neither a directory nor a regular file), where a symbolic link
    points and its target's identity (:func:`_target_identity`; the target
    is never opened), and the role (:func:`_role`) of a regular file."""
    key = os.fsencode(entry.name)
    if entry.is_symlink():
        key += b"\0->" + os.fsencode(os.readlink(entry.path))
        return key + _target_identity(entry.path)
    if entry.is_dir(follow_symlinks=False):
        return key + b"\0/"
    if not entry.is_file(follow_symlinks=False):
        return key + b"\0s"
    return key + b"\0" + _role(entry.path).encode("ascii")


def _listing_stamp(
    path: str, mtime_ns: int | None = None, *, hidden: bool = False
) -> Stamp:
    """A directory's stamp: a digest of the names in it that could be a
    COPY member (hidden entries, unless *hidden*, and
    :data:`_GENERATED_ENTRY` left out), each with its kind, link target and
    program role (:func:`_entry_key`), and how many there are. It changes
    when a member is added, removed, renamed, re-pointed, or replaced under
    its name by something of another kind or role (a copybook by a
    program); it holds when a database is written beside the members or a
    file is replaced by one of the same kind and role (an editor's or
    ``sed -i``'s atomic save of an edited program), which moves the
    directory's mtime alone: that file's own stamp says whether its content
    changed. A file edited in place (same inode) is read again only once
    the directory's mtime moves, so its new role may go unseen here, as an
    mtime stamp would miss it too."""
    if mtime_ns is not None and (path, mtime_ns, hidden) in _LISTINGS:
        return _LISTINGS[(path, mtime_ns, hidden)]
    try:
        keys = sorted(
            _entry_key(entry)
            for entry in os.scandir(path)
            if _counted(entry.name, hidden)
        )
    except OSError:
        return None
    digest = hashlib.sha256(b"\0\0".join(keys)).digest()
    result: Stamp = (int.from_bytes(digest[:7], "big"), len(keys))
    if mtime_ns is not None:
        if len(_LISTINGS) > 4096:
            _LISTINGS.clear()
        _LISTINGS[(path, mtime_ns, hidden)] = result
    return result


#: Each file's content digest by ``(path, mtime_ns, size, inode)``: a file
#: is read again only when one of them moved.
_DIGESTS: dict[tuple[str, int, int, int], int] = {}
_DIGESTS_LOCK = threading.Lock()
#: A fresh number for each stamp of a path that is no regular file.
_SPECIAL_STAMPS = itertools.count()


def _content_stamp(path: str, info: os.stat_result) -> Stamp:
    """``(content digest, size)`` of the file *path* (*info* its stat)."""
    key = (path, info.st_mtime_ns, info.st_size, info.st_ino)
    with _DIGESTS_LOCK:
        found = _DIGESTS.get(key)
    if found is None:
        try:
            hasher = hashlib.blake2b(digest_size=7)
            with open(path, "rb") as handle:
                # in chunks: a huge file costs time, never its size in memory
                while chunk := handle.read(1 << 20):
                    hasher.update(chunk)
            digest = hasher.digest()
        except OSError:
            return None
        found = int.from_bytes(digest, "big")
        with _DIGESTS_LOCK:
            if len(_DIGESTS) > 200_000:
                _DIGESTS.clear()
            _DIGESTS[key] = found
    return (found, info.st_size)


def stamp(path: str, *, hidden: bool = False) -> Stamp:
    """``(content digest, size)`` of the file *path*, or None when it does
    not exist; for a directory, :func:`_listing_stamp` (counting hidden
    entries too with *hidden*: a hidden ``.X.cbl`` is a program to
    ``lucille.workspace``, never a COPY member). A file is stamped by
    its content, so one whose mtime alone moved (``git checkout``,
    ``stash``, ``touch``) keeps what was stored for it; its digest is read
    once per mtime."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    if stat.S_ISDIR(info.st_mode):
        return _listing_stamp(path, info.st_mtime_ns, hidden=hidden)
    if not stat.S_ISREG(info.st_mode):
        # a FIFO or device is never read (opening a FIFO blocks until a
        # writer comes); its stamp is new each time, so nothing stored holds
        return (-1, next(_SPECIAL_STAMPS))
    found = _content_stamp(path, info)
    return _with_preprocessors(path, found)


#: Fingerprints by ``(directory, chain_key)``: a validation pass over
#: thousands of files sharing one config fingerprints its hooks once,
#: not once a file. The key is metadata only, the same mtime-based
#: trade the digest cache above makes.
_FINGERPRINTS: dict[tuple[str, Any], str] = {}


def _preprocessor_tag(directory: str) -> str:
    key = (directory, preprocessors.chain_key(directory))
    if key in _FINGERPRINTS:
        return _FINGERPRINTS[key]
    tag = preprocessors.fingerprint(directory)
    if len(_FINGERPRINTS) > 4096:
        _FINGERPRINTS.clear()
    _FINGERPRINTS[key] = tag
    return tag


def _with_preprocessors(path: str, found: Stamp) -> Stamp:
    """*found*, the content stamp of *path*, folded with the fingerprint of
    the preprocessors that apply to it (``[preprocess]`` of its nearest
    config, :mod:`lucille.core.preprocessors`): what a parse read of it is
    its bytes after those, so an edited hook makes every result that read
    the file stale, nested configs and copybooks included. Unchanged when
    none applies, so a project without any keeps its stamps."""
    if found is None:
        return None
    tag = _preprocessor_tag(os.path.dirname(os.path.abspath(path)))
    if not tag:
        return found
    digest, size = found
    mixed = hashlib.blake2b(f"{digest}:{tag}".encode(), digest_size=7).digest()
    return (int.from_bytes(mixed, "big"), size)


def stamp_holds(path: str, held: Any) -> bool:
    """Whether the stored stamp *held* of *path* still holds."""
    current = stamp(path)
    if current is not None and current[0] == -1:
        return False  # a special file: never the same twice, in any process
    return bool((list(current) if current is not None else None) == held)


def directory_stamps(directories: Iterable[str]) -> dict[str, Stamp]:
    """The stamp of each directory and of each subdirectory directly in it
    (``COPY X OF LIB`` searches one level down)."""
    out: dict[str, Stamp] = {}
    for base in directories:
        out[str(base)] = stamp(str(base))
        try:
            entries = list(os.scandir(base))
        except OSError:
            continue
        for entry in entries:
            if entry.is_dir():
                out[entry.path] = stamp(entry.path)
    return out


class FactsCache:
    """Per-file facts under *directory*, for one *namespace* and *settings*.

    *settings* is anything with a stable ``repr`` (a tuple, a frozen
    dataclass): two runs share entries only when it is equal.
    """

    def __init__(self, directory: str | Path, namespace: str, settings: Any) -> None:
        if is_postgres_url(directory):
            self.database: Path | str | None = str(directory).strip()
        elif is_database(directory):
            self.database = Path(directory)
        else:
            self.database = None
        self.namespace = namespace
        self.directory = Path(directory) / namespace
        # The running code's fingerprint, not __version__, which stays put
        # between releases while the analyzers change (#61).
        # LUCILLE_COPYBOOK_ORDER changes which namesake a COPY resolves to,
        # so results parsed under one order are not served under the other.
        order = os.environ.get("LUCILLE_COPYBOOK_ORDER", "")
        # (the project's preprocessors are in each file's stamp instead:
        # ``_with_preprocessors``, per file, wherever it is)
        prefix = [CACHE_FORMAT, build_fingerprint(), namespace, repr(settings), order]
        self._prefix = json.dumps(prefix)
        self.hits = 0
        self.misses = 0

    def _digest(self, path: str) -> str:
        return hashlib.sha256(
            (self._prefix + "\0" + os.path.abspath(path)).encode("utf-8")
        ).hexdigest()

    def _entry(self, path: str) -> Path:
        digest = self._digest(path)
        return self.directory / digest[:2] / f"{digest}.json"

    def _rows(self, path: str) -> list[Any]:
        """The stored (stamps, facts) rows of *path*: none or one."""
        assert self.database is not None
        query = "SELECT stamps, facts FROM file_results WHERE digest = ?"
        if isinstance(self.database, str):
            # PostgreSQL: the reused connection while one may be held
            with _postgres_connection(self.database, write=False) as con:
                return list(con.execute(query, (self._digest(path),)).fetchall())
        with _connection(self.database, write=False) as lite:
            # fetchall: a statement left unfinished would hold its read lock
            return lite.execute(query, (self._digest(path),)).fetchall()

    def _row(self, path: str) -> dict[str, Any]:
        """The entry of *path* in the database; raises as a missing file
        would when there is none."""
        assert self.database is not None
        rows = self._rows(path)
        if not rows:
            raise KeyError(path)
        row = rows[0]
        facts = json.loads(zlib.decompress(row[1]).decode("utf-8"))
        return {"stamps": json.loads(row[0]), "facts": facts}

    def _write_row(self, path: str, entry: dict[str, Any]) -> None:
        assert self.database is not None
        if isinstance(self.database, str):
            # PostgreSQL: the reused connection while one may be held
            with _postgres_connection(self.database, write=True) as con:
                with con:
                    exec_script(con, RESULTS_TABLE)
                    upsert_file_results(
                        con,
                        self._digest(path),
                        self.namespace,
                        entry["path"],
                        json.dumps(entry["stamps"]),
                        zlib.compress(json.dumps(entry["facts"]).encode("utf-8"), 6),
                    )
            return
        row = (
            self._digest(path),
            self.namespace,
            entry["path"],
            json.dumps(entry["stamps"]),
            zlib.compress(json.dumps(entry["facts"]).encode("utf-8"), 6),
        )
        with _connection(self.database, write=True) as con:
            if getattr(_HELD, "batching", 0) and _HELD.pid == os.getpid():
                con.execute(_INSERT_ROW, row)
                _HELD.pending = getattr(_HELD, "pending", 0) + 1
                if _HELD.pending >= _BATCH_ROWS:
                    _commit_held()
                return
            with con:
                con.execute(_INSERT_ROW, row)

    def holds(self, path: str, *, without: str | None = None) -> bool:
        """Whether a current entry for *path* is stored (what :meth:`get`
        would return, without decoding the facts themselves), and, with
        *without*, whether that text is absent from the stored facts' JSON."""
        try:
            if self.database is not None:
                rows = self._rows(path)
                if not rows:
                    return False
                stamps = json.loads(rows[0][0])
                # a damaged value is a miss, as get() would find
                facts = zlib.decompress(rows[0][1])
                if without is not None and without.encode("utf-8") in facts:
                    return False
            else:
                with open(self._entry(path), encoding="utf-8") as handle:
                    entry = json.load(handle)
                stamps = entry["stamps"]
                if without is not None and without in json.dumps(entry["facts"]):
                    return False
            return all(stamp_holds(name, held) for name, held in stamps.items())
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            sqlite3.Error,
            DatabaseError,
            zlib.error,
        ):
            return False

    def get(self, path: str) -> Any | None:
        """The facts stored for *path*, or None when there are none or any
        file or directory they were computed from has changed since."""
        try:
            if self.database is not None:
                entry = self._row(path)
            else:
                with open(self._entry(path), encoding="utf-8") as handle:
                    entry = json.load(handle)
            stamps = entry["stamps"]
            facts = entry["facts"]
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            sqlite3.Error,
            DatabaseError,
            zlib.error,
        ):
            self.misses += 1
            return None
        for name, held in stamps.items():
            if not stamp_holds(name, held):
                self.misses += 1
                return None
        self.hits += 1
        return facts

    def put(self, path: str, facts: Any, stamps: dict[str, Stamp]) -> None:
        """Store *facts* for *path*, valid while every one of *stamps* holds.
        A write that fails is ignored: the cache is an optimization."""
        target = self._entry(path)
        entry = {
            "path": os.path.abspath(path),
            "stamps": {
                name: (list(value) if value is not None else None)
                for name, value in stamps.items()
            },
            "facts": facts,
        }
        if self.database is not None:
            try:
                self._write_row(path, entry)
            except (OSError, TypeError, ValueError, sqlite3.Error, DatabaseError):
                pass
            return
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            handle, temporary = tempfile.mkstemp(
                dir=target.parent, prefix=".lucille-", suffix=".tmp"
            )
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as out:
                    json.dump(entry, out)
                os.replace(temporary, target)
            except BaseException:
                os.unlink(temporary)
                raise
        except (OSError, TypeError, ValueError):
            pass
