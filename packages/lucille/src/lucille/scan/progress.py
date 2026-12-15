"""How far a scan has got, shown while it runs so a long scan does not look
stuck.

``scan_repository`` calls its *progress* callback with ``(phase, done,
total)`` as it goes. :class:`ProgressLine` turns those calls into one
overall percentage on stderr: rewritten in place on a terminal, else a line
at most every ten percent (a CI log stays short).
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from typing import TextIO

#: ``(phase, done, total)``: *done* of *total* steps of *phase* are finished.
ProgressFn = Callable[[str, int, int], None]

DISCOVER = "discover"
READ = "read"
EXTRACT = "extract"
RESOLVE = "resolve"
WRITE = "write"
RESULTS = "results"

#: Each phase's share of the whole scan, and how it is named on screen.
#: Extraction (parsing every file) is nearly all of the time.
PHASES: dict[str, tuple[float, float, str]] = {
    DISCOVER: (0.00, 0.02, "finding files"),
    READ: (0.02, 0.08, "reading files"),
    EXTRACT: (0.08, 0.92, "extracting"),
    RESOLVE: (0.92, 0.96, "resolving names"),
    WRITE: (0.96, 1.00, "writing the database"),
    RESULTS: (1.00, 1.00, "storing each program's analysis results"),
}


def percent(phase: str, done: int, total: int) -> int:
    """The whole scan's percentage once *done* of *total* steps of *phase*
    are finished."""
    start, end, _label = PHASES[phase]
    share = min(max(done / total, 0.0), 1.0) if total > 0 else 0.0
    return int((start + (end - start) * share) * 100)


class ProgressLine:
    """A :data:`ProgressFn` writing ``lu scan: 45% extracting (340/745
    files)`` to *stream*. On a terminal the line is rewritten in place (at
    most every *interval* seconds); elsewhere a line is written each time
    the percentage passes another ten."""

    def __init__(
        self,
        stream: TextIO | None = None,
        prog: str = "lu scan",
        interval: float = 0.1,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.stream = stream if stream is not None else sys.stderr
        self.prog = prog
        self.interval = interval
        self.clock = clock
        isatty = getattr(self.stream, "isatty", None)
        self.live = bool(isatty and isatty())
        self._last_draw = float("-inf")
        self._last_decile = -1
        self._width = 0
        self.broken = False

    def __call__(self, phase: str, done: int, total: int) -> None:
        if self.broken:
            return
        try:
            self._show(phase, done, total)
        except (OSError, ValueError):
            # A closed or broken stderr must not stop the scan.
            self.broken = True

    def _show(self, phase: str, done: int, total: int) -> None:
        pct = percent(phase, done, total)
        label = PHASES[phase][2]
        counted = f" ({done}/{total} files)" if total > 1 else ""
        text = f"{self.prog}: {pct:3d}% {label}{counted}"
        if self.live:
            now = self.clock()
            finished = total > 0 and done >= total
            if now - self._last_draw < self.interval and not finished:
                return
            self._last_draw = now
            pad = " " * max(self._width - len(text), 0)
            self.stream.write(f"\r{text}{pad}")
            self._width = len(text)
        else:
            decile = pct // 10
            if decile <= self._last_decile:
                return
            self._last_decile = decile
            self.stream.write(text + "\n")
        self.stream.flush()

    def clear(self) -> None:
        """Clear the in-place line for a log line (``lu scan -v``); the next
        call draws it again."""
        self.close()
        self._last_draw = float("-inf")

    def close(self) -> None:
        """Clear the in-place line, so the summary starts on a clean line."""
        if self.live and self._width and not self.broken:
            try:
                self.stream.write("\r" + " " * self._width + "\r")
                self.stream.flush()
            except (OSError, ValueError):
                self.broken = True
            self._width = 0
