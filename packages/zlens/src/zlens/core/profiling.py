"""Profile one call: wall clock, CPU, peak memory and the slowest functions.

:class:`ProfilerContext` wraps the call with ``cProfile`` and
``tracemalloc``. CPU time comes from :func:`os.times`, so nothing beyond the
standard library is needed.
"""

from __future__ import annotations

import cProfile
import json
import os
import pstats
import sys
import time
import tracemalloc
from dataclasses import dataclass, field
from typing import Any

__all__ = ["FunctionProfile", "ProfilerContext", "ProfilingResult"]


@dataclass
class FunctionProfile:
    function: str  # "filename:lineno(funcname)"
    calls: int
    total_time_s: float  # time in the body only (excluding callees)
    cumul_time_s: float  # cumulative time including callees
    per_call_total_s: float
    per_call_cumul_s: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "function": self.function,
            "calls": self.calls,
            "total_time_s": self.total_time_s,
            "cumul_time_s": self.cumul_time_s,
            "per_call_total_s": self.per_call_total_s,
            "per_call_cumul_s": self.per_call_cumul_s,
        }


@dataclass
class ProfilingResult:
    wall_clock_s: float
    cpu_user_s: float | None
    cpu_system_s: float | None
    peak_memory_mb: float  # tracemalloc peak allocation within the profiled call
    top_functions: list[FunctionProfile]
    prof_file: str | None  # path to the .prof binary, or None
    # False only when an outer tracemalloc session was already running, the
    # context was not asked to reset its peak, and the profiled call never
    # rose above that session's earlier peak: peak_memory_mb is then an
    # upper bound.
    peak_memory_exact: bool = True
    # False when cProfile could not run because another profiler was already
    # active: top_functions is then empty and no .prof file is written, while
    # wall clock, CPU and memory are still measured. ``caveats`` says why.
    function_profile_available: bool = True
    caveats: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "wall_clock_s": self.wall_clock_s,
            "cpu_user_s": self.cpu_user_s,
            "cpu_system_s": self.cpu_system_s,
            "peak_memory_mb": self.peak_memory_mb,
            "peak_memory_exact": self.peak_memory_exact,
            "function_profile_available": self.function_profile_available,
            "caveats": list(self.caveats),
            "prof_file": self.prof_file,
            "top_functions": [f.to_dict() for f in self.top_functions],
        }

    def to_json(self, compact: bool = False) -> str:
        if compact:
            return json.dumps(self.to_dict(), separators=(",", ":"))
        return json.dumps(self.to_dict(), indent=2)


_PROFILER_BUSY_CAVEAT = (
    "another profiler was already active (a nested ProfilerContext, cProfile, "
    "or another profiling tool), so per-function profiling was skipped; "
    "wall-clock, CPU and memory figures are still this call's own"
)


def _profiler_already_active() -> bool:
    """Whether a profiling hook is already installed in this thread.

    On 3.11 cProfile installs itself with ``sys.setprofile``; from 3.12 it
    claims ``sys.monitoring``'s PROFILER_ID instead, and a second
    ``Profile.enable()`` raises ``ValueError``. Either way a second profiler
    cannot run: on 3.11 it silently replaces the first, which leaves the
    outer profile holding nothing but its own ``__enter__``.
    """
    if sys.getprofile() is not None:
        return True
    monitoring = getattr(sys, "monitoring", None)
    if monitoring is not None:
        return monitoring.get_tool(monitoring.PROFILER_ID) is not None
    return False


def _top_functions(profiler: cProfile.Profile, top_n: int) -> list[FunctionProfile]:
    """The *top_n* functions by cumulative time."""
    stats = pstats.Stats(profiler)
    # stats.stats: {(file, lineno, name): (cc, nc, tt, ct, callers)}
    entries = sorted(
        stats.stats.items(),  # type: ignore[attr-defined]
        key=lambda kv: kv[1][3],
        reverse=True,
    )[:top_n]
    return [
        FunctionProfile(
            function=f"{filename}:{lineno}({funcname})",
            calls=nc,
            total_time_s=tt,
            cumul_time_s=ct,
            per_call_total_s=tt / nc if nc else 0.0,
            per_call_cumul_s=ct / cc if cc else 0.0,
        )
        for (filename, lineno, funcname), (cc, nc, tt, ct, _) in entries
    ]


class ProfilerContext:
    """``with ProfilerContext() as prof: ...``, then ``prof.result``.

    Under a ``tracemalloc`` session that was already running, the peak is
    measured above what was traced at entry and reported as an upper bound
    when the call stays under the session's earlier peak. *reset_peak*
    resets the session's peak at entry instead: exact for this call, but the
    outer session loses its own peak.
    """

    def __init__(
        self,
        top_n: int = 50,
        prof_output: str | None = None,
        *,
        reset_peak: bool = False,
    ) -> None:
        self._top_n = top_n
        self._prof_output = prof_output
        self._reset_peak = reset_peak
        # A fresh cProfile.Profile per ``with``, so reusing the context
        # does not add a second run's stats to the first's.
        self._profiler = cProfile.Profile()
        self._wall_start: float = 0.0
        self._cpu_before: os.times_result | None = None
        self._was_tracing: bool = False
        self._traced_before: tuple[int, int] = (0, 0)
        self._profiling: bool = False
        self.result: ProfilingResult | None = None

    def __enter__(self) -> ProfilerContext:
        self._was_tracing = tracemalloc.is_tracing()
        if not self._was_tracing:
            tracemalloc.start()
        elif self._reset_peak:
            tracemalloc.reset_peak()
        # (current, peak) at entry. A fresh session starts at (0, 0); an
        # outer one already holds memory and a peak that are not this call's.
        self._traced_before = tracemalloc.get_traced_memory()
        self._wall_start = time.perf_counter()
        self._cpu_before = os.times()
        self._profiler = cProfile.Profile()
        self._profiling = False
        if not _profiler_already_active():
            try:
                self._profiler.enable()
                self._profiling = True
            except ValueError:
                # 3.12+: "Another profiling tool is already active", a tool
                # the check above could not see. Degrade rather than fail.
                pass
            except BaseException:
                # __exit__ never runs when __enter__ raises: do not leak the
                # tracemalloc session this call started.
                if not self._was_tracing:
                    tracemalloc.stop()
                raise
        return self

    def _peak(self) -> tuple[float, bool]:
        """The call's peak in MB, and whether it is exact."""
        _current, peak_bytes = tracemalloc.get_traced_memory()
        if not self._was_tracing:
            tracemalloc.stop()
        current_before, peak_before = self._traced_before
        exact = not self._was_tracing or self._reset_peak or peak_bytes > peak_before
        return max(0, peak_bytes - current_before) / (1024 * 1024), exact

    def __exit__(self, *_: Any) -> None:
        if self._profiling:
            self._profiler.disable()
        wall_clock_s = time.perf_counter() - self._wall_start
        peak_memory_mb, peak_memory_exact = self._peak()
        cpu_user_s = cpu_system_s = None
        if self._cpu_before is not None:
            after = os.times()
            cpu_user_s = max(0.0, after.user - self._cpu_before.user)
            cpu_system_s = max(0.0, after.system - self._cpu_before.system)
        if self._prof_output and self._profiling:
            # dump_stats() fails when the parent directory does not exist yet.
            parent = os.path.dirname(self._prof_output)
            if parent:
                os.makedirs(parent, exist_ok=True)
            self._profiler.dump_stats(self._prof_output)
        top = (
            _top_functions(self._profiler, self._top_n)
            if self._top_n > 0 and self._profiling
            else []
        )
        self.result = ProfilingResult(
            wall_clock_s=wall_clock_s,
            cpu_user_s=cpu_user_s,
            cpu_system_s=cpu_system_s,
            peak_memory_mb=peak_memory_mb,
            top_functions=top,
            prof_file=self._prof_output if self._profiling else None,
            peak_memory_exact=peak_memory_exact,
            function_profile_available=self._profiling,
            caveats=[] if self._profiling else [_PROFILER_BUSY_CAVEAT],
        )
