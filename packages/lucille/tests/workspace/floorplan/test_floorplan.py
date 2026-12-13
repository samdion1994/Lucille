"""lu floorplan: the graph built from a scan, the page and the command."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sqlite3
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main
from lucille.scan.api import scan_repository
from lucille.workspace.floorplan import graph as graph_mod
from lucille.workspace.floorplan.cli import main
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.page import render_page, script_code, script_json
from lucille.workspace.floorplan.scan_data import (
    ScanData,
    ScanDataError,
    ScanFile,
    load_scan,
)


def _links(graph: dict[str, object]) -> set[tuple[str, str, str]]:
    links = graph["links"]
    assert isinstance(links, list)
    return {(link["a"], link["b"], link["k"]) for link in links}


def test_graph_parts_links_routes_and_flows(db: Path, repo: Path) -> None:
    graph = build_graph(load_scan(db), repo)
    top = {n["id"] for n in graph["nodes"] if n["parent"] is None}
    assert {"batch", "online", "programs", "copybooks"} <= top
    assert {"ext.system", "ext.missing"} <= top
    links = _links(graph)
    assert ("f:cbl/ORDMAIN.cbl", "f:cbl/ORDCALC.cbl", "call") in links
    assert ("f:cbl/ORDMAIN.cbl", "f:cpy/ORDREC.cpy", "import") in links
    assert ("f:jcl/ORDJOB.jcl", "f:cbl/ORDMAIN.cbl", "call") in links
    assert ("f:cbl/ORDMAIN.cbl", "n:ext.missing", "call") in links
    assert ("f:jcl/ORDJOB.jcl", "n:ext.system", "call") in links
    # the GDG generations name one dataset, written by one job, read by another
    assert ("f:jcl/ORDJOB.jcl", "f:jcl/RPTJOB.jcl", "data") in links
    (route,) = graph["routes"]
    assert (route["f"], route["m"], route["p"]) == ("cbl/ORDMAIN.cbl", "TRAN", "ORD1")
    # flows: the job step by step, the two jobs the GDG joins, the transaction
    flows = {f["id"]: f for f in graph["flows"]}
    assert set(flows) == {"job.ORDJOB", "chain.ORDJOB", "tran.ORD1"}
    assert [(s["ref"], s["note"]) for s in flows["job.ORDJOB"]["steps"]] == [
        (
            "f:jcl/ORDJOB.jcl",
            "Job ORDJOB runs ORDMAIN; creates PROD.ORDERS. "
            "Its 2 steps follow, in order.",
        ),
        (
            "f:cbl/ORDMAIN.cbl",
            "Step STEP010 runs ORDMAIN: creates PROD.ORDERS. It calls ORDCALC.",
        ),
        ("f:cbl/ORDCALC.cbl", "ORDCALC, called by ORDMAIN."),
        ("f:jcl/ORDJOB.jcl", "Step STEP020 runs SORT (utility)."),
    ]
    chain = flows["chain.ORDJOB"]["steps"]
    assert [s["ref"] for s in chain] == ["f:jcl/ORDJOB.jcl", "f:jcl/RPTJOB.jcl"]
    assert chain[1]["note"].endswith("It takes PROD.ORDERS from ORDJOB.")
    assert [s["ref"] for s in flows["tran.ORD1"]["steps"]] == [
        "f:cbl/ORDMAIN.cbl",
        "f:cbl/ORDCALC.cbl",
    ]
    assert flows["tran.ORD1"]["steps"][1]["note"] == "ORDMAIN reaches ORDCALC by CALL."
    # flows come from the connections: a schema 2 scan has the same
    old = load_scan(db)
    old.entry_points = []
    assert build_graph(old, repo)["flows"] == graph["flows"]
    files = {f["p"]: f for f in graph["files"]}
    assert files["cbl/ORDMAIN.cbl"]["d"].startswith("COBOL program.")
    assert files["cbl/ORDMAIN.cbl"]["loc"] > 5
    assert ["STEP010", "function"] == files["jcl/ORDJOB.jcl"]["s"][0][:2]
    assert graph["meta"]["exported"]
    # the tour: what the app does, then the batch work, played step by step
    assert graph["tour"][0]["kicker"] == "What the app does"
    assert graph["tour"][-1]["flow"] in flows


def test_jobs_of_one_name_get_their_path_in_the_title(
    repo: Path, tmp_path: Path
) -> None:
    (repo / "old").mkdir()
    (repo / "old" / "ORDJOB.jcl").write_text(
        "//ORDJOB   JOB (ACCT),'OLD ORDERS',CLASS=A\n"
        "//STEP010  EXEC PGM=ORDMAIN\n"
        "//OUT      DD  DSN=PROD.OLDORD,DISP=(NEW,CATLG)\n"
    )
    db = tmp_path / "same.db"
    scan_repository(repo, db, jobs=1)
    titles = {f["title"] for f in build_graph(load_scan(db), repo)["flows"]}
    assert {"Job ORDJOB (jcl/ORDJOB.jcl)", "Job ORDJOB (old/ORDJOB.jcl)"} <= titles


def test_a_schema_3_scan_without_flow_tables_falls_back(
    db: Path, repo: Path, tmp_path: Path
) -> None:
    copy = tmp_path / "copy.db"
    con = sqlite3.connect(db)
    con.execute(f"VACUUM INTO '{copy}'")
    con.close()
    con = sqlite3.connect(copy)
    con.executescript("DROP TABLE flow_nodes; DROP TABLE entry_points;")
    con.close()
    scan = load_scan(copy)
    assert scan.entry_points == []
    ids = [f["id"] for f in build_graph(scan, repo)["flows"]]
    assert ids == ["job.ORDJOB", "chain.ORDJOB", "tran.ORD1"]


def test_children_by_directory_with_unique_labels() -> None:
    files = [
        ScanFile(i, f"{d}/P{i}.cbl", "cobol", "program", f"P{i}", "ok")
        for i, d in enumerate(["a/cobol"] * 3 + ["b/cobol"] * 3 + ["c"] * 1)
    ]
    children = graph_mod._children("programs", files)
    labels = sorted(label for label, _ in children.values())
    assert labels == ["Other", "a/cobol", "b/cobol"]


def test_a_folder_named_other_keeps_its_own_id() -> None:
    files = [
        ScanFile(i, f"{d}/P{i}.cbl", "cobol", "program", f"P{i}", "ok")
        for i, d in enumerate(["other"] * 3 + ["cbl"] * 3 + ["x"] * 1)
    ]
    children = graph_mod._children("programs", files)
    assert children["programs.other"][0] == "Other"
    assert children["programs.other-2"][0] == "other"


def test_children_by_name_prefix_in_one_directory() -> None:
    names = (
        [f"AB{i:02}" for i in range(20)] + [f"CD{i:02}" for i in range(10)] + ["ZZ1"]
    )
    files = [
        ScanFile(i, f"src/{n}.cbl", "cobol", "program", n, "ok")
        for i, n in enumerate(names)
    ]
    children = graph_mod._children("programs", files)
    assert {k: len(v[1]) for k, v in children.items()} == {
        "programs.AB": 20,
        "programs.CD": 10,
        "programs.other": 1,
    }
    assert graph_mod._children("programs", files[:5]) == {}


def test_rexx_and_unknown_kinds_get_their_own_parts() -> None:
    assert (
        graph_mod.part_of(ScanFile(1, "x", "rexx", "program", "X", "ok")) == "scripts"
    )
    assert graph_mod.part_of(ScanFile(1, "x", "?", "odd", "X", "ok")) == "other"


def test_temporary_datasets_link_nothing() -> None:
    assert graph_mod._dataset("&&TEMP") is None
    assert graph_mod._dataset("prod.x(+1)") == "PROD.X"


def test_page_policy_allows_exactly_its_scripts() -> None:
    graph = build_graph(ScanData("/r/shop", "", [], []), Path("/nonexistent"))
    graph["project"]["name"] = "</script><script>alert(1)</script>"
    page = render_page(graph)
    policy = re.search(r'Content-Security-Policy"[^>]*content="([^"]*)"', page)
    assert policy is not None
    blocks = re.findall(r"<script>(.*?)</script>", page, re.DOTALL)
    for body in blocks:
        digest = base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        assert f"'sha256-{digest}'" in policy.group(1)
    assert "<script>alert(1)" not in page
    assert "__FLOORPLAN_DATA__" not in page
    # third-party notices travel with every page (#338)
    head = page[: page.index("<script")]
    assert "Copyright (c) 2026 Hayden Smith" in head
    assert "Permission is hereby granted" in head
    assert "Eclipse Public License 2.0" in head
    assert "SIL Open Font License" in head
    assert "/*! elkjs (Eclipse Layout Kernel for JavaScript)" in page
    # Stitch minimalist sidebar & Catppuccin Frappé shell
    assert "zl-sidebar" in page
    assert "zl-shell-main" in page
    assert "#303446" in page
    for view in (
        "domains",
        "programs",
        "resources",
        "transaction",
        "screens",
        "batch",
        "metrics",
    ):
        assert f'data-view="{view}"' in page
    # no "Mock Tests: coming soon" entry (2026-12-08 bug hunt)
    assert 'data-view="mock"' not in page


def test_script_escaping() -> None:
    assert "<" not in script_json({"x": "</script>& "})
    assert json.loads(script_json({"x": "</script>"})) == {"x": "</script>"}
    assert script_code("a='</script>';b='<!--'") == "a='<\\/script>';b='\\x3C!--'"


def test_load_scan_errors(tmp_path: Path) -> None:
    with pytest.raises(ScanDataError, match="does not exist"):
        load_scan(tmp_path / "none.db")
    old = tmp_path / "old.db"
    sqlite3.connect(old).close()
    with pytest.raises(ScanDataError, match="schema version 0"):
        load_scan(old)
    bad = tmp_path / "bad.db"
    bad.write_text("not a database")
    with pytest.raises(ScanDataError, match="unreadable"):
        load_scan(bad)


def test_command_writes_the_map(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert lucille_main(["floorplan", "build", str(repo), "--no-progress"]) == 0
    out = capsys.readouterr().out
    assert "transactions: 1, flows: 3" in out
    assert (repo / ".lucille" / "floorplan" / "index.html").is_file()
    assert (repo / ".lucille" / "floorplan" / ".gitignore").read_text().endswith("*\n")
    graph = json.loads((repo / ".lucille" / "floorplan" / "graph.json").read_text())
    assert graph["schema"] == "floorplan/graph@1"
    # a second build scans incrementally and keeps the .gitignore
    assert main(["build", str(repo), "--no-progress"]) == 0


def test_build_moves_an_old_map_folder_into_dot_lucille(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        main(["build", str(repo), "--no-progress", "--out", str(repo / "floorplan")])
        == 0
    )
    (repo / "floorplan" / "saved.json").write_text("{}", "utf-8")
    capsys.readouterr()
    assert main(["build", str(repo), "--no-progress"]) == 0
    assert "moved" in capsys.readouterr().err
    assert not (repo / "floorplan").exists()
    assert (repo / ".lucille" / "floorplan" / "saved.json").is_file()
    assert (repo / ".lucille" / "floorplan" / "graph.json").is_file()


def test_build_leaves_an_old_map_alone_while_its_server_runs(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.workspace.floorplan import serve

    assert (
        main(["build", str(repo), "--no-progress", "--out", str(repo / "floorplan")])
        == 0
    )
    (repo / "floorplan" / ".cache").mkdir(exist_ok=True)
    (repo / "floorplan" / ".cache" / "server.json").write_text('{"port": 1}', "utf-8")
    monkeypatch.setattr(serve, "_serving", lambda state: True)
    capsys.readouterr()
    assert main(["build", str(repo), "--no-progress"]) == 0
    assert "while its server runs" in capsys.readouterr().err
    assert (repo / "floorplan" / "graph.json").is_file()
    assert not (repo / ".lucille" / "floorplan").exists()


def test_a_map_finds_the_checkout_database_in_either_layout(tmp_path: Path) -> None:
    from lucille.workspace.floorplan.scan_data import map_scan_db

    new_map, old_map = tmp_path / ".lucille" / "floorplan", tmp_path / "floorplan"
    new_map.mkdir(parents=True)
    old_map.mkdir()
    old_db = tmp_path / "lucille-connections.db"
    old_db.write_bytes(b"")
    assert map_scan_db(new_map) == old_db  # map moved, database not yet
    new_db = tmp_path / ".lucille" / "lucille-connections.db"
    old_db.rename(new_db)
    assert map_scan_db(old_map) == new_db  # database moved, map not yet
    assert map_scan_db(new_map) == new_db
    (new_map / ".cache").mkdir()
    (new_map / ".cache" / "scan.db").write_bytes(b"")
    assert map_scan_db(new_map) == new_map / ".cache" / "scan.db"


def test_a_map_does_not_follow_a_linked_dot_lucille(tmp_path: Path) -> None:
    from lucille.workspace.floorplan.scan_data import map_scan_db

    repo, away = tmp_path / "repo", tmp_path / "away"
    (repo / "floorplan").mkdir(parents=True)
    away.mkdir()
    (away / "lucille-connections.db").write_bytes(b"")
    (repo / ".lucille").symlink_to(away, target_is_directory=True)
    found = map_scan_db(repo / "floorplan")
    assert found == repo / "floorplan" / ".cache" / "scan.db"


def test_a_map_inside_a_linked_dot_lucille_reads_no_checkout_database(
    tmp_path: Path,
) -> None:
    from lucille.workspace.floorplan.scan_data import map_scan_db

    repo, away = tmp_path / "repo", tmp_path / "away"
    repo.mkdir()
    (away / "floorplan").mkdir(parents=True)
    (away / "lucille-connections.db").write_bytes(b"")
    (repo / ".lucille").symlink_to(away, target_is_directory=True)
    out = repo / ".lucille" / "floorplan"
    assert map_scan_db(out) == out / ".cache" / "scan.db"


def test_a_map_refuses_an_old_database_split_from_its_journal(
    tmp_path: Path,
) -> None:
    from lucille.workspace.floorplan.scan_data import map_scan_db

    (tmp_path / "floorplan").mkdir()
    (tmp_path / "lucille-connections.db").write_bytes(b"")
    (tmp_path / ".lucille").mkdir()
    (tmp_path / ".lucille" / "lucille-connections.db-wal").write_bytes(b"w")
    with pytest.raises(OSError, match="move them back by hand"):
        map_scan_db(tmp_path / "floorplan")


def test_a_link_to_the_map_folder_finds_the_checkout_database(tmp_path: Path) -> None:
    from lucille.workspace.floorplan.scan_data import map_scan_db

    (tmp_path / ".lucille" / "floorplan").mkdir(parents=True)
    db = tmp_path / ".lucille" / "lucille-connections.db"
    db.write_bytes(b"")
    (tmp_path / "maps").mkdir()
    alias = tmp_path / "maps" / "current"
    alias.symlink_to(tmp_path / ".lucille" / "floorplan", target_is_directory=True)
    assert map_scan_db(alias).resolve() == db.resolve()


def test_command_with_progress_and_db(
    repo: Path, db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "map"
    assert main(["build", str(repo), "--db", str(db), "--out", str(out)]) == 0
    assert (out / "index.html").is_file()
    assert main(["build", str(repo), "--out", str(tmp_path / "m2")]) == 0


def test_a_named_old_database_is_not_moved(
    repo: Path, db: Path, tmp_path: Path
) -> None:
    import shutil

    checkout = tmp_path / "checkout"
    shutil.copytree(repo, checkout)
    old = checkout / "lucille-connections.db"
    shutil.copyfile(db, old)
    assert main(["build", str(checkout), "--db", str(old), "--no-progress"]) == 0
    assert old.is_file()
    assert not (checkout / ".lucille" / "lucille-connections.db").exists()
    assert (checkout / ".lucille" / "floorplan" / "index.html").is_file()


def test_command_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 2
    assert main(["build", str(tmp_path / "missing")]) == 2
    assert "is not a directory" in capsys.readouterr().err
    assert main(["build", str(tmp_path), "--db", str(tmp_path / "none.db")]) == 2
    assert "does not exist" in capsys.readouterr().err
    assert main(["build", "--bogus"]) == 2
    blocked = tmp_path / "file"
    blocked.write_text("")
    assert main(["build", str(tmp_path), "--out", str(blocked / "x")]) == 2


def test_serve_refuses_while_the_recorded_server_cannot_be_probed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.workspace.floorplan import serve

    cache = tmp_path / ".cache"
    cache.mkdir()
    (cache / "server.json").write_text('{"port": 8123, "pid": 7}', "utf-8")
    monkeypatch.setattr(
        serve,
        "_probe_status",
        lambda state, timeout=3.0: serve._StatusProbe("error", error="timed out"),
    )
    with pytest.raises(serve.ServeError, match="timed out"):
        serve.running(tmp_path)
    monkeypatch.setattr(
        serve,
        "_probe_status",
        lambda state, timeout=3.0: serve._StatusProbe("not_running"),
    )
    assert serve.running(tmp_path) is None
