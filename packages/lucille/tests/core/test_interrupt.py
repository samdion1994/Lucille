"""``lucille.core.interrupt``: Ctrl+C, SIGTERM and SIGHUP end a command with
one line and 130 / 128 + the signal, after its clean-ups ran."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from lucille.core import interrupt

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")


def test_ctrl_c_returns_130_with_one_line(capsys: pytest.CaptureFixture[str]) -> None:
    def command() -> int:
        raise KeyboardInterrupt

    assert interrupt.guard(command, "lu scan") == interrupt.INTERRUPTED == 130
    assert capsys.readouterr().err == "lu scan: interrupted\n"


def test_stopped_returns_128_plus_signal(capsys: pytest.CaptureFixture[str]) -> None:
    def command() -> int:
        raise interrupt.Stopped(signal.SIGTERM)

    assert interrupt.guard(command) == 128 + signal.SIGTERM
    assert capsys.readouterr().err == "lu: stopped (SIGTERM)\n"


def test_stopped_is_a_system_exit_with_the_code() -> None:
    stopped = interrupt.Stopped(1)
    assert isinstance(stopped, SystemExit)
    assert stopped.code == 129
    assert interrupt.Stopped(250).name == "signal 250"


def test_other_errors_and_results_pass_through() -> None:
    assert interrupt.guard(lambda: 7) == 7

    def broken() -> int:
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        interrupt.guard(broken)


def test_closed_stderr_is_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class Closed:
        def write(self, _text: str) -> None:
            raise OSError("gone")

    monkeypatch.setattr(sys, "stderr", Closed())

    def command() -> int:
        raise KeyboardInterrupt

    assert interrupt.guard(command) == 130
    monkeypatch.setattr(sys, "stderr", None)
    assert interrupt.guard(command) == 130


@posix_only
def test_install_keeps_an_ignored_signal_ignored() -> None:
    old_term = signal.getsignal(signal.SIGTERM)
    old_hup = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        interrupt.install()
        assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN  # nohup
        assert signal.getsignal(signal.SIGTERM) is interrupt._stop
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGHUP, old_hup)


def test_install_off_the_main_thread_does_nothing() -> None:
    import threading

    signum = interrupt._catchable()[0]
    before = signal.getsignal(signum)
    worker = threading.Thread(target=interrupt.install)
    worker.start()
    worker.join()
    assert signal.getsignal(signum) is before


_CHILD = textwrap.dedent(
    """
    import signal, sys, time
    from pathlib import Path
    from lucille.core import interrupt

    # A parent that ignores SIGINT (a pytest-xdist worker) passes that on, and
    # Python then installs no Ctrl+C handler: put it back as a terminal has it.
    signal.signal(signal.SIGINT, signal.default_int_handler)

    marker = Path(sys.argv[1])

    def command():
        try:
            marker.with_suffix(".ready").write_text("")
            time.sleep(60)
        finally:
            marker.write_text("cleaned up")
        return 0

    sys.exit(interrupt.guard(command, "lu test"))
    """
)


@posix_only
@pytest.mark.parametrize(
    ("signum", "code", "line"),
    # SIGHUP does not exist on Windows: looked up only where it does
    [
        (getattr(signal, name), code, line)
        for name, code, line in (
            ("SIGTERM", 143, "lu test: stopped (SIGTERM)"),
            ("SIGHUP", 129, "lu test: stopped (SIGHUP)"),
            ("SIGINT", 130, "lu test: interrupted"),
        )
        if hasattr(signal, name)
    ],
)
def test_a_signalled_command_runs_its_clean_up(
    tmp_path: Path, signum: int, code: int, line: str
) -> None:
    marker = tmp_path / "marker"
    child = subprocess.Popen(
        [sys.executable, "-c", _CHILD, str(marker)],
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 30
    while not marker.with_suffix(".ready").exists():
        assert time.monotonic() < deadline, "the child never started"
        time.sleep(0.05)
    os.kill(child.pid, signum)
    _, err = child.communicate(timeout=30)
    assert child.returncode == code
    assert err.strip() == line
    assert marker.read_text() == "cleaned up"


@pytest.mark.skipif(not hasattr(signal, "raise_signal"), reason="no raise_signal")
def test_deferred_holds_a_signal_until_the_block_ends() -> None:
    """A signal inside the block is acted on as the block ends, so a step
    such as starting a child and recording it is never cut in two."""

    class Got(Exception):
        pass

    def handler(_signum: int, _frame: object) -> None:
        raise Got

    previous = signal.signal(signal.SIGTERM, handler)
    finished = False
    try:
        with pytest.raises(Got):
            with interrupt.deferred():
                signal.raise_signal(signal.SIGTERM)
                finished = True
        assert finished
        assert signal.getsignal(signal.SIGTERM) is handler
    finally:
        signal.signal(signal.SIGTERM, previous)


def test_deferred_off_the_main_thread_holds_nothing() -> None:
    ran: list[bool] = []

    def body() -> None:
        with interrupt.deferred():
            ran.append(True)

    worker = threading.Thread(target=body)
    worker.start()
    worker.join(10)
    assert ran == [True]
