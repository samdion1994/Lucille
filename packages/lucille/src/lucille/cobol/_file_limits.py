"""Per-file resource limits for ``batch.py`` and ``scan.py``.

Both modules isolate *faults* per file -- an exception costs one entry --
and two opt-in limits keep one pathological or hostile input from stalling
a whole portfolio run:

* ``max_file_bytes`` -- a file larger than this on disk is never read; it
  becomes that file's failure (:func:`oversize_reason`).
* ``timeout_seconds`` -- a file whose work runs longer than this is
  abandoned and becomes that file's failure (:func:`run_with_timeouts`).

The worker pool behind them is :mod:`lucille.core.isolated` (#58), the one
parallel-map primitive every batch path shares; the limit helpers live
there too and are re-exported here for the existing imports.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, TypeVar

from lucille.core.isolated import (
    MAX_TIMEOUT_SECONDS,
    WORKER_EXITED,
    map_isolated,
    oversize_reason,
    timeout_problem,
    timeout_reason,
    validate_limits,
)

__all__ = [
    "MAX_TIMEOUT_SECONDS",
    "WORKER_EXITED",
    "oversize_reason",
    "run_with_timeouts",
    "timeout_problem",
    "timeout_reason",
    "validate_limits",
]

R = TypeVar("R")


def run_with_timeouts(
    func: Callable[..., R],
    tasks: Sequence[tuple[Any, ...]],
    *,
    timeout_seconds: float | None,
    workers: int,
    failure: Callable[[int, str], R],
    warmup: Callable[..., Any] | None = None,
    warmup_args: tuple[Any, ...] = (),
) -> list[R]:
    """``[func(*t) for t in tasks]``, each in an isolated worker process
    under an optional deadline: :func:`lucille.core.isolated.map_isolated`."""
    return map_isolated(
        func,
        tasks,
        workers=workers,
        failure=failure,
        timeout_seconds=timeout_seconds,
        warmup=warmup,
        warmup_args=warmup_args,
    )
