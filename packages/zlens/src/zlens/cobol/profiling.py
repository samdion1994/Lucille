"""Profiling for zlens.cobol: now :mod:`zlens.core.profiling`.

``ProfilerContext`` wraps a call with cProfile and tracemalloc, and takes
CPU user and system time from :func:`os.times` (psutil is no longer read).
The names stay importable from here.
"""

from __future__ import annotations

from zlens.core.profiling import FunctionProfile as FunctionProfile
from zlens.core.profiling import ProfilerContext as ProfilerContext
from zlens.core.profiling import ProfilingResult as ProfilingResult

__all__ = ["FunctionProfile", "ProfilerContext", "ProfilingResult"]
