"""Live refresh engine, native file watcher, HTTP API, and Status & Options UI."""

from __future__ import annotations

import ctypes
import errno
import json
import os
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import page, refresh, saved, serve, watcher
from lucille.workspace.floorplan.cli import main

from .conftest import _program


def _call(
    state: serve.MapServer,
    path: str,
    body: Any = None,
    method: str | None = None,
    token: str | bool | None = None,
    host: str | None = None,
    origin: str | None = None,
) -> tuple[int, str]:
    headers = {"content-type": "application/json"}
    if origin:
        headers["Origin"] = origin
    if token is not False:
        headers["x-floorplan-token"] = token if isinstance(token, str) else state.token
    if host:
        headers["Host"] = host
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{state.port}{path}",
        data=data,
        method=method,
        headers=headers,
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as res:
            return res.status, res.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def _wait_until(pred: Any, timeout: float = 5.0, step: float = 0.03) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(step)
    return bool(pred())


# ---- watcher unit tests ----


def test_detect_available_backend() -> None:
    assert watcher.detect_available_backend("linux") == "inotify"
    assert watcher.detect_available_backend("linux2") == "inotify"
    assert watcher.detect_available_backend("win32") == "ReadDirectoryChangesW"
    assert watcher.detect_available_backend("darwin") == "polling"
    assert watcher.detect_available_backend("freebsd14") == "polling"


def test_ignore_filters(tmp_path: Path) -> None:
    out = tmp_path / "custom_out"
    out.mkdir()
    excl = (out.resolve(),)
    excl_rels = ("custom_out",)

    assert watcher.should_ignore_dir(".git", tmp_path / ".git", excl)
    assert watcher.should_ignore_dir(".venv", tmp_path / ".venv", excl)
    assert watcher.should_ignore_dir(".lucille", tmp_path / ".lucille", excl)
    assert watcher.should_ignore_dir("__pycache__", tmp_path / "__pycache__", excl)
    assert watcher.should_ignore_dir("custom_out", out.resolve(), excl)
    assert not watcher.should_ignore_dir("cbl", tmp_path / "cbl", excl)

    assert watcher.should_ignore_file(".DS_Store")
    assert watcher.should_ignore_file("foo.cbl~")
    assert watcher.should_ignore_file("foo.swp")
    assert watcher.should_ignore_file("#autosave#")
    assert not watcher.should_ignore_file("ORDMAIN.cbl")

    assert watcher.should_ignore_rel(".git/HEAD", excl_rels)
    assert watcher.should_ignore_rel("cbl/__pycache__/x.pyc", excl_rels)
    assert watcher.should_ignore_rel("custom_out/graph.json", excl_rels)
    assert watcher.should_ignore_rel("cbl/.hidden.cbl", excl_rels)
    assert not watcher.should_ignore_rel("cbl/ORDMAIN.cbl", excl_rels)


def test_parse_inotify_events() -> None:
    name1 = b"ORDMAIN.cbl\x00"
    name2 = b"sub\x00\x00\x00\x00\x00"
    buf = (
        struct.pack("<iIII", 1, watcher.IN_CLOSE_WRITE, 0, len(name1))
        + name1
        + struct.pack("<iIII", 2, watcher.IN_CREATE | watcher.IN_ISDIR, 7, len(name2))
        + name2
        + struct.pack("<iIII", 3, watcher.IN_IGNORED, 0, 0)
    )
    events = watcher.parse_inotify_events(buf)
    assert events == [
        (1, watcher.IN_CLOSE_WRITE, 0, "ORDMAIN.cbl"),
        (2, watcher.IN_CREATE | watcher.IN_ISDIR, 7, "sub"),
        (3, watcher.IN_IGNORED, 0, ""),
    ]


def test_parse_win32_notify_buffer() -> None:
    n1 = "cbl\\ORDMAIN.cbl".encode("utf-16-le")
    e1_size = 12 + len(n1)
    pad = (4 - (e1_size % 4)) % 4
    next_off = e1_size + pad
    n2 = "cpy\\ORDREC.cpy".encode("utf-16-le")
    buf = (
        struct.pack("<III", next_off, 3, len(n1))
        + n1
        + (b"\x00" * pad)
        + struct.pack("<III", 0, 1, len(n2))
        + n2
    )
    events = watcher.parse_win32_notify_buffer(buf, len(buf))
    assert events == [(3, "cbl/ORDMAIN.cbl"), (1, "cpy/ORDREC.cpy")]


def test_windows_backend_with_fake_kernel32(tmp_path: Path) -> None:
    """Exercise WindowsBackend overlapped loop, filtering, wake, and cleanup."""
    name_ignored = ".git\\HEAD".encode("utf-16-le")
    e1_size = 12 + len(name_ignored)
    pad = (4 - (e1_size % 4)) % 4
    name_real = "cbl\\NEW.cbl".encode("utf-16-le")
    payload = (
        struct.pack("<III", e1_size + pad, 3, len(name_ignored))
        + name_ignored
        + (b"\x00" * pad)
        + struct.pack("<III", 0, 1, len(name_real))
        + name_real
    )

    class FakeKernel32:
        def __init__(self) -> None:
            self.closed: list[int] = []
            self.calls = 0
            self.cancelled = False
            self.stopped = False

        def CreateFileW(self, *_args: Any) -> int:
            return 101

        def CreateEventW(self, *_args: Any) -> int:
            self.calls += 1
            return 200 + self.calls

        def ResetEvent(self, _ev: Any) -> int:
            return 1

        def SetEvent(self, _ev: Any) -> int:
            self.stopped = True
            return 1

        def CancelIoEx(self, *_args: Any) -> int:
            self.cancelled = True
            return 1

        def CloseHandle(self, h: int) -> int:
            self.closed.append(h)
            return 1

        def ReadDirectoryChangesW(
            self, _h: Any, buf: Any, _size: int, *_rest: Any
        ) -> int:
            self._buf = buf
            return 1

        def WaitForMultipleObjects(self, *_args: Any) -> int:
            self.calls += 1
            if self.calls == 3:
                return watcher.WAIT_TIMEOUT
            if self.calls == 4:
                ctypes.memmove(self._buf, payload, len(payload))
                return watcher.WAIT_OBJECT_0 + 1
            return watcher.WAIT_OBJECT_0

        def GetOverlappedResult(
            self, _h: Any, _ov: Any, transferred: Any, _wait: int
        ) -> int:
            ctypes.cast(
                transferred, ctypes.POINTER(ctypes.c_uint32)
            ).contents.value = len(payload)
            return 1

    fake = FakeKernel32()
    backend = watcher.WindowsBackend(tmp_path, (".lucille",), kernel32=fake)
    emitted: list[list[str]] = []
    stop = threading.Event()
    backend.run(stop, emitted.append)
    backend.wake()
    backend.close()

    assert emitted == [["cbl/NEW.cbl"]]
    assert fake.stopped and fake.cancelled
    assert set(fake.closed) == {101, 201, 202}


def test_windows_backend_init_errors(tmp_path: Path) -> None:
    class BadFileK32:
        def CreateFileW(self, *_args: Any) -> int:
            return 0

    with pytest.raises(OSError, match="CreateFileW failed"):
        watcher.WindowsBackend(tmp_path, (), kernel32=BadFileK32())

    class BadEventK32:
        def __init__(self) -> None:
            self.closed: list[int] = []

        def CreateFileW(self, *_args: Any) -> int:
            return 55

        def CreateEventW(self, *_args: Any) -> int:
            return 0

        def CloseHandle(self, h: int) -> int:
            self.closed.append(h)
            return 1

    k32 = BadEventK32()
    with pytest.raises(OSError, match="CreateEventW failed"):
        watcher.WindowsBackend(tmp_path, (), kernel32=k32)
    assert k32.closed == [55]


def test_polling_watcher_detects_changes_and_ignores_hidden(tmp_path: Path) -> None:
    src = tmp_path / "cbl"
    src.mkdir()
    hidden = tmp_path / ".git"
    hidden.mkdir()
    out = tmp_path / "out"
    out.mkdir()
    batches: list[list[str]] = []
    w = watcher.RepoWatcher(
        tmp_path,
        batches.append,
        exclude=(out,),
        debounce=0.06,
        max_wait=0.2,
        poll_interval=0.06,
        backend="polling",
    )
    w.start()
    try:
        assert w.is_running
        assert w.backend == "polling"
        # Ignored files must not trigger callbacks
        (hidden / "HEAD").write_text("ref: refs/heads/main\n")
        (out / "graph.json").write_text("{}")
        (src / "temp.swp").write_text("swap")
        time.sleep(0.2)
        assert batches == []

        # Both real files are reported (in one batch or two, as the poll
        # falls), and nothing else is
        (src / "A.cbl").write_text("A")
        (src / "B.cbl").write_text("B")
        wanted = {"cbl/A.cbl", "cbl/B.cbl"}
        assert _wait_until(
            lambda: wanted <= {p for b in batches for p in b}, timeout=3.0
        )
        flat = sorted({p for b in batches for p in b})
        assert flat == ["cbl/A.cbl", "cbl/B.cbl"]
    finally:
        w.stop()
    assert not w.is_running


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux inotify only")
def test_inotify_watcher_live_and_new_subdir(tmp_path: Path) -> None:
    src = tmp_path / "cbl"
    src.mkdir()
    dot = tmp_path / ".lucille"
    dot.mkdir()
    batches: list[list[str]] = []
    w = watcher.RepoWatcher(
        tmp_path,
        batches.append,
        exclude=(dot,),
        debounce=0.08,
        max_wait=0.3,
        backend="inotify",
    )
    w.start()
    try:
        assert w.backend == "inotify"
        assert w.error is None
        # Ignored changes should not emit
        (dot / "ignored.txt").write_text("x")
        time.sleep(0.15)
        assert batches == []

        # Create a new subdirectory + file inside it (tests dynamic watch add)
        sub = src / "sub"
        sub.mkdir()
        time.sleep(0.05)
        (sub / "NEWPROG.cbl").write_text("hello")
        assert _wait_until(
            lambda: any("cbl/sub/NEWPROG.cbl" in b for b in batches), timeout=3.0
        )
    finally:
        w.stop()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux inotify only")
def test_inotify_never_watches_through_a_swapped_in_link(tmp_path: Path) -> None:
    root, outside = tmp_path / "repo", tmp_path / "outside"
    root.mkdir()
    (outside / "deep").mkdir(parents=True)
    backend = watcher.InotifyBackend(root, (), ())
    try:
        # a directory announced as new, then replaced by a link before
        # its watch is placed
        (root / "new").symlink_to(outside, target_is_directory=True)
        assert backend._add_tree(root / "new") == []
        watched = set(backend._wd_to_path.values())
        assert watched == {root}
    finally:
        backend.close()


def test_a_rollback_leaves_another_builds_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    page, graph = tmp_path / "index.html", tmp_path / "graph.json"
    page.write_text("old page")
    graph.write_text("old graph")
    staged = [
        (refresh._stage_text(page, "new page"), page),
        (refresh._stage_text(graph, "new graph"), graph),
    ]
    real = refresh.os.replace

    def other_build_then_fail(src: Any, dst: Any) -> None:
        if Path(dst) == graph:
            # another build published the page after this refresh did
            other = tmp_path / "other.tmp"
            other.write_text("other page")
            real(other, page)
            raise OSError("disk full")
        real(src, dst)

    monkeypatch.setattr(refresh.os, "replace", other_build_then_fail)
    with pytest.raises(OSError, match="disk full"):
        refresh._publish(staged)
    assert page.read_text() == "other page"
    assert graph.read_text() == "old graph"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["graph.json", "index.html"]


def test_inotify_limit_falls_back_to_polling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise watcher.WatcherLimitError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(watcher, "InotifyBackend", boom)
    w = watcher.RepoWatcher(
        tmp_path, lambda _p: None, poll_interval=0.05, backend="inotify"
    )
    assert w.available_backend == "inotify"
    assert w.debounce_ms == 500
    w.start()
    w.start()  # idempotent
    try:
        assert w.is_running
        assert w.backend == "polling"
        assert w.error is not None and "polling" in w.error
    finally:
        w.stop()
        w.stop()  # idempotent


def test_windows_backend_fallback_and_runtime_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def bad_win(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("not windows")

    monkeypatch.setattr(watcher, "WindowsBackend", bad_win)
    w = watcher.RepoWatcher(
        tmp_path,
        lambda _p: None,
        poll_interval=0.05,
        backend="ReadDirectoryChangesW",
    )
    w.start()
    try:
        assert w.backend == "polling"
        assert w.error is not None and "ReadDirectoryChangesW" in w.error
    finally:
        w.stop()

    # Runtime OSError inside backend.run triggers _fallback_poll
    class FailingBackend:
        name = "inotify"

        def run(self, _stop: Any, _emit: Any) -> None:
            raise OSError("runtime watch failure")

        def wake(self) -> None:
            return

        def close(self) -> None:
            return

    monkeypatch.setattr(
        watcher, "_build_backend", lambda *_a, **_kw: (FailingBackend(), None)
    )
    w2 = watcher.RepoWatcher(
        tmp_path, lambda _p: None, poll_interval=0.05, backend="inotify"
    )
    w2.start()
    try:
        assert _wait_until(lambda: w2.backend == "polling", timeout=2.0)
        assert w2.error is not None and "runtime watch failure" in w2.error
    finally:
        w2.stop()


def test_load_kernel32_and_inotify_error_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Exercise _load_kernel32 argtype/restype binding via mocked WinDLL
    class DummyFn:
        argtypes: Any = None
        restype: Any = None

    class DummyK32:
        def __getattr__(self, name: str) -> Any:
            fn = DummyFn()
            setattr(self, name, fn)
            return fn

    dummy_k32 = DummyK32()
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_kw: dummy_k32, raising=False)
    assert watcher._load_kernel32() is dummy_k32
    assert dummy_k32.ReadDirectoryChangesW.restype is ctypes.c_int

    # Exercise InotifyBackend init error and ENOSPC/IN_IGNORED handling
    class BadInitLibc:
        def inotify_init(self) -> int:
            ctypes.set_errno(errno.EMFILE)
            return -1

    with pytest.raises(OSError):
        watcher.InotifyBackend(tmp_path, (), (), libc=BadInitLibc())

    # Debouncer logs callback exceptions without crashing
    seen: list[list[str]] = []

    def flaky(paths: list[str]) -> None:
        seen.append(paths)
        if len(seen) == 1:
            raise RuntimeError("callback boom")

    deb = watcher._Debouncer(flaky, debounce=0.03, max_wait=0.1)
    try:
        deb.push(["a.cbl"])
        assert _wait_until(lambda: len(seen) == 1, timeout=2.0)
        deb.push(["b.cbl"])
        assert _wait_until(lambda: len(seen) == 2, timeout=2.0)
    finally:
        deb.stop()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux inotify only")
def test_inotify_watch_limit_raises(tmp_path: Path) -> None:
    # a pipe stands in for the inotify descriptor: os.set_blocking on a pipe
    # is POSIX-only (Windows Python 3.11 has none)
    class LimitAddLibc:
        def inotify_init(self) -> int:
            import os

            r, w = os.pipe()
            os.close(w)
            return r

        def inotify_add_watch(self, _fd: int, _path: bytes, _mask: int) -> int:
            ctypes.set_errno(errno.ENOSPC)
            return -1

    with pytest.raises(watcher.WatcherLimitError):
        watcher.InotifyBackend(tmp_path, (), (), libc=LimitAddLibc())


# ---- refresh engine tests ----


def test_postgres_serve_db_is_read_as_it_is(repo: Path) -> None:
    """``serve --db postgresql://...`` (PR 166): a refresh scans into the
    map's own cache, and status and warnings never show the password."""
    out = repo / ".lucille" / "floorplan"
    url = "postgresql://scan:s3cret@db.example/lucille"
    assert refresh.resolve_scan_db(repo, out, url) == (
        out / refresh.CACHE_DB,
        False,
    )
    mgr = refresh.RefreshManager(repo, out, explicit_db=url)
    try:
        shown = mgr.status()["readsDb"]
    finally:
        mgr.close()
    assert shown is not None
    assert "s3cret" not in shown
    assert "db.example/lucille" in shown


def test_resolve_scan_db_and_write_atomic_and_previous_snapshot(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = repo / ".lucille" / "floorplan"
    explicit = tmp_path / "custom.db"
    # serve --db is read as it is: a refresh scans into the map's own cache
    assert refresh.resolve_scan_db(repo, out, explicit) == (
        out / refresh.CACHE_DB,
        False,
    )
    assert refresh.resolve_scan_db(repo, out, None) == (out / refresh.CACHE_DB, False)

    # Checkout DB reused when present for the same repo
    assert main(["build", str(repo), "--no-progress"]) == 0
    checkout = repo / ".lucille" / "lucille-connections.db"
    (out / refresh.CACHE_DB).replace(checkout)
    assert refresh.resolve_scan_db(repo, out, None) == (checkout, True)
    # ... but never when --db names another database
    assert refresh.resolve_scan_db(repo, out, checkout)[0] == out / refresh.CACHE_DB

    # _previous_snapshot falls back to scan.db when last-build.json is missing
    (out / saved.LAST_BUILD).unlink()
    seeded = refresh._previous_snapshot(out, checkout)
    assert "cbl/ORDMAIN.cbl" in seeded

    # write_atomic_text cleans up temp file when replace fails
    target = tmp_path / "atomic.txt"
    monkeypatch.setattr(
        refresh.os, "replace", lambda *_a: (_ for _ in ()).throw(OSError("disk full"))
    )
    with pytest.raises(OSError, match="disk full"):
        refresh.write_atomic_text(target, "data")
    assert not list(tmp_path.glob("*.tmp"))


def test_build_map_artifacts_tracks_added_modified_deleted(repo: Path) -> None:
    out = repo / ".lucille" / "floorplan"
    assert main(["build", str(repo), "--no-progress"]) == 0
    db, store_results = refresh.resolve_scan_db(repo, out, None)
    assert not store_results

    # Missing repo raises ScanDataError
    with pytest.raises(refresh.ScanDataError):
        refresh.build_map_artifacts(repo / "missing", out, db)

    # Add a described member so stale-description warning is exercised
    saved.write_json(
        out / "descriptions" / "prog.json",
        {"files": {"cbl/ORDCALC.cbl": {"name": "Calc", "d": "Totals"}}},
    )
    assert main(["build", str(repo), "--no-progress"]) == 0

    # Add a program, modify an existing one, delete a copybook
    (repo / "cbl" / "NEWPROG.cbl").write_text(_program("NEWPROG"))
    calc = repo / "cbl" / "ORDCALC.cbl"
    calc.write_text(calc.read_text() + "      * edited\n")
    (repo / "cpy" / "ORDREC.cpy").unlink()

    phases: list[str] = []
    res = refresh.build_map_artifacts(
        repo,
        out,
        db,
        store_results=store_results,
        progress=lambda phase, _done, _total: phases.append(phase),
    )
    assert res.added == ["cbl/NEWPROG.cbl"]
    assert res.modified == ["cbl/ORDCALC.cbl"]
    assert res.deleted == ["cpy/ORDREC.cpy"]
    assert any("changed since they were described" in w for w in res.warnings)
    assert "build" in phases
    assert res.file_count == 6
    paths = {f["p"] for f in json.loads((out / "graph.json").read_text())["files"]}
    assert "cbl/NEWPROG.cbl" in paths
    assert "cpy/ORDREC.cpy" not in paths


def test_refresh_manager_history_cap_persistence_and_dedup(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = repo / ".lucille" / "floorplan"
    assert main(["build", str(repo), "--no-progress"]) == 0

    rebuilt_calls: list[int] = []
    status_events: list[dict[str, Any]] = []
    step = 0
    gate = threading.Event()
    entered = threading.Event()
    block_next = False

    def fake_build(
        _repo: Path,
        _out: Path,
        _db: Path,
        *,
        progress: Any = None,
        **_kwargs: Any,
    ) -> refresh.BuildResult:
        nonlocal step, block_next
        step += 1
        if progress is not None:
            progress("extract", 1, 2)
            progress("build", 1, 1)
        if block_next:
            block_next = False
            entered.set()
            gate.wait(timeout=5.0)
        return refresh.BuildResult(
            graph={},
            page_path=out / "index.html",
            warnings=[],
            scan_mode="incremental",
            file_count=6 + step,
            added=[f"cbl/P{step}.cbl"],
            modified=[],
            deleted=[],
        )

    monkeypatch.setattr(refresh, "build_map_artifacts", fake_build)
    mgr = refresh.RefreshManager(
        repo,
        out,
        on_rebuilt=lambda: rebuilt_calls.append(1),
        on_status_change=status_events.append,
    )
    try:
        # Run 6 refreshes -> history must cap at MAX_HISTORY (5), newest first
        for _ in range(6):
            resp = mgr.trigger("manual")
            assert resp["ok"] and resp["started"]
            assert mgr.wait_idle(timeout=10.0)

        hist = mgr.history()
        assert len(hist) == refresh.MAX_HISTORY == 5
        assert hist[0]["id"] == 6
        assert hist[-1]["id"] == 2
        assert hist[0]["files"]["added"] == ["cbl/P6.cbl"]
        assert hist[0]["counts"]["added"] == 1
        assert hist[0]["trigger"] == "manual"
        assert hist[0]["status"] == "ok"
        assert len(rebuilt_calls) == 6
        assert any(ev["state"] == "refreshing" for ev in status_events)

        # Persisted history loads cleanly into a fresh manager instance
        mgr2 = refresh.RefreshManager(repo, out)
        assert [h["id"] for h in mgr2.history()] == [6, 5, 4, 3, 2]
        assert mgr2.status()["lastRefreshAt"] == hist[0]["finishedAt"]

        # Deduplication while a refresh is already running + queued auto rerun
        block_next = True
        first = mgr.trigger("manual")
        assert first["started"] is True
        assert entered.wait(timeout=5.0)
        dup = mgr.trigger("manual")
        assert dup["ok"] and not dup["started"] and dup["alreadyRefreshing"]
        # an auto request needs auto-refresh on and its watcher's token
        assert mgr.trigger("auto")["ok"] is False
        token = object()
        with mgr._lock:
            mgr._auto_refresh, mgr._watch_token = True, token
        auto1 = mgr.trigger("auto", token=token)
        auto2 = mgr.trigger("auto", token=token)
        assert auto1["alreadyRefreshing"] and auto2["alreadyRefreshing"]
        gate.set()
        assert mgr.wait_idle(timeout=10.0)
        assert step == 8
        # the queued manual run (the second click) is not replaced by autos
        assert mgr.history()[0]["trigger"] == "manual"

        # Empty fs change list is ignored
        mgr._on_fs_change(mgr._watch_token, [])
    finally:
        mgr.close()

    # Closed manager refuses new triggers and auto toggles cleanly
    assert mgr.trigger("manual")["ok"] is False
    assert mgr.set_auto_refresh(True)["ok"] is False


def test_refresh_manager_error_keeps_previous_map_and_recovers(repo: Path) -> None:
    out = repo / ".lucille" / "floorplan"
    assert main(["build", str(repo), "--no-progress"]) == 0
    before_graph = (out / "graph.json").read_text("utf-8")

    # Plant invalid architecture.json so build fails cleanly
    (out / "architecture.json").write_text("{not valid json")
    rebuilt: list[int] = []
    mgr = refresh.RefreshManager(repo, out, on_rebuilt=lambda: rebuilt.append(1))
    try:
        mgr.trigger("manual")
        assert mgr.wait_idle(timeout=15.0)
        st = mgr.status()
        assert st["state"] == "error"
        assert st["lastError"]
        assert rebuilt == []
        assert (out / "graph.json").read_text("utf-8") == before_graph
        assert st["history"][0]["status"] == "error"

        # Removing the broken file lets the next refresh succeed and recover
        (out / "architecture.json").unlink()
        mgr.trigger("manual")
        assert mgr.wait_idle(timeout=15.0)
        st2 = mgr.status()
        assert st2["state"] == "idle"
        assert st2["lastError"] is None
        assert st2["history"][0]["status"] == "ok"
        assert len(rebuilt) == 1
    finally:
        mgr.close()


# ---- HTTP server & end-to-end integration tests ----


@pytest.fixture
def server(repo: Path) -> Iterator[serve.MapServer]:
    assert main(["build", str(repo), "--no-progress"]) == 0
    out = repo / ".lucille" / "floorplan"
    state = serve.MapServer(
        repo,
        out,
        cli=None,
        refresh_debounce=0.08,
        watcher_backend="polling",
    )
    state.refresher._poll_interval = 0.06
    http = serve.start(state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield state
    http.stopping.set()
    state.close()
    http.shutdown()
    http.server_close()


def test_the_poll_never_loads_a_graph_that_is_rolled_back(
    server: serve.MapServer, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = repo / ".lucille" / "floorplan"
    shown = server.graph_sha
    (repo / "cbl" / "LATE.cbl").write_text(_program("LATE"))
    real = refresh.os.replace
    polled: list[bool] = []

    def fail_snapshot(src: Any, dst: Any) -> None:
        if Path(dst).name == Path(saved.LAST_BUILD).name:
            # graph.json is already the new one: the poll runs now
            poll = threading.Thread(
                target=lambda: polled.append(server.reload_if_changed())
            )
            poll.start()
            poll.join(10)
            raise OSError("disk full")
        real(src, dst)

    monkeypatch.setattr(refresh.os, "replace", fail_snapshot)
    assert server.refresher.trigger("manual")["ok"] is True
    assert server.refresher.wait_idle(60)
    assert server.refresher.status()["lastError"]
    assert polled == [False]
    # rolled back: the served graph is the one shown all along
    assert server.graph_sha == shown
    assert server.reload_if_changed() is False
    assert server.graph_sha == shown
    assert "LATE" not in (out / "graph.json").read_text()


def test_an_engine_switch_waits_for_a_publish_to_commit(
    server: serve.MapServer, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown = server.graph_sha
    (repo / "cbl" / "LATE.cbl").write_text(_program("LATE"))
    real = refresh.os.replace
    switched: list[str] = []

    def fail_snapshot(src: Any, dst: Any) -> None:
        if Path(dst).name == Path(saved.LAST_BUILD).name:
            switch = threading.Thread(
                target=lambda: (
                    server.set_engine(server.engine),
                    switched.append(server.graph_sha),
                ),
                daemon=True,
            )
            switch.start()
            switch.join(0.3)
            # the switch waits while the publish is undecided
            assert switched == []
            raise OSError("disk full")
        real(src, dst)

    monkeypatch.setattr(refresh.os, "replace", fail_snapshot)
    monkeypatch.setattr(server, "_agent_for", lambda _engine: (object(), "1.0"))
    assert server.refresher.trigger("manual")["ok"] is True
    assert server.refresher.wait_idle(60)
    assert _wait_until(lambda: switched != [], timeout=10)
    assert switched == [shown]


def test_an_engine_switch_and_the_poll_never_deadlock(
    server: serve.MapServer, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = repo / ".lucille" / "floorplan" / "graph.json"
    polled: list[bool] = []

    def agent_for(_engine: str) -> tuple[object, str]:
        # the switch is under way: the map changes and the poll runs now
        st = graph.stat()
        os.utime(graph, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
        poll = threading.Thread(
            target=lambda: polled.append(server.reload_if_changed()), daemon=True
        )
        poll.start()
        poll.join(0.5)
        return object(), "1.0"

    monkeypatch.setattr(server, "_agent_for", agent_for)
    switch = threading.Thread(
        target=lambda: server.set_engine(server.engine), daemon=True
    )
    switch.start()
    switch.join(10)
    assert not switch.is_alive()
    assert _wait_until(lambda: polled != [], timeout=10)


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links")
def test_a_refresh_never_writes_through_a_linked_lucille_folder(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / "cbl").mkdir(parents=True)
    (repo / "cbl" / "A.cbl").write_text(_program("A"))
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "floorplan").mkdir(parents=True)
    (repo / ".lucille").symlink_to(elsewhere, target_is_directory=True)
    out = repo / ".lucille" / "floorplan"
    mgr = refresh.RefreshManager(repo, out)
    try:
        assert mgr.trigger("manual")["ok"] is True
        assert mgr.wait_idle(30)
        entry = mgr.history()[0]
        assert entry["status"] == "error"
        assert "is a link" in entry["error"]
        assert not (elsewhere / "floorplan" / "graph.json").exists()
    finally:
        mgr.close()


def test_saved_history_is_rebuilt_with_its_own_types(tmp_path: Path) -> None:
    out = tmp_path / "out"
    (out / refresh.HISTORY_FILE).parent.mkdir(parents=True)
    (out / refresh.HISTORY_FILE).write_text(
        json.dumps(
            {
                "history": [
                    {
                        "id": "<b>",
                        "trigger": "<img>",
                        "status": "ok",
                        "counts": {"added": "<i>x</i>", "deleted": 2, "total": True},
                        "files": {"added": ["a.cbl", 3], "modified": "x"},
                        "warnings": ["w", {}],
                        "extra": "dropped",
                    },
                    "not an entry",
                ]
            }
        )
    )
    [entry] = refresh._load_history(out)
    assert entry["id"] == 0
    assert entry["trigger"] == "manual"
    assert entry["counts"] == {
        "added": 0,
        "modified": 0,
        "deleted": 2,
        "total": 0,
        "files": 0,
    }
    assert entry["files"] == {"added": ["a.cbl"], "modified": [], "deleted": []}
    assert entry["warnings"] == ["w"]
    assert "extra" not in entry


def test_refresh_http_auth_and_endpoints(server: serve.MapServer, repo: Path) -> None:
    # Missing token or bad origin is refused
    assert _call(server, "/api/refresh/status", token=False)[0] == 403
    assert _call(server, "/api/refresh/history", token="wrong")[0] == 403
    assert (
        _call(
            server,
            "/api/refresh",
            body={},
            origin="http://evil.example",
        )[0]
        == 403
    )

    # Initial status
    code, body = _call(server, "/api/refresh/status")
    assert code == 200
    st = json.loads(body)
    assert st["state"] == "idle"
    assert st["autoRefresh"] is False
    assert st["fileCount"] == 6
    assert st["history"] == []

    # Invalid auto-refresh payload returns 400
    assert _call(server, "/api/refresh/auto", body={"enabled": "yes"})[0] == 400

    # Capture SSE events broadcast during a manual refresh
    events: list[str] = []
    with server.lock:
        server.tabs.append(lambda msg: events.append(msg) is None or True)

    # Add a new COBOL program and trigger manual refresh over HTTP
    (repo / "cbl" / "LIVEADD.cbl").write_text(_program("LIVEADD"))
    code, body = _call(server, "/api/refresh", body={})
    assert code == 202
    assert json.loads(body)["ok"] is True
    assert server.refresher.wait_idle(timeout=20.0)

    # History endpoint lists the new file
    code, body = _call(server, "/api/refresh/history")
    assert code == 200
    hist_resp = json.loads(body)
    assert hist_resp["limit"] == 5
    assert len(hist_resp["history"]) == 1
    assert hist_resp["history"][0]["files"]["added"] == ["cbl/LIVEADD.cbl"]
    assert hist_resp["history"][0]["trigger"] == "manual"

    # Server page and graph updated in-place without restart
    assert any(f["p"] == "cbl/LIVEADD.cbl" for f in server.graph["files"])
    code, html = _call(server, "/", token=False)
    assert code == 200
    assert "cbl/LIVEADD.cbl" in html

    # SSE broadcasted both refresh status updates and reload
    assert any("event: refresh\n" in e for e in events)
    assert any("event: reload\n" in e for e in events)


def test_auto_refresh_via_http_toggle_triggers_on_edit(
    server: serve.MapServer, repo: Path
) -> None:
    code, body = _call(server, "/api/refresh/auto", body={"enabled": True})
    assert code == 200
    payload = json.loads(body)
    assert payload["ok"] and payload["enabled"] is True
    assert payload["status"]["watcher"]["active"] is True

    # Edit a COBOL source file while server is running
    calc = repo / "cbl" / "ORDCALC.cbl"
    calc.write_text(calc.read_text() + "      * auto-watch edit\n")

    assert _wait_until(
        lambda: any(
            h["trigger"] == "auto" and "cbl/ORDCALC.cbl" in h["files"]["modified"]
            for h in server.refresher.history()
        ),
        timeout=15.0,
    )
    assert server.refresher.wait_idle(timeout=15.0)

    # Turn auto-refresh off
    code, body = _call(server, "/api/refresh/auto", body={"enabled": False})
    assert code == 200
    payload = json.loads(body)
    assert payload["ok"] and payload["enabled"] is False
    assert payload["status"]["watcher"]["active"] is False


def test_serve_cli_has_auto_refresh_flag(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["serve", "--help"]) == 0
    assert "--auto-refresh" in capsys.readouterr().out


def test_rendered_page_includes_status_refresh_ui_and_csp(repo: Path) -> None:
    assert main(["build", str(repo), "--no-progress"]) == 0
    out = repo / ".lucille" / "floorplan"
    graph = json.loads((out / "graph.json").read_text("utf-8"))
    rendered = page.render_page(graph, {"token": "tok123", "cli": False})
    assert "ui/97-status-refresh/10-store.js" in rendered
    assert "ui/97-status-refresh/20-view.js" in rendered
    assert 'data-view="status"' in rendered
    assert "Status &amp; Options" in rendered
    assert "Refresh Now" in rendered
    assert "zl-autorefresh-toggle" in rendered
    assert "zl-refresh" in rendered
    assert "Content-Security-Policy" in rendered


# ---- review fixes (PR 163) ----


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_write_atomic_text_keeps_the_artifacts_mode(tmp_path: Path) -> None:
    import os
    import stat

    target = tmp_path / "graph.json"
    target.write_text("old")
    os.chmod(target, 0o600)
    refresh.write_atomic_text(target, "new")
    assert target.read_text() == "new"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_failed_page_write_leaves_the_served_graph(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = repo / ".lucille" / "floorplan"
    assert main(["build", str(repo), "--no-progress"]) == 0
    before = (out / "graph.json").read_text("utf-8")
    snapshot = (out / saved.LAST_BUILD).read_text("utf-8")
    (repo / "cbl" / "LATE.cbl").write_text(_program("LATE"))
    real = refresh.os.replace

    def fail_page(src: Any, dst: Any) -> None:
        if Path(dst).name == "index.html":
            raise OSError("disk full")
        real(src, dst)

    monkeypatch.setattr(refresh.os, "replace", fail_page)
    db, store = refresh.resolve_scan_db(repo, out, None)
    with pytest.raises(OSError, match="disk full"):
        refresh.build_map_artifacts(repo, out, db, store_results=store)
    # nothing a reader sees moved, and no temporary file is left
    assert (out / "graph.json").read_text("utf-8") == before
    assert (out / saved.LAST_BUILD).read_text("utf-8") == snapshot
    assert not list(out.glob(".*.tmp"))
    assert not list((out / ".cache").glob(".*.tmp"))


def test_status_does_not_move_a_legacy_database(repo: Path) -> None:
    out = repo / ".lucille" / "floorplan"
    legacy = repo / "lucille-connections.db"
    legacy.write_bytes(b"")
    mgr = refresh.RefreshManager(repo, out)
    try:
        st = mgr.status()
        assert legacy.is_file()
        assert not (repo / ".lucille" / "lucille-connections.db").exists()
        assert isinstance(st["revision"], int)
        assert mgr.status()["revision"] > st["revision"]
    finally:
        mgr.close()


def test_database_lookup_error_is_recorded_and_frees_the_slot(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = repo / ".lucille" / "floorplan"
    calls = 0

    def broken(*_a: Any, **_kw: Any) -> Any:
        nonlocal calls
        calls += 1
        raise OSError("stranded sidecar")

    monkeypatch.setattr(refresh, "resolve_scan_db", broken)
    mgr = refresh.RefreshManager(repo, out)
    try:
        assert mgr.trigger("manual")["started"]
        assert mgr.wait_idle(timeout=10.0)
        st = mgr.status()
        assert st["state"] == "error"
        assert "stranded sidecar" in st["lastError"]
        assert st["dbError"] == "stranded sidecar"
        assert st["history"][0]["status"] == "error"
        # the slot was released: the next request starts a new run
        assert mgr.trigger("manual")["started"]
        assert mgr.wait_idle(timeout=10.0)
    finally:
        mgr.close()


def test_one_worker_owns_the_map_until_it_has_published(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = repo / ".lucille" / "floorplan"
    running = 0
    overlap = False
    builds = 0
    publishing = threading.Event()
    release = threading.Event()

    def fake_build(*_a: Any, **_kw: Any) -> refresh.BuildResult:
        nonlocal running, overlap, builds
        running += 1
        overlap = overlap or running > 1
        builds += 1
        running -= 1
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

    def on_rebuilt() -> None:
        if builds == 1:
            publishing.set()
            release.wait(timeout=5.0)

    monkeypatch.setattr(refresh, "build_map_artifacts", fake_build)
    mgr = refresh.RefreshManager(repo, out, on_rebuilt=on_rebuilt)
    try:
        assert mgr.trigger("manual")["started"]
        assert publishing.wait(timeout=5.0)
        # the scan is over but the map is not yet published: a request now is
        # queued on the same worker, not run beside it
        late = mgr.trigger("manual")
        assert late["alreadyRefreshing"] and not late["started"]
        assert not mgr.wait_idle(timeout=0.1)
        release.set()
        assert mgr.wait_idle(timeout=10.0)
        assert builds == 2 and not overlap
        assert [h["trigger"] for h in mgr.history()] == ["manual", "manual"]
    finally:
        mgr.close()


def test_a_stopped_watchers_late_callback_is_dropped(repo: Path) -> None:
    out = repo / ".lucille" / "floorplan"
    mgr = refresh.RefreshManager(repo, out, watcher_backend="polling")
    try:
        mgr.set_auto_refresh(True)
        old_token = mgr._watch_token
        mgr.set_auto_refresh(False)
        mgr.set_auto_refresh(True)
        assert mgr._watch_token is not old_token
        mgr._on_fs_change(old_token, ["cbl/ORDMAIN.cbl"])
        assert mgr.status()["state"] == "idle"
        assert mgr.history() == []
    finally:
        mgr.close()
    assert mgr.status()["watcher"]["active"] is False


def test_auto_watch_excludes_the_scan_database(tmp_path: Path) -> None:
    repo = tmp_path / "shop"
    (repo / "cbl").mkdir(parents=True)
    out = tmp_path / "map"
    mgr = refresh.RefreshManager(repo, out)
    try:
        excludes = mgr._watch_excludes()
    finally:
        mgr.close()
    db = (out / refresh.CACHE_DB).resolve()
    assert db in [p.resolve() for p in excludes]
    assert Path(f"{db}-wal") in [p.resolve() for p in excludes]

    # a polling snapshot leaves an excluded file out
    (repo / "scan.db").write_text("x")
    (repo / "cbl" / "A.cbl").write_text("x")
    roots, _ = watcher._normalize_excludes(repo, (repo / "scan.db",))
    state = watcher.scan_tree_state(repo, roots)
    assert "cbl/A.cbl" in state and "scan.db" not in state


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux inotify only")
def test_inotify_reports_a_directory_leaving_and_an_overflow(tmp_path: Path) -> None:
    class FakeLibc:
        def __init__(self) -> None:
            self.removed: list[int] = []

        def inotify_rm_watch(self, _fd: int, wd: int) -> int:
            self.removed.append(wd)
            return 0

        def inotify_add_watch(self, _fd: int, _path: bytes, _mask: int) -> int:
            return 1

        def inotify_init(self) -> int:
            return _pipe_fd()

    backend = object.__new__(watcher.InotifyBackend)
    libc = FakeLibc()
    backend._root = tmp_path.resolve()
    backend._exclude_roots = ()
    backend._exclude_rels = ()
    backend._libc = libc
    backend._fd = _pipe_fd()
    backend._wake_r = backend._wake_w = None
    root = tmp_path.resolve()
    backend._wd_to_path = {1: root, 2: root / "cbl", 3: root / "cbl" / "sub"}

    moved = backend._handle_event(1, watcher.IN_MOVED_FROM | watcher.IN_ISDIR, "cbl")
    assert moved == ["cbl"]
    assert sorted(libc.removed) == [2, 3]
    assert backend._wd_to_path == {1: root}
    assert backend._handle_event(-1, watcher.IN_Q_OVERFLOW, "") == [watcher.RECONCILE]
    backend.close()


def _pipe_fd() -> int:
    """A readable descriptor standing in for an inotify stream."""
    r, w = os.pipe()
    os.close(w)
    return r


def test_runtime_fallback_asks_for_one_rescan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailingBackend:
        name = "inotify"

        def run(self, _stop: Any, _emit: Any) -> None:
            raise OSError("ENOSPC")

        def wake(self) -> None:
            return

        def close(self) -> None:
            return

    monkeypatch.setattr(
        watcher, "_build_backend", lambda *_a, **_kw: (FailingBackend(), None)
    )
    batches: list[list[str]] = []
    w = watcher.RepoWatcher(tmp_path, batches.append, debounce=0.02, poll_interval=0.05)
    w.start()
    try:
        assert _wait_until(lambda: [watcher.RECONCILE] in batches, timeout=3.0)
    finally:
        w.stop()


class _PendingKernel32:
    """A fake kernel32 whose reads finish only when told to."""

    def __init__(self, script: list[str]) -> None:
        self.script = script
        self.reads = 0
        self.cancelled = 0
        self.waited_for_cancel = False
        self.transferred = 0
        self.events = 0

    def CreateFileW(self, *_args: Any) -> int:
        return 101

    def CreateEventW(self, *_args: Any) -> int:
        self.events += 1
        return 200 + self.events

    def ResetEvent(self, _ev: Any) -> int:
        return 1

    def SetEvent(self, _ev: Any) -> int:
        return 1

    def CloseHandle(self, _h: int) -> int:
        return 1

    def ReadDirectoryChangesW(self, *_args: Any) -> int:
        self.reads += 1
        return 1

    def CancelIoEx(self, *_args: Any) -> int:
        self.cancelled += 1
        return 1

    def WaitForMultipleObjects(self, *_args: Any) -> int:
        step = self.script.pop(0) if self.script else "stop"
        if step == "timeout":
            return watcher.WAIT_TIMEOUT
        if step == "overflow":
            self.transferred = 0
            return watcher.WAIT_OBJECT_0 + 1
        return watcher.WAIT_OBJECT_0

    def GetOverlappedResult(
        self, _h: Any, _ov: Any, transferred: Any, wait: int
    ) -> int:
        if wait:
            self.waited_for_cancel = True
        ctypes.cast(
            transferred, ctypes.POINTER(ctypes.c_uint32)
        ).contents.value = self.transferred
        return 1


def test_windows_read_survives_timeouts_and_overflow_asks_for_rescan(
    tmp_path: Path,
) -> None:
    k32 = _PendingKernel32(["timeout", "timeout", "overflow", "timeout", "stop"])
    backend = watcher.WindowsBackend(tmp_path, (), kernel32=k32)
    emitted: list[list[str]] = []
    backend.run(threading.Event(), emitted.append)
    backend.close()
    # one read across the first two timeouts, a second after the overflow
    assert k32.reads == 2
    assert emitted == [[watcher.RECONCILE]]
    # stopping cancels the pending read and waits for it to complete
    assert k32.cancelled == 1 and k32.waited_for_cancel


class _SlowCancelKernel32(_PendingKernel32):
    """Cancelling the read completes only when the test says so."""

    def __init__(self, script: list[str]) -> None:
        super().__init__(script)
        self.cancel_waiting = threading.Event()
        self.cancel_done = threading.Event()

    def GetOverlappedResult(
        self, _h: Any, _ov: Any, transferred: Any, wait: int
    ) -> int:
        if wait:
            self.cancel_waiting.set()
            assert self.cancel_done.wait(10)
        return super().GetOverlappedResult(_h, _ov, transferred, wait)


def test_windows_run_waits_until_the_cancelled_read_completes(
    tmp_path: Path,
) -> None:
    k32 = _SlowCancelKernel32(["timeout", "stop"])
    backend = watcher.WindowsBackend(tmp_path, (), kernel32=k32)
    runner = threading.Thread(
        target=backend.run, args=(threading.Event(), lambda _p: None), daemon=True
    )
    runner.start()
    assert k32.cancel_waiting.wait(10)
    # the kernel may still write into the read's buffer: run() must not
    # return (and let the buffer go) before the cancel has completed
    runner.join(0.3)
    assert runner.is_alive()
    k32.cancel_done.set()
    runner.join(10)
    assert not runner.is_alive()
    assert k32.cancelled == 1
    backend.close()


def test_event_stream_sends_the_refresh_status_on_connect(
    server: serve.MapServer,
) -> None:
    req = urllib.request.Request(
        f"http://127.0.0.1:{server.port}/api/events?token={server.token}"
    )
    with urllib.request.urlopen(req, timeout=10) as res:
        seen = b""
        while b"event: refresh" not in seen or not seen.endswith(b"\n\n"):
            chunk = res.read1(4096)
            if not chunk:
                break
            seen += chunk
    assert b"event: refresh" in seen
    assert b'"revision"' in seen


# ---- second CodeRabbit round (PR 163) ----


def test_failed_graph_write_keeps_the_change_baseline(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = repo / ".lucille" / "floorplan"
    assert main(["build", str(repo), "--no-progress"]) == 0
    snapshot = (out / saved.LAST_BUILD).read_text("utf-8")
    (repo / "cbl" / "LATE.cbl").write_text(_program("LATE"))
    real = refresh.os.replace

    def fail_graph(src: Any, dst: Any) -> None:
        if Path(dst).name == "graph.json":
            raise OSError("disk full")
        real(src, dst)

    monkeypatch.setattr(refresh.os, "replace", fail_graph)
    db, store = refresh.resolve_scan_db(repo, out, None)
    with pytest.raises(OSError, match="disk full"):
        refresh.build_map_artifacts(repo, out, db, store_results=store)
    # the snapshot moves only after the graph: the retry still reports LATE
    assert (out / saved.LAST_BUILD).read_text("utf-8") == snapshot
    monkeypatch.setattr(refresh.os, "replace", real)
    res = refresh.build_map_artifacts(repo, out, db, store_results=store)
    assert "cbl/LATE.cbl" in res.added


def test_serve_db_naming_the_map_cache_is_never_written(repo: Path) -> None:
    out = repo / ".lucille" / "floorplan"
    assert main(["build", str(repo), "--no-progress"]) == 0
    cache = out / refresh.CACHE_DB
    before = cache.read_bytes()
    db, store = refresh.resolve_scan_db(repo, out, cache)
    assert db == out / refresh.REFRESH_DB and store is False
    refresh.build_map_artifacts(repo, out, db, store_results=store)
    assert cache.read_bytes() == before


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links")
def test_a_linked_map_cache_is_not_scanned_into(tmp_path: Path) -> None:
    repo = tmp_path / "shop"
    repo.mkdir()
    out = tmp_path / "map"
    (out / ".cache").mkdir(parents=True)
    elsewhere = tmp_path / "other.db"
    elsewhere.write_bytes(b"")
    (out / refresh.CACHE_DB).symlink_to(elsewhere)
    with pytest.raises(OSError, match="is a link"):
        refresh.resolve_scan_db(repo, out, None)


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links")
def test_serve_db_reached_through_a_cache_link_is_refused(tmp_path: Path) -> None:
    repo = tmp_path / "shop"
    repo.mkdir()
    out = tmp_path / "map"
    (out / ".cache").mkdir(parents=True)
    named = out / refresh.REFRESH_DB
    named.write_bytes(b"keep")
    (out / refresh.CACHE_DB).symlink_to(named)
    for explicit in (out / refresh.CACHE_DB, named):
        with pytest.raises(OSError, match="--db names"):
            refresh.resolve_scan_db(repo, out, explicit)
    assert named.read_bytes() == b"keep"


def test_serve_db_hard_linked_to_the_cache_is_not_scanned_into(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "shop"
    repo.mkdir()
    out = tmp_path / "map"
    (out / ".cache").mkdir(parents=True)
    named = tmp_path / "ask.db"
    named.write_bytes(b"keep")
    try:
        os.link(named, out / refresh.CACHE_DB)
    except OSError:
        pytest.skip("no hard links here")
    db, store = refresh.resolve_scan_db(repo, out, named)
    assert db == out / refresh.REFRESH_DB and store is False


def test_refresh_keeps_the_mode_the_map_was_built_with(repo: Path) -> None:
    out = repo / ".lucille" / "floorplan"
    assert main(["build", str(repo), "--no-progress", "--mode", "architect"]) == 0
    db, store = refresh.resolve_scan_db(repo, out, None)
    res = refresh.build_map_artifacts(repo, out, db, store_results=store)
    assert res.graph["meta"]["mode"] == "architect"
    # a map built without --mode keeps following its audience
    assert main(["build", str(repo), "--no-progress"]) == 0
    res = refresh.build_map_artifacts(repo, out, db, store_results=store)
    assert res.graph["meta"]["mode"] == "analyst"


def test_an_audience_mode_follows_an_audience_change(repo: Path) -> None:
    out = repo / ".lucille" / "floorplan"
    assert main(["build", str(repo), "--no-progress"]) == 0
    # as if built while architecture.json said audience "developers"; the
    # audience is now gone, so the map should open in Analyst again
    graph_json = out / "graph.json"
    graph = json.loads(graph_json.read_text("utf-8"))
    graph["meta"].update(mode="developer", modeChosen=False)
    graph_json.write_text(json.dumps(graph), "utf-8")
    db, store = refresh.resolve_scan_db(repo, out, None)
    res = refresh.build_map_artifacts(repo, out, db, store_results=store)
    assert res.graph["meta"]["mode"] == "analyst"
    assert res.graph["meta"]["modeChosen"] is False


@pytest.mark.parametrize("failing", [saved.LAST_BUILD.name, "graph.json"])
def test_a_failed_publish_rolls_the_whole_map_back(
    repo: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    out = repo / ".lucille" / "floorplan"
    assert main(["build", str(repo), "--no-progress"]) == 0
    before = {
        p: p.read_bytes()
        for p in (out / "index.html", out / "graph.json", out / saved.LAST_BUILD)
    }
    (repo / "cbl" / "LATE.cbl").write_text(_program("LATE"))
    real = refresh.os.replace

    def fail_one(src: Any, dst: Any) -> None:
        if Path(dst).name == failing:
            raise OSError("disk full")
        real(src, dst)

    monkeypatch.setattr(refresh.os, "replace", fail_one)
    mgr = refresh.RefreshManager(repo, out)
    assert mgr.trigger("manual")["ok"] is True
    assert mgr.wait_idle(60)
    assert mgr.status()["lastError"]
    # page, served graph and baseline are all the last good generation
    for path, data in before.items():
        assert path.read_bytes() == data, path.name
    assert not [p for p in out.rglob(".*") if p.suffix in (".tmp", ".old")]
    monkeypatch.setattr(refresh.os, "replace", real)
    assert mgr.trigger("manual")["ok"] is True
    assert mgr.wait_idle(60)
    entry = mgr.status()["history"][0]
    assert entry["status"] == "ok"
    assert "cbl/LATE.cbl" in entry["files"]["added"]
    mgr.close()


def test_a_worker_that_cannot_start_gives_the_slot_back(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = repo / ".lucille" / "floorplan"
    told: list[dict[str, Any]] = []
    mgr = refresh.RefreshManager(repo, out, on_status_change=told.append)
    real = threading.Thread.start

    def no_threads(self: threading.Thread) -> None:
        if self.name == "lucille-floorplan-refresh":
            raise RuntimeError("can't start new thread")
        real(self)

    monkeypatch.setattr(threading.Thread, "start", no_threads)
    try:
        first = mgr.trigger("manual")
        assert first["ok"] is False and "try again" in first["error"]
        assert mgr.wait_idle(timeout=0.1)
        # open tabs hear of it too (an auto request has no response)
        assert told and told[-1]["state"] == "error"
        monkeypatch.setattr(threading.Thread, "start", real)
        assert mgr.trigger("manual")["started"] is True
        assert mgr.wait_idle(timeout=15.0)
    finally:
        mgr.close()


def test_status_looks_the_database_up_again_when_a_refresh_moved_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = repo / ".lucille" / "floorplan"
    mgr = refresh.RefreshManager(repo, out)
    seen: list[str] = []

    def lookup() -> tuple[str | None, str | None]:
        if not seen:
            seen.append("old")
            with mgr._lock:
                mgr._generation += 1  # a refresh moved the database meanwhile
            return "old.db", None
        seen.append("new")
        return "new.db", None

    monkeypatch.setattr(mgr, "_status_db", lookup)
    try:
        assert mgr.status()["db"] == "new.db"
        assert seen == ["old", "new"]
    finally:
        mgr.close()


class _StreamLibc:
    """inotify on pipes: each stream numbers its watches from 1."""

    def __init__(self) -> None:
        self.streams: list[int] = []
        self.wds: dict[int, dict[bytes, int]] = {}

    def inotify_init(self) -> int:
        r, w = os.pipe()
        self.streams.append(w)
        self.wds[r] = {}
        return r

    def inotify_add_watch(self, fd: int, path: bytes, _mask: int) -> int:
        seen = self.wds[fd]
        return seen.setdefault(path, len(seen) + 1)

    def inotify_rm_watch(self, _fd: int, _wd: int) -> int:
        return 0


def _inotify_event(wd: int, mask: int, name: str = "") -> bytes:
    raw = name.encode() + b"\0" if name else b""
    raw += b"\0" * (-len(raw) % 16)
    return struct.pack("iIII", wd, mask, 0, len(raw)) + raw


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux inotify only")
def test_inotify_overflow_starts_a_fresh_stream(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    (root / "cbl" / "d").mkdir(parents=True)
    libc = _StreamLibc()
    backend = watcher.InotifyBackend(root, (), (), libc=libc)
    first = backend._fd
    assert first is not None
    d_wd = {p: w for w, p in backend._wd_to_path.items()}[root / "cbl"]
    # the queue overflowed, then "d" moved out and a new "d" took its
    # place: the move-out after the overflow belongs to the old stream
    os.write(
        libc.streams[0],
        _inotify_event(-1, watcher.IN_Q_OVERFLOW)
        + _inotify_event(d_wd, watcher.IN_MOVED_FROM | watcher.IN_ISDIR, "d"),
    )
    stop = threading.Event()
    seen: list[list[str]] = []

    def emit(paths: list[str]) -> None:
        seen.append(paths)
        stop.set()

    try:
        backend.run(stop, emit)
        assert seen == [[watcher.RECONCILE]]
        assert backend._fd != first
        # the new "d" keeps its watch in the new stream
        assert root / "cbl" / "d" in backend._wd_to_path.values()
    finally:
        backend.close()
        for w in libc.streams:
            os.close(w)


def test_outbox_never_blocks_and_keeps_only_the_latest_status() -> None:
    box = serve._Outbox()
    assert box.put("event: refresh\ndata: 1\n\n")
    assert box.put("event: reload\ndata: {}\n\n")
    assert box.put("event: refresh\ndata: 2\n\n")
    assert box.take(0.01) == ("event: reload\ndata: {}\n\nevent: refresh\ndata: 2\n\n")
    assert box.take(0.01) == ""
    box.close()
    assert box.put("event: reload\ndata: {}\n\n") is False


def test_a_slow_tab_does_not_hold_up_a_broadcast(server: serve.MapServer) -> None:
    import time as _time

    with server.lock:
        server.tabs.append(serve._Outbox().put)  # never read
    t0 = _time.monotonic()
    for _ in range(200):
        server.broadcast("refresh", {"state": "idle"})
    assert _time.monotonic() - t0 < 1.0


def test_a_connecting_tab_learns_which_graph_is_current(
    server: serve.MapServer,
) -> None:
    # the map's content digest (a rebuild with only new times is the same
    # map, bug hunt 1214 review), not the file's bytes
    assert f'"graphSha": "{server.content_sha}"' in server.page or (
        server.content_sha in server.page
    )
    req = urllib.request.Request(
        f"http://127.0.0.1:{server.port}/api/events?token={server.token}"
    )
    with urllib.request.urlopen(req, timeout=10) as res:
        seen = b""
        while b"event: refresh" not in seen:
            chunk = res.read1(4096)
            if not chunk:
                break
            seen += chunk
    assert b"event: graph" in seen
    assert server.content_sha.encode() in seen


# ---- fourth CodeRabbit round (PR 163) ----


def test_publish_rolls_back_before_cleanup_and_keeps_the_move_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = tmp_path / "a.txt", tmp_path / "b.txt"
    first.write_text("old a")
    second.write_text("old b")
    staged = [
        (refresh._stage_text(first, "new a"), first),
        (refresh._stage_text(second, "new b"), second),
    ]
    real_replace, real_unlink = refresh.os.replace, Path.unlink

    def fail_second(src: Any, dst: Any) -> None:
        if Path(dst) == second:
            raise OSError("disk full")
        real_replace(src, dst)

    def stuck_tmp(self: Path, missing_ok: bool = False) -> None:
        if self.suffix == ".tmp":
            raise PermissionError("locked")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(refresh.os, "replace", fail_second)
    monkeypatch.setattr(Path, "unlink", stuck_tmp)
    with pytest.raises(OSError, match="disk full"):
        refresh._publish(staged)
    assert first.read_text() == "old a" and second.read_text() == "old b"


def test_a_published_map_is_not_failed_by_a_stuck_old_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "a.txt"
    target.write_text("old")
    real_unlink = Path.unlink

    def stuck_old(self: Path, missing_ok: bool = False) -> None:
        if self.suffix == ".old":
            raise PermissionError("locked")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", stuck_old)
    refresh._publish([(refresh._stage_text(target, "new"), target)])
    assert target.read_text() == "new"


def test_the_snapshot_moves_after_the_graph(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = repo / ".lucille" / "floorplan"
    assert main(["build", str(repo), "--no-progress"]) == 0
    order: list[str] = []
    real = refresh.os.replace

    def record(src: Any, dst: Any) -> None:
        if Path(dst).parent in (out, out / ".cache") and Path(dst).suffix != ".db":
            order.append(Path(dst).name)
        real(src, dst)

    monkeypatch.setattr(refresh.os, "replace", record)
    db, store = refresh.resolve_scan_db(repo, out, None)
    refresh.build_map_artifacts(repo, out, db, store_results=store)
    # a process stopped between moves leaves the baseline behind its graph
    assert order == ["index.html", "graph.json", saved.LAST_BUILD.name]


def test_a_reparse_point_counts_as_a_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "junction"
    folder.mkdir()
    real = refresh.os.lstat

    class _Attrs:
        st_file_attributes = 0x400
        st_mode = 0o040755  # a directory, not a symlink to is_symlink()

    def lstat(path: Any) -> Any:
        return _Attrs() if Path(path) == folder else real(path)

    monkeypatch.setattr(refresh.os, "lstat", lstat)
    assert refresh._is_link(folder)
    assert not refresh._is_link(tmp_path)
    out = tmp_path / "map"
    out.mkdir()
    monkeypatch.setattr(
        refresh.os,
        "lstat",
        lambda p: _Attrs() if Path(p) == out / ".cache" else real(p),
    )
    (out / ".cache").mkdir()
    with pytest.raises(OSError, match="is a link"):
        refresh.resolve_scan_db(tmp_path, out, tmp_path / "ask.db")


def test_a_legacy_mode_is_read_against_its_saved_audience(tmp_path: Path) -> None:
    from types import SimpleNamespace

    out = tmp_path
    graph = {"meta": {"mode": "analyst", "audience": "everyone"}}
    (out / "graph.json").write_text(json.dumps(graph), "utf-8")
    # built for everyone, audience now developers: follow the audience
    assert refresh._kept_mode(out, SimpleNamespace(audience="developers")) is None
    graph["meta"]["mode"] = "architect"
    (out / "graph.json").write_text(json.dumps(graph), "utf-8")
    assert refresh._kept_mode(out, SimpleNamespace(audience="developers")) == (
        "architect"
    )


def test_outbox_keeps_the_newest_status_revision() -> None:
    box = serve._Outbox()

    def status(rev: int) -> str:
        return f"event: refresh\ndata: {json.dumps({'revision': rev})}\n\n"

    assert box.put(status(5))
    assert box.put(status(3))  # an emitter that lost the race: dropped
    assert box.take(0.01) == status(5)
    assert box.put(status(4))  # older than one already sent
    assert box.put("event: reload\ndata: {}\n\n")
    assert box.take(0.01) == "event: reload\ndata: {}\n\n"
    box.close()


def _fake_result(out: Path) -> refresh.BuildResult:
    return refresh.BuildResult(
        graph={},
        page_path=out / "index.html",
        warnings=[],
        scan_mode="incremental",
        file_count=1,
        added=["cbl/NEW.cbl"],
        modified=[],
        deleted=[],
    )


def test_a_server_that_cannot_load_the_map_keeps_the_run(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = repo / ".lucille" / "floorplan"
    monkeypatch.setattr(
        refresh, "build_map_artifacts", lambda *_a, **_k: _fake_result(out)
    )

    def broken() -> None:
        raise RuntimeError("bad page")

    mgr = refresh.RefreshManager(repo, out, on_rebuilt=broken)
    try:
        assert mgr.trigger("manual")["started"]
        assert mgr.wait_idle(10)
        entry = mgr.history()[0]
        # the map is published: the run, and its file changes, stand
        assert entry["status"] == "ok"
        assert entry["files"]["added"] == ["cbl/NEW.cbl"]
        assert any("bad page" in w for w in entry["warnings"])
    finally:
        mgr.close()


def test_close_waits_for_a_map_being_published(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = repo / ".lucille" / "floorplan"
    publishing, release = threading.Event(), threading.Event()

    def fake_build(*_a: Any, progress: Any = None, **_k: Any) -> Any:
        progress("publish", 0, 1)
        publishing.set()
        assert release.wait(10)
        return _fake_result(out)

    monkeypatch.setattr(refresh, "build_map_artifacts", fake_build)
    mgr = refresh.RefreshManager(repo, out)
    assert mgr.trigger("manual")["started"]
    assert publishing.wait(10)
    closer = threading.Thread(target=mgr.close, daemon=True)
    closer.start()
    closer.join(0.3)
    assert closer.is_alive()
    release.set()
    closer.join(10)
    assert not closer.is_alive()
    assert mgr.history()[0]["status"] == "ok"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_a_copied_aside_file_is_never_readable_by_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "graph.json"
    src.write_text("secret")
    src.chmod(0o640)
    modes: list[int] = []
    real_copy = refresh.shutil.copyfileobj

    def no_link(*_a: Any) -> None:
        raise OSError("no hard links here")

    def watch_copy(inp: Any, out: Any) -> None:
        modes.append(os.fstat(out.fileno()).st_mode & 0o777)
        real_copy(inp, out)

    monkeypatch.setattr(refresh.os, "link", no_link)
    monkeypatch.setattr(refresh.shutil, "copyfileobj", watch_copy)
    aside = refresh._keep_aside(src)
    assert aside is not None
    assert modes == [0o600]
    assert aside.read_text() == "secret"
    assert aside.stat().st_mode & 0o777 == 0o640


# ---- fifth CodeRabbit round (PR 163) ----


def test_a_failed_move_keeps_its_error_when_its_kept_copy_is_stuck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "a.txt"
    target.write_text("old")
    real_unlink = Path.unlink

    def fail(_src: Any, _dst: Any) -> None:
        raise OSError("disk full")

    def stuck_old(self: Path, missing_ok: bool = False) -> None:
        if self.suffix == ".old":
            raise PermissionError("locked")
        real_unlink(self, missing_ok=missing_ok)

    staged = [(refresh._stage_text(target, "new"), target)]
    monkeypatch.setattr(refresh.os, "replace", fail)
    monkeypatch.setattr(Path, "unlink", stuck_old)
    with pytest.raises(OSError, match="disk full"):
        refresh._publish(staged)


def test_a_legacy_analyst_map_is_never_a_chosen_mode(tmp_path: Path) -> None:
    from types import SimpleNamespace

    # what a map built with no architecture.json and no --mode saved
    graph = {"meta": {"mode": "analyst", "audience": "developers"}}
    (tmp_path / "graph.json").write_text(json.dumps(graph), "utf-8")
    assert refresh._kept_mode(tmp_path, None) is None
    assert refresh._kept_mode(tmp_path, SimpleNamespace(audience="developers")) is None


def _gated_build(
    out: Path, gate: threading.Event, reached: threading.Event, wrote: list[int]
) -> Any:
    def build(*_a: Any, progress: Any = None, **_k: Any) -> Any:
        progress("build", 0, 1)
        reached.set()
        assert gate.wait(10)
        progress("publish", 0, 1)
        wrote.append(1)
        return _fake_result(out)

    return build


def test_a_stop_during_the_build_cancels_the_publish(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = repo / ".lucille" / "floorplan"
    gate, reached, wrote = threading.Event(), threading.Event(), []
    monkeypatch.setattr(
        refresh, "build_map_artifacts", _gated_build(out, gate, reached, wrote)
    )
    mgr = refresh.RefreshManager(repo, out)
    assert mgr.trigger("manual")["started"]
    assert reached.wait(10)
    mgr.close()  # still building: nothing to wait for
    gate.set()
    assert mgr.wait_idle(10)
    assert wrote == []
    entry = mgr.history()[0]
    assert entry["status"] == "error" and "stopping" in entry["error"]


def test_a_manual_request_while_publishing_queues_one_more_run(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = repo / ".lucille" / "floorplan"
    publishing, release, builds = threading.Event(), threading.Event(), []

    def build(*_a: Any, progress: Any = None, **_k: Any) -> Any:
        progress("publish", 0, 1)
        builds.append(1)
        if len(builds) == 1:
            publishing.set()
            assert release.wait(10)
        return _fake_result(out)

    monkeypatch.setattr(refresh, "build_map_artifacts", build)
    mgr = refresh.RefreshManager(repo, out)
    try:
        assert mgr.trigger("manual")["started"]
        assert publishing.wait(10)
        # the sources were already read: an edit now needs another run
        assert mgr.trigger("manual")["alreadyRefreshing"]
        release.set()
        assert mgr.wait_idle(10)
        assert len(builds) == 2
    finally:
        mgr.close()


def test_a_vanished_graph_is_a_query_error(server: serve.MapServer) -> None:
    (server.out / "graph.json").unlink()
    with pytest.raises(serve.QueryError):
        server.load()


def test_stop_waits_long_enough_for_a_publishing_server() -> None:
    assert serve._STOP_TIMEOUT > refresh.CLOSE_WAIT


def test_a_graph_an_engine_switch_loaded_first_still_reloads_the_tabs(
    server: serve.MapServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # CodeRabbit on PR 192: a switch published the rebuilt graph before the
    # refresh callback ran, which then compared the new graph with itself
    sent: list[str] = []
    monkeypatch.setattr(server, "broadcast", lambda event, _data: sent.append(event))
    graph_file = server.out / "graph.json"
    graph = json.loads(graph_file.read_text())
    graph.setdefault("meta", {})["note"] = "rebuilt"
    graph_file.write_text(json.dumps(graph))
    server.load()  # what set_engine's publish does
    server._on_refreshed()
    assert sent == ["reload"]
    server._on_refreshed()  # nothing new since: the tabs stay
    assert sent == ["reload"]


def test_status_refresh_ui_round3_recovery_busy_and_open_ids() -> None:
    """Verify Round 3 Status UI fixes: statusError same-revision recovery,
    triggerRefresh immediate busy state & double-click guard, and string openIds."""
    import shutil
    import subprocess

    from tests.workspace.floorplan._ui_helpers import load_ui_bundle

    node = shutil.which("node")
    if node is None:
        return
    source = load_ui_bundle("97-status-refresh")
    script = (
        """
const assert = require('assert');
const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const winListeners = {};
const fetchCalls = [];
let nextFetch = null;

function makeMain() {
  let html = '';
  let details = [];
  let refreshBtn = null;
  const main = {
    get innerHTML() { return html; },
    set innerHTML(v) {
      html = String(v);
      details = [];
      const re = /<details\\b[^>]*data-hist-id="([^"]*)"([^>]*)>/g;
      let m;
      while ((m = re.exec(html)) !== null) {
        const detListeners = {};
        details.push({
          dataset: { histId: m[1] },
          open: /\\bopen\\b/.test(m[2]),
          addEventListener(ev, fn) { (detListeners[ev] ||= []).push(fn); },
          fire(ev) { (detListeners[ev] || []).forEach((fn) => fn()); },
        });
      }
      const btnMatch = html.match(/<button\\b[^>]*id="zl-refresh-now-btn"([^>]*)>/);
      const btnListeners = {};
      refreshBtn = btnMatch
        ? {
            attrs: btnMatch[1],
            getAttribute(k) {
              const am = this.attrs.match(new RegExp(k + '="([^"]*)"'));
              return am ? am[1] : null;
            },
            addEventListener(ev, fn) { (btnListeners[ev] ||= []).push(fn); },
            fire(ev) { (btnListeners[ev] || []).forEach((fn) => fn()); },
          }
        : null;
    },
    contains() { return false; },
    querySelector(sel) {
      if (sel === '#zl-status-root') return html.includes('id="zl-status-root"') ? {} : null;
      if (sel === '#zl-refresh-now-btn') return refreshBtn;
      if (sel === '#zl-autorefresh-toggle') return { addEventListener() {} };
      return null;
    },
    querySelectorAll(sel) {
      if (sel === 'details[data-hist-id]') return details;
      return [];
    },
  };
  return main;
}

globalThis.CSS = { escape: (s) => String(s) };
globalThis.location = { hash: '' };
globalThis.document = {
  activeElement: null,
  head: { appendChild() {} },
  createElement: () => ({}),
  getElementById: () => null,
};
globalThis.fetch = async (path, opts) => {
  fetchCalls.push({ path, method: opts.method || 'GET' });
  return nextFetch(path, opts);
};
globalThis.window = {
  FLOORPLAN_SERVER: { token: 'tok' },
  Floorplan: { graph: { files: [{ p: 'c/A.cbl' }] }, h: esc, hk: esc },
  addEventListener(ev, fn) { (winListeners[ev] ||= []).push(fn); },
};

const snapRev5 = {
  revision: 5,
  state: 'idle',
  autoRefresh: false,
  fileCount: 1,
  repo: '/repo',
  history: [
    { id: 'run-alpha', status: 'ok', trigger: 'manual', counts: { total: 0 }, files: {} },
    { id: 'run-beta', status: 'ok', trigger: 'manual', counts: { total: 0 }, files: {} },
  ],
};
nextFetch = async () => ({ ok: true, status: 200, text: async () => JSON.stringify(snapRev5) });
"""
        + source
        + """
(async () => {
  const main = makeMain();
  const api = { openInMap() {} };
  window.ZL_EXTRA_VIEWS.status(main, api);
  await new Promise((r) => setImmediate(r));
  assert.strictEqual(window.ZL_REFRESH_STATUS.get().revision, 5);

  // 1. statusError appears on failed GET, ignores stale rev 4, and clears on same rev 5.
  nextFetch = async () => ({ ok: false, status: 503, text: async () => JSON.stringify({ error: 'temporary outage' }) });
  await window.ZL_REFRESH_STATUS.reload();
  assert(main.innerHTML.includes('temporary outage'), 'statusError rendered');

  (winListeners['zl-refresh'] || []).forEach((fn) => fn({ detail: { ...snapRev5, revision: 4 } }));
  assert(main.innerHTML.includes('temporary outage'), 'older rev 4 must not clear statusError');

  nextFetch = async () => ({ ok: true, status: 200, text: async () => JSON.stringify(snapRev5) });
  await window.ZL_REFRESH_STATUS.reload();
  assert(!main.innerHTML.includes('temporary outage'), 'same rev 5 clears statusError');

  // 2. String openIds: toggling non-numeric data-hist-id persists across repaints.
  const dets = main.querySelectorAll('details[data-hist-id]');
  const alpha = dets.find((d) => d.dataset.histId === 'run-alpha');
  assert(alpha && !alpha.open);
  alpha.open = true;
  alpha.fire('toggle');
  (winListeners['zl-refresh'] || []).forEach((fn) => fn({ detail: { ...snapRev5, revision: 6 } }));
  const alphaAfterOpen = main.querySelectorAll('details[data-hist-id]').find((d) => d.dataset.histId === 'run-alpha');
  assert.strictEqual(alphaAfterOpen.open, true, 'string openId persisted open');
  alphaAfterOpen.open = false;
  alphaAfterOpen.fire('toggle');
  (winListeners['zl-refresh'] || []).forEach((fn) => fn({ detail: { ...snapRev5, revision: 7 } }));
  const alphaAfterClose = main.querySelectorAll('details[data-hist-id]').find((d) => d.dataset.histId === 'run-alpha');
  assert.strictEqual(alphaAfterClose.open, false, 'string openId persisted closed');

  // 3. triggerRefresh sets immediate busy state before POST resolves and blocks duplicate POSTs.
  let resolvePost;
  const postPromise = new Promise((r) => { resolvePost = r; });
  nextFetch = () => postPromise;
  const beforePosts = fetchCalls.filter((c) => c.path === '/api/refresh').length;
  const p1 = window.ZL_REFRESH_STATUS.trigger();
  const btnBusy = main.querySelector('#zl-refresh-now-btn');
  assert.strictEqual(btnBusy.getAttribute('aria-disabled'), 'true');
  assert.strictEqual(btnBusy.getAttribute('aria-busy'), 'true');
  const p2 = window.ZL_REFRESH_STATUS.trigger();
  assert.strictEqual(fetchCalls.filter((c) => c.path === '/api/refresh').length, beforePosts + 1);
  resolvePost({ ok: false, status: 500, text: async () => JSON.stringify({ error: 'scan failed' }) });
  await Promise.all([p1, p2]);
  const btnDone = main.querySelector('#zl-refresh-now-btn');
  assert.strictEqual(btnDone.getAttribute('aria-busy'), null);
  assert(main.innerHTML.includes('scan failed'));
})().catch((e) => { console.error(e); process.exit(1); });
"""
    )
    subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
