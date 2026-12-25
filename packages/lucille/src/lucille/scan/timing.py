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

A scan that seems to hang says where it is (#203): while logging is set up,
a heartbeat (:class:`Heartbeat`) logs every :data:`HEARTBEAT_SECONDS` the
step running and for how long, and what that step is on (:func:`working`):
the file being read, each file a worker holds and since when, each results
command still running with its own last log line. ``-vvv``/``--trace``
logs at :data:`~lucille.core.tracing.TRACE` too, and each heartbeat then
adds the scanning process's stacks.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
import traceback
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import TextIO

from lucille.core.preprocessors import ModuleStats
from lucille.core.tracing import TRACE
from lucille.scan.model import ScannedFile

logger = logging.getLogger("lucille.scan")

#: The slowest files ``-v`` names after extraction.
SLOWEST = 10

#: ``ScannedFile.seconds`` of a file whose worker died or ran out of time:
#: what the attempt took is not known.
UNTIMED = -1.0

_FORMAT = "%(prog)s: %(elapsed)7.2fs %(levelname)-5s %(name)s: %(message)s"

#: Seconds between two heartbeats (``lu scan --heartbeat``; 0: none).
HEARTBEAT_SECONDS = 30.0
#: The most items a heartbeat names (the oldest first).
HEARTBEAT_ITEMS = 8


class _Activity:
    """What the scan is doing now: the steps open (:func:`timed`), outermost
    first, and the items in progress (:func:`working`), each with when it
    started and, optionally, what more it can say about itself."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.steps: list[tuple[str, float]] = []
        self.items: dict[str, tuple[float, Callable[[], str] | None]] = {}
        #: whether anyone is watching: else :func:`working` records nothing
        self.watched = 0


_activity = _Activity()


def _forget_in_child() -> None:
    """A forked worker starts with no heartbeat and a lock of its own: the
    heartbeat thread may have held the parent's at the fork."""
    global _activity
    _activity = _Activity()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forget_in_child)


@contextmanager
def working(key: str, detail: Callable[[], str] | None = None) -> Iterator[None]:
    """*key* is in progress for the length of the block (the heartbeat names
    it); *detail*, when given, is called by the heartbeat for a few more
    words. Costs next to nothing when no heartbeat runs."""
    begin(key, detail)
    try:
        yield
    finally:
        end(key)


def begin(key: str, detail: Callable[[], str] | None = None) -> None:
    """Mark *key* in progress (until :func:`end`), as :func:`working` does."""
    if not _activity.watched:
        return
    with _activity.lock:
        _activity.items[key] = (time.monotonic(), detail)


def end(key: str) -> None:
    """*key* is no longer in progress."""
    if not _activity.watched:
        return
    with _activity.lock:
        _activity.items.pop(key, None)


def _step(label: str) -> None:
    with _activity.lock:
        _activity.steps.append((label, time.monotonic()))


def _step_done(label: str) -> None:
    with _activity.lock:
        for i in range(len(_activity.steps) - 1, -1, -1):
            if _activity.steps[i][0] == label:
                del _activity.steps[i]
                break


def _detail(detail: Callable[[], str] | None) -> str:
    if detail is None:
        return ""
    try:
        said = detail()
    except Exception:  # a heartbeat never stops the scan
        logger.debug("heartbeat detail failed", exc_info=True)
        return ""
    return f": {said}" if said else ""


def snapshot(now: float | None = None) -> list[str]:
    """The heartbeat's lines: the steps open, innermost last, each with how
    long it has run; then the items in progress, oldest first."""
    now = time.monotonic() if now is None else now
    with _activity.lock:
        steps = list(_activity.steps)
        items = sorted(_activity.items.items(), key=lambda kv: (kv[1][0], kv[0]))
    if not steps and not items:
        return []
    where = " > ".join(f"{label} ({now - since:.0f}s)" for label, since in steps)
    lines = [f"still working: {where or 'between steps'}"]
    for key, (since, detail) in items[:HEARTBEAT_ITEMS]:
        lines.append(f"  in progress {now - since:6.0f}s: {key}{_detail(detail)}")
    if len(items) > HEARTBEAT_ITEMS:
        lines.append(f"  ... and {len(items) - HEARTBEAT_ITEMS} more in progress")
    return lines


def _stacks(skip: int) -> list[str]:
    """Every thread's stack in this process but thread *skip*'s, one line
    per frame."""
    names = {t.ident: t.name for t in threading.enumerate()}
    lines: list[str] = []
    for ident, frame in sys._current_frames().items():
        if ident == skip:
            continue
        lines.append(f"stack of thread {names.get(ident, ident)}:")
        for entry in traceback.format_stack(frame):
            lines.extend("  " + part for part in entry.rstrip().splitlines())
    return lines


class Heartbeat:
    """A thread that logs :func:`snapshot` every *seconds* at INFO (and, at
    TRACE, the stacks) until :meth:`stop`."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self._stopped = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="lu-scan-heartbeat", daemon=True
        )
        with _activity.lock:
            _activity.watched += 1
        self._thread.start()

    def _run(self) -> None:
        while not self._stopped.wait(self.seconds):
            self.beat()

    def beat(self) -> None:
        """Log one heartbeat now."""
        for line in snapshot():
            logger.info("%s", line)
        if logger.isEnabledFor(TRACE):
            for line in _stacks(threading.get_ident()):
                logger.log(TRACE, "%s", line)
        flush()

    def stop(self) -> None:
        self._stopped.set()
        if self._thread is not threading.current_thread():
            self._thread.join(timeout=5)
        with _activity.lock:
            _activity.watched -= 1
            if not _activity.watched:
                _activity.items.clear()


def flush() -> None:
    """Flush every log handler on ``lucille`` / ``lucille.scan`` so buffered
    records reach stderr or ``--log-file`` before a slow call or ``fork()``."""
    seen: set[int] = set()
    for name in ("lucille", "lucille.scan"):
        for handler in logging.getLogger(name).handlers:
            hid = id(handler)
            if hid in seen:
                continue
            seen.add(hid)
            try:
                handler.flush()
            except (OSError, ValueError):
                pass  # a closed/broken sink must never stop a scan


@contextmanager
def timed(log: logging.Logger, label: str, level: int = logging.INFO) -> Iterator[None]:
    """Log *label* with the seconds the block took (at *level*), and its
    start at DEBUG; a block that raises is logged as failed after so long."""
    if not log.isEnabledFor(level):
        yield
        return
    log.debug("%s: started", label)
    started = time.perf_counter()
    _step(label.strip())
    try:
        yield
    except BaseException:
        log.log(level, "%s: failed after %.2fs", label, time.perf_counter() - started)
        raise
    finally:
        _step_done(label.strip())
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


def log_preprocessors(stats: Mapping[Path, ModuleStats]) -> None:
    """At INFO, what each ``[preprocess]`` module cost in this process: its
    calls, their seconds, the slowest and on which file, and how many reads
    were answered without a call. Worker processes keep their own counts,
    which are not in it: ``--jobs 1`` extracts here."""
    for module, held in sorted(stats.items()):
        extra = f", {held.timeouts} timed out" if held.timeouts else ""
        logger.info(
            "preprocessor %s: %d calls, %.2fs, slowest %.3fs (%s), %d reads reused%s",
            module,
            held.calls,
            held.seconds,
            held.slowest,
            held.slowest_path or "-",
            held.reused,
            extra,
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


def level_for(verbose: int, debug: bool, trace: bool = False) -> int | None:
    """The log level for ``-v`` given *verbose* times, ``--debug`` and
    ``--trace``: None (no logging set up) for none, INFO for ``-v``, DEBUG
    for ``-vv`` or ``--debug``, TRACE for ``-vvv`` or ``--trace``."""
    if trace or verbose >= 3:
        return TRACE
    if debug or verbose >= 2:
        return logging.DEBUG
    if verbose == 1:
        return logging.INFO
    return None


#: The logger of the project preprocessors (and their children).
_PREPROCESSORS = "lucille.core.preprocessors"


def configure(
    level: int,
    prog: str = "lu scan",
    log_file: TextIO | None = None,
    clear: Callable[[], None] = lambda: None,
    stream: TextIO | None = None,
    heartbeat: float = HEARTBEAT_SECONDS,
) -> Callable[[], None]:
    """Send the ``lucille.scan`` loggers' records at *level* and above (at
    DEBUG, every ``lucille`` logger's; else the others' warnings) to stderr
    (*stream*), or to the open *log_file* when given (warnings still to
    stderr; it is closed with the handler),
    each line stamped with the seconds since now. *clear* is called before a line goes to stderr (the
    progress line's). A :class:`Heartbeat` runs every *heartbeat* seconds
    (none for 0). Returns the function that takes the handler away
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
    hooks = logging.getLogger(_PREPROCESSORS)
    before = (root.level, logger.level, root.propagate)
    hooks_before = hooks.level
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
    # the project's preprocessors say what they changed at -v, as the scan does
    hooks.setLevel(level)
    logger.debug("python %s (%s)", sys.version.split()[0], sys.executable)
    beat = Heartbeat(heartbeat) if heartbeat > 0 else None

    def remove() -> None:
        if beat is not None:
            beat.stop()
        # levels first: a log file that cannot be flushed must not leave the
        # package loggers at the scan's levels
        root.setLevel(before[0])
        logger.setLevel(before[1])
        hooks.setLevel(hooks_before)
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
