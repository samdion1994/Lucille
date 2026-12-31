"""Lineage reports served from a scan's stored ``file_facts``.

``lu scan`` extraction derives each program's field-flow report once and
keeps it in the scan database's ``file_facts`` table, next to the stamps
of every file and directory the parse read. ``reach --store-only``
against that database used to re-parse and re-analyze every file anyway,
because the reports it fills (``file_results``, namespace ``scan``) are
a different table. When the stored facts cover a file, this module
stores the equivalent ``file_results`` entry from them instead; the
entry's stamps are the extraction's, so every later reader revalidates
the same files and directories before trusting it. A file whose facts
do not cover it is left for
:func:`lucille.cobol.portfolio.store_reports` to scan.

The cobol layer may not import ``lucille.scan``, so the current
``extract_version`` is not checked here: the ``facts_version`` guard
plus the stamps check is what stands in for it, as in the workspace's
stored-facts reader.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import pickle
import re
import sqlite3
import zlib
from collections.abc import Iterable
from typing import Any

from lucille.core.build_fingerprint import build_fingerprint
from lucille.core.db import is_postgres_url

from ._facts_cache import CACHE_FORMAT, FactsCache, batched_writes, is_database
from .analysis.file_facts import (
    FACTS_VERSION,
    DerivedFacts,
    LineagePayload,
    read_lineage_payload,
)
from .portfolio import FileScan, ScanOptions, UnitScan

log = logging.getLogger(__name__)


def _eligible(options: ScanOptions) -> bool:
    """Whether the run is a plain lineage store the stored facts can serve:
    the knobs that change a parse must be at the defaults the scan's own
    parse reads (the fill commands read the same config either way, so a
    non-default here is a CLI flag asking for a different program)."""
    cache_dir = options.cache_dir
    return (
        tuple(options.analyzers) == ("lineage",)
        and not options.defined_symbols
        and not options.abend_programs
        and options.preprocess_fixed is None
        and options.encoding is None
        and options.errors == "replace"
        and cache_dir is not None
        and not is_postgres_url(cache_dir)
        and is_database(cache_dir)
    )


def _already_stored(database: str, paths: list[str], options: ScanOptions) -> set[str]:
    """The *paths* that already have a ``file_results`` row for this run's
    settings (as ``FactsCache._digest`` keys them): whether the row is
    still current is ``store_reports``' ``holds`` check, so existence
    alone is enough to skip unpickling them here."""
    order = os.environ.get("LUCILLE_COPYBOOK_ORDER", "")
    prefix = json.dumps(
        [
            CACHE_FORMAT,
            build_fingerprint(),
            "scan",
            repr(options.cache_settings()),
            order,
        ]
    )
    digests = {
        hashlib.sha256(
            (prefix + "\0" + os.path.abspath(p)).encode("utf-8")
        ).hexdigest(): p
        for p in paths
    }
    if not digests:
        return set()
    try:
        con = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=30.0)
    except sqlite3.Error:
        return set()
    try:
        rows = con.execute(
            f"SELECT digest FROM file_results WHERE digest IN ({', '.join('?' * len(digests))})",  # noqa: S608
            tuple(digests),
        ).fetchall()
    except sqlite3.Error:
        return set()
    finally:
        con.close()
    return {digests[row[0]] for row in rows if row[0] in digests}


def _resolve(name: str, root: str) -> str:
    """*name* as an absolute path: a relative name is one of the scan's,
    under its root, not of the process's working directory."""
    return os.path.normpath(name if os.path.isabs(name) else os.path.join(root, name))


#: Most ``?`` placeholders one ``IN (...)`` may carry: SQLite's default
#: ``SQLITE_MAX_VARIABLE_NUMBER`` is 999 on older builds, 32766 on newer.
_IN_CHUNK = 500


def _rows_in(
    con: sqlite3.Connection,
    rels: list[str],
    sql: str,
    params: tuple[Any, ...] = (),
) -> list[tuple[Any, ...]]:
    """*sql* (a query whose ``WHERE`` ends in ``f.path IN (...)``) run over
    *rels* in chunks small enough for SQLite's variable limit."""
    if not rels:
        return []
    rows: list[tuple[Any, ...]] = []
    for start in range(0, len(rels), _IN_CHUNK):
        chunk = rels[start : start + _IN_CHUNK]
        marks = ", ".join("?" * len(chunk))
        rows += con.execute(
            f"{sql} AND f.path IN ({marks})",  # noqa: S608
            (*params, *chunk),
        ).fetchall()
    return rows


def _stored_blobs(
    database: str, wanted: set[str]
) -> tuple[str, dict[str, bytes], list[str], dict[str, list[str]]]:
    """The scan's root, the absolute path -> the lineage blob of every
    wanted file whose facts are of the current ``FACTS_VERSION``, the
    folders holding the scan's copybooks (the search set the extraction
    ordered nearest-first), and, per wanted file, the absolute paths of
    the copybooks its COPYs resolved to. An unreadable table or row is a
    miss, never an error."""
    try:
        con = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=30.0)
    except sqlite3.Error:
        log.debug("stored lineage facts not opened from %s", database, exc_info=True)
        return "", {}, [], {}
    try:
        root_row = con.execute(
            "SELECT repo_root FROM scans ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if root_row is None:
            return "", {}, [], {}
        root = str(root_row[0])
        # The DB stores each file's path relative to the root, POSIX-style:
        # filter in SQL so a partial run reads only its own rows, not every
        # payload in the table.
        rels = sorted(
            {os.path.relpath(path, root).replace(os.sep, "/") for path in wanted}
        )
        rows = _rows_in(
            con,
            rels,
            "SELECT f.path, ff.lineage, ff.payload FROM file_facts ff"
            " JOIN files f ON f.id = ff.file_id"
            " WHERE ff.facts_version = ?",
            (FACTS_VERSION,),
        )
        books = con.execute(
            "SELECT DISTINCT path FROM files"
            " WHERE kind = 'copybook' AND language = 'cobol'"
        ).fetchall()
        resolved = _rows_in(
            con,
            rels,
            "SELECT f.path, t.path FROM connections c"
            " JOIN files f ON f.id = c.source_file_id"
            " JOIN files t ON t.id = c.target_file_id"
            " WHERE c.type = 'includes'",
        )
    except sqlite3.Error:
        log.debug("stored lineage facts not read from %s", database, exc_info=True)
        return "", {}, [], {}
    finally:
        con.close()
    wanted_blobs = {
        _resolve(rel, root): lineage if lineage is not None else payload
        for rel, lineage, payload in rows
        if _resolve(rel, root) in wanted
    }
    includes: dict[str, list[str]] = {}
    for source, target in resolved:
        key = _resolve(source, root)
        if key in wanted_blobs:
            includes.setdefault(key, []).append(_resolve(target, root))
    return (
        root,
        wanted_blobs,
        sorted({os.path.dirname(_resolve(rel, root)) for (rel,) in books}),
        includes,
    )


def _parts(directory: str) -> tuple[str, ...]:
    return tuple(p for p in re.split(r"[\\/]+", os.path.normcase(directory)) if p)


def _shared_depth(a: str, b: str) -> int:
    depth = 0
    for x, y in zip(_parts(a), _parts(b), strict=False):
        if x != y:
            break
        depth += 1
    return depth


def _nearest_dirs(origin_dir: str, dirs: list[str]) -> list[str]:
    """*dirs* nearest *origin_dir* first, as ``lucille.scan.nearest`` orders
    the extraction's search: most leading directories shared, then fewest
    below the shared ones, ties by path. Reimplemented here, because the
    cobol layer may not import ``lucille.scan``."""

    def key(directory: str) -> tuple[int, int, str]:
        depth = _shared_depth(origin_dir, directory)
        return (-depth, len(_parts(directory)) - depth, directory)

    return sorted(dirs, key=key)


def _member_index(directories: Iterable[str]) -> dict[str, dict[str, str]]:
    """Member name (file stem, case-folded) -> folder -> the file there:
    the listing of each directory and its immediate subdirectories, as a
    COPY search sees them."""
    index: dict[str, dict[str, str]] = {}
    for base in directories:
        folders = [base]
        try:
            folders += [
                entry.path
                for entry in os.scandir(base)
                if entry.is_dir(follow_symlinks=False)
            ]
        except OSError:
            pass
        for folder in folders:
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            for entry in entries:
                if entry.is_file(follow_symlinks=False):
                    stem = os.path.splitext(entry.name)[0]
                    index.setdefault(os.path.normcase(stem), {}).setdefault(
                        folder, entry.path
                    )
    return index


def _resolves_the_same(
    path: str,
    root: str,
    copybook_dirs: list[str],
    copybook_paths: Iterable[str],
    targets: list[str],
    index: dict[str, dict[str, str]],
) -> bool:
    """Whether every COPY *path* made resolves to the same file under the
    run's search order as under the extraction's nearest-first order:
    which namesake a COPY reads depends on the order (nearest-first for
    the scan, the given order for ``reach``), so facts derived under one
    stand for a run under the other only when this file's members do.
    A folder outside the root is never matched: an external library the
    extraction searched last is not in the DB's copybook set."""
    wanted = [_resolve(base, root) for base in copybook_paths]
    if any(not name.startswith(root + os.sep) for name in wanted):
        return False
    origin = os.path.dirname(path)
    if os.environ.get("LUCILLE_COPYBOOK_ORDER", "") == "nearest":
        # the run ranks namesakes by nearness too, as the extraction did
        wanted = _nearest_dirs(origin, wanted)
    extraction = _nearest_dirs(origin, copybook_dirs)

    def first(member: str, order: list[str]) -> str | None:
        for folder in order:
            found = index.get(os.path.normcase(member), {}).get(folder)
            if found is not None:
                return found
        return None

    for target in targets:
        member = os.path.splitext(os.path.basename(target))[0]
        if first(member, extraction) != target or first(member, wanted) != target:
            return False
    return True


def _stamps_inside_root(stamps: dict[str, Any], root: str) -> bool:
    """Whether every stamped path is under the scan's root. An extraction
    that searched an external library stamped it too, and its members are
    not in the DB's copybook set, so the search order cannot be shown to
    match the run's."""
    return all(_resolve(name, root).startswith(root + os.sep) for name in stamps)


def _unit_scan(
    program: str, report: dict[str, Any], depths: dict[str, int]
) -> UnitScan:
    return UnitScan(
        program_name=program,
        depth=depths.get(program.upper(), 0),
        reports={"lineage": report},
    )


def _lineage_of(blob: bytes) -> LineagePayload | None:
    """The lineage report *blob* holds: the compact ``file_facts.lineage``
    payload, or the whole-facts ``payload`` of a row written before that
    column existed."""
    held = read_lineage_payload(blob)
    if held is not None:
        return held
    try:
        whole = pickle.loads(zlib.decompress(blob))
        derived: DerivedFacts = whole["derived"]
        stamps: dict[str, Any] = whole["stamps"]
    except (
        zlib.error,
        pickle.UnpicklingError,
        ValueError,
        TypeError,
        KeyError,
    ):
        return None
    return LineagePayload(
        lineage=[(e.program, e.report) for e in derived.lineage],
        depths={
            unit.program_id.upper(): unit.depth
            for unit in derived.units
            if unit.program_id
        },
        problems=list(derived.lineage_problems),
        stamps=stamps,
    )


def _synthesized(path: str, held: LineagePayload) -> FileScan | None:
    """The ``FileScan`` *path*'s stored facts stand for, or None when the
    facts hold no lineage report to store (a copybook, a file whose
    lineage failed: both are scanned, as before)."""
    if not held.lineage or held.problems:
        return None
    return FileScan(
        path=path,
        units=[
            _unit_scan(program, report, held.depths) for program, report in held.lineage
        ],
    )


def store_lineage_from_facts(
    paths: Iterable[str | Any], options: ScanOptions
) -> set[str]:
    """Store the lineage report of each *path* the scan's ``file_facts``
    already derived, into ``options.cache_dir``; the paths stored.
    Files already in the cache, and any file the stored facts do not
    cover, are left untouched for :func:`store_reports` (which then
    needs only the remainder: revalidating the entries just written
    would cost the stamp pass the synthesis replaced)."""
    if not _eligible(options):
        return set()
    assert options.cache_dir is not None
    cache = FactsCache(options.cache_dir, "scan", options.cache_settings())
    unique = list(dict.fromkeys(os.path.abspath(str(p)) for p in paths))
    already = _already_stored(str(options.cache_dir), unique, options)
    todo = [p for p in unique if p not in already]
    if not todo:
        return set()
    root, blobs, copybook_dirs, includes = _stored_blobs(
        str(options.cache_dir), set(todo)
    )
    if not root:
        return set()
    index = _member_index(
        dict.fromkeys(
            [*copybook_dirs, *(_resolve(b, root) for b in options.copybook_paths)]
        )
    )
    stored: set[str] = set()
    with batched_writes():
        for path in todo:
            payload = blobs.get(path)
            if payload is None:
                continue
            held = _lineage_of(payload)
            if held is None:
                log.debug("stored lineage facts of %s not read", path)
                continue
            # No stamp revalidation here: the entry is written with the
            # extraction's stamps, and every reader (``holds``/``get``,
            # ``results.write_tables``) revalidates them before trusting
            # it; a file edited since the scan is rescanned then.
            if not _stamps_inside_root(held.stamps, root):
                continue
            if not _resolves_the_same(
                path,
                root,
                copybook_dirs,
                options.copybook_paths,
                includes.get(path, []),
                index,
            ):
                continue
            scan = _synthesized(path, held)
            if scan is None:
                continue
            cache.put(path, scan.to_dict(), held.stamps)
            stored.add(path)
    return stored
