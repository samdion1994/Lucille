"""A time budget for a hook that runs before the agent's turn.

Claude Code holds the prompt until a ``UserPromptSubmit`` hook returns, and
gives up on it without a word when the hook's ``timeout`` passes. A lucille
hook that cannot answer in time therefore says so itself, early, with the
command to run: the agent then decides, instead of waiting minutes for
nothing.

``LUCILLE_HOOK_BUDGET`` (seconds; ``0`` or ``off`` for no budget) overrides
each hook's default.

Two ways to keep the budget:

* a hook whose work is in child processes passes :meth:`HookBudget.left`
  as their timeout;
* a hook that works in its own process calls :meth:`HookBudget.start`: a
  timer thread prints the hook's message when the budget runs out and ends
  the process (after the cleanups, e.g. removing a scratch folder).
"""

from __future__ import annotations

import math
import os
import sys
import threading
import time
from collections.abc import Callable

__all__ = ["BUDGET_ENV", "HookBudget", "budget_seconds"]

#: Overrides a hook's default budget, in seconds (0 or off: none).
BUDGET_ENV = "LUCILLE_HOOK_BUDGET"


def budget_seconds(default: float) -> float | None:
    """The budget in seconds: ``$LUCILLE_HOOK_BUDGET`` when it is a finite
    number (None for ``0`` or ``off``: no budget), else *default*."""
    raw = os.environ.get(BUDGET_ENV, "").strip().lower()
    if raw in ("off", "none", "no"):
        return None
    try:
        value = float(raw) if raw else default
    except ValueError:
        value = default
    if not math.isfinite(value):
        value = default
    return value if value > 0 else None


class HookBudget:
    """The seconds one hook run may take; see the module docstring."""

    def __init__(self, seconds: float | None) -> None:
        self.seconds = seconds
        self._started = time.monotonic()
        self._lock = threading.Lock()
        self._done = False
        self._timer: threading.Timer | None = None
        self._cleanups: list[Callable[[], None]] = []

    def spent(self) -> float:
        return time.monotonic() - self._started

    def left(self) -> float | None:
        """Seconds left (never under 0), or None when there is no budget."""
        if self.seconds is None:
            return None
        return max(0.0, self.seconds - self.spent())

    def exhausted(self) -> bool:
        left = self.left()
        return left is not None and left <= 0

    def add_cleanup(self, cleanup: Callable[[], None]) -> None:
        """Run *cleanup* before the process ends on an exhausted budget."""
        self._cleanups.append(cleanup)

    def start(self, on_expire: Callable[[], None]) -> None:
        """When the budget runs out before :meth:`finish`: call *on_expire*
        (it prints the hook's message), run the cleanups and end the
        process with status 0, whatever the main thread is doing."""
        left = self.left()
        if left is None:
            return
        self._timer = threading.Timer(left, self._expire, args=(on_expire,))
        self._timer.daemon = True
        self._timer.start()

    def _expire(self, on_expire: Callable[[], None]) -> None:
        with self._lock:
            if self._done:
                return
            try:
                on_expire()
                sys.stdout.flush()
            finally:
                for cleanup in self._cleanups:
                    try:
                        cleanup()
                    except Exception as exc:  # noqa: BLE001 -- the process is ending
                        print(f"lu hook: cleanup failed: {exc}", file=sys.stderr)
                os._exit(0)

    def finish(self) -> None:
        """The work is done in time: stop the clock. When the budget is
        running out in this very moment, wait for the process to end (the
        expiry message is the output, not the caller's)."""
        with self._lock:
            self._done = True
        if self._timer is not None:
            self._timer.cancel()
