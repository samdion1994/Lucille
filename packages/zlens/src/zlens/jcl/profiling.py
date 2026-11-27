"""Performance profiling for zlens.jcl, on :mod:`zlens.core.profiling`.

:class:`ProfilerContext` here resets an outer ``tracemalloc`` session's peak
at entry by default, so the peak memory ``parse_jcl(enable_profiling=True)``
and ``zlens jcl ... --profile`` report is the parse's own (issue #131). CPU
time comes from :func:`os.times`; psutil is not needed.
"""

from __future__ import annotations

from zlens.core.profiling import FunctionProfile, ProfilingResult
from zlens.core.profiling import ProfilerContext as _CoreProfilerContext

__all__ = ["FunctionProfile", "ProfilerContext", "ProfilingResult"]


class ProfilerContext(_CoreProfilerContext):
    """:class:`zlens.core.profiling.ProfilerContext` with ``reset_peak=True``
    by default."""

    def __init__(
        self,
        top_n: int = 50,
        prof_output: str | None = None,
        *,
        reset_peak: bool = True,
    ) -> None:
        super().__init__(top_n, prof_output, reset_peak=reset_peak)
