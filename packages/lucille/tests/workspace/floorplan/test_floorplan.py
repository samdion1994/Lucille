"""lu floorplan: the graph built from a scan, the page and the command."""

from __future__ import annotations

import argparse
import base64
import builtins
import hashlib
import json
import os
import re
import sqlite3
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from lucille.cli import main as lucille_main
from lucille.scan.api import scan_repository
from lucille.workspace.floorplan import cli as floorplan_cli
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


def test_floorplan_reuses_complete_scan_and_refreshes_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "archive").mkdir()
    (root / "archive" / "OLD.jcl").write_text("//OLD JOB\n")
    (root / "lucille.toml").write_text('[scan]\nexclude = ["archive"]\n')
    job = root / "JOB.jcl"
    job.write_text("//JOB JOB\n//S EXEC PGM=IEFBR14\n")
    db = root / ".lucille" / "lucille-connections.db"
    scan_repository(root, db, jobs=1, store_results=True)
    original = db.stat().st_ino
    args = argparse.Namespace(repo=str(root), out=None, db=None, no_progress=True)
    scans: list[bool] = []
    real_scan = floorplan_cli._scan

    def tracking_scan(*args: object, **kwargs: object) -> None:
        scans.append(True)
        real_scan(*args, **kwargs)

    monkeypatch.setattr(floorplan_cli, "_scan", tracking_scan)
    _, _, data = floorplan_cli._prepare(args, "lu floorplan")
    assert not scans
    assert db.stat().st_ino == original
    assert [f.path for f in data.files] == ["JOB.jcl"]
    assert data.entry_points
    assert all(not entry.nodes for entry in data.entry_points)

    job.write_text("//JOB JOB\n//S EXEC PGM=IEBGENER\n")
    _, _, data = floorplan_cli._prepare(args, "lu floorplan")
    assert len(scans) == 1
    assert any(link.target_name == "IEBGENER" for link in data.links)


def test_floorplan_checks_extraction_inputs_and_completed_results(
    tmp_path: Path,
) -> None:
    from lucille.scan.api import scan_is_current

    root = tmp_path / "repo"
    root.mkdir()
    job = root / "JOB.jcl"
    job.write_text("//JOB JOB\n//S EXEC PGM=IEFBR14\n")
    hook = root / "hook.py"
    hook.write_text("def preprocess(text, path):\n    return text\n")
    (root / "lucille.toml").write_text(
        '[preprocess]\nmodules = ["hook.py"]\ndependencies = []\n'
    )
    db = root / ".lucille" / "lucille-connections.db"
    scan_repository(root, db, jobs=1, store_results=False)
    assert not scan_is_current(root, db, require_results=True)
    scan_repository(root, db, jobs=1, store_results=True)
    assert scan_is_current(root, db, require_results=True)

    with sqlite3.connect(db) as con:
        raw = con.execute("SELECT detail_json FROM scans ORDER BY id DESC").fetchone()
        detail = json.loads(raw[0])
        detail["results_error"] = "fill failed"
        con.execute(
            "UPDATE scans SET detail_json = ? WHERE id = (SELECT MAX(id) FROM scans)",
            (json.dumps(detail),),
        )
    assert not scan_is_current(root, db, require_results=True)
    scan_repository(root, db, jobs=1, store_results=True)

    hook.write_text("def preprocess(text, path):\n    return text + '\\n'\n")
    assert not scan_is_current(root, db, require_results=True)
    scan_repository(root, db, jobs=1, store_results=True)
    stamp = job.stat().st_mtime_ns
    job.write_text("//JOB JOB\n//S EXEC PGM=IEBGENER\n")
    os.utime(job, ns=(stamp, stamp))
    assert not scan_is_current(root, db, require_results=True)


def test_freshness_discovers_once_and_short_circuits_missing_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import lucille.scan.discover as discovery
    from lucille.scan import runner

    root = tmp_path / "repo"
    root.mkdir()
    job = root / "JOB.jcl"
    job.write_text("//JOB JOB\n//S EXEC PGM=IEFBR14\n")
    db = tmp_path / "scan.db"
    scan_repository(root, db, jobs=1, store_results=False)
    tracked = Mock(wraps=discovery.discover)
    monkeypatch.setattr(discovery, "discover", tracked)
    monkeypatch.setattr(runner, "discover", tracked)

    assert not runner.scan_is_current(root, tmp_path / "missing.db")
    tracked.assert_not_called()
    assert runner.scan_is_current(root, db)
    assert tracked.call_count == 1

    tracked.reset_mock()
    stamp = job.stat().st_mtime_ns
    job.write_text("//JOB JOB\n//S EXEC PGM=IEBGENER\n")
    os.utime(job, ns=(stamp, stamp))
    assert not runner.scan_is_current(root, db)
    assert tracked.call_count == 1

    tracked.reset_mock()
    (root / "OTHER.jcl").write_text("//OTHER JOB\n")
    assert not runner.scan_is_current(root, db)
    assert tracked.call_count == 1


def test_optional_flow_nodes_preserves_map_and_entry_metadata(
    repo: Path, db: Path
) -> None:
    full = load_scan(db)
    light = load_scan(db, include_flow_nodes=False)
    assert any(entry.nodes for entry in full.entry_points)
    assert [
        replace(entry, nodes=[]) for entry in full.entry_points
    ] == light.entry_points

    complete_graph = build_graph(full, repo, datasets=False)
    light_graph = build_graph(light, repo, datasets=False)
    for graph in (complete_graph, light_graph):
        graph["meta"].pop("generatedAt")
        graph["meta"].pop("exported")
    assert complete_graph == light_graph


def test_freshness_detects_declared_preprocessor_input(tmp_path: Path) -> None:
    from lucille.scan.api import scan_is_current

    root = tmp_path / "repo"
    root.mkdir()
    (root / "JOB.jcl").write_text("//JOB JOB\n//S EXEC PGM=TOKEN\n")
    (root / "hook.py").write_text(
        "from pathlib import Path\n"
        "def preprocess(text, path):\n"
        "    return text.replace('TOKEN', Path(__file__).with_name('params.data').read_text())\n"
    )
    (root / "lucille.toml").write_text(
        '[preprocess]\nmodules = ["hook.py"]\ndependencies = ["params.data"]\n'
    )
    card = root / "params.data"
    card.write_text("IEFBR14")
    db = root / ".lucille" / "lucille-connections.db"
    scan_repository(root, db, jobs=1)
    assert scan_is_current(root, db)
    card.write_text("IEBGENER")
    assert not scan_is_current(root, db)
    scan_repository(root, db, jobs=1, incremental=True)
    assert scan_is_current(root, db)
    with sqlite3.connect(db) as con:
        assert (
            con.execute(
                "SELECT count(*) FROM connections WHERE target_name = 'IEBGENER'"
            ).fetchone()[0]
            > 0
        )


@pytest.mark.skipif(os.name == "nt", reason="persistent cache requires private ACLs")
@pytest.mark.parametrize("explicit_db", [False, True])
def test_floorplan_reuses_processed_jcl_for_freshness_and_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, explicit_db: bool
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    job = root / "JOB.jcl"
    job.write_text(
        "//JOB JOB\n//STEP EXEC PGM=IDCAMS\n//SYSIN DD *\n  DELETE TOKEN\n/*\n"
    )
    (root / "hook.py").write_text(
        "import builtins\n"
        "from pathlib import Path\n"
        "def preprocess(text, path):\n"
        "    builtins._lucille_test_hook_calls.append(path)\n"
        "    return text.replace('TOKEN', Path(path).with_name('params.data').read_text())\n"
    )
    (root / "lucille.toml").write_text(
        '[preprocess]\nmodules = ["hook.py"]\ndependencies = ["params.data"]\n'
    )
    card = root / "params.data"
    card.write_text("APP.INPUT")
    calls: list[str] = []
    monkeypatch.setattr(builtins, "_lucille_test_hook_calls", calls, raising=False)
    db = root / ".lucille" / "lucille-connections.db"
    scan_repository(root, db, jobs=1)
    calls.clear()
    args = ["build", str(root), "--no-progress"]
    if explicit_db:
        args += ["--db", str(db)]

    assert main(args) == 0
    assert len(calls) == 1
    graph_path = root / ".lucille" / "floorplan" / "graph.json"
    cold = json.loads(graph_path.read_text())
    assert "APP.INPUT" in json.dumps(cold)
    calls.clear()

    assert main(args) == 0
    assert calls == []
    warm = json.loads(graph_path.read_text())
    cold["meta"].pop("generatedAt")
    warm["meta"].pop("generatedAt")
    cold["meta"]["exported"].pop("at")
    warm["meta"]["exported"].pop("at")
    assert warm == cold

    if not explicit_db:
        stamp = card.stat().st_mtime_ns
        card.write_text("APP.OTHER")
        os.utime(card, ns=(stamp, stamp))
        assert main(args) == 0
        assert calls
        assert "APP.OTHER" in graph_path.read_text()
        calls.clear()
        stamp = job.stat().st_mtime_ns
        job.write_text(job.read_text().replace("TOKEN", "ALPHA"))
        os.utime(job, ns=(stamp, stamp))
        assert main(args) == 0
        assert calls
        assert "ALPHA" in graph_path.read_text()


def test_build_reports_phases_to_stderr_and_can_suppress_them(
    repo: Path, db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["build", str(repo), "--db", str(db)]) == 0
    captured = capsys.readouterr()
    phases = [
        "loading scan database",
        "building map connections",
        "building batch model",
        "building map structure and flows",
        "building dataset record layouts",
        "building code, architecture and lineage",
        "writing map files",
        "map complete",
    ]
    positions = [captured.err.index(phase) for phase in phases]
    assert positions == sorted(positions)
    assert "map:" in captured.out
    assert "building batch model" not in captured.out

    assert main(["build", str(repo), "--db", str(db), "--no-progress"]) == 0
    quiet = capsys.readouterr()
    assert quiet.err == ""
    assert "map:" in quiet.out


def test_build_reports_current_scan_reuse(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "JOB.jcl").write_text("//JOB JOB\n//S EXEC PGM=IEFBR14\n")
    db = root / ".lucille" / "lucille-connections.db"
    scan_repository(root, db, jobs=1, store_results=True)
    capsys.readouterr()
    assert main(["build", str(root)]) == 0
    captured = capsys.readouterr()
    assert "checking scan freshness" in captured.err
    assert "scan is current; reusing database" in captured.err
    assert "running incremental scan" not in captured.err


def test_build_debug_freshness_reports_timed_steps(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "JOB.jcl").write_text("//JOB JOB\n//S EXEC PGM=IEFBR14\n")
    db = root / ".lucille" / "lucille-connections.db"
    scan_repository(root, db, jobs=1, store_results=False)
    capsys.readouterr()

    assert main(["build", str(root), "--no-progress", "--debug-freshness"]) == 0
    captured = capsys.readouterr()
    for label in (
        "metadata, timestamps and auxiliary inputs",
        "discovering source files",
        "loading previous extractions",
        "reading and hashing files",
        "preprocessor fingerprints",
        "JCL decoding and preprocessing",
        "JCL classification and member indexing",
        "input preparation (reading, hashing and indexing)",
        "configured PROCs and wrappers",
        "loading cached copybook members",
        "checking content and dependency fingerprints",
    ):
        assert re.search(rf"freshness: {re.escape(label)}: \d+\.\d{{2}}s", captured.err)
    assert "(included in metadata checks)" in captured.err
    assert "(1 files; included in input preparation)" in captured.err
    assert "building batch model" not in captured.err

    assert main(["build", str(root), "--no-progress"]) == 0
    assert "freshness:" not in capsys.readouterr().err


def test_freshness_debug_reports_early_stale_check(tmp_path: Path) -> None:
    from lucille.scan.api import scan_is_current

    messages: list[str] = []
    assert not scan_is_current(tmp_path, tmp_path / "missing.db", debug=messages.append)
    assert len(messages) == 1
    assert messages[0].startswith("metadata, timestamps and auxiliary inputs: ")


def test_build_reuses_no_results_scan_then_refreshes_without_filling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    job = root / "JOB.jcl"
    job.write_text("//JOB JOB\n//S EXEC PGM=IEFBR14\n")
    db = root / ".lucille" / "lucille-connections.db"
    scan_repository(root, db, jobs=1, store_results=False)
    original = db.stat().st_ino
    seen: list[bool] = []
    real_scan = floorplan_cli.scan_api.scan_repository

    def tracking_scan(*args: object, **kwargs: object) -> object:
        seen.append(bool(kwargs["store_results"]))
        return real_scan(*args, **kwargs)

    monkeypatch.setattr(floorplan_cli.scan_api, "scan_repository", tracking_scan)
    assert main(["build", str(root), "--no-progress"]) == 0
    assert seen == []
    assert db.stat().st_ino == original

    job.write_text("//JOB JOB\n//S EXEC PGM=IEBGENER\n")
    assert main(["build", str(root), "--no-progress"]) == 0
    assert seen == [False]
    with sqlite3.connect(db) as con:
        assert (
            con.execute(
                "SELECT count(*) FROM connections WHERE target_name = 'IEBGENER'"
            ).fetchone()[0]
            > 0
        )
        detail = json.loads(
            con.execute("SELECT detail_json FROM scans ORDER BY id DESC").fetchone()[0]
        )
    assert "results_complete" not in detail
    capsys.readouterr()

    assert main(["build", str(root), "--no-progress"]) == 0
    assert seen == [False]


def test_scan_progress_reports_result_filling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_scan(*args: object, **kwargs: object) -> None:
        progress = kwargs["progress"]
        assert callable(progress)
        progress("write", 1, 1)
        progress("results", 0, 1)
        progress("results", 1, 1)

    monkeypatch.setattr(floorplan_cli.scan_api, "scan_repository", fake_scan)
    phases: list[str] = []
    floorplan_cli._scan(
        tmp_path, tmp_path / "scan.db", "lu floorplan build", True, notify=phases.append
    )
    assert phases == ["scan: writing scan database", "scan: storing analysis results"]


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
