"""CodeRabbit's third review of the floorplan Data Lineage (Lucille PR 165):
the CRUD view's bare IMS segment name is not a store of its own when the
scan says which DBD every call used."""

from __future__ import annotations

from typing import Any

from lucille.scan.api import STORE_DATASET, STORE_IMS_SEGMENT
from lucille.workspace.floorplan.lineage import _find_store_index, build_lineage
from lucille.workspace.floorplan.scan_data import (
    ScanData,
    ScanDataRelation,
    ScanFile,
)
from tests.workspace.floorplan.test_floorplan_lineage_review import _link

FILES = [
    ScanFile(
        1,
        "d/DB1.dbd",
        "dbd",
        "dbd",
        "DB1",
        "ok",
        defines={"dbd": ["DB1"], "ims_segment": ["SEG"]},
    ),
    ScanFile(
        2,
        "d/DB2.dbd",
        "dbd",
        "dbd",
        "DB2",
        "ok",
        defines={"dbd": ["DB2"], "ims_segment": ["SEG"]},
    ),
    ScanFile(3, "p/W.cbl", "cobol", "program", "W", "ok"),
    ScanFile(4, "p/U.cbl", "cobol", "program", "U", "ok"),
]
GRAPH: dict[str, Any] = {
    "nodes": [],
    # the CRUD matrix keys every DL/I use by its bare segment name
    "crud": {"stores": [{"name": "SEG", "kind": "ims_segment", "ref": "c:SEG"}]},
}
REL = ScanDataRelation("A", STORE_DATASET, "DB1.SEG", STORE_IMS_SEGMENT, program="W")


def _use(fid: int, prog: str, detail: dict[str, Any]) -> Any:
    return _link(
        fid,
        prog,
        "uses_ims_segment",
        "SEG",
        "ims_segment",
        detail,
        source_kind="program",
    )


def test_a_qualified_use_adds_no_bare_alias() -> None:
    scan = ScanData(
        "", "", FILES, [_use(3, "W", {"dbd": "DB1"})], version=12, data_relations=[REL]
    )
    stores = build_lineage(GRAPH, scan)["stores"]
    names = {s["name"] for s in stores if s["kind"] == STORE_IMS_SEGMENT}
    assert names == {"DB1.SEG"}
    # a bare query finds the one store the segment has
    found = _find_store_index(stores, "SEG")
    assert isinstance(found, int) and stores[found]["name"] == "DB1.SEG"
    assert stores[found]["ref"] == "c:SEG"


def test_an_unresolved_use_keeps_its_own_store() -> None:
    links = [_use(3, "W", {"dbd": "DB1"}), _use(4, "U", {"dli_function_code": "GU"})]
    scan = ScanData("", "", FILES, links, version=12, data_relations=[REL])
    stores = build_lineage(GRAPH, scan)["stores"]
    names = {s["name"] for s in stores if s["kind"] == STORE_IMS_SEGMENT}
    assert names == {"DB1.SEG", "SEG@U"}
