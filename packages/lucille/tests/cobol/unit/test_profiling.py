"""lucille.cobol.profiling re-exports lucille.core.profiling unchanged.

The behavior is tested once, in tests/core/test_profiling.py.
"""

import tracemalloc

from lucille.cobol import profiling as cobol_profiling
from lucille.cobol.profiling import ProfilerContext
from lucille.core import profiling as core_profiling


def test_names_are_the_core_objects() -> None:
    assert cobol_profiling.__all__ == [
        "FunctionProfile",
        "ProfilerContext",
        "ProfilingResult",
    ]
    for name in cobol_profiling.__all__:
        assert getattr(cobol_profiling, name) is getattr(core_profiling, name)


# -- profiling ----------------------------------------------------------------


def test_profiler_peak_excludes_memory_held_before_the_call() -> None:
    # Under an outer tracemalloc session the reported "peak within the
    # profiled call" was the session's all-time peak, memory allocated long
    # before the call included.
    tracemalloc.start()
    try:
        held = bytearray(20 * 1024 * 1024)  # live across the call
        with ProfilerContext(top_n=0) as ctx:
            inner = bytearray(8 * 1024 * 1024)
            del inner
        assert ctx.result is not None
        assert ctx.result.peak_memory_exact is True
        assert 7.5 < ctx.result.peak_memory_mb < 12
        del held
    finally:
        tracemalloc.stop()


def test_profiler_flags_an_unknowable_peak_and_keeps_the_outer_one() -> None:
    tracemalloc.start()
    try:
        big = bytearray(40 * 1024 * 1024)
        del big
        outer_peak = tracemalloc.get_traced_memory()[1]
        with ProfilerContext(top_n=0) as ctx:
            small = bytearray(1024)
            del small
        assert ctx.result is not None
        # The call never rose above the earlier peak: its own peak cannot be
        # known without resetting the outer session's, so it is flagged.
        assert ctx.result.peak_memory_exact is False
        assert ctx.result.to_dict()["peak_memory_exact"] is False
        # ...and the outer session's peak is left alone.
        assert tracemalloc.get_traced_memory()[1] >= outer_peak
    finally:
        tracemalloc.stop()


def test_profiler_fresh_session_is_exact() -> None:
    assert not tracemalloc.is_tracing()
    with ProfilerContext(top_n=0) as ctx:
        data = bytearray(4 * 1024 * 1024)
        del data
    assert ctx.result is not None
    assert ctx.result.peak_memory_exact is True
    assert ctx.result.peak_memory_mb >= 3.5
    assert not tracemalloc.is_tracing()
