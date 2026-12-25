"""Ctrl+C or SIGTERM during `lu mock` kills the compiler / test binary it
started: they run in their own session, which the terminal's Ctrl+C never
reaches, so they used to keep running after lu mock was gone."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")

_CHILD = textwrap.dedent(
    """
    import os, sys
    from pathlib import Path
    from lucille.core import interrupt
    from lucille.mock.runtime import _proc

    # A parent that ignores SIGINT (a pytest-xdist worker) passes that on:
    # put back the Ctrl+C handler a terminal gives Python.
    import signal
    signal.signal(signal.SIGINT, signal.default_int_handler)

    _proc.install_termination_handler()
    runner = sys.argv[1]
    cmd = [sys.executable, "-c",
           "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid()));"
           " time.sleep(120)", sys.argv[2]]
    env = dict(os.environ)

    def command():
        if runner == "run":
            _proc._run(cmd, cwd=Path("."), env=env, timeout=600, text=True)
        elif runner == "broker":
            from lucille.mock.runtime.broker import (
                RouterBrokerHandler,
                run_brokered_process,
            )

            run_brokered_process(
                cmd,
                cwd=Path("."),
                env=env,
                handler=RouterBrokerHandler(),
                timeout_seconds=600,
            )
        else:
            _proc._run_capped(cmd, cwd=Path("."), env=env, timeout=600)
        return 0

    sys.exit(interrupt.guard(command, "lu mock"))
    """
)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # a zombie is gone for our purpose; so is one reaped since the kill above
    try:
        state = Path(f"/proc/{pid}/stat").read_text().split()[2]
    except (FileNotFoundError, ProcessLookupError):
        # gone between the kill and the read (the read itself can fail with
        # ESRCH when the process is reaped while /proc is read)
        return False
    return state != "Z"


@pytest.mark.parametrize("runner", ["run", "binary", "broker"])
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_the_child_dies_with_lu_mock(tmp_path: Path, runner: str, signum: int) -> None:
    pid_file = tmp_path / "pid"
    parent = subprocess.Popen(
        [sys.executable, "-c", _CHILD, runner, str(pid_file)],
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 30
    while not pid_file.exists() or not pid_file.read_text():
        assert parent.poll() is None, parent.communicate()[1]
        assert time.monotonic() < deadline, "the child never started"
        time.sleep(0.05)
    child = int(pid_file.read_text())
    os.kill(parent.pid, signum)
    parent.communicate(timeout=30)
    assert parent.returncode == 128 + signum
    deadline = time.monotonic() + 10
    while _alive(child) and time.monotonic() < deadline:
        time.sleep(0.05)
    try:
        assert not _alive(child), "the test binary outlived lu mock"
    finally:
        if _alive(child):
            os.kill(child, signal.SIGKILL)
