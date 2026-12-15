"""Regression tests for the 2026-12-14 bug hunt's IMS system definition
findings."""

from __future__ import annotations

from lucille.defs.ims_gen import _fast_path, looks_like_ims_system_definition


def test_fpath_size_or_yes_is_fast_path() -> None:
    assert _fast_path("256") and _fast_path("YES")
    assert not _fast_path("NO") and not _fast_path("0") and not _fast_path("")


def test_applctn_in_a_comment_or_macro_definition_is_no_sysgen() -> None:
    copybook = (
        "000100 01  CUST-REC.\n"
        "000200*    APPLCTN NAME IS THE APPLICATION\n"
        "000300     05  CUST-ID  PIC X(8).\n"
    )
    assert not looks_like_ims_system_definition(copybook)
    macro = "         MACRO\n&LABEL   APPLCTN &PSB=,&PGMTYPE=BATCH\n         MEND\n"
    assert not looks_like_ims_system_definition(macro)
    assert looks_like_ims_system_definition("         APPLCTN PSB=PAYPSB\n")


def test_psb_on_a_later_continuation_line_is_a_sysgen() -> None:
    text = (
        "         APPLCTN PGMTYPE=BATCH,                                       X\n"
        "               SCHDTYP=PARALLEL,                                      X\n"
        "               PSB=PAYPSB\n"
    )
    assert looks_like_ims_system_definition(text)
    # PSB= on the third continuation (CodeRabbit on PR 192)
    third = (
        "         APPLCTN PGMTYPE=BATCH,                                       X\n"
        "               SCHDTYP=PARALLEL,                                      X\n"
        "               FPATH=NO,                                              X\n"
        "               PSB=PAYPSB\n"
    )
    assert looks_like_ims_system_definition(third)
    assert not looks_like_ims_system_definition("         APPLCTN PSB=&PSB\n")
