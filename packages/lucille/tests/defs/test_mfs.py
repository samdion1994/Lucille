"""Tests for IMS MFS parsing and floorplan screen integration."""

from __future__ import annotations

from pathlib import Path

from lucille.defs.mfs import parse_mfs
from lucille.workspace.floorplan.scan_data import ScanData, ScanFile
from lucille.workspace.floorplan.screens import build_screens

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


def test_build_screens_attaches_mfs_to_ims_screen(tmp_path: Path) -> None:
    (tmp_path / "CUSTPGM.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CUSTPGM.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-MOD PIC X(8) VALUE 'CUSTMOD'.\n",
        encoding="utf-8",
    )
    (tmp_path / "CUSTFMT.mfs").write_text(_SAMPLE_MFS, encoding="utf-8")

    scan = ScanData(
        repo_root=str(tmp_path),
        scanned_at="2026-12-07T00:00:00Z",
        files=[
            ScanFile(
                id=1,
                path="CUSTPGM.cbl",
                language="COBOL",
                kind="program",
                name="CUSTPGM",
                parse_status="ok",
            ),
        ],
        entry_points=[],
        links=[],
    )
    graph = {
        "files": [{"p": "CUSTPGM.cbl", "n": "app.cust", "name": "CUSTPGM", "d": ""}],
        "nodes": [{"id": "app.cust", "parent": None, "label": "Customer"}],
        "links": [],
        "routes": [],
        "more_flows": [],
    }
    # Directly add an IMS screen or test unreached MFS format fallback
    screens = build_screens(graph, scan, tmp_path)
    assert len(screens) == 1
    scr = screens[0]
    assert scr["id"] == "screen:mfs:CUSTFMT"
    assert scr["tags"] == ["MFS"]
    assert len(scr["bms_maps"]) == 1
    m = scr["bms_maps"][0]
    assert m["kind"] == "mfs"
    assert m["mapset"] == "CUSTFMT"
    assert m["map"] == "CUSTPG"
    assert len(m["fields"]) == 4
