"""Tests for floorplan data lineage (``lineage.py``, ``graph.lineage``,
``lu floorplan query ... lineage``, ``GET /api/lineage``, and
``ui/97-lineage.js``)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from lucille.scan.api import (
    STORE_DATASET,
    STORE_DB2,
    STORE_IMS_SEGMENT,
    STORE_VSAM,
    scan_repository,
)
from lucille.workspace.floorplan import page, serve
from lucille.workspace.floorplan.cli import main
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.lineage import build_lineage, lineage_of
from lucille.workspace.floorplan.query import GraphQuery
from lucille.workspace.floorplan.scan_data import (
    ScanData,
    ScanFile,
    ScanLink,
    load_scan,
)

PROG_A = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROGA.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-F  ASSIGN TO INDD.
           SELECT OUT-F ASSIGN TO OUTDD
               ORGANIZATION IS INDEXED
               ACCESS MODE IS DYNAMIC
               RECORD KEY IS OUT-K.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-F.
       01  IN-REC PIC X(80).
       FD  OUT-F.
       01  OUT-REC.
           05 OUT-K PIC X(10).
           05 OUT-V PIC X(70).
       WORKING-STORAGE SECTION.
       01  GU-FUNC  PIC X(4) VALUE 'GU  '.
       01  SSA-CUST PIC X(9) VALUE 'CUSTSEG '.
       01  PCB-1    PIC X(10).
       01  IO-1     PIC X(80).
       PROCEDURE DIVISION.
           OPEN INPUT IN-F
           OPEN OUTPUT OUT-F
           READ IN-F
           CALL 'CBLTDLI' USING GU-FUNC PCB-1 IO-1 SSA-CUST
           WRITE OUT-REC
           EXEC SQL
             INSERT INTO APP.SUMMARY (K) VALUES (:WS-K)
           END-EXEC
           CLOSE IN-F OUT-F
           GOBACK.
"""

JOB_A = """\
//JOBA     JOB (A),'FLOW'
//S1       EXEC PGM=SORT
//SORTIN   DD DSN=APP.RAW.DATA,DISP=SHR
//SORTOUT  DD DSN=APP.STAGE.DATA,DISP=(NEW,CATLG,DELETE)
//S2       EXEC PGM=PROGA
//INDD     DD DSN=APP.STAGE.DATA,DISP=SHR
//OUTDD    DD DSN=APP.MASTER.VSAM.KSDS,DISP=SHR
"""

DBD_A = """\
         DBD   NAME=CUSTDBD,ACCESS=HDAM
         SEGM  NAME=CUSTSEG,BYTES=80
         DBDGEN
         END
"""


def _build_map(tmp_path: Path) -> tuple[Path, dict[str, object]]:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "PROGA.cbl").write_text(PROG_A, encoding="utf-8")
    (repo / "JOBA.jcl").write_text(JOB_A, encoding="utf-8")
    (repo / "CUSTDBD.dbd").write_text(DBD_A, encoding="utf-8")
    db = tmp_path / "scan.db"
    scan_repository(repo, db)
    scan = load_scan(db)
    assert scan.version == 12
    assert len(scan.data_relations) > 0
    graph = build_graph(scan, repo)
    out_dir = tmp_path / "map"
    out_dir.mkdir()
    (out_dir / "graph.json").write_text(json.dumps(graph), encoding="utf-8")
    return out_dir, graph


def test_graph_lineage_and_query(tmp_path: Path) -> None:
    out_dir, graph = _build_map(tmp_path)
    lin = graph["lineage"]
    assert isinstance(lin, dict)
    stores = {s["name"]: s for s in lin["stores"]}
    assert stores["APP.RAW.DATA"]["kind"] == STORE_DATASET
    assert stores["APP.STAGE.DATA"]["kind"] == STORE_DATASET
    assert stores["APP.MASTER.VSAM.KSDS"]["kind"] == STORE_VSAM
    assert stores["APP.SUMMARY"]["kind"] == STORE_DB2
    assert stores["CUSTSEG"]["kind"] == STORE_IMS_SEGMENT
    assert stores["CUSTSEG"].get("dbd") == "CUSTDBD"

    # Multi-hop lineage_of
    res = lineage_of(graph, "APP.MASTER.VSAM.KSDS")
    assert res["store"]["name"] == "APP.MASTER.VSAM.KSDS"
    preds = {p["name"]: p["depth"] for p in res["predecessors"]}
    assert preds["APP.STAGE.DATA"] == 1
    assert preds["CUSTSEG"] == 1
    assert preds["APP.RAW.DATA"] == 2
    assert "PROGA" in res["programs"]
    assert "SORT" in res["programs"]
    assert "JOBA" in res["jobs"]

    # Direction filter
    down_only = lineage_of(graph, "APP.RAW.DATA", direction="downstream", max_depth=1)
    assert down_only["predecessors"] == []
    assert [s["name"] for s in down_only["successors"]] == ["APP.STAGE.DATA"]

    # Lookup by s:<index> and error on unknown
    idx = next(i for i, s in enumerate(lin["stores"]) if s["name"] == "APP.SUMMARY")
    assert lineage_of(graph, f"s:{idx}")["store"]["name"] == "APP.SUMMARY"
    assert "error" in lineage_of(graph, "DOES.NOT.EXIST")
    assert "error" in lineage_of(graph, "   ")

    # GraphQuery and CLI `lu floorplan query <map> lineage <store>`
    q_res = GraphQuery(graph).run("lineage", ["APP.MASTER.VSAM.KSDS"])
    assert q_res["store"]["name"] == "APP.MASTER.VSAM.KSDS"

    assert main(["query", str(out_dir), "lineage", "APP.MASTER.VSAM.KSDS"]) == 0


def test_lineage_fallback_on_synthetic_scan_without_stored_relations() -> None:
    files = [
        ScanFile(1, "j/J1.jcl", "jcl", "job", "J1", "ok"),
        ScanFile(2, "c/P1.cbl", "cobol", "program", "P1", "ok"),
    ]
    links = [
        ScanLink(
            1,
            "J1",
            "executes",
            "P1",
            "program",
            2,
            "resolved",
            2,
            {"step": "S1"},
            "job",
        ),
        ScanLink(
            1,
            "J1",
            "depends_on_dataset",
            "IN.FILE",
            "dataset",
            None,
            "external",
            3,
            {"step": "S1", "ddname": "INDD", "disp": "SHR"},
            "job",
        ),
        ScanLink(
            1,
            "J1",
            "creates_dataset",
            "OUT.FILE",
            "dataset",
            None,
            "external",
            4,
            {"step": "S1", "ddname": "OUTDD", "disp": "NEW,CATLG"},
            "job",
        ),
    ]
    scan = ScanData("", "", files, links, version=11)
    built = build_lineage({"nodes": [], "files": [], "crud": {"stores": []}}, scan)
    assert len(built["edges"]) == 1
    s = built["stores"][built["edges"][0]["s"]]
    t = built["stores"][built["edges"][0]["t"]]
    assert (s["name"], t["name"]) == ("IN.FILE", "OUT.FILE")


def test_rendered_page_includes_lineage_ui_and_nav(tmp_path: Path) -> None:
    _, graph = _build_map(tmp_path)
    html = page.render_page(graph)
    assert "ui/97-lineage.js" in html
    assert 'data-view="lineage"' in html
    assert "ZL_OPEN_LINEAGE" in html
    assert "APP.MASTER.VSAM.KSDS" in html


def test_server_api_lineage_endpoint(tmp_path: Path) -> None:
    out_dir, _ = _build_map(tmp_path)
    repo = tmp_path / "repo"
    state = serve.MapServer(repo, out_dir, None)
    http = serve.start(state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        headers = {"x-floorplan-token": state.token}
        # All stores
        req = urllib.request.Request(
            f"http://127.0.0.1:{state.port}/api/lineage", headers=headers
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            all_data = json.loads(resp.read().decode())
        assert len(all_data["stores"]) >= 4
        assert len(all_data["edges"]) >= 3

        # Specific store
        req2 = urllib.request.Request(
            f"http://127.0.0.1:{state.port}/api/lineage?store=APP.MASTER.VSAM.KSDS&direction=upstream&depth=2",
            headers=headers,
        )
        with urllib.request.urlopen(req2, timeout=5) as resp2:
            one = json.loads(resp2.read().decode())
        assert one["store"]["name"] == "APP.MASTER.VSAM.KSDS"
        assert one["successors"] == []
        assert any(p["name"] == "APP.RAW.DATA" for p in one["predecessors"])

        # Unknown store returns 404
        req3 = urllib.request.Request(
            f"http://127.0.0.1:{state.port}/api/lineage?store=NO.SUCH.STORE",
            headers=headers,
        )
        try:
            urllib.request.urlopen(req3, timeout=5)
            raise AssertionError("expected 404 for unknown store")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
    finally:
        http.stopping.set()
        http.shutdown()
        http.server_close()


def test_lineage_ambiguous_store_and_standalone_dataset_crud_stores() -> None:
    graph = {
        "nodes": [
            {"id": "ext.datasets.shared", "dataset": "SHARED.NAME"},
        ],
        "files": [],
        "datasets": [
            {"name": "STANDALONE.VSAM.FILE", "cics_files": ["STFILE"]},
            {"name": "STANDALONE.SEQ.FILE"},
        ],
        "crud": {
            "stores": [
                {
                    "name": "SHARED.NAME",
                    "kind": "dataset",
                    "ref": "n:ext.datasets.shared",
                },
                {"name": "SHARED.NAME", "kind": "table", "ref": "n:ext.db2.shared"},
                {
                    "name": "STANDALONE.SEG",
                    "kind": "ims_segment",
                    "ref": "n:ext.ims.seg",
                },
            ]
        },
    }
    scan = ScanData("", "", [], [], version=12)
    built = build_lineage(graph, scan)
    graph["lineage"] = built
    by_key = {(s["name"], s["kind"]): s for s in built["stores"]}
    assert ("STANDALONE.VSAM.FILE", STORE_VSAM) in by_key
    assert by_key[("STANDALONE.VSAM.FILE", STORE_VSAM)]["cics_files"] == ["STFILE"]
    assert ("STANDALONE.SEQ.FILE", STORE_DATASET) in by_key
    assert ("STANDALONE.SEG", STORE_IMS_SEGMENT) in by_key
    assert ("SHARED.NAME", STORE_DATASET) in by_key
    assert ("SHARED.NAME", STORE_DB2) in by_key

    # Ambiguous name returns a helpful error naming s:<index>
    ambig = lineage_of(graph, "SHARED.NAME")
    assert "error" in ambig
    assert "more than one store" in ambig["error"]
    # Picking by map ref disambiguates
    picked = lineage_of(graph, "n:ext.db2.shared")
    assert picked["store"]["kind"] == STORE_DB2
