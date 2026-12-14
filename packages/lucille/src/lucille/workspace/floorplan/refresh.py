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
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from lucille.core import workdir
from lucille.scan import api as scan_api
from lucille.workspace.floorplan import saved
from lucille.workspace.floorplan.architecture import (
    load_architecture,
    load_descriptions,
)
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.health import cobol_lint
from lucille.workspace.floorplan.page import render_page
from lucille.workspace.floorplan.scan_data import ScanDataError, load_scan
from lucille.workspace.floorplan.watcher import (
    RepoWatcher,
    detect_available_backend,
)

logger = logging.getLogger(__name__)

#: The scan database kept in the map folder between builds.
CACHE_DB = Path(".cache") / "scan.db"
#: Persisted history of the last refreshes.
HISTORY_FILE = Path(".cache") / "refresh-history.json"
#: Maximum number of refresh records kept in memory and on disk.
MAX_HISTORY = 5
#: Maximum file paths stored per category (added / modified / deleted) in one entry.
MAX_FILES_PER_KIND = 500
#: Default watcher debounce window in seconds.
DEFAULT_DEBOUNCE = 0.5
#: Minimum interval between progress SSE broadcasts during one refresh.
_PROGRESS_INTERVAL = 0.2

TriggerKind = Literal["manual", "auto"]
RefreshState = Literal["idle", "refreshing", "error"]


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_atomic_text(path: Path, text: str) -> None:
    """Write *text* to *path* via a sibling temporary file and atomic replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{secrets.token_hex(6)}.tmp"
    try:
        tmp.write_text(text, "utf-8")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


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


def checkout_db(repo: Path) -> Path | None:
    """The checkout's ``.lucille/lucille-connections.db`` when present for *repo*."""
    db = workdir.default_db(repo)
    if db.is_symlink() or not db.is_file():
        return None
    root = _scanned_root(db)
    if root is not None and Path(root).resolve() != repo.resolve():
        return None
    return db


def resolve_scan_db(
    repo: Path, out: Path, explicit_db: Path | None
) -> tuple[Path, bool]:
    """Return ``(db_path, store_results)`` matching ``lu floorplan build``."""
    if explicit_db is not None:
        return explicit_db, False
    beside = out.resolve().parent == workdir.path(repo).resolve()
    shared = checkout_db(repo) if beside else None
    if shared is not None:
        return shared, True
    return out / CACHE_DB, False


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
            return saved.snapshot(load_scan(db))
        except (ScanDataError, OSError, sqlite3.Error):
            logger.debug("could not seed previous snapshot from %s", db, exc_info=True)
    return {}


def _write_map(out: Path, graph: dict[str, Any]) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    ignore = out / ".gitignore"
    if not ignore.exists() and not ignore.is_symlink():
        ignore.write_text(f"{workdir.FLOORPLAN_MARK}\n*\n", "utf-8")
    write_atomic_text(
        out / "graph.json",
        json.dumps(graph, ensure_ascii=False, separators=(",", ":")),
    )
    page = out / "index.html"
    write_atomic_text(page, render_page(graph))
    return page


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
    stale_cache = out / CACHE_DB
    if db.resolve() != stale_cache.resolve() and stale_cache.is_file():
        stale_cache.unlink(missing_ok=True)
    if progress is not None:
        progress("build", 0, 1)
    scan = load_scan(db)
    warnings: list[str] = []
    found = load_descriptions(out)
    graph = build_graph(
        scan,
        repo,
        load_architecture(out),
        found,
        warnings,
        lint=cobol_lint if lint else None,
        mode=mode,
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
    page_path = _write_map(out, graph)
    saved.save_snapshot(out, now)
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


def _load_history(out: Path) -> list[dict[str, Any]]:
    raw = saved.read_json(out / HISTORY_FILE)
    items = raw.get("history") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return []
    cleaned = [entry for entry in items if isinstance(entry, dict)]
    return cleaned[:MAX_HISTORY]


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


class RefreshManager:
    """Thread-safe coordinator for manual and auto-watched map refreshes."""

    def __init__(
        self,
        repo: Path,
        out: Path,
        *,
        explicit_db: Path | None = None,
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
        self._idle_event = threading.Event()
        self._idle_event.set()
        self._closed = False
        self._state: RefreshState = "idle"
        self._current_trigger: TriggerKind | None = None
        self._current_started_at: str | None = None
        self._progress: dict[str, Any] | None = None
        self._last_progress_emit: float = 0.0
        self._last_error: str | None = None
        self._rerun_auto = False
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

    def status(self) -> dict[str, Any]:
        db_path, _ = resolve_scan_db(self._repo, self._out, self._explicit_db)
        with self._lock:
            watcher = self._watcher
            available = self._watcher_backend or detect_available_backend()
            watcher_info = {
                "active": bool(watcher and watcher.is_running),
                "backend": watcher.backend if watcher is not None else available,
                "available": available,
                "debounceMs": int(round(self._debounce * 1000)),
                "error": watcher.error if watcher is not None else None,
            }
            return {
                "state": self._state,
                "repo": str(self._repo.resolve()),
                "out": str(self._out.resolve()),
                "db": str(db_path.resolve()),
                "fileCount": self._file_count,
                "lastRefreshAt": self._last_refresh_at,
                "lastBuildAt": _last_build_at(self._out),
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

    def trigger(self, trigger: TriggerKind = "manual") -> dict[str, Any]:
        """Start a refresh if idle, or deduplicate if one is already running."""
        with self._lock:
            if self._closed:
                return {
                    "ok": False,
                    "started": False,
                    "alreadyRefreshing": False,
                    "error": "server is shutting down",
                }
            if self._state == "refreshing":
                if trigger == "auto":
                    self._rerun_auto = True
                already = True
            else:
                self._state = "refreshing"
                self._current_trigger = trigger
                self._current_started_at = _now()
                self._progress = {"phase": "discover", "done": 0, "total": 0}
                self._last_progress_emit = 0.0
                self._idle_event.clear()
                already = False
        if already:
            return {
                "ok": True,
                "started": False,
                "alreadyRefreshing": True,
                "status": self.status(),
            }
        self._emit_status()
        threading.Thread(
            target=self._worker,
            args=(trigger,),
            name="lucille-floorplan-refresh",
            daemon=True,
        ).start()
        return {
            "ok": True,
            "started": True,
            "alreadyRefreshing": False,
            "status": self.status(),
        }

    def _on_progress(self, phase: str, done: int, total: int) -> None:
        now = time.monotonic()
        should_emit = False
        with self._lock:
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

    def _worker(self, initial_trigger: TriggerKind) -> None:
        trigger: TriggerKind | None = initial_trigger
        try:
            while trigger is not None:
                self._run_once(trigger)
                trigger = self._take_pending()
        finally:
            self._idle_event.set()

    def _take_pending(self) -> TriggerKind | None:
        with self._lock:
            if self._closed or not self._rerun_auto:
                return None
            self._rerun_auto = False
            self._state = "refreshing"
            self._current_trigger = "auto"
            self._current_started_at = _now()
            self._progress = {"phase": "discover", "done": 0, "total": 0}
            self._last_progress_emit = 0.0
        self._emit_status()
        return "auto"

    def _run_once(self, trigger: TriggerKind) -> None:
        started_at = _now()
        t0 = time.monotonic()
        db_path, store_results = resolve_scan_db(
            self._repo, self._out, self._explicit_db
        )
        result: BuildResult | None = None
        error_msg: str | None = None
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
        except Exception as exc:
            logger.warning("floorplan refresh failed", exc_info=True)
            error_msg = str(exc) or type(exc).__name__
        finished_at = _now()
        duration_ms = max(0, int(round((time.monotonic() - t0) * 1000)))
        self._record_outcome(
            started_at, finished_at, duration_ms, trigger, result, error_msg
        )
        if result is not None and self._on_rebuilt is not None:
            try:
                self._on_rebuilt()
            except Exception:
                logger.warning("post-refresh publish failed", exc_info=True)
        self._emit_status()

    def _record_outcome(
        self,
        started_at: str,
        finished_at: str,
        duration_ms: int,
        trigger: TriggerKind,
        result: BuildResult | None,
        error_msg: str | None,
    ) -> None:
        with self._lock:
            entry_id = self._next_id
            self._next_id += 1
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
        _save_history(self._out, snapshot)

    def _on_fs_change(self, changed_paths: list[str]) -> None:
        if not changed_paths:
            return
        with self._lock:
            if not self._auto_refresh or self._closed:
                return
        self.trigger("auto")

    def set_auto_refresh(self, enabled: bool) -> dict[str, Any]:
        """Enable or disable the native OS file watcher."""
        to_stop: RepoWatcher | None = None
        to_start: RepoWatcher | None = None
        with self._lock:
            if self._closed:
                return {
                    "ok": False,
                    "enabled": False,
                    "error": "server is shutting down",
                }
            if enabled:
                self._auto_refresh = True
                if self._watcher is None or not self._watcher.is_running:
                    excludes = (self._out, workdir.path(self._repo))
                    watcher = RepoWatcher(
                        self._repo,
                        self._on_fs_change,
                        exclude=excludes,
                        debounce=self._debounce,
                        poll_interval=self._poll_interval,
                        backend=self._watcher_backend,
                    )
                    self._watcher = watcher
                    to_start = watcher
            else:
                self._auto_refresh = False
                self._rerun_auto = False
                to_stop = self._watcher
                self._watcher = None
        if to_start is not None:
            to_start.start()
        if to_stop is not None:
            to_stop.stop()
        self._emit_status()
        return {"ok": True, "enabled": self.auto_refresh, "status": self.status()}

    def wait_idle(self, timeout: float = 30.0) -> bool:
        """Block until any in-progress refresh completes."""
        return self._idle_event.wait(timeout=timeout)

    def close(self) -> None:
        """Stop auto-refresh watcher and prevent new refreshes during shutdown."""
        with self._lock:
            self._closed = True
            self._auto_refresh = False
            self._rerun_auto = False
            watcher = self._watcher
            self._watcher = None
        if watcher is not None:
            watcher.stop()
