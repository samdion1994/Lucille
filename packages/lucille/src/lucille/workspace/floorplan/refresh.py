"""Live map refresh engine, history tracking, and auto-refresh coordination.

Re-runs ``lucille.scan`` incrementally and rebuilds ``graph.json`` and
``index.html`` in place without stopping ``lu floorplan serve``. Keeps a
persisted history of the last :data:`MAX_HISTORY` refreshes with per-refresh
file changes (added, modified, deleted).
"""

from __future__ import annotations

import copy
import json
import logging
import os
import secrets
import shutil
import sqlite3
import stat
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from lucille.core import workdir
from lucille.core.db import redact_db_url
from lucille.scan import api as scan_api
from lucille.workspace.floorplan import saved
from lucille.workspace.floorplan.architecture import (
    load_architecture,
    load_descriptions,
)
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.health import cobol_lint
from lucille.workspace.floorplan.modes import MODES, default_mode
from lucille.workspace.floorplan.page import render_page
from lucille.workspace.floorplan.scan_data import ScanDataError, load_scan
from lucille.workspace.floorplan.watcher import (
    RepoWatcher,
    detect_available_backend,
)

logger = logging.getLogger(__name__)

#: The scan database kept in the map folder between builds.
CACHE_DB = Path(".cache") / "scan.db"
#: Where a refresh scans when ``serve --db`` names :data:`CACHE_DB` itself.
REFRESH_DB = Path(".cache") / "refresh-scan.db"
#: Persisted history of the last refreshes.
HISTORY_FILE = Path(".cache") / "refresh-history.json"
#: Maximum number of refresh records kept in memory and on disk.
MAX_HISTORY = 5
#: Maximum file paths stored per category (added / modified / deleted) in one entry.
MAX_FILES_PER_KIND = 500
#: Default watcher debounce window in seconds.
DEFAULT_DEBOUNCE = 0.5
#: Longest :meth:`RefreshManager.close` waits for a map being published.
CLOSE_WAIT = 10.0
#: Minimum interval between progress SSE broadcasts during one refresh.
_PROGRESS_INTERVAL = 0.2

TriggerKind = Literal["manual", "auto"]


class RefreshCancelled(Exception):
    """A refresh stopped before publishing because the server is closing."""


RefreshState = Literal["idle", "refreshing", "error"]


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _stage_text(path: Path, text: str) -> Path:
    """Write *text* to a new sibling temporary file of *path* and return it.

    The file is created owner-only and then given *path*'s current mode, so
    replacing an artifact never widens who can read it; a new artifact gets
    the usual mode (``0o666`` less the umask), as ``Path.write_text`` would.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode: int | None = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        mode = None
    tmp = path.parent / f".{path.name}.{secrets.token_hex(6)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, 0o600 if mode is not None else 0o666)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        if mode is not None:
            os.chmod(tmp, mode)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return tmp


def _publish(staged: list[tuple[Path, Path]]) -> None:
    """Move each staged ``(tmp, path)`` into place, in order, as one step.

    The files replaced so far are kept aside (``_keep_aside``); when a later
    move fails they are put back first (a file that did not exist is
    removed again), then the temporaries are deleted, a failure there only
    logged, and the move's error is raised. A path that no longer names the
    file this publish moved there (another build published meanwhile) is
    left as it is.
    """
    done: list[_Moved] = []
    try:
        for tmp, path in staged:
            kept = _keep_aside(path)
            try:
                os.replace(tmp, path)
                moved = _identity(path)
            except BaseException:
                if kept is not None:
                    _remove_quietly(kept)  # the move's error is the one to tell
                raise
            done.append((path, kept, moved))
    except BaseException:
        _roll_back(done)
        for tmp, _ in staged:
            _remove_quietly(tmp)
        raise
    # published: a copy left aside is only clutter, never a failed refresh
    for _, kept, _ in done:
        if kept is not None:
            _remove_quietly(kept)


#: a published path, the copy of what it replaced, and what was moved there
_Moved = tuple[Path, Path | None, tuple[int, int] | None]


def _identity(path: Path) -> tuple[int, int] | None:
    """*path*'s ``(device, inode)``, or None when it cannot be read."""
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError:
        logger.debug("cannot stat %s", path, exc_info=True)
        return None
    return st.st_dev, st.st_ino


def _remove_quietly(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("could not remove %s", path, exc_info=True)


def _keep_aside(path: Path) -> Path | None:
    """A second name for *path*'s current content (a hard link, else a
    copy), or None when *path* does not exist yet."""
    if not path.is_file():
        return None
    aside = path.parent / f".{path.name}.{secrets.token_hex(6)}.old"
    try:
        os.link(path, aside)
    except OSError:
        _copy_private(path, aside)
    return aside


def _copy_private(src: Path, dst: Path) -> None:
    """Copy *src* to a new *dst* that is owner-only while its bytes are
    written, then given *src*'s mode and times; a partial copy is removed."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(dst, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as out, src.open("rb") as inp:
            shutil.copyfileobj(inp, out)
        shutil.copystat(src, dst)
    except BaseException:
        dst.unlink(missing_ok=True)
        raise


def _roll_back(done: list[_Moved]) -> None:
    for path, kept, moved in reversed(done):
        if moved is None or _identity(path) != moved:
            # not ours any more: another build's publication stands
            logger.warning("not restoring %s: it was replaced meanwhile", path)
            if kept is not None:
                _remove_quietly(kept)
            continue
        try:
            if kept is None:
                path.unlink(missing_ok=True)
            else:
                os.replace(kept, path)
        except OSError:
            logger.warning("could not restore %s", path, exc_info=True)


#: The lock file every writer of a map folder holds while it publishes
#: (and, on failure, rolls back): ``serve``'s refresh and ``lu floorplan
#: build`` alike, so neither replaces or undoes the other's page midway.
MAP_LOCK = ".publish.lock"


@contextmanager
def map_lock(out: Path) -> Iterator[None]:
    """Hold *out*'s publish lock (:data:`MAP_LOCK`), waiting for another
    process or thread that holds it. An advisory OS lock (``flock``, or
    ``msvcrt.locking`` on Windows): a writer that dies lets it go."""
    held: set[Path] = getattr(_HELD, "maps", set())
    key = out.resolve()
    if key in held:
        # this thread holds it already (a second OS lock on a new
        # descriptor would wait for the first one forever)
        yield
        return
    out.mkdir(parents=True, exist_ok=True)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(out / MAP_LOCK, flags, 0o600)
    try:
        with _THREAD_MAP_LOCK:
            _lock_fd(fd)
            _HELD.maps = held | {key}
            try:
                yield
            finally:
                _HELD.maps = held
                _unlock_fd(fd)
    finally:
        os.close(fd)


#: ``flock`` locks one open file per process; threads of one server take
#: this first, so two refreshes in one process wait for each other too.
_THREAD_MAP_LOCK = threading.Lock()
#: The map folders this thread holds the lock of.
_HELD = threading.local()


def _lock_fd(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        while True:
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                return
            except OSError:
                time.sleep(0.1)  # LK_LOCK gave up after ten tries; go on waiting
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


def write_atomic_text(path: Path, text: str) -> None:
    """Write *text* to *path* via a sibling temporary file and atomic replace,
    keeping *path*'s permissions when it exists."""
    _publish([(_stage_text(path, text), path)])


def _scanned_root(db: Path) -> str | None:
    try:
        con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            row = con.execute(
                "SELECT repo_root FROM scans ORDER BY id DESC LIMIT 1"
            ).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    return str(row[0]) if row and row[0] else None


def checkout_db(repo: Path, *, migrate: bool = True) -> Path | None:
    """The checkout's ``.lucille/lucille-connections.db`` when present for *repo*
    (*migrate* False: an older root-level database is only looked at, never
    moved)."""
    db = workdir.default_db(repo, migrate=migrate)
    if db.is_symlink() or not db.is_file():
        return None
    root = _scanned_root(db)
    if root is not None and Path(root).resolve() != repo.resolve():
        return None
    return db


def _own_db(out: Path, name: Path) -> Path:
    """*out*'s database *name*, refused when it or its folder is a link: a
    refresh must not write wherever a link points."""
    db = out / name
    for part in (db, db.parent):
        if _is_link(part):
            raise OSError(f"{part} is a link: a refresh does not scan into it")
    return db


def _refuse_linked_map(repo: Path, out: Path) -> None:
    """Refuse the checkout's default map folder when it, or the ``.lucille``
    folder holding it, is a link, as ``lu floorplan build`` does; a folder
    named with ``--out`` is written as given, as there. The map's ``.cache``
    folder (snapshot, history, its own scan database) is refused as a link
    whatever the folder, and whichever database the refresh scans into."""
    dot = workdir.path(repo)
    parts = [out / ".cache"]
    if out == dot / workdir.FLOORPLAN:
        parts += [out, dot]
    for part in parts:
        if _is_link(part):
            raise OSError(
                f"{part} is a link: a refresh does not write the map through it"
            )


#: ``stat.FILE_ATTRIBUTE_REPARSE_POINT`` (Windows only in :mod:`stat`).
_REPARSE_POINT = 0x400


def _is_link(path: Path) -> bool:
    """True for a symbolic link, and on Windows for any reparse point (a
    directory junction is not a symlink to ``Path.is_symlink`` on 3.11)."""
    if path.is_symlink():
        return True
    try:
        attrs = getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attrs & _REPARSE_POINT)


def resolve_scan_db(
    repo: Path, out: Path, explicit_db: Path | str | None, *, migrate: bool = True
) -> tuple[Path, bool]:
    """Return ``(db_path, store_results)``: where a refresh scans to.

    Matches ``lu floorplan build`` except for *explicit_db*: ``serve --db``
    names a database that is read as it is (``build --db`` does not scan
    either), so a refresh never writes it and scans into the map's own
    ``<out>/.cache/scan.db`` instead, or ``refresh-scan.db`` when the named
    database is that file, and refuses when it is both (through a link).
    A PostgreSQL URL is never a file under *out*.
    """
    if isinstance(explicit_db, str):
        return _own_db(out, CACHE_DB), False
    if explicit_db is None:
        beside = out.resolve().parent == workdir.path(repo).resolve()
        shared = checkout_db(repo, migrate=migrate) if beside else None
        if shared is not None:
            return shared, True
        return _own_db(out, CACHE_DB), False
    for name in (CACHE_DB, REFRESH_DB):
        if not _same_file(explicit_db, out / name):
            return _own_db(out, name), False
    raise OSError(
        f"{explicit_db} is the map's own scan database: a refresh does not "
        "scan into a database --db names"
    )


def _same_file(a: Path, b: Path) -> bool:
    """True when *a* and *b* are one file: the same path once links are
    followed, or one file under two names (a hard link)."""
    if a.resolve() == b.resolve():
        return True
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def diff_file_snapshots(
    before: dict[str, str], after: dict[str, str]
) -> dict[str, list[str]]:
    """Compare two ``{path: sha256}`` snapshots into added, modified, deleted."""
    added = sorted(p for p in after if p not in before)
    modified = sorted(p for p in after if p in before and before[p] != after[p])
    deleted = sorted(p for p in before if p not in after)
    return {"added": added, "modified": modified, "deleted": deleted}


def _previous_snapshot(out: Path, db: Path) -> dict[str, str]:
    raw = saved.read_json(out / saved.LAST_BUILD)
    if isinstance(raw, dict) and isinstance(raw.get("files"), dict):
        return {
            str(k): str(v)
            for k, v in raw["files"].items()
            if isinstance(k, str) and isinstance(v, str)
        }
    if db.is_file():
        try:
            return saved.snapshot(load_scan(db, include_flow_nodes=False))
        except (ScanDataError, OSError, sqlite3.Error):
            logger.debug("could not seed previous snapshot from %s", db, exc_info=True)
    return {}


def _write_map(out: Path, graph: dict[str, Any], files: dict[str, str]) -> Path:
    """Write the page, the build snapshot and ``graph.json`` as one step.

    All three are staged first, then moved into place: the page,
    ``graph.json`` (the server reloads the map when it changes), then the
    snapshot the next refresh compares against. When a move fails, the ones
    already made are undone (``_publish``). A process stopped between moves
    leaves the snapshot behind its graph, never ahead, so the next refresh
    reports those files again rather than missing them.
    """
    out.mkdir(parents=True, exist_ok=True)
    ignore = out / ".gitignore"
    if not ignore.exists() and not ignore.is_symlink():
        ignore.write_text(f"{workdir.FLOORPLAN_MARK}\n*\n", "utf-8")
    page = out / "index.html"
    snapshot = out / saved.LAST_BUILD
    graph_json = out / "graph.json"
    texts = [
        (page, render_page(graph)),
        (graph_json, json.dumps(graph, ensure_ascii=False, separators=(",", ":"))),
        (
            snapshot,
            json.dumps({"at": _now(), "files": files}, indent=2, ensure_ascii=False)
            + "\n",
        ),
    ]
    staged: list[tuple[Path, Path]] = []
    try:
        for path, text in texts:
            staged.append((_stage_text(path, text), path))
    except BaseException:
        for tmp, _ in staged:
            tmp.unlink(missing_ok=True)
        raise
    with map_lock(out):
        _publish(staged)
    return page


def _kept_mode(out: Path, arch: Any) -> str | None:
    """The mode the map was built with when ``build --mode`` chose it
    (``meta.modeChosen``); a mode the audience gave is left to follow the
    audience. An older graph without the flag keeps its mode when it is not
    the one its saved ``meta.audience`` implies."""
    raw = saved.read_json(out / "graph.json")
    meta = raw.get("meta") if isinstance(raw, dict) else None
    current = meta.get("mode") if isinstance(meta, dict) else None
    if not isinstance(current, str) or current not in MODES:
        return None
    assert isinstance(meta, dict)
    chosen = meta.get("modeChosen")
    if isinstance(chosen, bool):
        return current if chosen else None
    # a map built before ``modeChosen`` was recorded. Analyst is also what
    # such a map opened in with no architecture.json at all (its saved
    # audience then is only a default), so it never counts as chosen;
    # another mode does when the audience it was built for implies a
    # different one
    if current == MODES[0]:
        return None
    saved_audience = meta.get("audience")
    if not isinstance(saved_audience, str):
        saved_audience = arch.audience if arch else None
    implied = default_mode(None, saved_audience)
    return current if current != implied else None


@dataclass(frozen=True)
class BuildResult:
    """Result of one incremental scan + floorplan rebuild."""

    graph: dict[str, Any]
    page_path: Path
    warnings: list[str]
    scan_mode: str
    file_count: int
    added: list[str]
    modified: list[str]
    deleted: list[str]


def build_map_artifacts(
    repo: Path,
    out: Path,
    db: Path,
    *,
    store_results: bool = False,
    lint: bool = False,
    mode: str | None = None,
    progress: Callable[[str, int, int], None] | None = None,
) -> BuildResult:
    """Incrementally scan *repo* into *db* and atomically write *out*."""
    from lucille.core import preprocessors

    with preprocessors.cached_results(out / ".cache" / "preprocessed-jcl.sqlite"):
        return _build_map_artifacts(
            repo,
            out,
            db,
            store_results=store_results,
            lint=lint,
            mode=mode,
            progress=progress,
        )


def _build_map_artifacts(
    repo: Path,
    out: Path,
    db: Path,
    *,
    store_results: bool = False,
    lint: bool = False,
    mode: str | None = None,
    progress: Callable[[str, int, int], None] | None = None,
) -> BuildResult:
    if not repo.is_dir():
        raise ScanDataError(f"{repo} is not a directory")
    before = _previous_snapshot(out, db)
    db.parent.mkdir(parents=True, exist_ok=True)
    summary = scan_api.scan_repository(
        repo,
        db,
        incremental=True,
        progress=progress,
        store_results=store_results,
    )
    if progress is not None:
        progress("build", 0, 1)
    scan = load_scan(db, include_flow_nodes=False)
    warnings: list[str] = []
    found = load_descriptions(out)
    arch = load_architecture(out)
    graph = build_graph(
        scan,
        repo,
        arch,
        found,
        warnings,
        lint=cobol_lint if lint else None,
        mode=mode if mode is not None else _kept_mode(out, arch),
        layout_cache_path=out / ".cache" / "dataset-layouts.json",
    )
    now = saved.snapshot(scan)
    saved.add_custom_flows(out, graph, warnings)
    saved.add_dismissed(out, graph["health"], warnings)
    saved.add_recent(out, graph, now, warnings)
    stale = saved.stale_descriptions(out, found.files, now)
    if stale:
        more = ", ..." if len(stale) > 5 else ""
        warnings.append(
            f"{len(stale)} described member(s) changed since they were described "
            f"({', '.join(stale[:5])}{more}); lu floorplan describe lists them "
            "for review"
        )
    if progress is not None:
        progress("publish", 0, 1)
    page_path = _write_map(out, graph, now)
    _drop_stale_cache(out, db, store_results)
    changes = diff_file_snapshots(before, now)
    if progress is not None:
        progress("build", 1, 1)
    return BuildResult(
        graph=graph,
        page_path=page_path,
        warnings=warnings,
        scan_mode=summary.mode,
        file_count=len(scan.files),
        added=changes["added"],
        modified=changes["modified"],
        deleted=changes["deleted"],
    )


def _drop_stale_cache(out: Path, db: Path, store_results: bool) -> None:
    """Remove the map's own scan copy once a refresh into the checkout's
    database has published its graph. Only then: until the new graph is in
    place, Ask keeps reading the copy that matches the map it shows (a
    refresh that fails to validate or publish leaves both as they were).
    Never removed otherwise (``serve --db`` may name it)."""
    stale_cache = out / CACHE_DB
    if (
        store_results
        and db.resolve() != stale_cache.resolve()
        and stale_cache.is_file()
    ):
        stale_cache.unlink(missing_ok=True)


def _load_history(out: Path) -> list[dict[str, Any]]:
    raw = saved.read_json(out / HISTORY_FILE)
    items = raw.get("history") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return []
    cleaned = [_clean_entry(entry) for entry in items if isinstance(entry, dict)]
    return cleaned[:MAX_HISTORY]


def _count(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _texts(value: object) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


_COUNT_KEYS = ("added", "modified", "deleted", "total", "files")
_FILE_KINDS = ("added", "modified", "deleted")


def _clean_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """A saved history entry rebuilt from the fields and types this module
    writes: the file can be edited by hand, and the Status view shows it."""
    counts = entry.get("counts")
    counts = counts if isinstance(counts, dict) else {}
    files = entry.get("files")
    files = files if isinstance(files, dict) else {}
    return {
        "id": _count(entry.get("id")),
        "startedAt": _text(entry.get("startedAt")),
        "finishedAt": _text(entry.get("finishedAt")),
        "durationMs": _count(entry.get("durationMs")),
        "trigger": "auto" if entry.get("trigger") == "auto" else "manual",
        "status": "ok" if entry.get("status") == "ok" else "error",
        "error": _text(entry.get("error")),
        "scanMode": _text(entry.get("scanMode")),
        "warnings": _texts(entry.get("warnings")),
        "counts": {key: _count(counts.get(key)) for key in _COUNT_KEYS},
        "files": {
            kind: _texts(files.get(kind))[:MAX_FILES_PER_KIND] for kind in _FILE_KINDS
        },
        "truncated": entry.get("truncated") is True,
    }


def _save_history(out: Path, history: list[dict[str, Any]]) -> None:
    try:
        write_atomic_text(
            out / HISTORY_FILE,
            json.dumps({"history": history[:MAX_HISTORY]}, indent=2, ensure_ascii=False)
            + "\n",
        )
    except OSError:
        logger.warning("could not persist refresh history", exc_info=True)


def _last_build_at(out: Path) -> str | None:
    raw = saved.read_json(out / saved.LAST_BUILD)
    if isinstance(raw, dict):
        at = raw.get("at")
        if isinstance(at, str):
            return at
    return None


def _make_entry(
    entry_id: int,
    started_at: str,
    finished_at: str,
    duration_ms: int,
    trigger: TriggerKind,
    result: BuildResult | None,
    error: str | None,
    fallback_file_count: int,
) -> dict[str, Any]:
    if result is None:
        return {
            "id": entry_id,
            "startedAt": started_at,
            "finishedAt": finished_at,
            "durationMs": duration_ms,
            "trigger": trigger,
            "status": "error",
            "error": error or "refresh failed",
            "scanMode": None,
            "warnings": [],
            "counts": {
                "added": 0,
                "modified": 0,
                "deleted": 0,
                "total": 0,
                "files": fallback_file_count,
            },
            "files": {"added": [], "modified": [], "deleted": []},
            "truncated": False,
        }
    truncated = (
        len(result.added) > MAX_FILES_PER_KIND
        or len(result.modified) > MAX_FILES_PER_KIND
        or len(result.deleted) > MAX_FILES_PER_KIND
    )
    total = len(result.added) + len(result.modified) + len(result.deleted)
    return {
        "id": entry_id,
        "startedAt": started_at,
        "finishedAt": finished_at,
        "durationMs": duration_ms,
        "trigger": trigger,
        "status": "ok",
        "error": None,
        "scanMode": result.scan_mode,
        "warnings": list(result.warnings),
        "counts": {
            "added": len(result.added),
            "modified": len(result.modified),
            "deleted": len(result.deleted),
            "total": total,
            "files": result.file_count,
        },
        "files": {
            "added": result.added[:MAX_FILES_PER_KIND],
            "modified": result.modified[:MAX_FILES_PER_KIND],
            "deleted": result.deleted[:MAX_FILES_PER_KIND],
        },
        "truncated": truncated,
    }


def _db_excludes(db: Path) -> tuple[Path, ...]:
    """*db* and its SQLite sidecars: a scan rewrites them on every run."""
    return (db, *(Path(f"{db}{suffix}") for suffix in ("-journal", "-wal", "-shm")))


class RefreshManager:
    """Thread-safe coordinator for manual and auto-watched map refreshes.

    One worker at a time owns the scan database and the map folder: it takes
    the slot in :meth:`trigger` and gives it up only after the map is
    published, the history saved, and no queued run is left to take
    (:meth:`_finish_or_take`), so :meth:`wait_idle` returns only when no
    refresh remains.
    """

    def __init__(
        self,
        repo: Path,
        out: Path,
        *,
        explicit_db: Path | str | None = None,
        on_rebuilt: Callable[[], None] | None = None,
        on_status_change: Callable[[dict[str, Any]], None] | None = None,
        debounce: float = DEFAULT_DEBOUNCE,
        poll_interval: float = 1.0,
        watcher_backend: str | None = None,
        lint: bool = False,
        mode: str | None = None,
        file_count: int = 0,
    ) -> None:
        self._repo = repo
        self._out = out
        self._explicit_db = explicit_db
        self._on_rebuilt = on_rebuilt
        self._on_status_change = on_status_change
        self._debounce = debounce
        self._poll_interval = poll_interval
        self._watcher_backend = watcher_backend
        self._lint = lint
        self._mode = mode
        self._lock = threading.Lock()
        #: Held while a watcher is made, started or stopped, so a disable or
        #: shutdown never races a start.
        self._watch_lock = threading.Lock()
        self._idle_event = threading.Event()
        # held by the worker from the publish phase until the build
        # returns: the server's poll never loads a graph that a failed
        # publish is about to roll back (taken before _lock, never inside)
        self._publish_gate = threading.Lock()
        self._gate_held = False
        self._idle_event.set()
        self._closed = False
        #: A worker owns the scan database and the map folder.
        self._running = False
        #: The running worker has not finished reading the checkout yet: a
        #: manual request now is served by that run.
        self._scanning = False
        self._state: RefreshState = "idle"
        self._current_trigger: TriggerKind | None = None
        self._current_started_at: str | None = None
        self._progress: dict[str, Any] | None = None
        self._last_progress_emit: float = 0.0
        self._last_error: str | None = None
        #: The run queued while the worker was busy, taken before it stops.
        self._rerun: TriggerKind | None = None
        #: Numbers each status snapshot, so a page drops an older one.
        self._revision = 0
        #: Moves whenever a refresh may have changed which database is used
        #: (a migration, a finished run): a status read that saw it move
        #: looks the database up again.
        self._generation = 0
        self._file_count = file_count
        self._history: list[dict[str, Any]] = _load_history(out)
        self._next_id = self._initial_next_id()
        self._last_refresh_at: str | None = (
            str(self._history[0]["finishedAt"])
            if self._history and isinstance(self._history[0].get("finishedAt"), str)
            else None
        )
        self._auto_refresh = False
        self._watcher: RepoWatcher | None = None
        #: Identifies the current watcher: a stopped one's late callbacks
        #: carry another token and are dropped.
        self._watch_token: object | None = None

    def _initial_next_id(self) -> int:
        highest = 0
        for item in self._history:
            raw = item.get("id")
            if isinstance(raw, int) and not isinstance(raw, bool) and raw > highest:
                highest = raw
        return highest + 1

    def set_file_count(self, count: int) -> None:
        with self._lock:
            self._file_count = count

    @property
    def auto_refresh(self) -> bool:
        with self._lock:
            return self._auto_refresh

    def history(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._history)

    def _status_db(self) -> tuple[str | None, str | None]:
        """The scan database a refresh would use, looked up without moving
        anything (a status read must not migrate a database)."""
        try:
            db_path, _ = resolve_scan_db(
                self._repo, self._out, self._explicit_db, migrate=False
            )
        except OSError as exc:
            logger.debug("could not resolve the scan database", exc_info=True)
            return None, str(exc) or type(exc).__name__
        return str(db_path.resolve()), None

    def _shown_db(self) -> str | None:
        """The ``serve --db`` database as status and warnings show it: a
        resolved path, or a PostgreSQL URL without its password."""
        if self._explicit_db is None:
            return None
        if isinstance(self._explicit_db, str):
            return redact_db_url(self._explicit_db)
        return str(self._explicit_db.resolve())

    def status(self) -> dict[str, Any]:
        """The current state. The database is looked up outside the lock;
        when a refresh moved it meanwhile the lookup is repeated, so a newer
        revision never reports an older database."""
        for _ in range(3):
            with self._lock:
                generation = self._generation
            db_path, db_error = self._status_db()
            last_build_at = _last_build_at(self._out)
            with self._lock:
                if generation == self._generation:
                    return self._status_locked(db_path, db_error, last_build_at)
        with self._lock:
            return self._status_locked(db_path, db_error, last_build_at)

    def _status_locked(
        self, db_path: str | None, db_error: str | None, last_build_at: str | None
    ) -> dict[str, Any]:
        """The status dict (the caller holds :attr:`_lock`)."""
        watcher = self._watcher
        available = self._watcher_backend or detect_available_backend()
        watcher_info = {
            "active": bool(watcher and watcher.is_running),
            "backend": watcher.backend if watcher is not None else available,
            "available": available,
            "debounceMs": int(round(self._debounce * 1000)),
            "error": watcher.error if watcher is not None else None,
        }
        self._revision += 1
        return {
            "revision": self._revision,
            "state": self._state,
            "repo": str(self._repo.resolve()),
            "out": str(self._out.resolve()),
            "db": db_path,
            "dbError": db_error,
            "readsDb": self._shown_db(),
            "fileCount": self._file_count,
            "lastRefreshAt": self._last_refresh_at,
            "lastBuildAt": last_build_at,
            "currentTrigger": self._current_trigger,
            "currentStartedAt": self._current_started_at,
            "progress": dict(self._progress) if self._progress else None,
            "lastError": self._last_error,
            "autoRefresh": self._auto_refresh,
            "watcher": watcher_info,
            "history": copy.deepcopy(self._history),
        }

    def _emit_status(self) -> None:
        if self._on_status_change is None:
            return
        try:
            self._on_status_change(self.status())
        except Exception:
            logger.debug("refresh status broadcast failed", exc_info=True)

    def _begin(self, trigger: TriggerKind) -> None:
        """Mark a run as started (the caller holds :attr:`_lock`)."""
        self._state = "refreshing"
        self._scanning = True
        self._current_trigger = trigger
        self._current_started_at = _now()
        self._progress = {"phase": "discover", "done": 0, "total": 0}
        self._last_progress_emit = 0.0

    def trigger(
        self, trigger: TriggerKind = "manual", *, token: object | None = None
    ) -> dict[str, Any]:
        """Start a refresh if idle, or deduplicate if one is already running.

        Any request while a run is going queues one more run (at most
        one), which the same worker takes: no point in a scan reliably
        precedes reading every source (discovery itself reads some), so a
        request that came after an edit must not be folded into a run
        that may already have read the old text. A queued manual run is
        not replaced by an auto one.
        An auto request carries its watcher's *token* and is admitted only
        while that watcher is current and auto-refresh is on, in the same
        locked decision. The status broadcast happens on the worker, never
        on the caller.
        """
        with self._lock:
            refused = self._refusal(trigger, token)
            if refused is not None:
                return refused
            if self._running:
                if self._rerun != "manual":
                    self._rerun = trigger
                already = True
            else:
                self._running = True
                self._idle_event.clear()
                self._begin(trigger)
                already = False
        if not already and not self._launch(trigger):
            return {
                "ok": False,
                "started": False,
                "alreadyRefreshing": False,
                "error": "could not start the refresh; try again",
            }
        return {
            "ok": True,
            "started": not already,
            "alreadyRefreshing": already,
            "status": self.status(),
        }

    def _refusal(
        self, trigger: TriggerKind, token: object | None
    ) -> dict[str, Any] | None:
        """Why a request is not admitted (the caller holds :attr:`_lock`)."""
        if self._closed:
            error = "server is shutting down"
        elif trigger == "auto" and (
            not self._auto_refresh or token is not self._watch_token
        ):
            error = "auto-refresh is off"
        else:
            return None
        return {
            "ok": False,
            "started": False,
            "alreadyRefreshing": False,
            "error": error,
        }

    def _launch(self, trigger: TriggerKind) -> bool:
        """Start the worker that owns the slot just taken; give the slot
        back when no thread can be started."""
        try:
            threading.Thread(
                target=self._worker,
                args=(trigger,),
                name="lucille-floorplan-refresh",
                daemon=True,
            ).start()
        except RuntimeError:
            logger.warning("could not start a refresh worker", exc_info=True)
            with self._lock:
                self._running = False
                self._scanning = False
                self._rerun = None
                self._state = "error"
                self._last_error = "could not start the refresh"
                self._current_trigger = None
                self._current_started_at = None
                self._progress = None
                self._idle_event.set()
            # an auto request has no response to carry this: tell the tabs
            self._emit_status()
            return False
        return True

    def _on_progress(self, phase: str, done: int, total: int) -> None:
        now = time.monotonic()
        should_emit = False
        if phase == "publish" and not self._gate_held:
            # only the worker thread runs this and reads the flag
            self._publish_gate.acquire()
            self._gate_held = True
        with self._lock:
            if phase == "publish":
                self._enter_publish()
            prev_phase = self._progress.get("phase") if self._progress else None
            self._progress = {"phase": phase, "done": done, "total": total}
            if (
                phase != prev_phase
                or (now - self._last_progress_emit) >= _PROGRESS_INTERVAL
            ):
                self._last_progress_emit = now
                should_emit = True
        if should_emit:
            self._emit_status()

    def _enter_publish(self) -> None:
        """The build is about to publish the map (caller holds the lock).
        Refused once :meth:`close` has run, which decided under this lock
        whether a publish was there to wait for; otherwise the sources
        were read, so a manual request from now on queues one more run."""
        if self._closed:
            raise RefreshCancelled("the server is stopping: map not published")
        self._scanning = False

    def _release_gate(self) -> None:
        """The publish committed or was rolled back: the poll may load."""
        if self._gate_held:
            self._gate_held = False
            self._publish_gate.release()

    @contextmanager
    def map_steady(self, *, wait: bool = False) -> Iterator[bool]:
        """Yield whether the published map may be read now: False while a
        refresh is publishing it (a failed move rolls back what it moved,
        so a graph read meanwhile could be one that never commits). With
        *wait*, wait for that publish to commit or roll back first."""
        if not self._publish_gate.acquire(blocking=wait):
            yield False
            return
        try:
            yield True
        finally:
            self._publish_gate.release()

    def _worker(self, initial_trigger: TriggerKind) -> None:
        trigger: TriggerKind | None = initial_trigger
        released = False
        try:
            self._emit_status()
            while trigger is not None:
                self._run_once(trigger)
                trigger = self._finish_or_take()
                released = trigger is None
                self._emit_status()
        finally:
            if not released:
                # only reached when a run raised past its own handler
                with self._lock:
                    self._running = False
                    self._scanning = False
                    self._rerun = None
                    if self._state == "refreshing":
                        self._state = "error"
                        self._last_error = self._last_error or "refresh stopped"
                    self._idle_event.set()

    def _finish_or_take(self) -> TriggerKind | None:
        """Under one lock: hand the worker its queued run, or give up the
        slot and signal idle."""
        with self._lock:
            pending = self._rerun
            self._rerun = None
            if self._closed or pending is None:
                self._running = False
                self._idle_event.set()
                return None
            self._begin(pending)
            return pending

    def _run_once(self, trigger: TriggerKind) -> None:
        started_at = _now()
        t0 = time.monotonic()
        result: BuildResult | None = None
        error_msg: str | None = None
        try:
            _refuse_linked_map(self._repo, self._out)
        except OSError as exc:
            # nothing may be written through the link, history included:
            # the failure stays in memory and reaches the tabs only
            logger.warning("floorplan refresh refused: %s", exc)
            self._record_outcome(
                started_at, _now(), 0, trigger, None, str(exc), persist=False
            )
            return
        try:
            db_path, store_results = resolve_scan_db(
                self._repo, self._out, self._explicit_db
            )
            with self._lock:
                self._generation += 1
            try:
                result = build_map_artifacts(
                    self._repo,
                    self._out,
                    db_path,
                    store_results=store_results,
                    lint=self._lint,
                    mode=self._mode,
                    progress=self._on_progress,
                )
            finally:
                self._release_gate()
            if self._explicit_db is not None:
                result.warnings.append(
                    f"serve --db {self._shown_db()} is read as it is: this "
                    f"refresh scanned into {db_path} and Ask still reads "
                    f"{self._shown_db()}"
                )
        except Exception as exc:
            logger.warning("floorplan refresh failed", exc_info=True)
            error_msg = str(exc) or type(exc).__name__
        with self._lock:
            self._scanning = False
        if result is not None and self._on_rebuilt is not None:
            try:
                self._on_rebuilt()
            except Exception as exc:
                # the map is already published (the server's poll still
                # picks it up): keep the run and its file changes, warn
                logger.warning("post-refresh publish failed", exc_info=True)
                result.warnings.append(
                    "the map was rebuilt but the server could not load it yet: "
                    f"{str(exc) or type(exc).__name__}"
                )
        finished_at = _now()
        duration_ms = max(0, int(round((time.monotonic() - t0) * 1000)))
        self._record_outcome(
            started_at, finished_at, duration_ms, trigger, result, error_msg
        )

    def _record_outcome(
        self,
        started_at: str,
        finished_at: str,
        duration_ms: int,
        trigger: TriggerKind,
        result: BuildResult | None,
        error_msg: str | None,
        *,
        persist: bool = True,
    ) -> None:
        with self._lock:
            self._scanning = False
            entry_id = self._next_id
            self._next_id += 1
            self._generation += 1
            entry = _make_entry(
                entry_id,
                started_at,
                finished_at,
                duration_ms,
                trigger,
                result,
                error_msg,
                self._file_count,
            )
            self._history = [entry, *self._history][:MAX_HISTORY]
            self._last_refresh_at = finished_at
            self._current_trigger = None
            self._current_started_at = None
            self._progress = None
            if result is not None:
                self._state = "idle"
                self._last_error = None
                self._file_count = result.file_count
            else:
                self._state = "error"
                self._last_error = error_msg or "refresh failed"
            snapshot = list(self._history)
        if persist:
            # still the slot's owner: no other worker writes the history now
            _save_history(self._out, snapshot)

    def _on_fs_change(self, token: object, changed_paths: list[str]) -> None:
        if changed_paths:
            # admitted only while this watcher is current (checked in trigger)
            self.trigger("auto", token=token)

    def _watch_excludes(self) -> tuple[Path, ...]:
        excludes: list[Path] = [self._out, workdir.path(self._repo)]
        db, _ = self._status_db()
        if db is not None:
            excludes.extend(_db_excludes(Path(db)))
        return tuple(excludes)

    def _new_watcher(self) -> tuple[RepoWatcher, object]:
        token = object()

        def on_change(paths: list[str]) -> None:
            self._on_fs_change(token, paths)

        watcher = RepoWatcher(
            self._repo,
            on_change,
            exclude=self._watch_excludes(),
            debounce=self._debounce,
            poll_interval=self._poll_interval,
            backend=self._watcher_backend,
        )
        return watcher, token

    def set_auto_refresh(self, enabled: bool) -> dict[str, Any]:
        """Enable or disable the native OS file watcher."""
        with self._watch_lock:
            with self._lock:
                if self._closed:
                    return {
                        "ok": False,
                        "enabled": False,
                        "error": "server is shutting down",
                    }
                current = self._watcher
            if enabled:
                if current is None or not current.is_running:
                    error = self._start_watcher(current)
                    if error is not None:
                        self._emit_status()
                        return {
                            "ok": False,
                            "enabled": self.auto_refresh,
                            "error": error,
                        }
                else:
                    with self._lock:
                        self._auto_refresh = True
            else:
                with self._lock:
                    self._auto_refresh = False
                    if self._rerun == "auto":
                        self._rerun = None
                    self._watcher = None
                    self._watch_token = None
                if current is not None:
                    current.stop()
        self._emit_status()
        return {"ok": True, "enabled": self.auto_refresh, "status": self.status()}

    def _start_watcher(self, current: RepoWatcher | None) -> str | None:
        """Replace the stopped watcher *current* with a started one (the
        caller holds :attr:`_watch_lock`); on a failed start, put the
        setting back, keep no watcher and say why, so the user can retry.
        ``RepoWatcher.start`` releases what it had started."""
        watcher, token = self._new_watcher()
        with self._lock:
            was_on = self._auto_refresh
            self._watcher = watcher
            self._watch_token = token
            self._auto_refresh = True
        try:
            if current is not None:
                current.stop()
            watcher.start()
        except Exception as exc:
            logger.warning("could not start the file watcher", exc_info=True)
            with self._lock:
                if self._watch_token is token:
                    self._watcher = None
                    self._watch_token = None
                    self._auto_refresh = was_on and not self._closed
            return (
                "could not start the file watcher: "
                f"{str(exc) or type(exc).__name__}; try again"
            )
        return None

    def wait_idle(self, timeout: float = 30.0) -> bool:
        """Block until any in-progress refresh completes."""
        return self._idle_event.wait(timeout=timeout)

    def close(self) -> None:
        """Stop auto-refresh watcher and prevent new refreshes during shutdown.

        A refresh still scanning is left to the process exit (nothing it
        wrote is published yet); one already publishing the map is given
        up to :data:`CLOSE_WAIT` seconds to finish, so a stop does not cut
        the page, graph and snapshot apart or lose its history entry."""
        with self._watch_lock:
            with self._lock:
                self._closed = True
                self._auto_refresh = False
                self._rerun = None
                watcher = self._watcher
                self._watcher = None
                self._watch_token = None
            if watcher is not None:
                watcher.stop()
        with self._lock:
            phase = self._progress.get("phase") if self._progress else None
            publishing = self._running and (not self._scanning or phase == "publish")
        if publishing and not self._idle_event.wait(CLOSE_WAIT):
            logger.warning("closing while a refresh is still publishing the map")
