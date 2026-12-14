"""A stopped command (Ctrl+C, ``kill``, a closed terminal) ends cleanly.

Python raises :class:`KeyboardInterrupt` on Ctrl+C, so ``finally`` blocks and
``except BaseException`` clean-ups run (``lu scan`` removes its half-written
database, ``lu mock`` kills the compiler and test binaries it started). The
other ways a command is stopped kill the interpreter on the spot, leaving
those temporaries behind (a 900 MB ``lucille-connections.db.*.tmp`` on a
large checkout) and child processes running: SIGTERM (``kill``, a CI job's
cancel, an IDE's stop button), SIGHUP (the terminal closed) and, on Windows,
SIGBREAK (Ctrl+Break). :func:`install` turns each into :class:`Stopped`, a
:class:`SystemExit` carrying 128 + the signal number, so the same clean-ups
run for them as for Ctrl+C.

:func:`guard` wraps a command line's entry point: Ctrl+C prints
``lu: interrupted`` instead of a traceback and returns 130 (128 + SIGINT,
what a shell reports), a :class:`Stopped` prints which signal and returns its
code. A second Ctrl+C while the first one's clean-up runs is let through: the
person pressing it again wants out now, and what that clean-up leaves the next
run removes (``lucille.scan`` deletes a dead scan's temporaries).

SIGKILL, a power cut and closing the console window on Windows cannot be
caught: whatever writes a file must still never leave a half-written one where
the finished one belongs (write beside it, then rename), and a temporary left
behind must be recognisable and removed by the next run.
"""

from __future__ import annotations

import signal
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TypeVar

__all__ = ["INTERRUPTED", "Stopped", "deferred", "guard", "install"]

#: The exit code after Ctrl+C: 128 + SIGINT.
INTERRUPTED = 130

_T = TypeVar("_T")


class Stopped(SystemExit):
    """The process was asked to stop by *signum* (SIGTERM, SIGHUP, SIGBREAK):
    a :class:`SystemExit` with code 128 + *signum*, raised where the main
    thread was, so its clean-ups run on the way out."""

    def __init__(self, signum: int) -> None:
        super().__init__(128 + signum)
        self.signum = signum

    @property
    def name(self) -> str:
        try:
            return signal.Signals(self.signum).name
        except ValueError:
            return f"signal {self.signum}"


def _stop(signum: int, _frame: object) -> None:
    raise Stopped(signum)


def _catchable() -> list[int]:
    names = ("SIGBREAK",) if sys.platform == "win32" else ("SIGTERM", "SIGHUP")
    return [getattr(signal, name) for name in names if hasattr(signal, name)]


def install() -> None:
    """Raise :class:`Stopped` on SIGTERM and SIGHUP (SIGBREAK on Windows) in
    this process. Only for a real command line's process, from its main
    thread (elsewhere nothing is installed); a signal set to be ignored
    (``nohup``) stays ignored."""
    if threading.current_thread() is not threading.main_thread():
        return
    for signum in _catchable():
        try:
            if signal.getsignal(signum) is signal.SIG_IGN:
                continue
            signal.signal(signum, _stop)
        except (OSError, ValueError):  # pragma: no cover - platform refusal
            continue


@contextmanager
def deferred() -> Iterator[None]:
    """Hold Ctrl+C and :func:`install`'s signals until the block ends, then
    act on them as they would have: for a step that must not be cut in two,
    such as starting a child process and recording it for clean-up. Off the
    main thread (where Python runs no handler) it holds nothing."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    caught: list[int] = []
    saved = {}
    for signum in (signal.SIGINT, *_catchable()):
        try:
            previous = signal.getsignal(signum)
            if previous is signal.SIG_IGN or previous is None:
                continue  # ignored, or a handler Python did not install
            signal.signal(signum, lambda got, _frame: caught.append(got))
        except (OSError, ValueError):  # pragma: no cover - platform refusal
            continue
        saved[signum] = previous
    try:
        yield
    finally:
        for signum, previous in saved.items():
            signal.signal(signum, previous)
        for signum in dict.fromkeys(caught):
            signal.raise_signal(signum)


def guard(call: Callable[[], _T], prog: str = "lu") -> _T | int:
    """Run *call* with :func:`install`'s handlers. Ctrl+C returns
    :data:`INTERRUPTED` after one line on stderr; :class:`Stopped` returns
    its code after naming the signal. Anything else propagates."""
    install()
    try:
        return call()
    except KeyboardInterrupt:
        _say(f"{prog}: interrupted")
        return INTERRUPTED
    except Stopped as stopped:
        _say(f"{prog}: stopped ({stopped.name})")
        return 128 + stopped.signum


def _say(text: str) -> None:
    stream = sys.stderr
    if stream is None:
        return
    try:
        stream.write(text + "\n")
        stream.flush()
    except (OSError, ValueError):  # stderr closed with the terminal
        return
