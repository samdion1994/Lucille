"""The 3270 preview names input fields, as it names output fields (issue
185), for IMS MFS and CICS BMS maps alike, so both renderings stay in step."""

from __future__ import annotations

import json

from tests.workspace.floorplan._ui_helpers import (
    load_ui_files,
    load_ui_text,
    run_node_json,
)


def _texts(fields: list[dict[str, object]]) -> list[str]:
    stub = (
        "globalThis.location = { hash: '' };\n"
        "globalThis.window = { Floorplan: { graph: {}, h: (s) => String(s), "
        "hk: (s) => String(s) } };\n"
    )
    script = (
        stub
        + load_ui_files("95-shell", ["00-context.js", "35b-screen-3270.js"])
        + f"\nconst fs = {json.dumps(fields)};\n"
        + "console.log(JSON.stringify(fs.map((f) => window.ZL_SHELL.screen3270.fieldText(f))));\n"
    )
    texts: list[str] = run_node_json(script)
    return texts


FIELDS = [
    {"k": "input", "n": "CUSTID", "l": 8},
    {"k": "input", "n": "CUSTOMERNO", "l": 6},
    {"k": "input", "n": "PASSWD", "l": 8, "a": ["DRK"]},
    {"k": "input", "l": 4},
    {"k": "input", "n": "PREFILL", "l": 8, "i": "ABC"},
    {"k": "output", "n": "ERRMSG", "l": 60},
]


def test_input_fields_show_their_name_bms_and_mfs_alike() -> None:
    assert _texts(FIELDS) == [
        "CUSTID",
        "CUSTOM",
        "PASSWD",
        "",
        "ABC",
        "ERRMSG",
    ]


def test_an_unnamed_dark_input_stays_masked() -> None:
    assert _texts([{"k": "input", "l": 4, "a": ["DRK"]}]) == ["****"]


def test_the_preview_passes_no_map_kind() -> None:
    shell = load_ui_text("95-shell/35b-screen-3270.js")
    assert "fieldText(f)" in shell
    assert "fieldText(f, " not in shell
