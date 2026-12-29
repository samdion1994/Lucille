"""CodeRabbit's fourth review of the floorplan Data Lineage (Lucille PR 165):
an outside IMS card in Resources opens the lineage of its segment store."""

from __future__ import annotations

import json
from typing import Any

from tests.workspace.floorplan._ui_helpers import load_ui_files, run_node_json


def _run(items: list[dict[str, Any]]) -> Any:
    stub = (
        "globalThis.location = { hash: '' };\n"
        "globalThis.window = { Floorplan: { graph: {}, h: (s) => String(s), "
        "hk: (s) => String(s) } };\n"
    )
    script = (
        stub
        + load_ui_files("95-shell", ["00-context.js", "33-view-resources.js"])
        + "\nconst { lineageName, lineageKind } = window.ZL_SHELL;\n"
        + "const items = "
        + json.dumps(items)
        + ";\nprocess.stdout.write(JSON.stringify("
        "items.map((i) => [lineageName(i), lineageKind(i)])));"
    )
    return run_node_json(script)


def test_an_outside_ims_card_opens_its_segment_store() -> None:
    items = [
        # an ext.ims card: a segment no DBD here defines, badged IMS DB
        {"id": "n:ext.ims.SEG", "name": "SEG", "type": "IMS", "badge": "IMS DB"},
        # a segment a DBD here defines
        {
            "name": "SEG",
            "type": "IMS",
            "badge": "IMS SEGMENT",
            "devres": {"kind": "ims_segment", "schema": {"database": "DB1"}},
        },
        {"name": "CUST", "type": "DB2", "badge": "DB2 TABLE"},
        {"name": "A.B", "type": "PS", "dataset": True},
    ]
    assert _run(items) == [
        ["SEG", "ims_segment"],
        ["DB1.SEG", "ims_segment"],
        ["CUST", "db2_table"],
        ["A.B", "dataset"],
    ]
