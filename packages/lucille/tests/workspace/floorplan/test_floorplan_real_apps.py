"""lucille floorplan on what real applications (AWS CardDemo) hold: transactions
a job's in-stream DFHCSDUP input defines, more long transaction walks than
flows, a dataset several programs lay out, and the map's wording."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lucille.scan.api import scan_repository
from lucille.workspace.floorplan import cli
from lucille.workspace.floorplan.datasets import _shown_first
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.scan_data import load_scan

CSDJOB = """//CSDJOB   JOB (ACCT),'CSD',CLASS=A
//STEP1    EXEC PGM=DFHCSDUP
//DFHCSD   DD  DSN=OEM.CICSTS.DFHCSD,DISP=SHR
//SYSIN    DD  *
 DEFINE TRANSACTION(ORD2) GROUP(SHOP) PROGRAM(ORDCALC)
 DEFINE TRANSACTION(ORD3) GROUP(SHOP) PROGRAM(GONEPGM)
 DEFINE TRANSACTION(ORD1) GROUP(SHOP) PROGRAM(ORDMAIN)
/*
"""


def test_transactions_a_job_defines_are_routes_and_screens(
    repo: Path, tmp_path: Path
) -> None:
    (repo / "jcl" / "CSDJOB.jcl").write_text(CSDJOB)
    db = tmp_path / "scan.db"
    scan_repository(repo, db, jobs=1)
    graph = build_graph(load_scan(db), repo)
    # ORD1, which the CSD member defines too, is one route, the CSD's
    assert sorted(r["p"] for r in graph["routes"]) == ["ORD1", "ORD2", "ORD3"]
    routes = {r["p"]: r for r in graph["routes"]}
    assert routes["ORD1"]["f"] == "cbl/ORDMAIN.cbl"
    # on the program it starts, or on the job when that is not here
    assert routes["ORD2"]["f"] == "cbl/ORDCALC.cbl"
    assert routes["ORD3"]["f"] == "jcl/CSDJOB.jcl"
    screens = {s["id"] for s in graph["screens"]}
    # a job is no screen
    assert "screen:tran:ORD2" in screens and "screen:tran:ORD3" not in screens
    assert "1 CICS CSD member," in graph["project"]["summary"]


def _layout(program: str, fields: int, member: str = "") -> dict[str, Any]:
    source = {"path": program, **({"member": member} if member else {})}
    view = {"fields": [{}] * fields}
    return {"program": program, "source": source, "records": [{"views": [view]}]}


def test_a_dataset_shows_its_copybook_layout_first_then_the_fullest() -> None:
    thin = _layout("A.cbl", 2)
    full = _layout("B.cbl", 9)
    book = _layout("C.cbl", 5, "ACCTREC")
    assert sorted([thin, full, book], key=_shown_first) == [book, full, thin]


def test_the_build_line_counts_health_as_the_badge_does() -> None:
    issues = [{"severity": s} for s in ("high", "medium", "medium", "low")]
    graph = {"health": {"issues": issues}}
    assert cli._health(graph) == "3 to look at (high 1, medium 2), 1 minor"
    graph["health"]["issues"] = issues[:1]
    assert cli._health(graph) == "1 to look at (high 1, medium 0)"
