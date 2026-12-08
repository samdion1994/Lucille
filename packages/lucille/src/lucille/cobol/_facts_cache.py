"""An on-disk cache of per-file analysis facts, for runs over many files.

``scan`` and the MCP server's root-wide indexes parse and analyze every
program under a tree, and most of that work comes out the same as last time:
a shop edits a few programs a day. :class:`FactsCache` keeps what one file
produced (a JSON-serializable value: a scan's per-file report, an index's
per-file facts) next to the stamp of every file and directory that went into
it, and hands it back only while all of those stamps still match.

A stamp is ``(mtime_ns, size)``, or None for a path that did not exist --
the same stamp the MCP server's in-memory caches already invalidate on. The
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

import hashlib
import json
import os
import sqlite3
import stat
import tempfile
import zlib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from lucille.core.build_fingerprint import build_fingerprint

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

#: Seconds a reader or writer waits for another process's write.
_DB_TIMEOUT = 30.0


def is_database(directory: str | Path) -> bool:
    """Whether *directory* names a SQLite database file, not a folder."""
    path = Path(directory)
    return path.suffix == ".db" and not path.is_dir()


#: Entries of a directory that are never a COPY member: the scan database
#: and SQLite's files beside it, and what ``lu init`` writes. A directory's
#: stamp leaves them out, so writing the database into the checkout root
#: (where copybooks may sit) does not make every stored result stale.
_NOT_MEMBER_SUFFIXES = (
    ".db",
    ".db-journal",
    ".db-wal",
    ".db-shm",
    ".md",
    ".toml",
    ".json",
    ".pickle",
    ".lock",
    ".tmp",
)


def _listing_stamp(path: str) -> Stamp:
    """A directory's stamp: a digest of the names in it that could be a
    COPY member (hidden entries and :data:`_NOT_MEMBER_SUFFIXES` left out),
    and how many there are. A member added, removed or renamed changes it;
    a database written beside the members does not."""
    try:
        names = sorted(
            entry.name
            for entry in os.scandir(path)
            if not entry.name.startswith(".")
            and not entry.name.lower().endswith(_NOT_MEMBER_SUFFIXES)
        )
    except OSError:
        return None
    digest = hashlib.sha256("\0".join(names).encode("utf-8")).digest()
    return (int.from_bytes(digest[:7], "big"), len(names))


def stamp(path: str) -> Stamp:
    """``(mtime_ns, size)`` of *path*, or None when it does not exist; for
    a directory, :func:`_listing_stamp`."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    if stat.S_ISDIR(info.st_mode):
        return _listing_stamp(path)
    return (info.st_mtime_ns, info.st_size)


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
        self.database = Path(directory) if is_database(directory) else None
        self.namespace = namespace
        self.directory = Path(directory) / namespace
        # The running code's fingerprint, not __version__, which stays put
        # between releases while the analyzers change (#61).
        self._prefix = json.dumps(
            [CACHE_FORMAT, build_fingerprint(), namespace, repr(settings)]
        )
        self.hits = 0
        self.misses = 0

    def _digest(self, path: str) -> str:
        return hashlib.sha256(
            (self._prefix + "\0" + os.path.abspath(path)).encode("utf-8")
        ).hexdigest()

    def _entry(self, path: str) -> Path:
        digest = self._digest(path)
        return self.directory / digest[:2] / f"{digest}.json"

    def _row(self, path: str) -> dict[str, Any]:
        """The entry of *path* in the database; raises as a missing file
        would when there is none."""
        assert self.database is not None
        con = sqlite3.connect(
            self.database.resolve().as_uri() + "?mode=ro", uri=True, timeout=_DB_TIMEOUT
        )
        try:
            row = con.execute(
                "SELECT stamps, facts FROM file_results WHERE digest = ?",
                (self._digest(path),),
            ).fetchone()
        finally:
            con.close()
        if row is None:
            raise KeyError(path)
        facts = json.loads(zlib.decompress(row[1]).decode("utf-8"))
        return {"stamps": json.loads(row[0]), "facts": facts}

    def _write_row(self, path: str, entry: dict[str, Any]) -> None:
        assert self.database is not None
        con = sqlite3.connect(self.database, timeout=_DB_TIMEOUT)
        try:
            with con:
                con.execute(RESULTS_TABLE)
                con.execute(
                    "INSERT OR REPLACE INTO file_results"
                    " (digest, namespace, path, stamps, facts) VALUES (?, ?, ?, ?, ?)",
                    (
                        self._digest(path),
                        self.namespace,
                        entry["path"],
                        json.dumps(entry["stamps"]),
                        zlib.compress(json.dumps(entry["facts"]).encode("utf-8"), 6),
                    ),
                )
        finally:
            con.close()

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
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, zlib.error):
            self.misses += 1
            return None
        for name, held in stamps.items():
            current = stamp(name)
            if (list(current) if current is not None else None) != held:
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
            except (OSError, TypeError, ValueError, sqlite3.Error):
                pass
            return
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            handle, temporary = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as out:
                    json.dump(entry, out)
                os.replace(temporary, target)
            except BaseException:
                os.unlink(temporary)
                raise
        except (OSError, TypeError, ValueError):
            pass
