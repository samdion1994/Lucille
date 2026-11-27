"""``closed_stdout.guard``: the reader of stdout going away ends a command
quietly with 141, including when the error only shows at the final flush
(how a Windows closed pipe appears). A pipe error that is not stdout's
propagates. Runs the same on every OS: the Windows branches are reached by
patching ``sys.platform`` and the pipe probe."""

from __future__ import annotations

import errno
import io
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from zlens.core import closed_stdout


class _Stdout(io.StringIO):
    """A stdout whose flush fails with *error* (or works when it is None)."""

    def __init__(self, error: OSError | None) -> None:
        super().__init__()
        self.error = error

    def flush(self) -> None:
        if self.error is not None:
            raise self.error

    def fileno(self) -> int:
        return 99


@pytest.fixture
def dup2_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """Stdout is pointed at the null device: recorded, not done."""
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "dup2", lambda src, dst: calls.append((src, dst)))
    return calls


def _stdout(monkeypatch: pytest.MonkeyPatch, error: OSError | None) -> None:
    monkeypatch.setattr(closed_stdout.sys, "stdout", _Stdout(error))


def _stdout_reader(monkeypatch: pytest.MonkeyPatch, *, gone: bool) -> list[int]:
    """The stdout probe answers *gone*; returns the fds it was asked about."""
    asked: list[int] = []

    def probe(fd: int) -> bool:
        asked.append(fd)
        return gone

    monkeypatch.setattr(closed_stdout, "_pipe_closed", probe)
    return asked


def _raise(exc: BaseException) -> Callable[[], Any]:
    def call() -> Any:
        raise exc

    return call


BROKEN = BrokenPipeError(errno.EPIPE, "Broken pipe")
EINVAL = OSError(errno.EINVAL, "Invalid argument")


@pytest.fixture
def pipe() -> Iterator[tuple[int, int]]:
    read_end, write_end = os.pipe()
    yield read_end, write_end
    for fd in (read_end, write_end):
        try:
            os.close(fd)
        except OSError:
            pass


# -- the guard's own flush: stdout's by construction --------------------------


def test_a_closed_pipe_at_the_final_flush_exits_141(
    monkeypatch: pytest.MonkeyPatch, dup2_calls: list[tuple[int, int]]
) -> None:
    _stdout(monkeypatch, BROKEN)
    with pytest.raises(SystemExit) as stop:
        closed_stdout.guard(lambda: None)
    assert stop.value.code == closed_stdout.READER_GONE == 141
    assert 99 in [dst for _, dst in dup2_calls]


def test_a_windows_einval_at_the_final_flush_exits_141(
    monkeypatch: pytest.MonkeyPatch, dup2_calls: list[tuple[int, int]]
) -> None:
    monkeypatch.setattr(closed_stdout.sys, "platform", "win32")
    _stdout(monkeypatch, EINVAL)
    asked = _stdout_reader(monkeypatch, gone=False)
    with pytest.raises(SystemExit) as stop:
        closed_stdout.guard(lambda: None)
    assert stop.value.code == 141
    assert 99 in [dst for _, dst in dup2_calls]
    assert asked == []  # the flush is stdout's own: no probe needed


def test_the_flush_covers_a_call_that_exits(
    monkeypatch: pytest.MonkeyPatch, dup2_calls: list[tuple[int, int]]
) -> None:
    _stdout(monkeypatch, BROKEN)
    with pytest.raises(SystemExit) as stop:
        closed_stdout.guard(_raise(SystemExit(3)))
    assert stop.value.code == 141


class _WriteFails(_Stdout):
    """A stdout whose write fails with *error* (argparse's help path)."""

    def write(self, text: str) -> int:
        if self.error is not None:
            raise self.error
        return super().write(text)

    def flush(self) -> None:
        return None


def _help_then_exit_0() -> None:
    import argparse

    argparse.ArgumentParser(prog="x").print_help()
    raise SystemExit(0)


def test_a_closed_pipe_at_the_help_write_exits_141(
    monkeypatch: pytest.MonkeyPatch, dup2_calls: list[tuple[int, int]]
) -> None:
    # #29: argparse's _print_message swallows the write's error, then exit 0.
    monkeypatch.setattr(closed_stdout.sys, "stdout", _WriteFails(BROKEN))
    with pytest.raises(SystemExit) as stop:
        closed_stdout.guard(_help_then_exit_0)
    assert stop.value.code == 141


def test_another_help_write_error_is_still_swallowed(
    monkeypatch: pytest.MonkeyPatch, dup2_calls: list[tuple[int, int]]
) -> None:
    import argparse

    full = OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(closed_stdout.sys, "stdout", _WriteFails(full))
    original = argparse.ArgumentParser._print_message
    with pytest.raises(SystemExit) as stop:
        closed_stdout.guard(_help_then_exit_0)
    assert stop.value.code == 0
    assert argparse.ArgumentParser._print_message is original  # restored


def test_a_plain_exit_0_is_not_probed(
    monkeypatch: pytest.MonkeyPatch, dup2_calls: list[tuple[int, int]]
) -> None:
    # A command that wrote everything and exits 0 stays 0, reader or not.
    _stdout(monkeypatch, None)
    asked = _stdout_reader(monkeypatch, gone=True)
    with pytest.raises(SystemExit) as stop:
        closed_stdout.guard(_raise(SystemExit(0)))
    assert stop.value.code == 0
    assert asked == []


def test_einval_at_the_flush_on_linux_is_not_a_closed_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(closed_stdout.sys, "platform", "linux")
    _stdout(monkeypatch, EINVAL)
    with pytest.raises(OSError) as raised:
        closed_stdout.guard(lambda: None)
    assert raised.value is EINVAL


def test_another_flush_error_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    full = OSError(errno.ENOSPC, "No space left on device")
    _stdout(monkeypatch, full)
    with pytest.raises(OSError) as raised:
        closed_stdout.guard(lambda: None)
    assert raised.value is full


# -- an error inside the call: only when stdout's reader is gone --------------


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_a_pipe_error_inside_the_call_exits_141_when_stdout_is_gone(
    monkeypatch: pytest.MonkeyPatch,
    dup2_calls: list[tuple[int, int]],
    platform: str,
) -> None:
    monkeypatch.setattr(closed_stdout.sys, "platform", platform)
    _stdout(monkeypatch, None)
    asked = _stdout_reader(monkeypatch, gone=True)
    with pytest.raises(SystemExit) as stop:
        closed_stdout.guard(_raise(BROKEN))
    assert stop.value.code == 141
    assert asked == [99]


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_a_pipe_error_from_another_pipe_propagates_while_stdout_is_read(
    monkeypatch: pytest.MonkeyPatch,
    dup2_calls: list[tuple[int, int]],
    platform: str,
) -> None:
    # A child process's stdin closing early (zlens mock) must not look like
    # `| head`: the error is shown, not turned into a quiet 141.
    monkeypatch.setattr(closed_stdout.sys, "platform", platform)
    _stdout(monkeypatch, None)
    _stdout_reader(monkeypatch, gone=False)
    with pytest.raises(BrokenPipeError):
        closed_stdout.guard(_raise(BROKEN))
    assert 99 not in [dst for _, dst in dup2_calls]


def test_a_windows_einval_inside_the_call(
    monkeypatch: pytest.MonkeyPatch, dup2_calls: list[tuple[int, int]]
) -> None:
    # Windows reports a closed pipe as EINVAL, but so do unrelated calls
    # (datetime.fromtimestamp(-1e12), a write to some other closed pipe).
    monkeypatch.setattr(closed_stdout.sys, "platform", "win32")
    _stdout(monkeypatch, None)
    _stdout_reader(monkeypatch, gone=False)
    with pytest.raises(OSError) as raised:
        closed_stdout.guard(_raise(EINVAL))
    assert raised.value is EINVAL
    _stdout_reader(monkeypatch, gone=True)
    with pytest.raises(SystemExit) as stop:
        closed_stdout.guard(_raise(EINVAL))
    assert stop.value.code == 141


def test_which_errors_are_pipe_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    _stdout(monkeypatch, None)
    _stdout_reader(monkeypatch, gone=True)
    went_away = closed_stdout.reader_went_away
    assert went_away(BROKEN)
    monkeypatch.setattr(closed_stdout.sys, "platform", "linux")
    assert not went_away(EINVAL)
    monkeypatch.setattr(closed_stdout.sys, "platform", "win32")
    assert went_away(EINVAL)
    assert not went_away(OSError(errno.ENOENT, "gone"))
    assert not went_away(OSError(errno.EINVAL, "bad", "a:b.cbl"))  # a path's


def test_no_stdout_fd_means_not_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _stdout_reader(monkeypatch, gone=True)
    for stdout in (None, object(), io.StringIO()):  # no fileno / unsupported
        monkeypatch.setattr(closed_stdout.sys, "stdout", stdout)
        assert not closed_stdout.reader_went_away(BROKEN)
    assert asked == []


# -- the stdout probe -----------------------------------------------------------


def test_the_probe_on_real_pipes(pipe: tuple[int, int], tmp_path: Path) -> None:
    # Real OS pipes, on whichever OS runs this: NtQueryInformationFile on
    # Windows, poll() on POSIX.
    read_end, write_end = pipe
    assert closed_stdout._pipe_closed(write_end) is False
    os.close(read_end)
    assert closed_stdout._pipe_closed(write_end) is True
    with open(tmp_path / "out.txt", "wb") as regular:
        assert closed_stdout._pipe_closed(regular.fileno()) is False
    assert closed_stdout._pipe_closed(10_000) is None  # not open: fstat fails


@pytest.mark.parametrize(
    ("platform", "probe"),
    [("win32", "_windows_pipe_closed"), ("linux", "_posix_pipe_closed")],
)
def test_the_probe_asks_the_os_only_about_pipes(
    monkeypatch: pytest.MonkeyPatch,
    pipe: tuple[int, int],
    tmp_path: Path,
    platform: str,
    probe: str,
) -> None:
    monkeypatch.setattr(closed_stdout.sys, "platform", platform)
    asked: list[int] = []
    monkeypatch.setattr(closed_stdout, probe, lambda fd: asked.append(fd) or True)
    _, write_end = pipe
    assert closed_stdout._pipe_closed(write_end)
    with open(tmp_path / "out.txt", "wb") as regular:
        assert not closed_stdout._pipe_closed(regular.fileno())
    assert asked == [write_end]


def test_a_failing_os_probe_means_not_gone(
    monkeypatch: pytest.MonkeyPatch, pipe: tuple[int, int]
) -> None:
    # On a non-Windows host the Windows probe cannot import msvcrt; on any
    # host a probe that raises is "unknown", which never swallows an error.
    monkeypatch.setattr(closed_stdout.sys, "platform", "win32")

    def no_msvcrt(fd: int) -> bool:
        raise ImportError("msvcrt")

    monkeypatch.setattr(closed_stdout, "_windows_pipe_closed", no_msvcrt)
    assert closed_stdout._pipe_closed(pipe[1]) is None


def test_importing_the_module_does_not_import_ctypes() -> None:
    # ctypes costs tens of milliseconds at every CLI start, and a Python
    # built without _ctypes would make every command fail on import.
    script = (
        "import sys\nimport zlens.core.closed_stdout\nprint('ctypes' in sys.modules)\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=120
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "False"


@pytest.fixture
def no_ctypes(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """``import ctypes`` raises ImportError, as on a Python without _ctypes."""
    closed_stdout._nt_query_information_file.cache_clear()
    monkeypatch.setitem(sys.modules, "ctypes", None)
    yield
    closed_stdout._nt_query_information_file.cache_clear()


@pytest.mark.usefixtures("no_ctypes")
def test_without_ctypes_the_windows_probe_cannot_tell(
    monkeypatch: pytest.MonkeyPatch,
    pipe: tuple[int, int],
) -> None:
    read_end, write_end = pipe
    os.close(read_end)  # gone, but the probe has no way to know
    assert closed_stdout._windows_pipe_closed(write_end) is None
    monkeypatch.setattr(closed_stdout.sys, "platform", "win32")
    assert closed_stdout._pipe_closed(write_end) is None
    # Unknown is not gone: the pipe error inside the command is shown.
    out = _Stdout(None)
    monkeypatch.setattr(out, "fileno", lambda: write_end)
    monkeypatch.setattr(closed_stdout.sys, "stdout", out)
    assert not closed_stdout.reader_went_away(EINVAL)
    with pytest.raises(OSError) as raised:
        closed_stdout.guard(_raise(EINVAL))
    assert raised.value is EINVAL


@pytest.mark.skipif(sys.platform != "win32", reason="NtQueryInformationFile")
def test_the_windows_probe_cannot_tell_on_a_non_pipe(tmp_path: Path) -> None:
    # NtQueryInformationFile refuses pipe information for a file: a nonzero
    # NTSTATUS is "unknown", not "alive" and not "gone".
    with open(tmp_path / "out.txt", "wb") as regular:
        assert closed_stdout._windows_pipe_closed(regular.fileno()) is None


def test_posix_probe_without_poll(
    monkeypatch: pytest.MonkeyPatch, pipe: tuple[int, int]
) -> None:
    import select

    monkeypatch.delattr(select, "poll", raising=False)
    assert closed_stdout._posix_pipe_closed(pipe[1]) is None


# -- stdout missing or left alone --------------------------------------------


def test_a_stdout_the_command_closed_is_left_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = io.StringIO()
    monkeypatch.setattr(closed_stdout.sys, "stdout", out)

    def close() -> int:
        out.close()  # as the mcp server does with the stdout it replaces
        return 5

    assert closed_stdout.guard(close) == 5


@pytest.mark.parametrize("stdout", [None, object()])
def test_no_stdout_is_nothing_to_guard(
    monkeypatch: pytest.MonkeyPatch, stdout: object
) -> None:
    # pythonw or a service: sys.stdout is None (or a stand-in with no flush).
    monkeypatch.setattr(closed_stdout.sys, "stdout", stdout)
    assert closed_stdout.guard(lambda: 4) == 4
    with pytest.raises(SystemExit) as stop:
        closed_stdout.guard(_raise(SystemExit(0)))
    assert stop.value.code == 0


def test_other_errors_and_exits_pass_through(
    monkeypatch: pytest.MonkeyPatch, dup2_calls: list[tuple[int, int]]
) -> None:
    _stdout(monkeypatch, None)
    assert closed_stdout.guard(lambda: 7) == 7
    with pytest.raises(FileNotFoundError):
        closed_stdout.guard(_raise(FileNotFoundError(errno.ENOENT, "gone", "x.cbl")))
    with pytest.raises(SystemExit) as stop:
        closed_stdout.guard(_raise(SystemExit(3)))
    assert stop.value.code == 3
    assert 99 not in [dst for _, dst in dup2_calls]


class _FakeQuery:
    """``NtQueryInformationFile``: writes *state* into the pipe state field
    and returns *status*."""

    def __init__(self, status: int, state: int) -> None:
        self.status = status
        self.state = state
        self.handles: list[int] = []

    def __call__(
        self, handle: int, status_block: Any, info: Any, size: int, cls: int
    ) -> int:
        self.handles.append(handle)
        assert cls == closed_stdout._FILE_PIPE_LOCAL_INFORMATION
        info._obj[closed_stdout._PIPE_STATE_FIELD] = self.state
        return self.status


@pytest.fixture
def fake_windows(monkeypatch: pytest.MonkeyPatch) -> Callable[[_FakeQuery], None]:
    """The Windows probe's two OS calls, faked so it runs on any OS."""

    def install(query: _FakeQuery) -> None:
        monkeypatch.setattr(closed_stdout, "_nt_query_information_file", lambda: query)
        msvcrt = type(sys)("msvcrt")
        msvcrt.get_osfhandle = lambda fd: fd + 1000  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "msvcrt", msvcrt)

    return install


@pytest.mark.parametrize(
    ("state", "gone"), [(1, True), (4, True), (3, False), (2, False)]
)
def test_the_windows_probe_reads_the_pipe_state(
    fake_windows: Callable[[_FakeQuery], None], state: int, gone: bool
) -> None:
    query = _FakeQuery(status=0, state=state)
    fake_windows(query)
    assert closed_stdout._windows_pipe_closed(7) is gone
    assert query.handles == [1007]


def test_a_failed_windows_query_cannot_tell(
    fake_windows: Callable[[_FakeQuery], None],
) -> None:
    fake_windows(_FakeQuery(status=-1073741790, state=1))  # ACCESS_DENIED
    assert closed_stdout._windows_pipe_closed(7) is None


def test_the_ntdll_prototype_is_declared(monkeypatch: pytest.MonkeyPatch) -> None:
    import ctypes

    class _Function:
        argtypes: tuple[Any, ...] = ()
        restype: Any = None

    loaded: list[str] = []

    def win_dll(name: str) -> Any:
        loaded.append(name)
        return type("Dll", (), {"NtQueryInformationFile": _Function()})()

    monkeypatch.setattr(ctypes, "WinDLL", win_dll, raising=False)
    closed_stdout._nt_query_information_file.cache_clear()
    try:
        query = closed_stdout._nt_query_information_file()
    finally:
        closed_stdout._nt_query_information_file.cache_clear()
    assert loaded == ["ntdll"]
    assert len(query.argtypes) == 5
    assert query.restype is ctypes.c_long


def test_an_empty_help_message_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import argparse

    out = _WriteFails(BrokenPipeError(errno.EPIPE, "gone"))
    monkeypatch.setattr(sys, "stdout", out)
    with closed_stdout._argparse_reports_a_closed_stdout():
        argparse.ArgumentParser()._print_message("", sys.stdout)


def test_a_help_target_without_write_is_ignored() -> None:
    import argparse

    with closed_stdout._argparse_reports_a_closed_stdout():
        argparse.ArgumentParser()._print_message("text", object())


def test_exiting_quietly_survives_a_stdout_without_a_descriptor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "stdout", io.StringIO())  # fileno() raises
    with pytest.raises(SystemExit) as exit_info:
        closed_stdout._exit_quietly()
    assert exit_info.value.code == closed_stdout.READER_GONE
