"""Business rules, complexity and interfaces for the map's modes
(``rules.py`` reading the scan's tables, ``modes.py``'s interfaces,
``ui/20-rules.js``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lucille.workspace.floorplan import page
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.modes import build_architect
from lucille.workspace.floorplan.rules import MAX_RULES, build_rules
from lucille.workspace.floorplan.scan_data import (
    ScanData,
    ScanFile,
    ScanLink,
    load_scan,
)


def test_build_rules_keeps_programs_with_rules_and_all_complexity() -> None:
    row = ["Checks X", "validation", 1, "code", "", ""]
    none = {"validation": 0, "calculation": 0, "decision": 0}
    scan = ScanData(
        "/r",
        "t",
        [],
        [],
        rules={
            "c/A.cbl": {
                "rules": [row] * (MAX_RULES + 5),
                "counts": {**none, "validation": MAX_RULES + 5},
                "complexity": {"max": 3},
            },
            "c/B.cbl": {"rules": [], "counts": none, "complexity": {"max": 1}},
        },
    )
    rules, complexity = build_rules(scan)
    assert list(rules) == ["c/A.cbl"]  # B has nothing to list or count
    assert len(rules["c/A.cbl"]["rules"]) == MAX_RULES
    assert rules["c/A.cbl"]["counts"]["validation"] == MAX_RULES + 5
    assert set(complexity) == {"c/A.cbl", "c/B.cbl"}


def test_the_graph_carries_rules_and_complexity_from_the_scan(
    db: Path, repo: Path
) -> None:
    scan = load_scan(db)
    assert "cbl/ORDMAIN.cbl" in scan.rules  # read from program_metrics
    graph = build_graph(scan, repo)
    assert "complexity" in graph["code"]["cbl/ORDMAIN.cbl"]
    assert "rules" in graph and "interfaces" in graph["architect"]


def _node(i: str, label: str, **more: Any) -> dict[str, Any]:
    return {
        "id": i,
        "parent": "ext.datasets",
        "label": label,
        "kind": "external",
        "summary": label + ".",
        **more,
    }


def test_interfaces_name_what_comes_in_and_goes_out() -> None:
    graph: dict[str, Any] = {
        "routes": [],
        "files": [
            {"p": "c/BAT.cbl", "n": "programs", "loc": 300, "name": "BAT"},
            {"p": "c/MQP.cbl", "n": "programs", "loc": 100, "name": "MQP"},
            {"p": "j/JOB.jcl", "n": "batch", "loc": 20, "name": "JOB"},
        ],
        "nodes": [
            _node("ext.datasets.IN.FEED", "IN.FEED", dataset="IN.FEED"),
            _node("ext.datasets.OUT.RPT", "OUT.RPT", dataset="OUT.RPT"),
            _node("ext.datasets.BOTH", "BOTH", dataset="BOTH"),
            _node("ext.datasets.TMP", "&&TMP", dataset="&&TMP"),
        ],
        "links": [
            {"a": "f:c/MQP.cbl", "b": "n:x", "k": "call", "w": 1, "names": ["MQPUT1"]},
            {"a": "f:j/JOB.jcl", "b": "f:c/BAT.cbl", "k": "call", "w": 1},
        ],
        "datasets": [
            {"name": "IN.FEED", "readers": ["c/BAT.cbl"], "writers": []},
            # the job's DD on the report (DISP=OLD) is not a program reading it
            {"name": "OUT.RPT", "readers": ["j/JOB.jcl"], "writers": ["c/BAT.cbl"]},
            {"name": "BOTH", "readers": ["c/BAT.cbl"], "writers": ["c/MQP.cbl"]},
            {"name": "&&TMP", "readers": ["c/BAT.cbl"], "writers": []},
        ],
        "flows": [],
        "code": {"c/BAT.cbl": {"complexity": {"max": 42}}},
    }
    scan = ScanData(
        "/r",
        "t",
        [
            ScanFile(1, "c/BAT.cbl", "cobol", "program", "BAT", "ok"),
            ScanFile(2, "c/MQP.cbl", "cobol", "program", "MQP", "ok"),
            ScanFile(3, "j/JOB.jcl", "jcl", "job", "JOB", "ok"),
        ],
        [
            ScanLink(3, "", "executes", "BAT", "program", 1, "resolved", 2),
            ScanLink(3, "", "executes", "FTP", "program", None, "unresolved", 3),
        ],
    )
    board = build_architect(graph, scan)
    by_kind = {x["kind"]: x for x in board["interfaces"]}
    assert set(by_kind) == {"mq", "transfer", "in", "out"}
    assert by_kind["mq"]["users"] == ["f:c/MQP.cbl"]
    assert by_kind["transfer"]["users"] == ["f:j/JOB.jcl"]
    assert by_kind["in"]["label"] == "IN.FEED"  # not the temporary dataset
    assert by_kind["out"]["ref"] == "n:ext.datasets.OUT.RPT"
    hot = {x["ref"]: x for x in board["hot"]}
    assert hot["f:c/BAT.cbl"]["cc"] == 42


def test_the_page_has_the_rules_panel() -> None:
    scripts = page._ui_scripts()
    assert "ui/20-rules.js" in scripts
    assert scripts.index("ui/10-modes.js") < scripts.index("ui/20-rules.js")


def test_an_older_scan_says_why_there_are_no_rules(db: Path, repo: Path) -> None:
    scan = load_scan(db)
    older = ScanData(scan.repo_root, scan.scanned_at, scan.files, scan.links, version=3)
    notes: list[str] = []
    graph = build_graph(older, repo, warnings=notes)
    assert graph["rules"] == {}
    assert any("schema version 3" in n for n in notes)
