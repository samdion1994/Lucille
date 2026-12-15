"""Where a scan's time goes, for ``lu scan -v`` (issue 191).

Each step of a scan is logged with how long it took on the ``lucille.scan``
loggers: a phase (finding files, extracting, resolving, writing the
database, storing results) at INFO, a step inside one (each table group the
database write fills) at INFO too, and every file's extraction at DEBUG.
Nothing is shown unless a handler is set up for them: ``lu scan -v`` and
``--debug`` do that (:func:`configure`), a library caller can with
:mod:`logging`.

Extraction runs in worker processes, whose own log records reach this
process's stderr only where a worker is forked (Linux), not on Windows or
macOS; each file's time comes back on its record (``ScannedFile.seconds``)
and :func:`log_slowest` reports it here wherever it ran. ``--jobs 1``
extracts in this process, so ``--debug`` shows the parsers' own records
everywhere.
"""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import TextIO

from lucille.scan.model import ScannedFile

logger = logging.getLogger("lucille.scan")

#: The slowest files ``-v`` names after extraction.
SLOWEST = 10

#: ``ScannedFile.seconds`` of a file whose worker died or ran out of time:
#: what the attempt took is not known.
UNTIMED = -1.0

_FORMAT = "%(prog)s: %(elapsed)7.2fs %(levelname)-5s %(name)s: %(message)s"


@contextmanager
def timed(log: logging.Logger, label: str, level: int = logging.INFO) -> Iterator[None]:
    """Log *label* with the seconds the block took (at *level*), and its
    start at DEBUG; a block that raises is logged as failed after so long."""
    if not log.isEnabledFor(level):
        yield
        return
    log.debug("%s: started", label)
    started = time.perf_counter()
    try:
        yield
    except BaseException:
        log.log(level, "%s: failed after %.2fs", label, time.perf_counter() - started)
        raise
    log.log(level, "%s: %.2fs", label, time.perf_counter() - started)


def log_slowest(files: Iterable[ScannedFile], limit: int = SLOWEST) -> None:
    """Every extracted file's time at DEBUG, slowest first, and the *limit*
    slowest at INFO with their share of the extraction time. A file reused
    by an incremental scan took no time and is left out; one whose worker
    died or ran out of time (:data:`UNTIMED`) is named at INFO with why."""
    if not logger.isEnabledFor(logging.INFO):
        return
    files = list(files)
    for f in sorted((f for f in files if f.seconds < 0), key=lambda f: f.path):
        logger.info("  not timed: %s (%s): %s", f.path, f.language, f.error)
    timed_files = sorted(
        (f for f in files if f.seconds > 0), key=lambda f: (-f.seconds, f.path)
    )
    if not timed_files:
        return
    total = sum(f.seconds for f in timed_files)
    logger.info(
        "extraction: %d files, %.2fs of work (summed over workers)",
        len(timed_files),
        total,
    )
    for f in timed_files[:limit]:
        logger.info(
            "  slow: %.3fs %4.1f%% %s (%s)",
            f.seconds,
            100 * f.seconds / total if total else 0.0,
            f.path,
            f.language,
        )
    if logger.isEnabledFor(logging.DEBUG):
        for f in timed_files:
            logger.debug(
                "  file: %.3fs %s (%s, %s)",
                f.seconds,
                f.path,
                f.language,
                f.parse_status,
            )


class _Elapsed(logging.Filter):
    """Stamps each record with the program name and the seconds since
    :func:`configure`."""

    def __init__(self, prog: str, started: float) -> None:
        super().__init__()
        self.prog = prog
        self.started = started

    def filter(self, record: logging.LogRecord) -> bool:
        record.prog = self.prog
        record.elapsed = record.created - self.started
        return True


class _OneLineFormatter(logging.Formatter):
    """A record on one line: a line break or other control character in its
    message (a file name from the checkout) is written escaped, so no name
    can pass for a log line of its own or drive the terminal."""

    def formatMessage(self, record: logging.LogRecord) -> str:  # noqa: N802
        text = super().formatMessage(record)
        return "".join(
            c if c.isprintable() else c.encode("unicode_escape").decode("ascii")
            for c in text
        )


def _warn(prog: str, exc: BaseException | None) -> None:
    """Say on stderr that the log file is short; a broken stderr too is
    ignored, so a log problem never changes the scan's outcome."""
    try:
        print(f"{prog}: warning: log file not fully written: {exc}", file=sys.stderr)
    except (OSError, ValueError):
        pass  # stderr is gone (or closed) as well: nowhere left to say it


class _FileHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """The ``--log-file`` sink. A record it cannot write is dropped with one
    short warning on stderr, naming no record: logging's default error
    report would print the record (member names and all) to stderr."""

    def __init__(self, log_file: TextIO, prog: str) -> None:
        super().__init__(log_file)
        self.prog = prog
        self.failed = False

    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802
        if not self.failed:
            self.failed = True
            _warn(self.prog, sys.exc_info()[1])


class _ClearingHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """A stderr handler that clears the in-place progress line first, so a
    log line never starts after the percentage."""

    def __init__(self, stream: TextIO, clear: Callable[[], None]) -> None:
        super().__init__(stream)
        self._clear = clear

    def emit(self, record: logging.LogRecord) -> None:
        self._clear()
        super().emit(record)


class _HostGate(logging.Filter):
    """On a handler that was already on a ``lucille`` logger (a host's, as
    ``lucille.mcp`` attaches): pass only the records it would have had with
    the levels as they were before the scan raised them."""

    def __init__(self, levels: dict[str, int]) -> None:
        super().__init__()
        self._levels = levels

    def filter(self, record: logging.LogRecord) -> bool:
        current: logging.Logger | None = logging.getLogger(record.name)
        while current is not None:
            level = self._levels.get(current.name, current.level)
            if level:
                return record.levelno >= level
            current = current.parent
        return True


def level_for(verbose: int, debug: bool) -> int | None:
    """The log level for ``-v`` given *verbose* times and ``--debug``: None
    (no logging set up) for neither, INFO for ``-v``, DEBUG for ``-vv`` or
    ``--debug``."""
    if debug or verbose >= 2:
        return logging.DEBUG
    if verbose == 1:
        return logging.INFO
    return None


def configure(
    level: int,
    prog: str = "lu scan",
    log_file: TextIO | None = None,
    clear: Callable[[], None] = lambda: None,
    stream: TextIO | None = None,
) -> Callable[[], None]:
    """Send the ``lucille.scan`` loggers' records at *level* and above (at
    DEBUG, every ``lucille`` logger's; else the others' warnings) to stderr
    (*stream*), or to the open *log_file* when given (warnings still to
    stderr; it is closed with the handler),
    each line stamped with the seconds since now. *clear* is called before a line goes to stderr (the
    progress line's). Returns the function that takes the handler away
    again."""
    stamp = _Elapsed(prog, time.time())
    err = _ClearingHandler(stream if stream is not None else sys.stderr, clear)
    handlers: list[logging.Handler] = [err]
    if log_file is not None:
        # the detail goes to the file; warnings still reach stderr
        err.setLevel(logging.WARNING)
        handlers.append(_FileHandler(log_file, prog))
    else:
        err.setLevel(level)
    for handler in handlers:
        handler.addFilter(stamp)
        handler.setFormatter(_OneLineFormatter(_FORMAT))
    if log_file is not None:
        handlers[1].setLevel(level)
    root = logging.getLogger("lucille")
    before = (root.level, logger.level, root.propagate)
    # a host's handlers already on these loggers keep the detail they had
    gate = _HostGate({root.name: root.level, logger.name: logger.level})
    hosts = [h for log in (root, logger) for h in log.handlers]
    for host in hosts:
        host.addFilter(gate)
    for handler in handlers:
        root.addHandler(handler)
    # the records go to these handlers only: a host's own handlers above
    # ``lucille`` must not receive the member names -v/--debug turn on
    root.propagate = False
    # -v is the scan's own steps; the parsers' INFO lines (one per file)
    # would bury them, so only --debug lets the rest of lucille through
    root.setLevel(level if level <= logging.DEBUG else logging.WARNING)
    logger.setLevel(level)

    def remove() -> None:
        # levels first: a log file that cannot be flushed must not leave the
        # package loggers at the scan's levels
        root.setLevel(before[0])
        logger.setLevel(before[1])
        root.propagate = before[2]
        for host in hosts:
            host.removeFilter(gate)
        for handler in handlers:
            root.removeHandler(handler)
            handler.close()
        if log_file is not None:
            try:
                log_file.close()
            except OSError as exc:
                # the scan's result stands; only its log is short
                _warn(prog, exc)

    return remove
