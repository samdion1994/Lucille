"""The 3270 preview names input fields, as it names output fields (issue
185), for IMS MFS and CICS BMS maps alike, so both renderings stay in step."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from lucille.workspace.floorplan import page

UI = Path(page.__file__).parent / "ui"


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("no node here")
    return node


def _preview_function(name: str) -> str:
    shell = (UI / "95-stitch-shell.js").read_text("utf-8")
    start = shell.index(f"      function {name}(")
    return shell[start : shell.index("\n      }\n", start) + 8]


def _texts(fields: list[dict[str, object]]) -> list[str]:
    script = (
        _preview_function("fieldName")
        + _preview_function("fieldText")
        + f"const fs = {json.dumps(fields)};\n"
        + "console.log(JSON.stringify(fs.map((f) => fieldText(f))));\n"
    )
    done = subprocess.run(
        [_node(), "-"], input=script, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]
    texts: list[str] = json.loads(done.stdout)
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
    shell = (UI / "95-stitch-shell.js").read_text("utf-8")
    assert "fieldText(f)" in shell
    assert "fieldText(f, " not in shell
