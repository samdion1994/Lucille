"""Wave-3 regression tests for lucille.asm ICTL custom margins."""

from __future__ import annotations

import pytest

from lucille.asm import parse_hlasm


@pytest.mark.unit
def test_ictl_custom_begin_end_continue_margins() -> None:
    # ICTL 10,60,15: cols 10-60 statement area, col 61 continuation indicator,
    # cols 62+ sequence area, col 15 resume column.
    src = (
        "* Leading comment is allowed before ICTL\n"
        "         ICTL  10,60,15\n"
        "123456789MYPROG   CSECT                                      62_IS_SEQ\n"
        "123456789         CALL  SUBICTL,(P1,                        X62_IS_SEQ\n"
        "123456789     P2),VL                                         62_IS_SEQ\n"
        "123456789         END                                        62_IS_SEQ\n"
    )
    res = parse_hlasm(src)
    assert res.success and res.ast is not None
    assert res.ast.program_name == "MYPROG"
    assert res.ast.csects == ["MYPROG"]
    assert res.ast.dependencies[0].target == "SUBICTL"
    assert res.ast.dependencies[0].raw_operands == "SUBICTL,(P1,P2),VL"


@pytest.mark.unit
def test_ictl_end_80_disables_continuation() -> None:
    # ICTL 1,80: full 80-column statement area, no continuation column.
    src = (
        "         ICTL  1,80\n"
        "MOD80    CSECT\n"
        + "         CALL  FIRST".ljust(71)
        + "X\n"
        + "         CALL  SECOND\n"
        + "         END\n"
    )
    res = parse_hlasm(src)
    assert res.success and res.ast is not None
    assert [d.target for d in res.ast.dependencies] == ["FIRST", "SECOND"]


@pytest.mark.unit
def test_ictl_invalid_bounds_and_non_first_statement_ignored() -> None:
    # Invalid bounds (continue <= begin) must keep default margins 1,71,16.
    bad_bounds = (
        "         ICTL  10,60,10\nMODBAD   CSECT\n         CALL  TGT1\n         END\n"
    )
    res = parse_hlasm(bad_bounds)
    assert res.success and res.ast is not None
    assert res.ast.program_name == "MODBAD"
    assert [d.target for d in res.ast.dependencies] == ["TGT1"]

    # ICTL after CSECT is not the first non-comment statement and must be ignored.
    late_ictl = (
        "MODLATE  CSECT\n         ICTL  10,60,15\n         CALL  TGT2\n         END\n"
    )
    res2 = parse_hlasm(late_ictl)
    assert res2.success and res2.ast is not None
    assert res2.ast.program_name == "MODLATE"
    assert [d.target for d in res2.ast.dependencies] == ["TGT2"]
