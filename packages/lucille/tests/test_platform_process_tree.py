"""``tests._platform.run_with_stdout_closed`` kills the whole process tree:
a descendant still holding stderr after the child exits, and a tree kill
that fails, on every OS."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from tests import _platform
from tests._platform import STDERR_READER, gone_within, run_with_stdout_closed


def _readers() -> set[threading.Thread]:
    return {t for t in threading.enumerate() if t.name == STDERR_READER}


def test_a_grandchild_holding_stderr_after_the_child_exits_is_killed(
    tmp_path: Path,
) -> None:
    # The child starts a grandchild that inherits its stderr, then exits at
    # once. On Windows the child is gone before the drain timeout, so a kill
    # anchored on its PID (taskkill /T) cannot find the grandchild.
    pid_file = tmp_path / "grandchild.pid"
    script = (
        "import subprocess, sys\n"
        "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(g.pid))\n"
    )
    # A reader another test leaked (its holder escaped the tree) is not ours.
    earlier_readers = _readers()
    started = time.monotonic()
    with pytest.raises(pytest.fail.Exception) as failed:
        run_with_stdout_closed(
            [sys.executable, "-c", script], timeout=60, drain_timeout=3
        )
    grandchild = int(pid_file.read_text())
    message = str(failed.value)
    assert "but its stderr was still open 3 s later" in message
    assert "The process tree was killed, which closed it." in message
    if sys.platform == "win32":
        assert str(grandchild) in message  # the job lists who still ran
    assert gone_within(grandchild, 10)
    assert not _readers() - earlier_readers  # our reader saw EOF and ended
    assert time.monotonic() - started < 30


def test_a_failing_tree_kill_still_reaps_and_keeps_the_original_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # macOS answers killpg on a group of zombies with EPERM; any OSError from
    # the tree kill must neither skip the reap nor replace TimeoutExpired.
    trees: list[_platform._Tree] = []

    def refuse(self: _platform._Tree) -> None:
        trees.append(self)
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(_platform._Tree, "_signal", refuse)
    with pytest.raises(subprocess.TimeoutExpired):
        run_with_stdout_closed(
            [sys.executable, "-c", "import time; time.sleep(60)"], timeout=1
        )
    (tree,) = trees
    assert tree.proc.returncode is not None  # killed and reaped regardless


@pytest.mark.skipif(sys.platform != "win32", reason="Job objects are Windows'")
def test_the_job_lists_every_pid_even_past_its_first_buffer(tmp_path: Path) -> None:
    # Room for one PID: the query fails with ERROR_MORE_DATA and must retry
    # with a buffer the size the job reported, not give up with [].
    pid_file = tmp_path / "grandchild.pid"
    script = (
        "import subprocess, sys, time\n"
        "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(g.pid))\n"
        "time.sleep(60)\n"
    )
    tree = _platform._Tree([sys.executable, "-c", script], None)
    try:
        deadline = time.monotonic() + 30
        while not pid_file.exists() or not pid_file.read_text():
            assert time.monotonic() < deadline, "the grandchild never started"
            time.sleep(0.05)
        grandchild = int(pid_file.read_text())
        assert tree._job is not None
        pids = _platform._win_job_pids(tree._job, room=1)
        assert {tree.proc.pid, grandchild} <= set(pids)
    finally:
        tree.kill()
        tree.close()
        for pipe in (tree.proc.stdout, tree.proc.stderr):
            if pipe is not None:
                pipe.close()
    assert gone_within(grandchild, 10)
