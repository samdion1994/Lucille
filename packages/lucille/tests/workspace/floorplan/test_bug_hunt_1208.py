"""Regression tests for the floorplan, metrics and call-tree findings of the
2026-12-08 bug hunt, on a small CICS and batch checkout."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lucille.scan.api import scan_repository
from lucille.workspace.floorplan.cli import main
from lucille.workspace.floorplan.describe import header_comments
from lucille.workspace.floorplan.impact import impact_of
from lucille.workspace.floorplan.purpose import purpose_of_text
from tests._platform import symlink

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
        (shop / ".lucille" / "floorplan" / "graph.json").read_text("utf-8")
    )
    return graph


def test_the_call_tree_names_xctl_and_leaves_out_the_load_library(
    shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 4 and 14: an XCTL target is a transfer, STEPLIB is not a dataset.
    from lucille.cli import main as lucille_main

    db = shop / ".lucille" / "lucille-connections.db"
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
    db = shop / ".lucille" / "lucille-connections.db"
    scan_repository(shop, db, jobs=1, store_results=True)
    assert main(["build", str(shop), "--no-progress"]) == 0
    assert not (shop / ".lucille" / "floorplan" / ".cache" / "scan.db").exists()
    capsys.readouterr()
    assert main(["query", str(shop / ".lucille" / "floorplan"), "facts", "PGMA"]) == 0
    assert "PGMA" in capsys.readouterr().out


def test_build_keeps_storing_results_in_the_checkouts_database(
    shop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # review of PR 141: the check was "the database sits in the repo root",
    # false once it moved into .lucille/, so a build dropped COBOL results
    from lucille.workspace.floorplan import cli as floorplan_cli

    db = shop / ".lucille" / "lucille-connections.db"
    scan_repository(shop, db, jobs=1, store_results=True)
    seen: list[bool] = []
    real = floorplan_cli._scan

    def spy(*args: Any, results: bool = False, **kwargs: Any) -> None:
        seen.append(results)
        real(*args, results=results, **kwargs)

    monkeypatch.setattr(floorplan_cli, "_scan", spy)
    assert main(["build", str(shop), "--no-progress"]) == 0
    assert seen == [True]


def test_the_shell_has_no_coming_soon_entry_and_screens_skip_mq() -> None:
    from tests.workspace.floorplan._ui_helpers import load_ui_bundle

    source = load_ui_bundle("95-shell", include_shared=False)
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


# -- review of PR 138 ---------------------------------------------------------


def test_a_map_outside_the_checkout_root_keeps_its_own_database(
    shop: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scan_repository(shop, shop / ".lucille" / "lucille-connections.db", jobs=1)
    out = shop / "docs" / "map"
    assert main(["build", str(shop), "--out", str(out), "--no-progress"]) == 0
    assert (out / ".cache" / "scan.db").is_file()
    capsys.readouterr()
    assert main(["query", str(out), "facts", "PGMA"]) == 0
    assert '"found": false' not in capsys.readouterr().out


def test_facts_take_the_maps_own_ids(shop: Path, built: dict[str, Any]) -> None:
    from lucille.workspace.agent import CobolTools, ProjectConfig, Workspace

    tools = CobolTools(Workspace(shop, ProjectConfig()))
    file_id = next(
        "f:" + f["p"] for f in built["files"] if str(f["p"]).endswith("PGMA.cbl")
    )
    answer = tools.floorplan_map("facts", id=file_id)["answer"]
    assert answer["items"][0].get("found") is not False
    assert "PGMA" in json.dumps(answer["items"])


SORTJOB = """\
//SORTJOB  JOB (ACCT),'S',CLASS=A
//STEP01   EXEC PGM=SORT
//SORTIN   DD DSN=P.IN,DISP=SHR
//SORTOUT  DD DSN=P.TMPOUT,DISP=(MOD,DELETE,DELETE),SPACE=(TRK,1)
//SYSIN    DD *
  SORT FIELDS=COPY
/*
"""


def test_a_utility_load_coded_delete_still_writes(tmp_path: Path) -> None:
    # Review: the pre-delete guard dropped a utility's output (``written_by``)
    # whose normal disposition is DELETE; the step still writes the records.
    root = tmp_path / "shop"
    (root / "jcl").mkdir(parents=True)
    (root / "jcl" / "SORTJOB.jcl").write_text(SORTJOB)
    assert main(["build", str(root), "--no-progress"]) == 0
    graph = json.loads(
        (root / ".lucille" / "floorplan" / "graph.json").read_text("utf-8")
    )
    by_name = {d["name"]: d for d in graph["datasets"]}
    assert by_name["P.TMPOUT"]["writers"] == ["jcl/SORTJOB.jcl"]


def test_mcp_facts_refuses_a_scan_database_outside_the_root(
    tmp_path: Path, shop: Path, built: dict[str, Any]
) -> None:
    # Review: the map's cache, linked out of the root, let facts read a scan
    # database the MCP root does not hold.
    from lucille.workspace.agent import (
        CobolTools,
        ProjectConfig,
        ToolError,
        Workspace,
    )

    cache = shop / ".lucille" / "floorplan" / ".cache"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (cache / "scan.db").rename(elsewhere / "scan.db")
    symlink(cache / "scan.db", elsewhere / "scan.db")
    tools = CobolTools(Workspace(shop, ProjectConfig()))
    with pytest.raises(ToolError, match="outside the root"):
        tools.floorplan_map("facts", id="PGMA")


def test_a_file_id_takes_the_members_program_id(tmp_path: Path) -> None:
    # Review: f:cbl/MEMBER.cbl was looked up as MEMBER, not its PROGRAM-ID.
    from lucille.workspace.floorplan.cli import query_facts

    root = tmp_path / "shop"
    (root / "cbl").mkdir(parents=True)
    (root / "cbl" / "MEMBER.cbl").write_text(
        WRT.replace("PROGRAM-ID. WRT.", "PROGRAM-ID. PGMX.")
    )
    assert main(["build", str(root), "--no-progress"]) == 0
    graph = json.loads(
        (root / ".lucille" / "floorplan" / "graph.json").read_text("utf-8")
    )
    (facts,) = query_facts(
        graph, root / ".lucille" / "floorplan", None, ["f:cbl/MEMBER.cbl"]
    )
    assert facts.get("found") is not False
    assert "PGMX" in json.dumps(facts)


def test_a_running_server_follows_the_maps_database_when_it_moves(
    shop: Path, built: dict[str, Any]
) -> None:
    # review of PR 138: serve chose its database at startup; a rebuild that
    # moved to the checkout's database left it checking against nothing.
    from lucille.workspace.floorplan import serve

    out = shop / ".lucille" / "floorplan"
    state = serve.MapServer(shop, out, None, cache=False)
    assert state.db == out / ".cache" / "scan.db"
    (out / ".cache" / "scan.db").rename(shop / ".lucille" / "lucille-connections.db")
    scan = state.open_scan()
    assert scan is not None
    scan.close()
    assert state.db.name == "lucille-connections.db"


def test_agents_follow_the_maps_database_unless_db_names_one(
    shop: Path, built: dict[str, Any], tmp_path: Path
) -> None:
    # review of PR 138: started on the checkout's database, serve made later
    # agents with that path; a rebuild that removed it broke their facts.
    from lucille.workspace.floorplan import serve

    out = shop / ".lucille" / "floorplan"
    (out / ".cache" / "scan.db").rename(shop / ".lucille" / "lucille-connections.db")
    state = serve.MapServer(shop, out, None, cache=False)
    assert state.db.name == "lucille-connections.db"
    assert state._db_given is None
    given = tmp_path / "other.db"
    assert serve.MapServer(shop, out, None, db=given, cache=False)._db_given == given


def _last_root(db: Path) -> str:
    import sqlite3

    con = sqlite3.connect(db)
    try:
        row = con.execute("SELECT repo_root FROM scans ORDER BY id DESC").fetchone()
    finally:
        con.close()
    return str(row[0])


def test_build_leaves_a_checkout_database_of_another_root_alone(
    shop: Path, tmp_path: Path
) -> None:
    # review of PR 138: an implicit build refreshed lucille-connections.db
    # from this checkout although another root's scan had written it.
    other = tmp_path / "other"
    (other / "cbl").mkdir(parents=True)
    (other / "cbl" / "PGMA.cbl").write_text(PGMA)
    db = shop / ".lucille" / "lucille-connections.db"
    scan_repository(other, db)
    before = _last_root(db)
    assert main(["build", str(shop), "--no-progress"]) == 0
    assert _last_root(db) == before
    assert (shop / ".lucille" / "floorplan" / ".cache" / "scan.db").is_file()


def test_a_running_server_takes_a_cache_that_appears_beside_the_checkouts(
    shop: Path, built: dict[str, Any]
) -> None:
    # review of PR 138: serve kept its startup database while the agents'
    # queries followed map_scan_db to a newly restored map-local cache.
    from lucille.workspace.floorplan import serve

    out = shop / ".lucille" / "floorplan"
    cache = out / ".cache" / "scan.db"
    cache.rename(shop / ".lucille" / "lucille-connections.db")
    state = serve.MapServer(shop, out, None, cache=False)
    assert state.db.name == "lucille-connections.db"
    cache.write_bytes((shop / ".lucille" / "lucille-connections.db").read_bytes())
    scan = state.open_scan()
    assert scan is not None
    scan.close()
    assert state.db == cache


# -- 2026-12-09 bug hunt: the Impact view's own copy of the walk --------------


def _node(script: str) -> Any:
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("no node here")
    done = subprocess.run(
        [node, "-e", script], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


def _impact_js() -> str:
    from tests.workspace.floorplan._ui_helpers import load_ui_bundle

    return load_ui_bundle("96-crud-impact")


def _runner_graph() -> dict[str, Any]:
    """JOB runs PROC, which runs P; P writes D, which R reads. The job and
    the PROC code no DISP on D themselves."""

    def f(path: str, kind: str) -> dict[str, Any]:
        return {"p": path, "name": Path(path).stem, "kind": kind}

    links = [("j/JOB.jcl", "p/PROC.prc"), ("p/PROC.prc", "c/P.cbl")]
    return {
        "files": [
            f("j/JOB.jcl", "job"),
            f("p/PROC.prc", "proc"),
            f("c/P.cbl", "program"),
            f("c/R.cbl", "program"),
        ],
        "links": [{"a": "f:" + a, "b": "f:" + b, "k": "call"} for a, b in links],
        "routes": [],
        "crud": {
            "stores": [{"ref": "n:ext.datasets.D", "name": "D", "kind": "dataset"}],
            "members": [
                {"ref": "f:c/P.cbl", "name": "P", "kind": "program"},
                {"ref": "f:c/R.cbl", "name": "R", "kind": "program"},
            ],
            "cells": [[0, 0, "C", [3]], [1, 0, "R", [4]]],
        },
    }


def test_the_impact_view_walks_a_job_as_impact_py_does() -> None:
    # The browser said "Nothing on the map depends on" a job that impact.py
    # (CLI, MCP) gave the data its programs change.
    graph = _runner_graph()
    stub = (
        "globalThis.location = { hash: '' };\n"
        "globalThis.document = { createElement: () => ({}), head: { appendChild() {} } };\n"
        "const fp = { graph: "
        + json.dumps(graph)
        + ", h: (s) => s, hk: (s) => s, exists: () => true };\n"
        # the panel and view hooks the page gives are not needed here
        "globalThis.window = { Floorplan: new Proxy(fp, "
        "{ get: (t, k) => (k in t ? t[k] : () => {}) }) };\n"
    )
    script = (
        stub
        + _impact_js()
        + "\nconst r = ['f:j/JOB.jcl', 'f:p/PROC.prc'].map((t) => window.ZL_IMPACT(t));"
        + "\nprocess.stdout.write(JSON.stringify(r));"
    )

    def shape(result: dict[str, Any]) -> dict[str, list[str]]:
        return {
            g["key"]: sorted(i["name"] for i in g["items"]) for g in result["groups"]
        }

    job, proc = _node(script)
    assert shape(job) == shape(impact_of(graph, "JOB"))
    assert shape(proc) == shape(impact_of(graph, "PROC"))
    assert shape(job) == {"changes": ["D"], "read_next": ["R"]}


def test_the_impact_view_takes_a_bare_transaction_id(built: dict[str, Any]) -> None:
    # Typing CAUP said "No single item is named CAUP".
    options = [
        {"label": "PGMA (program)", "name": "PGMA", "target": "f:cbl/PGMA.cbl"},
        {"label": "PGMB (program)", "name": "PGMB", "target": "f:cbl/PGMB.cbl"},
    ]
    stub = (
        "globalThis.location = { hash: '' };\n"
        "globalThis.document = { createElement: () => ({}), head: { appendChild() {} } };\n"
        "const fp = { graph: "
        + json.dumps(built)
        + ", h: (s) => String(s), hk: (s) => String(s), exists: () => true };\n"
        "globalThis.window = { Floorplan: new Proxy(fp, "
        "{ get: (t, k) => (k in t ? t[k] : () => {}) }) };\n"
    )
    script = (
        stub
        + _impact_js()
        + f"\nconst o = {json.dumps(options)};"
        + "\nprocess.stdout.write(JSON.stringify(["
        + "'trna', 'TRAN TRNB', 'NOPE'].map((t) => (window.ZL_CRUD.pickOption(o, t) || {}).target"
        + " || null)));"
    )
    assert _node(script) == ["f:cbl/PGMA.cbl", "f:cbl/PGMB.cbl", None]
