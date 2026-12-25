"""Batch or online, for IMS programs, in the map: the floorplan reads the
region type the scan finds (JCL, IMS system definition, code), so a DL/I
batch program or a BMP is no IMS transaction, and the transactions an IMS
system definition holds reach the Transactions menu."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.scan import api as scan_api
from lucille.workspace.floorplan.architect_diagram import ims_regions, online_evidence
from lucille.workspace.floorplan.modes import _sides
from lucille.workspace.floorplan.scan_data import ScanData, load_scan
from lucille.workspace.floorplan.screens import _entry_programs

_HEAD = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. {name}.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01  GU-FUNC  PIC X(4) VALUE 'GU  '.\n"
    "       01  GN-FUNC  PIC X(4) VALUE 'GN  '.\n"
    "       01  ISRT-FUNC PIC X(4) VALUE 'ISRT'.\n"
    "       01  MSG-AREA PIC X(80).\n"
    "       01  SSA      PIC X(9) VALUE 'CUSTSEG  '.\n"
    "       LINKAGE SECTION.\n"
    "       01  IOPCB    PIC X(32).\n"
    "       01  DBPCB    PIC X(32).\n"
    "       PROCEDURE DIVISION USING IOPCB DBPCB.\n"
)
_MESSAGES = (
    "           CALL 'CBLTDLI' USING GU-FUNC IOPCB MSG-AREA.\n"
    "           CALL 'CBLTDLI' USING ISRT-FUNC IOPCB MSG-AREA.\n"
)
_DATABASE = "           CALL 'CBLTDLI' USING GN-FUNC IOPCB MSG-AREA SSA.\n"


def _program(name: str, body: str) -> str:
    return _HEAD.format(name=name) + body + "           GOBACK.\n"


FILES = {
    "ims/APPS.gen": (
        "         APPLCTN PSB=ACCTINQ,PGMTYPE=TP\n"
        "*        APPLCTN PSB=OLDPGM,PGMTYPE=TP\n"
        "         TRANSACT CODE=(INQ1,INQ2)\n"
        "         APPLCTN PSB=QBMP,PGMTYPE=BATCH\n"
    ),
    # PROGRAM-ID MAIN: the scan resolves PSB=ACCTINQ by the member name.
    "src/ACCTINQ.cbl": _program("MAIN", _MESSAGES),
    "src/QBMP.cbl": _program("QBMP", _MESSAGES),
    "src/DLIENT.cbl": _program(
        "DLIENT",
        "       MAIN-PARA.\n           ENTRY 'DLITCBL' USING IOPCB DBPCB.\n"
        + _DATABASE,
    ),
    "src/DBONLY.cbl": _program("DBONLY", _DATABASE),
}


@pytest.fixture(scope="module")
def scan(tmp_path_factory: pytest.TempPathFactory) -> ScanData:
    root = tmp_path_factory.mktemp("imsmap")
    for rel, text in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    db = root / "scan.db"
    scan_api.scan_repository(root, db, jobs=1)
    return load_scan(db, include_flow_nodes=False)


def test_the_map_reads_each_program_s_region(scan: ScanData) -> None:
    assert ims_regions(scan) == {
        "src/ACCTINQ.cbl": "MPP",
        "src/QBMP.cbl": "BMP",  # it reads messages, but the sysgen says BMP
        "src/DLIENT.cbl": "DLI",
    }
    evidence = online_evidence(scan)
    assert "ims_online" in evidence["src/ACCTINQ.cbl"]
    assert "ims_batch" in evidence["src/QBMP.cbl"]
    assert evidence["src/DBONLY.cbl"] == {"ims"}  # a DL/I call says nothing


def test_only_mpp_programs_are_on_the_online_side(scan: ScanData) -> None:
    online, batch = _sides({"files": [], "routes": []}, scan)
    assert "src/ACCTINQ.cbl" in online
    for path in ("src/QBMP.cbl", "src/DLIENT.cbl", "src/DBONLY.cbl"):
        assert path not in online
    assert {"src/QBMP.cbl", "src/DLIENT.cbl"} <= batch


def test_a_defined_transaction_reaches_the_transactions_menu(scan: ScanData) -> None:
    by_id = {ep.id: ep for ep in scan.entry_points}
    started = {by_id[i].name: path for i, path in _entry_programs(scan).items()}
    assert started["INQ1"] == started["INQ2"] == "src/ACCTINQ.cbl"
    kinds = {ep.kind for ep in scan.entry_points}
    assert "ims_transaction" in kinds


def test_the_system_definition_is_a_card_of_its_own() -> None:
    from lucille.workspace.floorplan.graph import _KIND_WORD, _PART_OF_KIND

    assert _PART_OF_KIND["imsgen"] == "online"
    assert _KIND_WORD["imsgen"] == "IMS system definition"


def test_each_transaction_code_is_its_own_menu_entry(scan: ScanData) -> None:
    from lucille.workspace.floorplan.screens import _add_entry_transactions

    added: list[str] = []
    programs = {f.path for f in scan.files if f.kind == "program"}
    _add_entry_transactions(
        scan, programs, set(), {}, {}, lambda sid, *a, **k: added.append(sid)
    )
    assert {"screen:imstran:INQ1", "screen:imstran:INQ2"} <= set(added)
    # a program a CICS transaction already started keeps its IMS codes
    started = set(programs)
    again: list[str] = []
    _add_entry_transactions(
        scan, programs, started, {}, {}, lambda sid, *a, **k: again.append(sid)
    )
    assert {"screen:imstran:INQ1", "screen:imstran:INQ2"} == set(again)


def test_a_bmp_an_mpp_calls_is_on_both_sides(tmp_path: Path) -> None:
    files = {
        "ims/APPS.gen": (
            "         APPLCTN PSB=TOP,PGMTYPE=TP\n"
            "         TRANSACT CODE=TOP1\n"
            "         APPLCTN PSB=SUBBMP,PGMTYPE=BATCH\n"
        ),
        "src/TOP.cbl": _program("TOP", _MESSAGES + "           CALL 'SUBBMP'.\n"),
        "src/SUBBMP.cbl": _program("SUBBMP", _DATABASE),
    }
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    scan_api.scan_repository(tmp_path, tmp_path / "scan.db", jobs=1)
    online, batch = _sides({"files": [], "routes": []}, load_scan(tmp_path / "scan.db"))
    assert "src/SUBBMP.cbl" in online
    assert "src/SUBBMP.cbl" in batch
