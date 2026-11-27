"""PERF-C1: a picture's repeat factor is sized, never expanded.

``PIC X(33554436)`` (a 32 MB XML buffer in the dbb sample ``epscsmrd.cbl``)
was read as a list with one entry per character position: 2.9 s and 1.9 GB
for a 4,000-line program. Found by ``harness bench`` in parser-harness. The
plain, national and P-scaled pictures are now read as runs of one symbol, so
time and memory follow the length of the picture text, not the size it
declares.
"""

import tracemalloc

import pytest

from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.data_items import PictureClause
from tests.cobol._builders import FAIL_FAST, parse

_LOC = SourceLocation(1, 1)
_HUGE = 33_554_436


def _peak_mb(pattern: str) -> tuple[PictureClause, float]:
    tracemalloc.start()
    try:
        pic = PictureClause(pattern, _LOC)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return pic, peak / (1024 * 1024)


@pytest.mark.parametrize(
    "pattern, size, digits",
    [
        (f"X({_HUGE})", _HUGE, None),
        (f"9({_HUGE})", _HUGE, _HUGE),
        (f"S9({_HUGE})V99", _HUGE + 2, _HUGE + 2),
        (f"N({_HUGE})", 2 * _HUGE, None),
        (f"N({_HUGE})B", 2 * (_HUGE + 1), None),
        (f"9({_HUGE})P(3)", _HUGE, _HUGE),
    ],
)
def test_huge_repeat_factor_is_sized_without_expanding(
    pattern: str, size: int, digits: int | None
) -> None:
    pic, mb = _peak_mb(pattern)
    assert pic.size == size
    if digits is not None:
        assert pic.total_digits == digits
    # One entry per position would be hundreds of MB; runs are a few bytes.
    assert mb < 5, f"{pattern}: {mb:.1f} MB peak"


def test_symbol_runs_merge_and_read_like_expand_symbols() -> None:
    runs = PictureClause._symbol_runs("s9(2)99v9(3)cr")
    assert runs == [("S", 1), ("9", 4), ("V", 1), ("9", 3), ("CR", 1)]
    expanded = [s.upper() for s in PictureClause._expand_symbols("s9(2)99v9(3)cr")]
    assert sum(c for _, c in runs) == len(expanded)


def test_buffer_in_a_program_parses() -> None:
    source = f"""\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BIGBUF.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  XML-BUFFER PIC X({_HUGE}).
       PROCEDURE DIVISION.
           STOP RUN.
"""
    result = parse(source, recovery=FAIL_FAST)
    assert result.success
    item = result.ast.find_all_by_type("CobolDataItem")[0]
    assert item.picture_clause is not None
    assert item.picture_clause.size == _HUGE
