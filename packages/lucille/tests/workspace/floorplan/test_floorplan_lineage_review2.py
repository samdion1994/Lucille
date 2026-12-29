"""CodeRabbit's second review of the floorplan Data Lineage (Lucille PR 165):
a bare IMS segment store kept beside its qualified twin, and the Resources
view opening a segment by its database."""

from __future__ import annotations

from typing import Any

from lucille.scan.api import STORE_DATASET, STORE_IMS_SEGMENT
from lucille.workspace.floorplan.lineage import _find_store_index, build_lineage
from lucille.workspace.floorplan.scan_data import ScanData, ScanDataRelation
from tests.workspace.floorplan.test_floorplan_lineage_review import _lineage_js


def _built() -> dict[str, Any]:
    rels = [
        ScanDataRelation("A", STORE_DATASET, "DB1.SEG", STORE_IMS_SEGMENT, program="P"),
    ]
    graph: dict[str, Any] = {
        "nodes": [],
        "crud": {"stores": [{"name": "SEG", "kind": "ims_segment"}]},
    }
    return build_lineage(
        graph, ScanData("", "", [], [], version=12, data_relations=rels)
    )


def test_a_bare_segment_store_stays_beside_its_qualified_twin() -> None:
    stores = _built()["stores"]
    names = {(s["name"], s["kind"]) for s in stores}
    assert {("SEG", STORE_IMS_SEGMENT), ("DB1.SEG", STORE_IMS_SEGMENT)} <= names
    bare = _find_store_index(stores, "SEG")
    assert isinstance(bare, int) and stores[bare]["name"] == "SEG"
    both = _find_store_index(stores, "DB1.SEG")
    assert isinstance(both, int) and stores[both]["name"] == "DB1.SEG"


def test_a_database_qualified_name_finds_the_bare_segment_of_that_database() -> None:
    stores = [
        {"name": "SEG", "kind": STORE_IMS_SEGMENT, "dbd": "DB1", "in": 0, "out": 0},
        {"name": "OTHER", "kind": STORE_IMS_SEGMENT, "dbd": "DB2", "in": 0, "out": 0},
    ]
    assert _find_store_index(stores, "DB1.SEG") == 0
    assert _find_store_index(stores, "DB2.SEG") == []
    body = (
        "\nprocess.stdout.write(JSON.stringify(["
        "window.ZL_LINEAGE_SUMMARY('DB1.SEG', 'ims_segment')?.name ?? null,"
        "window.ZL_LINEAGE_SUMMARY('DB2.SEG', 'ims_segment')?.name ?? null,"
        "]));"
    )
    assert _lineage_js(stores, [], body) == ["SEG", None]


def test_the_browser_picks_the_bare_segment_before_a_qualified_one() -> None:
    stores = [
        {"name": "DB1.SEG", "kind": STORE_IMS_SEGMENT, "in": 1, "out": 0},
        {"name": "DB2.SEG", "kind": STORE_IMS_SEGMENT, "in": 0, "out": 0},
        {"name": "SEG", "kind": STORE_IMS_SEGMENT, "in": 0, "out": 0},
    ]
    body = (
        "\nprocess.stdout.write(JSON.stringify(["
        "window.ZL_LINEAGE_SUMMARY('SEG', 'ims_segment')?.name,"
        "window.ZL_LINEAGE_SUMMARY('DB2.SEG', 'ims_segment')?.name,"
        "]));"
    )
    assert _lineage_js(stores, [], body) == ["SEG", "DB2.SEG"]


def test_resources_open_an_ims_segment_by_its_database() -> None:
    from tests.workspace.floorplan._ui_helpers import load_ui_text

    shell = load_ui_text("95-shell/33-view-resources.js")
    assert shell.count("ZL_OPEN_LINEAGE?.(lineageName(") == 2
    fn = shell[shell.index("function lineageName(item)") :]
    fn = fn[: fn.index("\n  }\n")]
    assert "devres?.schema?.database" in fn
