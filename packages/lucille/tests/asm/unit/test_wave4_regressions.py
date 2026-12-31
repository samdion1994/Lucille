"""Wave-4 regression tests for lucille.asm macro expression relations."""

from __future__ import annotations

from lucille.asm import parse_hlasm


def test_unquoted_arithmetic_relation_compares_self_defining_terms() -> None:
    """Unquoted &A EQ &B compares self-defining terms arithmetically per HLASM 1.6."""
    src = """\
         MACRO
         CHKEQ &A,&B,&OK,&BAD
         AIF   (&A EQ &B).MATCH
         CALL  &BAD
         MEXIT
.MATCH   CALL  &OK
         MEND
SDTMOD   CSECT
         CHKEQ X'0A',10,HEX_OK,HEX_BAD
         CHKEQ 05,5,PAD_OK,PAD_BAD
         CHKEQ B'1010',X'0A',BIN_OK,BIN_BAD
         CHKEQ C'A',193,CHR_OK,CHR_BAD
         END
"""
    res = parse_hlasm(src)
    assert res.success and res.ast is not None
    targets = [d.target for d in res.ast.dependencies]
    assert targets == ["HEX_OK", "PAD_OK", "BIN_OK", "CHR_OK"]


def test_quoted_character_relation_still_compares_as_strings() -> None:
    """Quoted '&A' EQ '&B' still uses HLASM character comparison ('05' NE '5')."""
    src = """\
         MACRO
         CHKSTR &A,&B,&EQ_TGT,&NE_TGT
         AIF   ('&A' EQ '&B').SAME
         CALL  &NE_TGT
         MEXIT
.SAME    CALL  &EQ_TGT
         MEND
STRMOD   CSECT
         CHKSTR 05,5,BAD_EQ,GOOD_NE
         CHKSTR 05,05,GOOD_EQ,BAD_NE
         END
"""
    res = parse_hlasm(src)
    assert res.success and res.ast is not None
    targets = [d.target for d in res.ast.dependencies]
    assert targets == ["GOOD_NE", "GOOD_EQ"]
