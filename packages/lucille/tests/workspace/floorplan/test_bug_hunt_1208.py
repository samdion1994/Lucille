"""Regression tests for the floorplan, metrics and call-tree findings of the
2026-12-08 bug hunt, on a small CICS and batch checkout."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from lucille.scan import metrics
from lucille.scan.api import scan_repository
from lucille.workspace.floorplan import page
from lucille.workspace.floorplan.cli import main
from lucille.workspace.floorplan.describe import header_comments
from lucille.workspace.floorplan.impact import impact_of
from lucille.workspace.floorplan.purpose import purpose_of_text

PGMA = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PGMA.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-REC PIC X(80).
       PROCEDURE DIVISION.
           EXEC CICS READ FILE('ACCTF') INTO(WS-REC) RIDFLD(WS-REC)
           END-EXEC
           EXEC CICS XCTL PROGRAM('PGMB') END-EXEC
           GOBACK.
"""
PGMB = PGMA.replace("PGMA", "PGMB").replace(
    "           EXEC CICS XCTL PROGRAM('PGMB') END-EXEC\n", ""
)
WRT = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. WRT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-FILE ASSIGN TO OUTDD.
       DATA DIVISION.
       FILE SECTION.
       FD OUT-FILE.
       01 OUT-REC PIC X(80).
       PROCEDURE DIVISION.
           OPEN OUTPUT OUT-FILE
           WRITE OUT-REC
           CLOSE OUT-FILE
           GOBACK.
"""
CSD = """\
DEFINE TRANSACTION(TRNA) GROUP(APP) PROGRAM(PGMA)
DEFINE TRANSACTION(TRNB) GROUP(APP) PROGRAM(PGMB)
DEFINE FILE(ACCTF) GROUP(APP) DSNAME(P.ACCT.KSDS)
"""
WRTJOB = """\
//WRTJOB   JOB (ACCT),'W',CLASS=A
//*******************************************************************//
//* USE THIS JOB TO REBUILD THE EXTRACT FILE                        *//
//*******************************************************************//
//PREDEL   EXEC PGM=IEFBR14
//DD01     DD DSN=P.EXTRACT,DISP=(MOD,DELETE,DELETE),SPACE=(TRK,1)
//STEP05   EXEC PGM=WRT
//STEPLIB  DD DSN=P.LOADLIB,DISP=SHR
//OUTDD    DD DSN=P.EXTRACT,DISP=(NEW,CATLG,DELETE),SPACE=(TRK,1)
"""


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    for folder, name, text in (
        ("cbl", "PGMA.cbl", PGMA),
        ("cbl", "PGMB.cbl", PGMB),
        ("cbl", "WRT.cbl", WRT),
        ("csd", "APP.csd", CSD),
        ("jcl", "WRTJOB.jcl", WRTJOB),
    ):
        (root / folder).mkdir(parents=True, exist_ok=True)
        (root / folder / name).write_text(text)
    return root


@pytest.fixture
def built(shop: Path) -> dict[str, Any]:
    assert main(["build", str(shop), "--no-progress"]) == 0
    graph: dict[str, Any] = json.loads(
        (shop / "floorplan" / "graph.json").read_text("utf-8")
    )
    return graph


def test_xctl_is_not_a_dependency_in_the_blast_radius(shop: Path) -> None:
    # 4: every CICS program XCTLs to the menu, so counting XCTL made every
    # program depend on every other one.
    db = shop / "lucille-connections.db"
    scan_repository(shop, db, jobs=1)
    with closing(sqlite3.connect(db)) as con:
        graph = metrics.load_graph(con)
        ids = {row[1]: row[0] for row in con.execute("SELECT id, name FROM files")}
    assert ids["PGMB"] in graph.targets[ids["PGMA"]]  # still a target
    assert ids["PGMA"] not in graph.dependents[ids["PGMB"]]


def test_the_call_tree_names_xctl_and_leaves_out_the_load_library(
    shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 4 and 14: an XCTL target is a transfer, STEPLIB is not a dataset.
    from lucille.cli import main as lucille_main

    db = shop / "lucille-connections.db"
    scan_repository(shop, db, jobs=1)
    capsys.readouterr()
    assert lucille_main(["call-tree", "WRTJOB", "--db", str(db), "--summary"]) == 0
    out = capsys.readouterr().out
    datasets = out.split("load_libraries")[0]
    assert "P.LOADLIB" not in datasets
    assert lucille_main(["call-tree", "PGMA", "--db", str(db), "--summary"]) == 0
    assert "transfers" in capsys.readouterr().out


def test_impact_takes_a_bare_transaction_and_a_job(built: dict[str, Any]) -> None:
    # 5: a bare TRANSID was refused, and a job's impact was empty.
    assert impact_of(built, "TRNA")["target"]["name"] == "PGMA"
    job = impact_of(built, "WRTJOB")
    changes = [g for g in job["groups"] if g["key"] == "changes"]
    assert changes and changes[0]["items"][0]["name"] == "P.EXTRACT"


def test_a_route_points_at_its_program_and_its_definition(
    built: dict[str, Any],
) -> None:
    # 6: the route's file was the program but its line the CSD's.
    (route,) = [r for r in built["routes"] if r["p"] == "TRNB"]
    assert route["f"] == "cbl/PGMB.cbl" and route["l"] == 1
    assert route["def"] == {"f": "csd/APP.csd", "l": 2}


def test_a_cics_file_dataset_is_marked_and_a_pre_delete_is_no_writer(
    built: dict[str, Any],
) -> None:
    # 13: "CICS Files (0)"; 2026-12-07 leftover: IEFBR14 pre-delete counted
    # the job as a second writer.
    by_name = {d["name"]: d for d in built["datasets"]}
    assert by_name["P.ACCT.KSDS"]["cics_files"] == ["ACCTF"]
    assert by_name["P.EXTRACT"]["writers"] == ["cbl/WRT.cbl"]


def test_boxed_jcl_comments_lose_their_closing_slashes(
    built: dict[str, Any],
) -> None:
    # 13: "... in batch. *//." in the Types description.
    (job,) = [f for f in built["files"] if f["p"] == "jcl/WRTJOB.jcl"]
    assert "*//" not in job["d"] and "rebuild the extract file" in job["d"]
    assert purpose_of_text(WRTJOB, "jcl", "WRTJOB").endswith("extract file")
    assert header_comments(WRTJOB) == ["USE THIS JOB TO REBUILD THE EXTRACT FILE"]


def test_build_reads_the_checkouts_scan_database(
    shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 12: build scanned again into .cache/scan.db although lu scan had
    # written lucille-connections.db.
    db = shop / "lucille-connections.db"
    scan_repository(shop, db, jobs=1, store_results=True)
    assert main(["build", str(shop), "--no-progress"]) == 0
    assert not (shop / "floorplan" / ".cache" / "scan.db").exists()
    capsys.readouterr()
    assert main(["query", str(shop / "floorplan"), "facts", "PGMA"]) == 0
    assert "PGMA" in capsys.readouterr().out


def test_the_shell_has_no_coming_soon_entry_and_screens_skip_mq() -> None:
    source = (Path(page.__file__).parent / "ui" / "95-stitch-shell.js").read_text(
        "utf-8"
    )
    # 13: no "Mock Tests: Coming soon" in the sidebar
    assert 'data-view="mock" title="Mock Tests (Coming soon)"' not in source
    # 13: an MQ message program has no screen
    assert "!t.includes('MQ') || t.includes('BMS') || t.includes('MFS')" in source
    assert "d.cics_files?.length" in source


def test_the_mcp_map_tool_answers_facts(shop: Path, built: dict[str, Any]) -> None:
    # 10: floorplan_map had no facts, which `lu floorplan query` has.
    from lucille.workspace.agent import CobolTools, ProjectConfig, Workspace

    tools = CobolTools(Workspace(shop, ProjectConfig()))
    answer = tools.floorplan_map("facts", id="PGMA")["answer"]
    assert answer["items"] and "PGMA" in json.dumps(answer["items"])
