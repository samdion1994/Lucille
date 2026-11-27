"""A native traced run's trace, capped as GnuCOBOL writes it (POSIX).

GnuCOBOL writes `COB_TRACE_FILE` a line at a time and never stops: a case
that loops until its timeout writes about 47 MB a second, while the host
reads back only `TRACE_BYTE_CAP` bytes. Pointed at a FIFO instead of a
file, the trace is read here as it is written: the first bytes go to the
real trace file, the rest is read and dropped, so no disk fills. The Docker
toolchain does the same in a shell script (`docker_toolchain._TRACED_RUN`).

The rest is drained rather than refused so the binary never meets a closed
pipe: SIGPIPE would end a looping case before its timeout, and a long but
finite run would be cut short."""

from __future__ import annotations

import os
import select
import sys
import threading
import time
from pathlib import Path
from types import TracebackType
from typing import BinaryIO

#: Seconds the reader goes on after the binary is done, for a writer that
#: outlived it (a background child holding the FIFO open).
_GRACE_SECONDS = 5.0
_POLL_SECONDS = 0.1
_CHUNK = 64 * 1024


class CappedTraceFifo:
    """A FIFO for `COB_TRACE_FILE` whose reader keeps the first `keep`
    bytes in `path` and drops the rest. `with` yields the FIFO's path; on
    exit (the binary is done) the reader finishes, `path` holds the head of
    the trace (no file when nothing was traced, as a binary that never
    traces creates none) and the FIFO is removed.

    The reader holds its own write end open until exit, so it meets no end
    of file before the binary opens the FIFO, or when the binary never
    does; and opening the read end first, without blocking, lets both
    opens return at once.

    A failure is kept in `error`, never left silent: when the head cannot
    be written (a full disk) the reader goes on draining, so the run is
    unchanged; when reading itself fails the read end is closed and the
    FIFO removed, so the binary meets a closed pipe (or, not yet opened,
    writes a plain file that exit removes) rather than block on a full
    pipe, or on an open no reader will answer, until its timeout."""

    def __init__(self, path: Path, keep: int) -> None:
        self.path = path
        self.keep = keep
        self.fifo = path.with_name(path.name + ".fifo")
        self.kept = 0
        self.dropped = 0
        #: Why the trace kept may be incomplete; None when nothing failed.
        self.error: str | None = None
        self._read_fd = -1
        self._keeper = -1
        self._fds = threading.Lock()
        self._out: BinaryIO | None = None
        self._done = threading.Event()
        self._give_up = 0.0
        self._thread = threading.Thread(target=self._read, daemon=True)

    def __enter__(self) -> str:
        if sys.platform == "win32":  # pragma: no cover
            raise OSError("FIFOs are POSIX only")
        os.mkfifo(self.fifo, 0o600)
        try:
            self._read_fd = os.open(self.fifo, os.O_RDONLY | os.O_NONBLOCK)
            self._keeper = os.open(self.fifo, os.O_WRONLY)
        except OSError:
            self._close()
            raise
        self._thread.start()
        return str(self.fifo)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        # The binary is done: once its own write end is closed too (it
        # exited, or was killed), the reader meets end of file.
        with self._fds:
            if self._keeper >= 0:
                os.close(self._keeper)
            self._keeper = -1
        self._give_up = time.monotonic() + _GRACE_SECONDS
        self._done.set()
        self._thread.join(_GRACE_SECONDS + 2 * _POLL_SECONDS + 1)
        self._close()

    def _close(self) -> None:
        # Removed before its ends close: an open of the path from here on
        # makes a plain file rather than wait for a reader that is gone.
        self.fifo.unlink(missing_ok=True)
        with self._fds:
            for fd in (self._read_fd, self._keeper):
                if fd >= 0:
                    os.close(fd)
            self._read_fd = self._keeper = -1

    def _read(self) -> None:
        try:
            self._drain()
        except Exception as exc:  # noqa: BLE001 -- kept in `error`, reported by the run
            self.error = (
                f"the trace reader stopped ({type(exc).__name__}: {exc}) and "
                "closed the trace pipe"
            )
            self._close()
        finally:
            self._finish()

    def _finish(self) -> None:
        if self._out is None:
            return
        try:
            self._out.close()  # flushes: a full disk shows here
        except OSError as exc:
            if self.error is None:
                self.error = f"could not write the trace to {self.path} ({exc})"

    def _drain(self) -> None:
        while not (self._done.is_set() and time.monotonic() > self._give_up):
            ready, _, _ = select.select([self._read_fd], [], [], _POLL_SECONDS)
            if not ready:
                continue
            try:
                chunk = os.read(self._read_fd, _CHUNK)
            except BlockingIOError:
                continue
            if not chunk:
                return  # every write end is closed
            self._keep(chunk)

    def _keep(self, chunk: bytes) -> None:
        room = self.keep - self.kept
        if room > 0 and self.error is None:
            try:
                if self._out is None:
                    self._out = self.path.open("wb")
                self._out.write(chunk[:room])
            except OSError as exc:
                # Drained from here on: the run goes on, without a trace.
                self.error = f"could not write the trace to {self.path} ({exc})"
            else:
                self.kept += min(room, len(chunk))
                self.dropped += max(0, len(chunk) - room)
                return
        self.dropped += len(chunk)
