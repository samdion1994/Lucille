"""A closed stdout, end to end, through every entry point wrapped in
``lucille.core.closed_stdout.guard``: the ``lucille`` controller
(``python -m lucille``), ``python -m lucille.jcl`` and ``python -m lucille.mock``.
(``lucille cobol parse`` has its own case in
``tests/cobol/unit/cli/``.)

The reader closing gives 141 and no traceback; a pipe error that is not
stdout's, while stdout is still read, is shown. Real pipes, every OS."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from lucille.cli import run
from tests._platform import run_with_stdout_closed

ENTRY_POINTS = {
    "controller": ["-m", "lucille", "jcl", "--help"],
    "controller-top": ["-m", "lucille", "--help"],
    "jcl": ["-m", "lucille.jcl", "--help"],
    "mock": ["-m", "lucille.mock", "--help"],
}


@pytest.mark.parametrize("args", ENTRY_POINTS.values(), ids=ENTRY_POINTS.keys())
def test_a_closed_reader_exits_141_quietly(args: list[str]) -> None:
    code, err = run_with_stdout_closed([sys.executable, *args])
    assert err == ""
    assert code == 141


WRITERS = {
    # Far past the stdout buffer and any OS pipe buffer, so the write fails
    # inside the command, not at the guard's final flush.
    "print": "print('x' * 4_000_000)",
    # Looped: if the reader closes after a write has started, Linux returns a
    # short count instead of an error, so one call could succeed; the next
    # one fails.
    "os-write": "while True: os.write(1, b'x' * 1_000_000)",
}


@pytest.mark.parametrize("write", WRITERS.values(), ids=WRITERS.keys())
def test_a_write_error_inside_the_command_asks_the_probe(
    write: str, tmp_path: Path
) -> None:
    # The --help cases above end at the guard's own flush; here the command
    # itself writes into the closed pipe, so the guard must probe stdout.
    record = tmp_path / "probe.txt"
    script = (
        "import os\n"
        "from lucille.core import closed_stdout\n"
        "probe = closed_stdout._pipe_closed\n"
        "def recorded(fd):\n"
        "    answer = probe(fd)\n"
        f"    with open({str(record)!r}, 'a') as out:\n"
        "        out.write(repr(answer))\n"
        "    return answer\n"
        "closed_stdout._pipe_closed = recorded\n"
        "def call():\n"
        f"    {write}\n"
        "closed_stdout.guard(call)\n"
    )
    code, err = run_with_stdout_closed([sys.executable, "-c", script])
    assert err == ""
    assert code == 141
    assert record.read_text() == "True"


UNRELATED = {
    # EINVAL with no file name: what a Windows closed pipe raises, but not
    # stdout's here.
    "einval": "raise OSError(errno.EINVAL, 'Invalid argument')",
    # A write to another pipe whose reader is gone: EINVAL on Windows,
    # BrokenPipeError on POSIX.
    "other-pipe": "r, w = os.pipe(); os.close(r); os.write(w, b'data')",
}


@pytest.mark.parametrize("body", UNRELATED.values(), ids=UNRELATED.keys())
def test_an_unrelated_pipe_error_is_shown_while_stdout_is_read(body: str) -> None:
    script = (
        "import errno, os\n"
        "from lucille.core.closed_stdout import guard\n"
        "def call():\n"
        "    print('partial output')\n"
        f"    {body}\n"
        "guard(call)\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=120
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" in proc.stderr
    assert "partial output" in proc.stdout  # stdout was alive the whole time


@pytest.mark.parametrize("flag", ["--version", "--help"])
def test_the_controller_without_stdout_exits_0(
    monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    # pythonw, a no-console embed or a service: sys.stdout is None.
    monkeypatch.setattr("sys.stdout", None)
    monkeypatch.setattr("sys.argv", ["lucille", flag])
    with pytest.raises(SystemExit) as stop:
        run()
    assert stop.value.code in (0, None)
