"""An interrupted scan leaves nothing behind and two scans of one database
take turns (``lucille.scan.lock``); a stopped scan stops the commands that
store the results (``lucille.scan.results.fill``)."""

from __future__ import annotations

import contextlib
import errno
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from lucille.scan import lock, results
from lucille.scan.runner import scan_repository

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. HELLO.
       PROCEDURE DIVISION.
           CALL 'OTHER'.
           GOBACK.
"""


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "HELLO.cbl").write_text(PROGRAM, encoding="utf-8")
    return repo


def test_leftovers_match_only_the_scans_own_temporaries(tmp_path: Path) -> None:
    db = tmp_path / "lucille-connections.db"
    names = [
        "lucille-connections.db.a1B2_c3d.tmp",
        "lucille-connections.db.a1B2_c3d.tmp-journal",
        "lucille-connections.db.zzzzzzzz.tmp-wal",
        # not the scan's: kept
        "lucille-connections.db",
        "lucille-connections.db-wal",
        "lucille-connections.db.lock",
        "lucille-connections.db.short.tmp",
        "other.db.a1B2_c3d.tmp",
        "notes.tmp",
    ]
    for name in names:
        (tmp_path / name).write_text("", encoding="utf-8")
    assert [p.name for p in lock.leftovers(db)] == sorted(names[:3])
    assert lock.leftovers(tmp_path / "missing" / "x.db") == []


def test_a_scan_removes_what_a_killed_scan_left(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    db = tmp_path / "out" / "lucille-connections.db"
    db.parent.mkdir()
    dead = [
        db.parent / (db.name + ".k1lled00.tmp"),
        db.parent / (db.name + ".k1lled00.tmp-journal"),
    ]
    for path in dead:
        path.write_bytes(b"\0" * 64)
    scan_repository(repo, db, jobs=1)
    assert sorted(p.name for p in db.parent.iterdir()) == [db.name, db.name + ".lock"]


def test_a_second_scan_waits_for_the_first(tmp_path: Path) -> None:
    db = tmp_path / "lucille-connections.db"
    said: list[str] = []
    order: list[str] = []
    first_in = threading.Event()
    release = threading.Event()

    def first() -> None:
        with lock.held(db):
            order.append("first in")
            first_in.set()
            release.wait(10)
            order.append("first out")

    # Another thread waits as another process would: the OS lock is per open
    # file, and only the holding thread may nest.
    holder = threading.Thread(target=first)
    holder.start()
    assert first_in.wait(10)

    def second() -> None:
        with lock.held(db, say=said.append):
            order.append("second in")

    waiter = threading.Thread(target=second)
    waiter.start()
    time.sleep(0.5)
    assert order == ["first in"]
    release.set()
    holder.join(10)
    waiter.join(10)
    assert order == ["first in", "first out", "second in"]
    assert said == [f"lu scan: waiting for another scan of {db} to finish"]


def test_a_nested_scan_of_the_same_database_does_not_wait(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    with lock.held(db), lock.held(db, say=pytest.fail):
        pass


def test_no_lock_possible_runs_unlocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "x.db"
    leftover = tmp_path / "x.db.abcdefgh.tmp"
    leftover.write_text("", encoding="utf-8")
    monkeypatch.setattr(lock, "_try_lock", lambda _fd: None)
    with lock.held(db, say=pytest.fail):
        pass
    assert leftover.exists()  # another scan may be writing it


def test_stop_all_kills_the_fill_commands(tmp_path: Path) -> None:
    err = (tmp_path / "err").open("w+b")
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    results._stop_all([(["x"], sleeper, err)])
    assert sleeper.poll() is not None
    assert err.closed


_SCAN = textwrap.dedent(
    """
    import sys
    from pathlib import Path
    from lucille.core import interrupt
    from lucille.scan import store
    from lucille.scan.runner import scan_repository

    # A parent that ignores SIGINT (a pytest-xdist worker) passes that on:
    # put back the Ctrl+C handler a terminal gives Python.
    import signal
    signal.signal(signal.SIGINT, signal.default_int_handler)

    real = store._fill

    def slow_fill(*args, **kwargs):
        counts = real(*args, **kwargs)
        Path(sys.argv[3]).write_text("")
        import time
        time.sleep(60)
        return counts

    store._fill = slow_fill
    sys.exit(interrupt.guard(lambda: scan_repository(sys.argv[1], sys.argv[2], jobs=1) and 0))
    """
)


@posix_only
@pytest.mark.parametrize(
    "signum",
    # SIGHUP does not exist on Windows: looked up only where it does
    [
        getattr(signal, name)
        for name in ("SIGTERM", "SIGHUP", "SIGINT")
        if hasattr(signal, name)
    ],
)
def test_a_stopped_scan_leaves_the_old_database_and_no_temporary(
    tmp_path: Path, signum: int
) -> None:
    repo = _repo(tmp_path)
    db = tmp_path / "out" / "lucille-connections.db"
    scan_repository(repo, db, jobs=1)
    before = db.read_bytes()
    writing = tmp_path / "writing"
    child = subprocess.Popen(
        [sys.executable, "-c", _SCAN, str(repo), str(db), str(writing)],
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 60
    while not writing.exists():
        assert child.poll() is None, child.communicate()[1]
        assert time.monotonic() < deadline, "the scan never reached its write"
        time.sleep(0.05)
    assert lock.leftovers(db)  # the new database is being written
    os.kill(child.pid, signum)
    child.communicate(timeout=30)
    assert child.returncode == 128 + signum
    assert lock.leftovers(db) == []
    assert db.read_bytes() == before


_FORKING_HOLDER = textwrap.dedent(
    """
    import os, signal, sys, time
    from pathlib import Path
    from lucille.scan import lock

    with lock.held(Path(sys.argv[1])):
        forked = Path(sys.argv[2] + ".child")
        if os.fork() == 0:  # a scan worker, still busy when the parent dies
            forked.write_text("")  # the fork hooks have run by now
            time.sleep(30)
            os._exit(0)
        while not forked.exists():
            time.sleep(0.01)
        Path(sys.argv[2]).write_text("")
        os.kill(os.getpid(), signal.SIGKILL)
    """
)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="no fork")
def test_a_killed_scan_frees_the_lock_though_its_worker_runs(tmp_path: Path) -> None:
    """A worker forked while the lock is held closes its copy of the lock
    file, so SIGKILL of the parent frees the lock at once."""
    db = tmp_path / "x.db"
    ready = tmp_path / "ready"
    holder = subprocess.Popen(
        [sys.executable, "-c", _FORKING_HOLDER, str(db), str(ready)],
        start_new_session=True,
    )
    try:
        holder.wait(timeout=30)
        assert ready.exists()
        assert holder.returncode == -signal.SIGKILL
        with lock.held(db, say=pytest.fail):
            pass
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(holder.pid, signal.SIGKILL)  # the sleeping worker


_FORK_WHILE_WAITING = textwrap.dedent(
    """
    import os, signal, sys, threading, time
    from pathlib import Path
    from lucille.scan import lock

    db, out = Path(sys.argv[1]), Path(sys.argv[2])
    waiting, acquired = threading.Event(), threading.Event()

    def scan():
        with lock.held(db, say=lambda _text: waiting.set()):
            acquired.set()
            time.sleep(60)

    threading.Thread(target=scan, daemon=True).start()
    waiting.wait(30)
    if os.fork() == 0:  # a worker forked while the scan waits for its lock
        (out / "child").write_text("")
        time.sleep(30)
        os._exit(0)
    while not (out / "child").exists():
        time.sleep(0.01)
    (out / "forked").write_text("")
    acquired.wait(30)
    os.kill(os.getpid(), signal.SIGKILL)
    """
)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="no fork")
def test_a_worker_forked_while_the_scan_waits_does_not_keep_the_lock(
    tmp_path: Path,
) -> None:
    """The lock file is opened before the lock is taken: a fork in that
    window still closes the child's copy, so the lock dies with the scan."""
    import fcntl

    db = tmp_path / "x.db"
    blocker = os.open(lock.lock_path(db), os.O_RDWR | os.O_CREAT, 0o666)
    fcntl.flock(blocker, fcntl.LOCK_EX)
    holder = subprocess.Popen(
        [sys.executable, "-c", _FORK_WHILE_WAITING, str(db), str(tmp_path)],
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 30
        while not (tmp_path / "forked").exists():
            assert holder.poll() is None, "the holder ended early"
            assert time.monotonic() < deadline
            time.sleep(0.01)
        os.close(blocker)  # let the waiting scan take the lock
        holder.wait(timeout=30)
        assert holder.returncode == -signal.SIGKILL
        with lock.held(db, say=pytest.fail):
            pass
    finally:
        with contextlib.suppress(OSError):
            os.close(blocker)
        with contextlib.suppress(ProcessLookupError):
            os.killpg(holder.pid, signal.SIGKILL)


_STUBBORN_FILL = textwrap.dedent(
    """
    import signal, subprocess, sys, time
    from pathlib import Path

    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    worker = subprocess.Popen(
        [sys.executable, "-c",
         "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN);"
         " time.sleep(60)"]
    )
    Path(sys.argv[1]).write_text(str(worker.pid))
    time.sleep(60)
    """
)


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX")
def test_stop_all_kills_a_stubborn_fill_command_with_its_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(results, "_STOP_GRACE", 0.5)
    pid_file = tmp_path / "worker.pid"
    err = (tmp_path / "err").open("w+b")
    command = subprocess.Popen(
        [sys.executable, "-c", _STUBBORN_FILL, str(pid_file)],
        start_new_session=True,
    )
    deadline = time.monotonic() + 30
    while not pid_file.exists() or not pid_file.read_text():
        assert time.monotonic() < deadline
        time.sleep(0.01)
    worker = int(pid_file.read_text())
    try:
        results._stop_all([(["x"], command, err)])
        assert command.poll() is not None
        deadline = time.monotonic() + 10
        while _alive(worker):
            assert time.monotonic() < deadline, "the fill worker survived"
            time.sleep(0.05)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(command.pid, signal.SIGKILL)


def _alive(pid: int) -> bool:
    """True while *pid* runs (a zombie, reaped by init later, counts as gone)."""
    try:
        state = Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0]
    except OSError:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    return state != "Z"


@pytest.mark.skipif(not os.path.isdir("/dev/fd"), reason="no /dev/fd")
def test_a_child_forked_while_the_lock_file_opens_closes_that_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fork between ``os.open`` and ``_FDS`` still finds the copy, by the
    lock file's identity, and closes it."""
    db = tmp_path / "x.db"
    path = str(lock.lock_path(db))
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    other = os.open(tmp_path / "other", os.O_RDWR | os.O_CREAT, 0o666)
    monkeypatch.setattr(lock, "_OPENING", [path])
    monkeypatch.setattr(lock, "_FDS", set())
    monkeypatch.setattr(lock, "_HELD", set())
    try:
        lock._close_in_child()  # what the child runs after the fork
        with pytest.raises(OSError):
            os.fstat(fd)
        os.fstat(other)  # any other file stays open
        assert lock._OPENING == []
    finally:
        os.close(other)
        with contextlib.suppress(OSError):
            os.close(fd)


def test_a_child_finds_its_copy_without_dev_fd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where ``/dev/fd`` cannot be listed, every descriptor number up to the
    limit is checked instead."""
    db = tmp_path / "x.db"
    path = str(lock.lock_path(db))
    opened = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    high = os.sysconf("SC_OPEN_MAX") - 1  # the highest descriptor open() can give
    try:
        fd = os.dup2(opened, high)
    except OSError:
        fd = opened
    else:
        os.close(opened)
    listdir = os.listdir

    def no_dev_fd(where: object = ".") -> list[str]:
        if str(where) == "/dev/fd":
            raise OSError(errno.ENOENT, "no /dev/fd")
        return listdir(where)  # type: ignore[arg-type]

    monkeypatch.setattr(lock.os, "listdir", no_dev_fd)
    monkeypatch.setattr(lock, "_FDS", set())
    try:
        assert fd in lock._untracked([path])
    finally:
        os.close(fd)


@pytest.mark.skipif(sys.platform == "win32", reason="a held file cannot be replaced")
def test_a_waiting_scan_follows_a_replaced_lock_file(tmp_path: Path) -> None:
    """The lock file renamed over while a scan waits: the scan locks the file
    now at that name, not the old one nobody will look at again."""
    import fcntl

    db = tmp_path / "x.db"
    path = lock.lock_path(db)
    blocker = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    fcntl.flock(blocker, fcntl.LOCK_EX)
    waiting, inside = threading.Event(), threading.Event()
    got: list[int] = []

    def scan() -> None:
        with lock.held(db, say=lambda _text: waiting.set()):
            got.extend(os.fstat(fd).st_ino for fd in lock._FDS)
            inside.set()

    worker = threading.Thread(target=scan, daemon=True)
    worker.start()
    assert waiting.wait(10)
    replacement = tmp_path / "new.lock"
    replacement.write_text("", encoding="utf-8")
    os.replace(replacement, path)
    os.close(blocker)  # the old file's lock goes; the scan must reopen
    assert inside.wait(10)
    worker.join(10)
    assert got == [path.stat().st_ino]


def test_a_database_named_like_a_lock_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(OSError, match=r"cannot end in \.lock"):
        with lock.held(tmp_path / "x.db.lock"):
            pass


def test_stop_all_kills_the_process_tree_on_windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Windows has no SIGTERM: the fill command's tree goes at once, with
    ``taskkill /T``, so a parser worker busy on a task goes too."""
    seen: list[list[str]] = []

    def taskkill(
        args: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[bytes]:
        seen.append(args)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    class Command:
        pid = 4242
        killed = False

        def poll(self) -> int | None:
            return None if not seen else 1

        def wait(self, timeout: float | None = None) -> int:
            return 1

        def kill(self) -> None:
            self.killed = True

    monkeypatch.setattr(results.sys, "platform", "win32")
    monkeypatch.setattr(results.subprocess, "run", taskkill)
    command = Command()
    err = (tmp_path / "err").open("w+b")
    results._stop_all([(["x"], command, err)])  # type: ignore[list-item]
    assert seen == [["taskkill", "/F", "/T", "/PID", "4242"]]
    assert not command.killed
    assert err.closed


_BUSY_FILL = textwrap.dedent(
    """
    import subprocess, sys, time
    from pathlib import Path

    worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    Path(sys.argv[1]).write_text(str(worker.pid))
    time.sleep(60)
    """
)


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows process tree")
def test_stop_all_kills_a_busy_worker_on_windows(tmp_path: Path) -> None:
    pid_file = tmp_path / "worker.pid"
    err = (tmp_path / "err").open("w+b")
    command = subprocess.Popen([sys.executable, "-c", _BUSY_FILL, str(pid_file)])
    deadline = time.monotonic() + 30
    while not pid_file.exists() or not pid_file.read_text():
        assert time.monotonic() < deadline
        time.sleep(0.05)
    worker = int(pid_file.read_text())
    results._stop_all([(["x"], command, err)])
    assert command.poll() is not None
    deadline = time.monotonic() + 10
    while _windows_alive(worker):
        assert time.monotonic() < deadline, "the fill worker survived"
        time.sleep(0.1)


def _windows_alive(pid: int) -> bool:
    listed = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
        capture_output=True,
        text=True,
        check=False,
    )
    return str(pid) in listed.stdout
