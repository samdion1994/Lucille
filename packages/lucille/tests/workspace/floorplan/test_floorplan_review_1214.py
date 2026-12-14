"""CodeRabbit's 2026-12-14 findings on the floorplan refresh and watcher
(PR 165 review rounds 4 and 5, code from PRs 161 and 163)."""

from __future__ import annotations

import os
import select
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import refresh, saved, watcher

from .conftest import _program


def _fake_result(out: Path) -> refresh.BuildResult:
    return refresh.BuildResult(
        graph={},
        page_path=out / "index.html",
        warnings=[],
        scan_mode="incremental",
        file_count=1,
        added=[],
        modified=[],
        deleted=[],
    )


# ---------- watcher ----------


def test_build_and_dist_folders_are_watched_like_discovery_reads_them(
    tmp_path: Path,
) -> None:
    for name in ("build", "dist", "node_modules"):
        assert not watcher.should_ignore_dir(name, tmp_path / name, ())
    assert watcher.should_ignore_dir("__pycache__", tmp_path / "__pycache__", ())
    assert watcher.should_ignore_dir(".git", tmp_path / ".git", ())


def test_a_same_size_replace_with_the_old_mtime_is_a_change(tmp_path: Path) -> None:
    target = tmp_path / "A.cbl"
    target.write_text("AAAA")
    stamp = target.stat().st_mtime_ns
    before = watcher.scan_tree_state(tmp_path, ())
    fresh = tmp_path / "A.new"
    fresh.write_text("BBBB")
    os.utime(fresh, ns=(stamp, stamp))
    keep = fresh.stat().st_ino  # still held: the inode is not reused
    os.replace(fresh, target)
    after = watcher.scan_tree_state(tmp_path, ())
    assert after["A.cbl"][:2] == before["A.cbl"][:2]  # mtime and size alike
    assert keep == after["A.cbl"][2]
    assert watcher.diff_tree_state(before, after) == ["A.cbl"]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux inotify only")
def test_inotify_watches_each_directory_before_listing_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "c").mkdir()
    order: list[tuple[str, Path]] = []
    add_watch = watcher.InotifyBackend._add_watch
    list_dir = watcher._list_dir

    def watching(self: Any, directory: Path) -> bool:
        order.append(("watch", directory))
        return add_watch(self, directory)

    def listing(directory: Path) -> tuple[list[str], list[str]]:
        order.append(("list", directory))
        return list_dir(directory)

    monkeypatch.setattr(watcher.InotifyBackend, "_add_watch", watching)
    monkeypatch.setattr(watcher, "_list_dir", listing)
    backend = watcher.InotifyBackend(tmp_path, (), ())
    try:
        root = tmp_path.resolve()
        dirs = [root, root / "a", root / "a" / "b", root / "c"]
        for d in dirs:
            assert order.index(("watch", d)) < order.index(("list", d))
    finally:
        backend.close()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux inotify only")
def test_a_failed_inotify_wait_is_an_error_not_a_quiet_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = watcher.InotifyBackend(tmp_path, (), ())

    def broken(*_a: Any) -> Any:
        raise ValueError("filedescriptor out of range in select()")

    monkeypatch.setattr(select, "select", broken)
    try:
        with pytest.raises(OSError, match="inotify wait failed"):
            backend.run(threading.Event(), lambda _p: None)
        stopping = threading.Event()
        stopping.set()
        backend.run(stopping, lambda _p: None)  # an orderly stop: no error
    finally:
        backend.close()


def test_a_failed_windows_wait_is_an_error(tmp_path: Path) -> None:
    from .test_floorplan_refresh import _PendingKernel32

    class FailingWait(_PendingKernel32):
        def WaitForMultipleObjects(self, *_a: Any) -> int:
            return 0xFFFFFFFF  # WAIT_FAILED

    backend = watcher.WindowsBackend(tmp_path, (), kernel32=FailingWait([]))
    try:
        with pytest.raises(OSError, match="wait returned 0xffffffff"):
            backend.run(threading.Event(), lambda _p: None)
    finally:
        backend.close()


def test_a_failed_backend_falls_back_to_polling_and_rescans(tmp_path: Path) -> None:
    class Broken:
        name = "inotify"

        def run(self, *_a: Any) -> None:
            raise OSError("inotify wait failed: bad descriptor")

        def wake(self) -> None:
            return

        def close(self) -> None:
            return

    batches: list[list[str]] = []
    w = watcher.RepoWatcher(tmp_path, batches.append, debounce=0.02, max_wait=0.1)
    stop = threading.Event()
    debouncer = watcher._Debouncer(batches.append, debounce=0.02, max_wait=0.1)
    runner = threading.Thread(
        target=w._run_loop, args=(Broken(), debouncer, stop), daemon=True
    )
    runner.start()
    try:
        deadline = time.monotonic() + 5
        while not batches and time.monotonic() < deadline:
            time.sleep(0.02)
        assert batches == [[watcher.RECONCILE]]
        assert w.backend == "polling"
        assert "fell back to polling" in (w.error or "")
    finally:
        stop.set()
        runner.join(5)
        debouncer.stop()


def test_a_watcher_whose_thread_cannot_start_leaves_nothing_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[str] = []
    stopped: list[str] = []

    class Backend:
        name = "polling"

        def run(self, *_a: Any) -> None:
            return

        def wake(self) -> None:
            return

        def close(self) -> None:
            closed.append("backend")

    monkeypatch.setattr(watcher, "_build_backend", lambda *_a, **_k: (Backend(), None))
    real_stop = watcher._Debouncer.stop

    def stop(self: Any) -> None:
        stopped.append("debouncer")
        real_stop(self)

    monkeypatch.setattr(watcher._Debouncer, "stop", stop)
    real_start = threading.Thread.start

    def refuse(self: threading.Thread) -> None:
        if self.name == "lucille-watch-polling":
            raise RuntimeError("can't start new thread")
        real_start(self)

    monkeypatch.setattr(threading.Thread, "start", refuse)
    w = watcher.RepoWatcher(tmp_path, lambda _p: None)
    with pytest.raises(RuntimeError):
        w.start()
    assert closed == ["backend"] and stopped == ["debouncer"]
    assert not w.is_running
    w.stop()  # nothing half started to join or stop


# ---------- refresh manager ----------


def test_a_failed_auto_refresh_start_is_undone_and_can_be_retried(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = repo / ".lucille" / "floorplan"
    fail = [True]
    real_start = watcher.RepoWatcher.start

    def start(self: Any) -> None:
        if fail[0]:
            raise RuntimeError("can't start new thread")
        real_start(self)

    monkeypatch.setattr(watcher.RepoWatcher, "start", start)
    mgr = refresh.RefreshManager(repo, out, watcher_backend="polling")
    try:
        res = mgr.set_auto_refresh(True)
        assert res["ok"] is False and "try again" in res["error"]
        assert mgr.auto_refresh is False
        assert mgr._watcher is None and mgr._watch_token is None
        fail[0] = False
        res = mgr.set_auto_refresh(True)
        assert res["ok"] is True and mgr.auto_refresh is True
        assert mgr._watcher is not None and mgr._watcher.is_running
    finally:
        mgr.close()


def test_a_manual_request_while_scanning_queues_one_more_run(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = repo / ".lucille" / "floorplan"
    scanning, release, builds = threading.Event(), threading.Event(), []

    def build(*_a: Any, progress: Any = None, **_k: Any) -> Any:
        progress("write", 0, 1)  # the scan has read its sources
        builds.append(1)
        if len(builds) == 1:
            scanning.set()
            assert release.wait(10)
        return _fake_result(out)

    monkeypatch.setattr(refresh, "build_map_artifacts", build)
    mgr = refresh.RefreshManager(repo, out)
    try:
        assert mgr.trigger("manual")["started"]
        assert scanning.wait(10)
        # an edit saved now may be after the scan read that file
        assert mgr.trigger("manual")["alreadyRefreshing"]
        assert mgr.trigger("manual")["alreadyRefreshing"]  # still one more
        release.set()
        assert mgr.wait_idle(10)
        assert len(builds) == 2
    finally:
        mgr.close()


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links")
@pytest.mark.parametrize("linked", [".lucille", "floorplan", ".cache"])
def test_a_refused_refresh_writes_no_history_through_a_link(
    tmp_path: Path, linked: str
) -> None:
    repo = tmp_path / "repo"
    (repo / "cbl").mkdir(parents=True)
    (repo / "cbl" / "A.cbl").write_text(_program("A"))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    dot = repo / ".lucille"
    out = dot / "floorplan"
    if linked == ".lucille":
        (elsewhere / "floorplan").mkdir()
        dot.symlink_to(elsewhere, target_is_directory=True)
    elif linked == "floorplan":
        dot.mkdir()
        out.symlink_to(elsewhere, target_is_directory=True)
    else:
        out.mkdir(parents=True)
        (out / ".cache").symlink_to(elsewhere, target_is_directory=True)
    mgr = refresh.RefreshManager(repo, out)
    try:
        assert mgr.trigger("manual")["ok"] is True
        assert mgr.wait_idle(30)
        entry = mgr.history()[0]
        assert entry["status"] == "error" and "is a link" in entry["error"]
        assert mgr.status()["state"] == "error"
        written = sorted(p.name for p in elsewhere.rglob("*") if p.is_file())
        assert written == []
    finally:
        mgr.close()


def test_map_lock_lets_one_writer_publish_at_a_time(tmp_path: Path) -> None:
    out = tmp_path / "map"
    inside: list[int] = []
    overlap: list[bool] = []
    held = threading.Event()

    def writer(n: int) -> None:
        with refresh.map_lock(out):
            inside.append(n)
            overlap.append(len(inside) > 1)
            held.set()
            time.sleep(0.05)
            inside.remove(n)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert held.is_set() and overlap == [False] * 4
    # one thread may take it again inside its own hold
    with refresh.map_lock(out), refresh.map_lock(out):
        pass
    assert (out / refresh.MAP_LOCK).is_file()


def test_a_failed_publish_keeps_the_map_cache_ask_reads(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.workspace.floorplan.cli import main

    out = repo / ".lucille" / "floorplan"
    # a map built first with its own scan copy, then the checkout scanned
    assert main(["build", str(repo), "--no-progress", "--out", str(out)]) == 0
    cache = out / refresh.CACHE_DB
    assert cache.is_file()
    refresh.scan_api.scan_repository(repo, refresh.workdir.default_db(repo))
    db, store = refresh.resolve_scan_db(repo, out, None)
    assert store and db != cache

    def broken(*_a: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(refresh, "_write_map", broken)
    with pytest.raises(OSError, match="disk full"):
        refresh.build_map_artifacts(repo, out, db, store_results=store)
    assert cache.exists()
    monkeypatch.undo()
    refresh.build_map_artifacts(repo, out, db, store_results=store)
    assert not cache.exists()


def test_build_publishes_under_the_map_lock(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.workspace.floorplan.cli import main

    out = repo / ".lucille" / "floorplan"
    seen: list[bool] = []
    real = saved.save_snapshot

    def save(*a: Any, **k: Any) -> Any:
        seen.append(out.resolve() in getattr(refresh._HELD, "maps", set()))
        return real(*a, **k)

    monkeypatch.setattr(saved, "save_snapshot", save)
    assert main(["build", str(repo), "--no-progress"]) == 0
    assert seen == [True]
