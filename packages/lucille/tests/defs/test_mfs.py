"""Tests for IMS MFS parsing."""

from __future__ import annotations

from lucille.defs import parse_mfs

_SAMPLE_MFS = """\
         PRINT NOGEN
CUSTFMT  FMT
         DEV   TYPE=(3270,2),FEAT=IGNORE
         DIV   TYPE=INOUT
CUSTPG   DPAGE CURSOR=(5,20)
         DFLD  'CUSTOMER INQUIRY',POS=(1,30),ATTR=(PROT,HI),EATTR=BLUE
CUSTID   DFLD  POS=(5,20),LTH=8,ATTR=(NUM,ALPHA)
PASSWD   DFLD  POS=(6,20),LTH=8,ATTR=(NODISP)
ERRMSG   DFLD  POS=(23,2),LTH=60,ATTR=(PROT),EATTR=RED
         FMTEND
CUSTMOD  MSG   TYPE=OUTPUT,SOR=(CUSTFMT,IGNORE)
         SEG
         MFLD  ERRMSG,LTH=60
         MSGEND
"""


def test_parse_mfs_formats_and_fields() -> None:
    defs = parse_mfs(_SAMPLE_MFS)
    assert len(defs.formats) == 1
    fmt = defs.formats[0]
    assert fmt.name == "CUSTFMT"
    assert (fmt.rows, fmt.columns) == (24, 80)
    assert len(fmt.pages) == 1
    page = fmt.pages[0]
    assert page.name == "CUSTPG"
    assert [f.kind for f in page.fields] == ["constant", "input", "input", "output"]

    heading, custid, passwd, errmsg = page.fields
    assert heading.initial == "CUSTOMER INQUIRY"
    assert heading.length == 16
    assert heading.color == "BLUE"
    assert "BRT" in heading.attributes

    assert custid.name == "CUSTID"
    assert (custid.row, custid.column, custid.length) == (5, 20, 8)
    assert "IC" in custid.attributes

    assert passwd.name == "PASSWD"
    assert "DRK" in passwd.attributes

    assert errmsg.name == "ERRMSG"
    assert errmsg.color == "RED"

    assert len(defs.messages) == 1
    assert defs.messages[0].name == "CUSTMOD"
    assert defs.messages[0].fmt_name == "CUSTFMT"
