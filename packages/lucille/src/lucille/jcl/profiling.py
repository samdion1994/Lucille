"""Performance profiling for lucille.jcl, on :mod:`lucille.core.profiling`.

:class:`ProfilerContext` here resets an outer ``tracemalloc`` session's peak
at entry by default, so the peak memory ``parse_jcl(enable_profiling=True)``
and ``lucille jcl ... --profile`` report is the parse's own (issue #131). CPU
time comes from :func:`os.times`; psutil is not needed.
"""

from __future__ import annotations

from lucille.core.profiling import FunctionProfile, ProfilingResult
from lucille.core.profiling import ProfilerContext as _CoreProfilerContext

__all__ = ["FunctionProfile", "ProfilerContext", "ProfilingResult"]


class ProfilerContext(_CoreProfilerContext):
    """:class:`lucille.core.profiling.ProfilerContext` with ``reset_peak=True``
    by default."""

    def __init__(
        self,
        top_n: int = 50,
        prof_output: str | None = None,
        *,
        reset_peak: bool = True,
    ) -> None:
        super().__init__(top_n, prof_output, reset_peak=reset_peak)
