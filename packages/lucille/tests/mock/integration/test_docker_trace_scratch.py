"""A traced run in the Docker toolchain writes its trace in the container's
own file system and copies it into the sandbox afterwards: written straight
into the bind mount, each trace line crossed Docker Desktop's host file
share, and a long trace ran a suite past its timeout. These pin what the
copy must keep: the trace where the host reads it, the binary's exit status,
the trace of a run the timeout stopped, and nothing left behind in /tmp; and
what it must bound: a case that loops writes about 47 MB of trace a second,
of which only `TRACE_BYTE_CAP` bytes are kept, read and parsed."""

from __future__ import annotations

import subprocess
import time
import tracemalloc
from pathlib import Path

import pytest

from lucille.mock.report.trace import iter_trace, read_trace
from lucille.mock.runtime import docker_toolchain
from lucille.mock.runtime.executor import TRACE_BYTE_CAP
from lucille.mock.runtime.sandbox import sandbox_dir
from lucille.mock.runtime.toolchain import selected
from tests.mock.integration._docker import requires_docker

pytestmark = [
    requires_docker,
    pytest.mark.skipif(
        selected() != "docker", reason="the Docker toolchain is not selected"
    ),
]

ENDS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TRACEMV.
       PROCEDURE DIVISION.
       FIRST-PARA.
           PERFORM SECOND-PARA 3 TIMES
           MOVE 3 TO RETURN-CODE
           STOP RUN.
       SECOND-PARA.
           CONTINUE.
"""

LOOPS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TRACELP.
       PROCEDURE DIVISION.
       FIRST-PARA.
           PERFORM SECOND-PARA UNTIL 1 = 2
           STOP RUN.
       SECOND-PARA.
           CONTINUE.
"""


def _scratch_left(sandbox_name: str) -> list[str]:
    listing = subprocess.run(
        ["docker", "exec", docker_toolchain.CONTAINER, "ls", "/tmp"],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return [name for name in listing.stdout.split() if name.startswith(sandbox_name)]


def _traced_run(source: str, name: str, timeout_seconds: int, check=None):
    """Compile and run `source` traced; `check(trace_path)` sees the trace
    while the sandbox still exists."""
    docker_toolchain.ensure_toolchain()
    with sandbox_dir(root=docker_toolchain.WORK_ROOT) as tmp:
        program = tmp / f"{name}.cbl"
        program.write_text(source, newline="\n")
        compiled = docker_toolchain.compile_source(program, trace=True)
        assert compiled.success, compiled.stderr
        trace = tmp / f"{name}.trace"
        started = time.monotonic()
        executed = docker_toolchain.run_binary(
            compiled.binary_path, timeout_seconds=timeout_seconds, trace_path=trace
        )
        elapsed = time.monotonic() - started
        checked = check(trace) if check is not None and trace.exists() else None
        text = None
        if trace.exists() and trace.stat().st_size < 1024 * 1024:
            text = trace.read_text(errors="replace")
        return executed, text, _scratch_left(tmp.name), elapsed, checked


def test_the_trace_lands_in_the_sandbox_and_the_exit_status_survives():
    executed, trace, left, _, _ = _traced_run(ENDS, "TRACEMV", 30)
    assert executed.exit_code == 3, executed.stderr
    assert executed.stderr == ""
    assert trace is not None
    assert trace.count("SECOND-PARA") >= 3
    assert left == []


def test_a_timed_out_run_keeps_its_trace():
    executed, _, left, _, head = _traced_run(
        LOOPS, "TRACELP", 1, check=lambda path: path.read_bytes()[:4096]
    )
    assert executed.exit_code == 124, executed.stderr
    assert head is not None
    assert b"SECOND-PARA" in head
    assert left == []


def _measure(path: Path) -> tuple[int, bool, int, int]:
    """The trace's size, whether reading it was cut, the entries parsed
    from it, and the peak memory reading and parsing it took."""
    size = path.stat().st_size
    tracemalloc.start()
    try:
        trace = read_trace(path)
        entries = sum(1 for _ in iter_trace(trace.lines()))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return size, trace.cut, entries, peak


def test_a_looping_trace_is_cut_at_the_cap_and_read_in_bounded_memory():
    """8 s of a loop is about 370 MB of trace: only the cap's worth reaches
    the sandbox and the host, it comes back well within the host timeout
    (no "daemon may be wedged"), and parsing it holds the bytes and not
    their text, lines or entries (7 GB for 1.4 GB, 2026-11-26)."""
    executed, _, left, elapsed, measured = _traced_run(
        LOOPS, "TRACELP", 8, check=_measure
    )
    assert executed.exit_code == 124, executed.stderr
    assert "wedged" not in executed.stderr
    assert elapsed < 8 + 30
    assert measured is not None
    size, cut, entries, peak = measured
    assert size == TRACE_BYTE_CAP + 1
    assert cut
    assert entries > 1_000_000
    assert peak < TRACE_BYTE_CAP + 16 * 1024 * 1024
    assert left == []
