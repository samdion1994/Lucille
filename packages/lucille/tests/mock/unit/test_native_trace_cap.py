"""A native traced run caps its trace as it is written (#559).

GnuCOBOL writes `COB_TRACE_FILE` a line at a time, about 47 MB a second for
a case that loops until its timeout, and the host reads back only
`TRACE_BYTE_CAP` bytes. The native toolchain wrote it uncapped. Now, as in
the Docker toolchain (#517), `TRACE_BYTE_CAP + 1` bytes are kept, so
`read_trace` sees the cut (`traceCut`, #520): on POSIX through a FIFO whose
reader drains the rest while the run goes on, on Windows by cutting the file
back after the run (the binary is stopped only at a 2 GiB disk-safety
limit). Either way every case still reports.

The binaries here are stubs that write their "trace" as fast as they can.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from lucille.mock.report.trace import read_trace
from lucille.mock.runtime import _proc, native_toolchain
from lucille.mock.runtime._trace_fifo import CappedTraceFifo

posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX FIFOs")

CAP = 10_000

#: Writes argv[1] bytes of trace lines to argv[2] (or $COB_TRACE_FILE) --
#: forever when argv[1] is -1 -- then prints a line and exits 3.
WRITER = """\
import os, sys
total = int(sys.argv[1])
target = sys.argv[2] if len(sys.argv) > 2 else os.environ["COB_TRACE_FILE"]
line = b"Program-Id: STUB     | Paragraph: LOOP-PARA        |     7\\n"
written = 0
if total:
    with open(target, "wb") as out:
        while total < 0 or written < total:
            out.write(line)
            written += len(line)
print("__LUCILLE__ STUB DONE", flush=True)
sys.exit(3)
"""


@pytest.fixture
def writer(tmp_path: Path) -> Path:
    script = tmp_path / "writer.py"
    script.write_text(WRITER)
    return script


def _stub_binary(tmp_path: Path, writer: Path, total: int) -> Path:
    """A "test binary": a shell script running the writer."""
    binary = tmp_path / "STUB"
    binary.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{writer}" {total}\n')
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    return binary


@pytest.fixture
def native(monkeypatch, tmp_path: Path):
    """run_binary with no GnuCOBOL tree, and a small cap."""
    monkeypatch.setattr(native_toolchain, "_require_home", lambda: tmp_path)
    monkeypatch.setattr(
        native_toolchain, "_env", lambda _home, extra: {**os.environ, **extra}
    )
    monkeypatch.setattr(native_toolchain, "TRACE_BYTE_CAP", CAP)


# -- the FIFO reader ---------------------------------------------------------


@posix
def test_the_fifo_keeps_the_head_and_drains_the_rest(tmp_path: Path, writer) -> None:
    path = tmp_path / "RUN.trace"
    with CappedTraceFifo(path, 1000) as fifo:
        done = subprocess.run(
            [sys.executable, str(writer), str(5_000_000), fifo],
            capture_output=True,
            timeout=60,
            check=False,
        )
    # The writer was never cut off (SIGPIPE): it wrote everything and exited.
    assert done.returncode == 3, done.stderr
    data = path.read_bytes()
    assert len(data) == 1000
    assert data.startswith(b"Program-Id: STUB")
    assert not Path(fifo).exists()


@posix
def test_the_fifo_counts_what_it_dropped(tmp_path: Path, writer) -> None:
    capped = CappedTraceFifo(tmp_path / "RUN.trace", 1000)
    with capped as fifo:
        subprocess.run(
            [sys.executable, str(writer), str(100_000), fifo], timeout=60, check=False
        )
    assert capped.kept == 1000
    assert capped.kept + capped.dropped >= 100_000


@posix
def test_a_run_that_traces_nothing_leaves_no_file(tmp_path: Path) -> None:
    path = tmp_path / "RUN.trace"
    with CappedTraceFifo(path, 1000) as fifo:
        assert Path(fifo).exists()
    assert not path.exists()
    assert not Path(fifo).exists()


# -- run_binary on POSIX: the FIFO -------------------------------------------


@posix
def test_a_long_trace_keeps_the_cap_and_the_exit_status(
    native, tmp_path: Path, writer
) -> None:
    trace = tmp_path / "STUB.trace"
    binary = _stub_binary(tmp_path, writer, 2_000_000)
    result = native_toolchain.run_binary(binary, timeout_seconds=60, trace_path=trace)
    assert result.exit_code == 3, result.stderr
    assert "__LUCILLE__ STUB DONE" in result.stdout
    assert "stopped there" not in result.stderr
    assert trace.stat().st_size == CAP + 1
    assert read_trace(trace, cap=CAP).cut
    assert list(tmp_path.glob("*.fifo")) == []


@posix
def test_a_short_trace_is_kept_whole(native, tmp_path: Path, writer) -> None:
    trace = tmp_path / "STUB.trace"
    binary = _stub_binary(tmp_path, writer, 5_000)
    result = native_toolchain.run_binary(binary, timeout_seconds=60, trace_path=trace)
    assert result.exit_code == 3, result.stderr
    assert 5_000 <= trace.stat().st_size <= CAP
    assert not read_trace(trace, cap=CAP).cut


@posix
def test_a_looping_trace_times_out_with_its_head(
    native, tmp_path: Path, writer
) -> None:
    trace = tmp_path / "STUB.trace"
    binary = _stub_binary(tmp_path, writer, -1)
    started = time.monotonic()
    result = native_toolchain.run_binary(binary, timeout_seconds=2, trace_path=trace)
    assert result.exit_code == 124, result.stderr
    assert time.monotonic() - started < 20
    assert trace.stat().st_size == CAP + 1
    assert trace.read_bytes().startswith(b"Program-Id: STUB")


# -- the FIFO reader's failures ----------------------------------------------


@posix
def test_a_head_that_cannot_be_written_is_named_and_the_rest_drained(
    tmp_path: Path, writer
) -> None:
    path = tmp_path / "RUN.trace"
    path.mkdir()  # opening it to write fails
    capped = CappedTraceFifo(path, 1000)
    with capped as fifo:
        done = subprocess.run(
            [sys.executable, str(writer), str(500_000), fifo], timeout=60, check=False
        )
    assert done.returncode == 3  # drained to the end all the same
    assert capped.error is not None
    assert capped.error.startswith(f"could not write the trace to {path}")
    assert capped.dropped >= 500_000


@posix
def test_a_reader_that_fails_closes_the_pipe_rather_than_block_the_binary(
    monkeypatch, tmp_path: Path, writer
) -> None:
    """The reader fails on the binary's first bytes: the binary meets a
    closed pipe at once instead of filling one until a timeout."""

    def broken(self, chunk: bytes) -> None:
        raise RuntimeError("lost")

    monkeypatch.setattr(CappedTraceFifo, "_keep", broken)
    capped = CappedTraceFifo(tmp_path / "RUN.trace", 1000)
    started = time.monotonic()
    with capped as fifo:
        done = subprocess.run(
            [sys.executable, str(writer), "-1", fifo],
            capture_output=True,
            timeout=60,
            check=False,
        )
    assert done.returncode not in (0, 3)
    assert b"BrokenPipeError" in done.stderr
    assert time.monotonic() - started < 30
    assert capped.error == (
        "the trace reader stopped (RuntimeError: lost) and closed the trace pipe"
    )
    assert not Path(fifo).exists()


@posix
def test_a_reader_that_fails_before_the_binary_opens_the_fifo_blocks_no_open(
    monkeypatch, tmp_path: Path, writer
) -> None:
    """With the FIFO removed, the binary's open makes a plain file instead
    of waiting for a reader that is gone; exit removes it."""
    monkeypatch.setattr(
        CappedTraceFifo, "_drain", lambda self: (_ for _ in ()).throw(OSError("EIO"))
    )
    capped = CappedTraceFifo(tmp_path / "RUN.trace", 1000)
    with capped as fifo:
        capped._thread.join(5)
        assert not Path(fifo).exists()
        done = subprocess.run(
            [sys.executable, str(writer), "5000", fifo], timeout=60, check=False
        )
    assert done.returncode == 3
    assert (
        capped.error
        == "the trace reader stopped (OSError: EIO) and closed the trace pipe"
    )
    assert not Path(fifo).exists()
    assert not capped.path.exists()


@posix
def test_run_binary_names_a_trace_it_could_not_keep(
    native, tmp_path: Path, writer
) -> None:
    trace = tmp_path / "STUB.trace"
    trace.mkdir()
    binary = _stub_binary(tmp_path, writer, 100_000)
    result = native_toolchain.run_binary(binary, timeout_seconds=60, trace_path=trace)
    assert result.exit_code == 3
    assert f"lucille mock: could not write the trace to {trace}" in result.stderr
    assert result.stderr.endswith("; the trace kept may be incomplete\n")


# -- the file-size watch (Windows, or no FIFO) -------------------------------


def test_the_file_cap_stops_the_binary(tmp_path: Path, writer) -> None:
    trace = tmp_path / "RUN.trace"
    started = time.monotonic()
    with pytest.raises(_proc.FileCapReached) as caught:
        _proc._run_capped(
            [sys.executable, str(writer), "-1", str(trace)],
            cwd=tmp_path,
            env=dict(os.environ),
            timeout=60,
            file_cap=(trace, 100_000),
        )
    assert time.monotonic() - started < 30
    assert caught.value.returncode != 0
    assert trace.stat().st_size >= 100_000


def test_the_file_cap_lets_a_short_file_through(tmp_path: Path, writer) -> None:
    trace = tmp_path / "RUN.trace"
    code, stdout, _, _ = _proc._run_capped(
        [sys.executable, str(writer), "5000", str(trace)],
        cwd=tmp_path,
        env=dict(os.environ),
        timeout=60,
        file_cap=(trace, 100_000),
    )
    assert code == 3
    assert b"__LUCILLE__ STUB DONE" in stdout
    assert 5_000 <= trace.stat().st_size < 100_000


def test_the_file_cap_still_times_out(tmp_path: Path) -> None:
    trace = tmp_path / "RUN.trace"
    with pytest.raises(subprocess.TimeoutExpired):
        _proc._run_capped(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=tmp_path,
            env=dict(os.environ),
            timeout=1,
            file_cap=(trace, 100_000),
        )


@pytest.fixture(params=["windows", "no fifo"])
def no_fifo(request, monkeypatch) -> None:
    """run_binary where no FIFO can be made: Windows, or a file system
    without them."""
    if request.param == "windows":
        monkeypatch.setattr(native_toolchain, "_TRACE_FIFO", False)
    else:

        def refuse(*_args, **_kwargs):
            raise OSError("Operation not permitted")

        monkeypatch.setattr(os, "mkfifo", refuse)


@posix
def test_without_a_fifo_a_long_trace_still_runs_to_the_end(
    native, no_fifo, tmp_path: Path, writer
) -> None:
    """The run's outcome is the one POSIX and the container give: every
    case reports, and only the trace is cut, after the run."""
    trace = tmp_path / "STUB.trace"
    binary = _stub_binary(tmp_path, writer, 2_000_000)
    result = native_toolchain.run_binary(binary, timeout_seconds=60, trace_path=trace)
    assert result.exit_code == 3, result.stderr
    assert "__LUCILLE__ STUB DONE" in result.stdout
    assert "stopped there" not in result.stderr
    assert trace.stat().st_size == CAP + 1
    assert read_trace(trace, cap=CAP).cut


@posix
def test_without_a_fifo_a_looping_trace_times_out_cut_back(
    native, no_fifo, tmp_path: Path, writer
) -> None:
    trace = tmp_path / "STUB.trace"
    binary = _stub_binary(tmp_path, writer, -1)
    result = native_toolchain.run_binary(binary, timeout_seconds=2, trace_path=trace)
    assert result.exit_code == 124, result.stderr
    assert trace.stat().st_size == CAP + 1


@posix
def test_without_a_fifo_the_binary_is_stopped_at_the_disk_limit(
    native, no_fifo, monkeypatch, tmp_path: Path, writer
) -> None:
    monkeypatch.setattr(native_toolchain, "TRACE_DISK_LIMIT", 2_000_000)
    trace = tmp_path / "STUB.trace"
    binary = _stub_binary(tmp_path, writer, -1)
    result = native_toolchain.run_binary(binary, timeout_seconds=60, trace_path=trace)
    assert result.exit_code == 137  # killed, read like a shell exit
    assert "GiB on disk, so the binary was stopped there" in result.stderr
    assert trace.stat().st_size == CAP + 1
    assert read_trace(trace, cap=CAP).cut


def test_run_binary_watches_the_trace_for_the_disk_limit(
    native, monkeypatch, tmp_path: Path
) -> None:
    """Every platform: the file cap run_binary asks for, the cut back once
    the run is over, and what it makes of `FileCapReached`."""
    monkeypatch.setattr(native_toolchain, "_TRACE_FIFO", False)
    seen = {}

    def capped(cmd, *, cwd, env, timeout, file_cap):
        seen.update(env=env, file_cap=file_cap)
        file_cap[0].write_bytes(b"x" * (CAP * 3))
        raise _proc.FileCapReached(1, b"__LUCILLE__ CASE 001 START\n", b"oops\n", 0)

    monkeypatch.setattr(native_toolchain, "_run_capped", capped)
    trace = tmp_path / "STUB.trace"
    result = native_toolchain.run_binary(tmp_path / "STUB", trace_path=trace)
    assert seen["env"]["COB_TRACE_FILE"] == str(trace)
    assert seen["file_cap"] == (trace, native_toolchain.TRACE_DISK_LIMIT)
    assert native_toolchain.TRACE_DISK_LIMIT == 2 * 1024**3
    assert trace.stat().st_size == CAP + 1
    assert result.exit_code == 1
    assert result.stdout == "__LUCILLE__ CASE 001 START\n"
    assert result.stderr.startswith("oops\n")
    assert "2 GiB on disk, so the binary was stopped there" in result.stderr
    assert "Windows" not in result.stderr


def test_without_a_fifo_a_trace_under_the_cap_is_left_whole(
    native, monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(native_toolchain, "_TRACE_FIFO", False)

    def run(cmd, *, cwd, env, timeout, file_cap):
        file_cap[0].write_bytes(b"y" * CAP)
        return 0, b"", b"", 0

    monkeypatch.setattr(native_toolchain, "_run_capped", run)
    trace = tmp_path / "STUB.trace"
    assert native_toolchain.run_binary(tmp_path / "STUB", trace_path=trace).stderr == ""
    assert trace.read_bytes() == b"y" * CAP


def test_an_untraced_run_has_no_cap(native, monkeypatch, tmp_path: Path) -> None:
    seen = {}

    def run(cmd, *, cwd, env, timeout, file_cap):
        seen.update(env=env, file_cap=file_cap)
        return 0, b"", b"", 0

    monkeypatch.setattr(native_toolchain, "_run_capped", run)
    assert native_toolchain.run_binary(tmp_path / "STUB").exit_code == 0
    assert seen["file_cap"] is None
    assert "COB_TRACE_FILE" not in seen["env"] or (
        seen["env"]["COB_TRACE_FILE"] == os.environ.get("COB_TRACE_FILE")
    )


# -- review follow-ups: the FIFO path is watched too ------------------------


@posix
def test_a_head_whose_close_fails_is_named(monkeypatch, tmp_path: Path, writer) -> None:
    """A full disk may show only when the head is flushed on close."""

    class Full:
        def write(self, data: bytes) -> int:
            return len(data)

        def close(self) -> None:
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "open", lambda self, mode="r": Full())
    capped = CappedTraceFifo(tmp_path / "RUN.trace", 1000)
    with capped as fifo:
        done = subprocess.run(
            [sys.executable, str(writer), "5000", fifo], timeout=60, check=False
        )
    assert done.returncode == 3
    assert capped.error is not None
    assert capped.error.startswith(f"could not write the trace to {capped.path}")
    assert "No space left on device" in capped.error


@posix
def test_run_binary_watches_the_fifo_path_for_the_disk_limit(
    native, monkeypatch, tmp_path: Path
) -> None:
    seen = {}

    def run(cmd, *, cwd, env, timeout, file_cap):
        seen.update(env=env, file_cap=file_cap)
        return 0, b"", b"", 0

    monkeypatch.setattr(native_toolchain, "_run_capped", run)
    trace = tmp_path / "STUB.trace"
    native_toolchain.run_binary(tmp_path / "STUB", trace_path=trace)
    fifo = Path(seen["env"]["COB_TRACE_FILE"])
    assert fifo.name == "STUB.trace.fifo"
    assert seen["file_cap"] == (fifo, native_toolchain.TRACE_DISK_LIMIT)


@posix
def test_a_failed_reader_s_plain_file_is_stopped_at_the_disk_limit(
    native, monkeypatch, tmp_path: Path, writer
) -> None:
    """The reader fails before the binary opens the FIFO: the plain file
    the binary then writes in its place is watched like a Windows trace,
    and removed after the run."""
    monkeypatch.setattr(native_toolchain, "TRACE_DISK_LIMIT", 2_000_000)
    monkeypatch.setattr(
        CappedTraceFifo, "_drain", lambda self: (_ for _ in ()).throw(OSError("EIO"))
    )
    enter = CappedTraceFifo.__enter__

    def enter_then_fail(self) -> str:
        fifo = enter(self)
        self._thread.join(5)  # the reader is gone before the binary starts
        return fifo

    monkeypatch.setattr(CappedTraceFifo, "__enter__", enter_then_fail)
    trace = tmp_path / "STUB.trace"
    binary = _stub_binary(tmp_path, writer, -1)
    started = time.monotonic()
    result = native_toolchain.run_binary(binary, timeout_seconds=60, trace_path=trace)
    assert time.monotonic() - started < 30
    assert result.exit_code == 137
    assert "GiB on disk, so the binary was stopped there" in result.stderr
    assert "the trace reader stopped (OSError: EIO)" in result.stderr
    assert not (tmp_path / "STUB.trace.fifo").exists()
