"""lucille.jcl.profiling: the core ProfilerContext with reset_peak on by default.

The rest of the behavior is tested once, in tests/core/test_profiling.py.
"""

import tracemalloc

import pytest

from lucille.core import profiling as core_profiling
from lucille.jcl.profiling import FunctionProfile, ProfilerContext, ProfilingResult


def test_result_types_are_the_core_ones() -> None:
    assert FunctionProfile is core_profiling.FunctionProfile
    assert ProfilingResult is core_profiling.ProfilingResult
    assert issubclass(ProfilerContext, core_profiling.ProfilerContext)


def test_peak_is_the_parse_own_under_an_outer_session() -> None:
    """With an outer tracemalloc session whose peak is high, the jcl context
    resets the peak at entry (issue #131), so a small call reports a small
    peak; the core default keeps the outer peak."""
    tracemalloc.start()
    try:
        big = bytearray(8 * 1024 * 1024)
        del big
        with core_profiling.ProfilerContext() as core_ctx:
            sum(range(1000))
        with ProfilerContext() as jcl_ctx:
            sum(range(1000))
        assert tracemalloc.is_tracing()
    finally:
        tracemalloc.stop()
    assert jcl_ctx.result is not None and core_ctx.result is not None
    assert jcl_ctx.result.peak_memory_mb < 1
    assert core_ctx.result.peak_memory_mb > 7
    assert (jcl_ctx.result.peak_memory_exact, core_ctx.result.peak_memory_exact) == (
        True,
        False,
    )


@pytest.mark.unit
def test_profiler_peak_is_reset_under_outer_tracer():
    tracemalloc.start()
    try:
        big = bytearray(8 * 1024 * 1024)
        del big
        with ProfilerContext(top_n=0) as ctx:
            pass
        assert ctx.result is not None
        assert ctx.result.peak_memory_mb < 4
        assert tracemalloc.is_tracing()
    finally:
        tracemalloc.stop()
