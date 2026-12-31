"""Wave-4 regression tests for 3270 BMS field wrapping in _render_bms_grid."""

from __future__ import annotations

from lucille.defs import parse_bms
from lucille.mock.runtime.cics_session import _render_bms_grid


def test_bms_field_extending_past_cols_wraps_to_next_row() -> None:
    """A 3270 BMS field at POS=(10,75) LENGTH=10 wraps cols 75-80 -> row 11 cols 1-4."""
    bms = """\
WRAPSET  DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
WRAPMAP  DFHMDI SIZE=(24,80)
WRAP1    DFHMDF POS=(10,75),LENGTH=10,INITIAL='ABCDEFGHIJ'
         DFHMSD TYPE=FINAL
"""
    bms_map = parse_bms(bms).mapsets[0].maps[0]
    rows, cols, grid = _render_bms_grid(bms_map, {})
    assert (rows, cols) == (24, 80)
    assert grid[9][74:80] == "ABCDEF"
    assert grid[10][0:4] == "GHIJ"


def test_bms_field_wrapping_stops_at_bottom_row_boundary() -> None:
    """A field extending past the last row/column stops cleanly at screen end."""
    bms = """\
ENDSET   DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
ENDMAP   DFHMDI SIZE=(24,80)
TAIL     DFHMDF POS=(24,77),LENGTH=10,INITIAL='0123456789'
         DFHMSD TYPE=FINAL
"""
    bms_map = parse_bms(bms).mapsets[0].maps[0]
    _, _, grid = _render_bms_grid(bms_map, {})
    assert grid[23][76:80] == "0123"
    assert grid[0][0:6] == "      "
