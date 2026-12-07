"""The floorplan's 3270 previews: BMS maps and IMS MFS formats on screens."""

from __future__ import annotations

from pathlib import Path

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

_SAMPLE_BMS = """\
SIGNSET  DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
SIGNMAP  DFHMDI SIZE=(24,80)
         DFHMDF POS=(1,30),LENGTH=12,ATTRB=(PROT,BRT),INITIAL='SIGN ON HERE'
USERID   DFHMDF POS=(5,20),LENGTH=8,ATTRB=(UNPROT,IC)
         DFHMSD TYPE=FINAL
         END
"""

_GRAPH_FILES = [{"p": "SIGNPGM.cbl", "n": "app.sign", "name": "SIGNPGM", "d": ""}]


def test_build_screens_previews_the_bms_map_a_program_sends(tmp_path: Path) -> None:
    (tmp_path / "SIGNPGM.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SIGNPGM.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-MAPSET PIC X(8) VALUE 'SIGNSET'.\n"
        "       PROCEDURE DIVISION.\n"
        "           EXEC CICS SEND MAP('SIGNMAP') MAPSET(WS-MAPSET) END-EXEC.\n",
        encoding="utf-8",
    )
    (tmp_path / "SIGNSET.bms").write_text(_SAMPLE_BMS, encoding="utf-8")
    scan = ScanData(
        repo_root=str(tmp_path),
        scanned_at="2026-12-07T00:00:00Z",
        files=[
            ScanFile(1, "SIGNPGM.cbl", "cobol", "program", "SIGNPGM", "ok"),
            ScanFile(2, "SIGNSET.bms", "bms", "bms", "SIGNSET", "ok"),
        ],
        links=[],
    )
    graph = {
        "files": _GRAPH_FILES,
        "nodes": [{"id": "app.sign", "parent": None, "label": "Sign"}],
        "links": [],
        "routes": [],
        "more_flows": [],
    }
    (screen,) = build_screens(graph, scan, tmp_path)
    assert screen["id"] == "screen:map:SIGNSET"
    (preview,) = screen["bms_maps"]
    assert (preview["mapset"], preview["map"]) == ("SIGNSET", "SIGNMAP")
    assert (preview["rows"], preview["cols"]) == (24, 80)
    assert preview["file"] == "SIGNSET.bms"
    heading, userid = preview["fields"]
    assert (heading["r"], heading["c"], heading["i"]) == (1, 30, "SIGN ON HERE")
    assert (userid["n"], userid["r"], userid["c"], userid["l"]) == ("USERID", 5, 20, 8)


def test_mfs_members_under_dot_folders_are_not_read(tmp_path: Path) -> None:
    hidden = tmp_path / ".git" / "objects"
    hidden.mkdir(parents=True)
    (hidden / "CUSTFMT.mfs").write_text(_SAMPLE_MFS, encoding="utf-8")
    scan = ScanData(str(tmp_path), "2026-12-07T00:00:00Z", files=[], links=[])
    graph = {"files": [], "nodes": [], "links": [], "routes": [], "more_flows": []}
    assert build_screens(graph, scan, tmp_path) == []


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
                language="cobol",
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
