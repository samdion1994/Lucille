"""The one parallel-map primitive: a worker death costs one item (#58).

Every batch path (COBOL batch parse, scan and lint, PL/I batch parse, the MCP
facts store) used to run its own ``ProcessPoolExecutor``, where one worker
that dies (a segfault, the OOM killer, ``os._exit`` in a C extension) breaks
the pool and fails the whole run, or every pending file. Here each worker is
a long-lived process this module owns, handed one item at a time:

* a worker that dies costs the item it was running (``failure(i, reason)``
  with :data:`WORKER_EXITED` in the reason), and a fresh worker takes over;
* with ``timeout_seconds``, an item that overruns has its worker terminated
  (``terminate()``, then ``kill()``, then ``join()``: reaped, never leaked)
  and becomes that item's failure (:func:`timeout_reason`);
* an exception that escapes the function is that item's failure too.

WHY A PROCESS, EVEN FOR ONE WORKER. A Python thread cannot be killed, and
neither can a ``ProcessPoolExecutor`` worker without breaking the pool, so
the only way to *stop* a runaway item is to run it in a process this module
owns and terminate that process. It uses the platform's default start
method (or the one given), so it works under Windows and macOS spawn as well
as Linux fork; what is sent to a worker is a module-level function plus
picklable arguments.

The clock for an item starts when it is handed to a worker that has already
started up and run its warm-up, so interpreter start-up and the first
imports (seconds under spawn) never count against the first item.

One item at a time loses ``chunksize`` batching: a few percent on tiny
files, against a run that a single bad file can no longer sink.

Each worker has a reader thread that unpickles its replies into a queue,
so handing out the next item never waits on unpickling the last one: with
the parent reading itself, a burst of finished workers idled while it
unpickled them one by one.
"""

from __future__ import annotations

import logging
import math
import multiprocessing
import os
import queue
import signal
import threading
import time
from collections import deque
from collections.abc import Callable, Generator, Sequence
from multiprocessing.connection import Connection
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

__all__ = [
    "ITEM_TIMEOUT_ENV",
    "MAX_TIMEOUT_SECONDS",
    "WORKER_EXITED",
    "inherited_timeout",
    "iter_isolated",
    "map_isolated",
    "oversize_reason",
    "timeout_problem",
    "timeout_reason",
    "validate_limits",
]

R = TypeVar("R")

#: How long a worker gets to exit after being asked to, or after
#: ``terminate()``, before it is killed outright.
_EXIT_GRACE_SECONDS = 2.0

#: The largest per-item timeout accepted: one week. Far past any real parse,
#: and well inside what ``multiprocessing.connection.wait`` can take (an
#: infinite or ~1e308 timeout overflows it; Windows waits in milliseconds).
MAX_TIMEOUT_SECONDS = 7 * 24 * 60 * 60

#: Replacement workers that may die while starting up, in a row with no
#: item finishing in between, before the run gives up (the environment, not
#: an item, is at fault).
_MAX_RESTART_FAILURES = 3

#: A queued reply that is not a message: the worker's pipe is gone.
_PIPE_GONE = object()

#: How a ``failure`` reason starts when the item's worker process died.
WORKER_EXITED = "the worker process exited unexpectedly"

#: The environment variable that gives every :func:`iter_isolated` call of a
#: process (and of its children) that sets no ``timeout_seconds`` a deadline
#: per item: ``lu scan`` sets it for the commands that store its results, so
#: one program they cannot finish fails alone at the scan's own per-file
#: deadline, not after the whole results step's hour.
ITEM_TIMEOUT_ENV = "LUCILLE_ITEM_TIMEOUT"


# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------


def timeout_problem(timeout_seconds: float) -> str | None:
    """Why *timeout_seconds* is unusable, or ``None`` when it is fine.

    The one check behind every place a timeout comes in (the library, the
    CLI flag, ``lucille.toml``), so NaN, infinity and huge values are refused
    the same way everywhere.
    """
    if not math.isfinite(timeout_seconds) or not timeout_seconds > 0:
        return "must be a finite number greater than 0"
    if timeout_seconds > MAX_TIMEOUT_SECONDS:
        return f"must be at most {MAX_TIMEOUT_SECONDS} (one week)"
    return None


def validate_limits(timeout_seconds: float | None, max_file_bytes: int | None) -> None:
    """Raise ``ValueError`` for a limit that cannot mean anything."""
    if timeout_seconds is not None:
        if isinstance(timeout_seconds, bool) or not isinstance(
            timeout_seconds, (int, float)
        ):
            raise ValueError("timeout_seconds must be a number of seconds or None")
        problem = timeout_problem(timeout_seconds)
        if problem is not None:
            raise ValueError(f"timeout_seconds {problem}, or None")
    if max_file_bytes is not None:
        if isinstance(max_file_bytes, bool) or not isinstance(max_file_bytes, int):
            raise ValueError("max_file_bytes must be an integer or None")
        if max_file_bytes <= 0:
            raise ValueError("max_file_bytes must be >= 1 or None")


def oversize_reason(path: str, max_file_bytes: int | None) -> str | None:
    """Why *path* is skipped under *max_file_bytes*, or ``None`` to go ahead.

    Checked with ``os.stat`` before the file is opened, so an oversize file
    is never read into memory. A file that cannot be stat'ed is not judged
    here: the read that follows reports it the usual way.
    """
    if max_file_bytes is None:
        return None
    try:
        size = os.stat(path).st_size
    except OSError:
        return None
    if size <= max_file_bytes:
        return None
    return (
        f"skipped: file is {size} bytes, over the max_file_bytes limit "
        f"of {max_file_bytes}"
    )


def inherited_timeout() -> float | None:
    """The per-item deadline :data:`ITEM_TIMEOUT_ENV` gives, or ``None``
    (unset, or not a usable number of seconds: then ignored, with a debug
    line)."""
    raw = os.environ.get(ITEM_TIMEOUT_ENV, "").strip()
    if not raw:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        seconds = math.nan
    if timeout_problem(seconds) is not None:
        logger.debug("%s=%r ignored: not a usable timeout", ITEM_TIMEOUT_ENV, raw)
        return None
    return seconds


def timeout_reason(timeout_seconds: float) -> str:
    """The per-item failure text for an item that overran its deadline."""
    return f"timed out after {timeout_seconds:g} s (the worker process was terminated)"


# ---------------------------------------------------------------------------
# Worker side
# ---------------------------------------------------------------------------


def _leave_signals_to_parent() -> None:
    """Ignore Ctrl+C; give SIGTERM its default action back when the parent
    left the plain ``lucille.core.interrupt`` handler. A handler of the
    parent's own stays: ``lu mock``'s kills the test binaries this worker
    started (``mutate --jobs``), which run in their own session and which
    the parent cannot see."""
    from lucille.core import interrupt

    try:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        if signal.getsignal(signal.SIGTERM) is interrupt._stop:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
    except (OSError, ValueError):  # pragma: no cover - not the main thread
        logger.debug("worker signals left as they were", exc_info=True)


def _worker_main(
    conn: Connection,
    func: Callable[..., Any],
    warmup: Callable[..., Any] | None,
    warmup_args: tuple[Any, ...],
) -> None:
    """A worker's loop: warm up, say ready, then run one task at a time.

    Module-level so it pickles under spawn. *func* arrives with the process
    arguments, so its module is imported before ``ready`` (unpickled with
    the first task, that import was charged to the first item's deadline).
    Each task message is just the argument tuple. Every message back is a
    tuple: ``("ready",)``, ``("ok", value)`` or ``("error", "<ExcType>:
    <msg>")``.

    Ctrl+C is the parent's to handle: it reaches the whole process group,
    and a worker of its own would only print a traceback before the parent
    terminates it (``lucille.core.interrupt``). SIGTERM gets its default
    action back, so ``terminate()`` ends a worker at once (a parent's own SIGTERM handler,
    such as ``lu mock``'s, is kept).
    """
    _leave_signals_to_parent()
    if warmup is not None:
        try:
            warmup(*warmup_args)
        except Exception:  # noqa: BLE001 -- warm-up is best effort
            logger.debug("isolated worker warm-up failed", exc_info=True)
    conn.send(("ready",))
    while True:
        try:
            message = conn.recv()
        except (EOFError, OSError):
            return
        if message is None:
            return
        args = message
        try:
            reply: tuple[Any, ...] = ("ok", func(*args))
        except Exception as exc:  # noqa: BLE001 -- reported per item
            reply = ("error", f"{type(exc).__name__}: {exc}")
        try:
            conn.send(reply)
        except (EOFError, OSError):
            return
        except Exception as exc:  # noqa: BLE001 -- e.g. a result that won't pickle
            # pickle runs before anything is written, so the pipe is clean.
            try:
                conn.send(
                    (
                        "error",
                        f"result could not be sent back: {type(exc).__name__}: {exc}",
                    )
                )
            except (EOFError, OSError):
                return


# ---------------------------------------------------------------------------
# Parent side
# ---------------------------------------------------------------------------


class _Worker:
    """One worker process and the task it is running, if any."""

    def __init__(
        self,
        ctx: Any,
        func: Callable[..., Any],
        warmup: Callable[..., Any] | None,
        warmup_args: tuple[Any, ...],
    ) -> None:
        parent_conn, child_conn = ctx.Pipe(duplex=True)
        self.conn: Connection = parent_conn
        self.process = ctx.Process(
            target=_worker_main,
            args=(child_conn, func, warmup, warmup_args),
            daemon=True,
        )
        self.process.start()
        child_conn.close()
        self.ready = False
        self.task: int | None = None
        self.deadline = math.inf
        self.dead = False
        self._reader: threading.Thread | None = None

    def start_reader(self, incoming: queue.Queue[tuple[_Worker, Any]]) -> None:
        """Start the thread that unpickles this worker's replies into
        *incoming*, so handing out work never waits on unpickling."""
        self._reader = threading.Thread(
            target=_read_loop, args=(self, incoming), daemon=True
        )
        self._reader.start()

    def stop(self, *, graceful: bool) -> None:
        """End the process and reap it; never leaves it running."""
        if graceful and self.process.is_alive():
            try:
                self.conn.send(None)
            except (OSError, ValueError):
                pass
            self.process.join(_EXIT_GRACE_SECONDS)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(_EXIT_GRACE_SECONDS)
        if self.process.is_alive():  # pragma: no cover -- terminate() ignored
            self.process.kill()
            self.process.join()
        self.conn.close()
        self.process.close()
        if self._reader is not None:
            self._reader.join(_EXIT_GRACE_SECONDS)
            self._reader = None


def _read_loop(worker: _Worker, incoming: queue.Queue[tuple[_Worker, Any]]) -> None:
    """Unpickle *worker*'s replies into *incoming* until its pipe is gone,
    then say so (``_PIPE_GONE``) and end."""
    while True:
        try:
            message = worker.conn.recv()
        except (EOFError, OSError):
            worker.dead = True
            incoming.put((worker, _PIPE_GONE))
            return
        incoming.put((worker, message))


class _Run:
    """The state of one :func:`iter_isolated` call: the pool, the tasks not
    handed out yet, and the results not yielded yet."""

    def __init__(
        self,
        func: Callable[..., Any],
        tasks: Sequence[tuple[Any, ...]],
        failure: Callable[[int, str], Any],
        timeout_seconds: float | None,
        warmup: Callable[..., Any] | None,
        warmup_args: tuple[Any, ...],
        ctx: Any,
        on_start: Callable[[int], None] | None = None,
    ) -> None:
        self.tasks = tasks
        self.on_start = on_start
        self.failure = failure
        self.timeout_seconds = timeout_seconds
        self._spawn: Callable[[], _Worker] = lambda: _Worker(
            ctx, func, warmup, warmup_args
        )
        self.pending: deque[int] = deque(range(len(tasks)))
        self.remaining = len(tasks)
        self.pool: list[_Worker] = []
        self.done: deque[tuple[int, Any]] = deque()
        self.incoming: queue.Queue[tuple[_Worker, Any]] = queue.Queue()
        #: Whether any worker has started up: until one has, a start-up
        #: death is the environment's and ends the run.
        self.started = False
        self.restart_failures = 0

    def _spawn_started(self) -> _Worker:
        worker = self._spawn()
        worker.start_reader(self.incoming)
        return worker

    def start(self, workers: int) -> None:
        for _ in range(max(1, min(workers, len(self.tasks)))):
            self.pool.append(self._spawn_started())

    def replace(self, worker: _Worker) -> None:
        """Reap a dead or overrunning worker; start another only if there
        is still work to hand out (the others hold the rest)."""
        worker.stop(graceful=False)
        if self.pending:
            self.pool[self.pool.index(worker)] = self._spawn_started()
        else:
            self.pool.remove(worker)

    def finish(self, worker: _Worker, value: Any) -> None:
        assert worker.task is not None
        self.done.append((worker.task, value))
        worker.task = None
        worker.deadline = math.inf
        self.remaining -= 1
        self.restart_failures = 0

    def fail(self, worker: _Worker, reason: str) -> None:
        assert worker.task is not None
        self.finish(worker, self.failure(worker.task, reason))

    def hand_out(self) -> None:
        """Give each idle, ready worker the next task."""
        for worker in list(self.pool):
            if not (
                worker.ready
                and worker.task is None
                and not worker.dead
                and self.pending
            ):
                continue
            index = self.pending.popleft()
            try:
                worker.conn.send(self.tasks[index])
            except (OSError, ValueError) as exc:
                if isinstance(exc, ValueError) and not worker.conn.closed:
                    raise
                # The worker died while idle (killed from outside): the
                # item never reached it, so it goes back in line.
                self.pending.appendleft(index)
                self.replace(worker)
                continue
            worker.task = index
            if self.timeout_seconds is not None:
                worker.deadline = time.monotonic() + self.timeout_seconds
            if self.on_start is not None:
                self.on_start(index)

    def collect(self) -> None:
        """Take the replies the reader threads have unpickled, and reap
        every worker whose pipe is gone. Waits for the first reply, at most
        until the soonest deadline, then drains what else is already in."""
        if not self.pool:
            return
        soonest = min((w.deadline for w in self.pool), default=math.inf)
        wait_for = max(0.0, soonest - time.monotonic()) if soonest < math.inf else None
        try:
            first = self.incoming.get(timeout=wait_for)
        except queue.Empty:
            return
        self._handle(first)
        while True:
            try:
                item = self.incoming.get_nowait()
            except queue.Empty:
                return
            self._handle(item)

    def _handle(self, item: tuple[_Worker, Any]) -> None:
        """Act on one queued reply from a worker's reader thread."""
        worker, message = item
        if message is _PIPE_GONE:
            self._reap(worker)
            return
        if message[0] == "ready":
            worker.ready = True
            self.started = True
        elif worker.task is not None:
            if message[0] == "ok":
                self.finish(worker, message[1])
            else:
                self.fail(worker, message[1])

    def _reap(self, worker: _Worker) -> None:
        worker.process.join(_EXIT_GRACE_SECONDS)
        code = worker.process.exitcode
        if not worker.ready:
            # A replacement started under the pressure that killed its
            # predecessor (the OOM killer) may die too: that costs no item,
            # so start another, up to a limit. Before any worker started,
            # or past the limit, it is the environment's problem.
            self.restart_failures += 1
            if not self.started or self.restart_failures > _MAX_RESTART_FAILURES:
                raise RuntimeError(
                    f"a worker process exited while starting up (exit code {code})"
                )
        if worker.task is not None:
            self.fail(worker, f"{WORKER_EXITED} (exit code {code})")
        self.replace(worker)

    def expire(self) -> None:
        """Fail and replace every worker past its deadline."""
        now = time.monotonic()
        for worker in list(self.pool):
            if worker.task is not None and worker.deadline <= now:
                assert self.timeout_seconds is not None
                self.fail(worker, timeout_reason(self.timeout_seconds))
                self.replace(worker)

    def stop(self, *, graceful: bool) -> None:
        for worker in self.pool:
            worker.stop(graceful=graceful)


def iter_isolated(
    func: Callable[..., R],
    tasks: Sequence[tuple[Any, ...]],
    *,
    workers: int,
    failure: Callable[[int, str], R],
    timeout_seconds: float | None = None,
    warmup: Callable[..., Any] | None = None,
    warmup_args: tuple[Any, ...] = (),
    mp_context: Any = None,
    on_start: Callable[[int], None] | None = None,
) -> Generator[tuple[int, R], None, None]:
    """``(i, func(*tasks[i]))`` for every task, as each one finishes, each
    in a worker process of its own.

    Args:
        func: A module-level function (it is pickled by reference).
        tasks: One argument tuple per item.
        workers: Worker processes to run (capped at ``len(tasks)``).
        failure: Builds the result for task ``i`` that did not produce one,
            from a reason string: a timeout (:func:`timeout_reason`), an
            exception that escaped *func*, or a worker that died (starts
            with :data:`WORKER_EXITED`). Runs in the calling process.
        timeout_seconds: Wall-clock budget per task, from hand-off; None
            for the one :data:`ITEM_TIMEOUT_ENV` gives, else no deadline (a
            worker death still costs one task only).
        warmup: Optional module-level function each worker runs once before
            taking work, so lazy imports are not charged to the first item.
        warmup_args: Its arguments.
        mp_context: A ``multiprocessing`` context (default: the platform's).
        on_start: Called in the calling process with ``i`` when task ``i``
            is handed to a worker (``lu scan``'s heartbeat names the files
            the workers hold).

    A consumer that stops early (closes the generator) stops every worker:
    the tasks not handed out never run, and those running are terminated.

    Raises:
        RuntimeError: A worker process died before it finished starting up,
            before any worker had started or several times in a row (an
            environment problem, not a per-item one). A replacement that
            dies starting up is otherwise just replaced again.
    """
    if not tasks:
        return
    if timeout_seconds is None:
        timeout_seconds = inherited_timeout()
    else:
        validate_limits(timeout_seconds, None)
    run = _Run(
        func,
        tasks,
        failure,
        timeout_seconds,
        warmup,
        warmup_args,
        mp_context or multiprocessing.get_context(),
        on_start,
    )
    graceful = False
    try:
        run.start(workers)
        while run.remaining:
            run.hand_out()
            run.collect()
            run.expire()
            while run.done:
                yield run.done.popleft()
        graceful = True
    finally:
        run.stop(graceful=graceful)


def map_isolated(
    func: Callable[..., R],
    tasks: Sequence[tuple[Any, ...]],
    *,
    workers: int,
    failure: Callable[[int, str], R],
    timeout_seconds: float | None = None,
    warmup: Callable[..., Any] | None = None,
    warmup_args: tuple[Any, ...] = (),
    mp_context: Any = None,
) -> list[R]:
    """``[func(*t) for t in tasks]`` in task order, through
    :func:`iter_isolated` (same arguments)."""
    results: list[Any] = [None] * len(tasks)
    for index, value in iter_isolated(
        func,
        tasks,
        workers=workers,
        failure=failure,
        timeout_seconds=timeout_seconds,
        warmup=warmup,
        warmup_args=warmup_args,
        mp_context=mp_context,
    ):
        results[index] = value
    return results
