"""A traced run in the native toolchain keeps `TRACE_BYTE_CAP + 1` bytes of
its trace as GnuCOBOL writes it (#559), as the Docker toolchain does
(`test_docker_trace_scratch.py`): a case that loops writes about 47 MB of
trace a second, which went to the sandbox uncapped. These pin the trace
where the host reads it, the binary's exit status, the trace of a run the
timeout stopped, the cap on a looping one, and no FIFO left behind."""

from __future__ import annotations

import time

import pytest

from lucille.mock.report.trace import iter_trace, read_trace
from lucille.mock.runtime import native_toolchain
from lucille.mock.runtime.executor import TRACE_BYTE_CAP
from lucille.mock.runtime.sandbox import sandbox_dir
from lucille.mock.runtime.toolchain import selected
from tests.mock.integration._docker import requires_docker

pytestmark = [
    requires_docker,
    pytest.mark.skipif(
        selected() != "native", reason="the native toolchain is not selected"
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


def _traced_run(source: str, name: str, timeout_seconds: int, check=None):
    """Compile and run `source` traced; `check(trace_path)` sees the trace
    while the sandbox still exists."""
    native_toolchain.ensure_toolchain()
    with sandbox_dir() as tmp:
        program = tmp / f"{name}.cbl"
        program.write_text(source, newline="\n")
        compiled = native_toolchain.compile_source(program, trace=True)
        assert compiled.success, compiled.stderr
        trace = tmp / f"{name}.trace"
        started = time.monotonic()
        executed = native_toolchain.run_binary(
            compiled.binary_path, timeout_seconds=timeout_seconds, trace_path=trace
        )
        elapsed = time.monotonic() - started
        checked = check(trace) if check is not None and trace.exists() else None
        left = sorted(path.name for path in tmp.glob("*.fifo"))
        return executed, elapsed, checked, left


def test_the_trace_lands_in_the_sandbox_and_the_exit_status_survives():
    executed, _, text, left = _traced_run(
        ENDS, "TRACEMV", 30, check=lambda path: path.read_text(errors="replace")
    )
    assert executed.exit_code == 3, executed.stderr
    assert text is not None
    assert text.count("SECOND-PARA") >= 3
    assert left == []


def test_a_timed_out_run_keeps_its_trace():
    executed, _, head, left = _traced_run(
        LOOPS, "TRACELP", 1, check=lambda path: path.read_bytes()[:4096]
    )
    assert executed.exit_code == 124, executed.stderr
    assert head is not None
    assert b"SECOND-PARA" in head
    assert left == []


def _measure(path):
    trace = read_trace(path)
    return path.stat().st_size, trace.cut, sum(1 for _ in iter_trace(trace.lines()))


def test_a_looping_trace_is_cut_at_the_cap():
    """8 s of a loop is about 370 MB of trace: the sandbox gets the cap's
    worth, and the run still ends at its timeout, not at a closed pipe."""
    executed, elapsed, measured, left = _traced_run(LOOPS, "TRACELP", 8, check=_measure)
    assert executed.exit_code == 124, executed.stderr
    assert 8 <= elapsed < 8 + 15
    assert measured is not None
    size, cut, entries = measured
    assert size == TRACE_BYTE_CAP + 1
    assert cut
    assert entries > 1_000_000
    assert left == []
