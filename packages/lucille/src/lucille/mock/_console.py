"""Where `lu mock`'s engine writes what it has to say.

The engine services (`engine.run_suite`, `engine.generate_suite`) print the
same lines `lu mock run` and `lu mock generate` always printed. A caller
that runs them in process (a job step, `lu mock init`, the report) wants
those lines in its own log, not on the terminal, and swapping
`sys.stdout` for the whole process (`contextlib.redirect_stdout`) also
swallowed every other thread's output. `capture` instead routes `echo`
for the current context only (a `ContextVar`, so threads and asyncio
tasks each keep their own), and `echo` falls back to the real
stdout/stderr when nothing captures it.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TextIO

_STREAM: ContextVar[TextIO | None] = ContextVar("lucille_mock_console", default=None)


def echo(*values: object, sep: str = " ", end: str = "\n", err: bool = False) -> None:
    """`print(*values)` to the captured stream, else to stdout (stderr
    when `err`)."""
    stream = _STREAM.get()
    if stream is None:
        stream = sys.stderr if err else sys.stdout
    print(*values, sep=sep, end=end, file=stream)


def stream() -> TextIO | None:
    """The stream `echo` writes to in this context, None when it is the
    real stdout/stderr."""
    return _STREAM.get()


@contextmanager
def capture(target: TextIO) -> Iterator[TextIO]:
    """Send every `echo` in this context (both its stdout and its stderr
    lines) to `target` until the block ends."""
    token = _STREAM.set(target)
    try:
        yield target
    finally:
        _STREAM.reset(token)
