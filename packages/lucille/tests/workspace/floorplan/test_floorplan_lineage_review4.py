"""CodeRabbit's fourth review of the floorplan Data Lineage (Lucille PR 165):
an outside IMS card in Resources opens the lineage of its segment store."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import serve

UI = Path(serve.__file__).parent / "ui"


def _function(source: str, name: str) -> str:
    start = source.index(f"  function {name}(item)")
    return source[start : source.index("\n  }\n", start) + 4]


def _run(items: list[dict[str, Any]]) -> Any:
    node = shutil.which("node")
    if node is None:
        pytest.skip("no node here")
    shell = (UI / "95-stitch-shell.js").read_text("utf-8")
    script = (
        _function(shell, "lineageKind")
        + _function(shell, "lineageName")
        + "const items = "
        + json.dumps(items)
        + ";\nprocess.stdout.write(JSON.stringify("
        "items.map((i) => [lineageName(i), lineageKind(i)])));"
    )
    done = subprocess.run(
        [node, "-e", script], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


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
