"""CodeRabbit's review of the floorplan Data Lineage (Lucille PR 165): traits
in the older-scan fallback, counts of neighbouring stores, two job files with
one job name, the published graph behind ``/api/lineage``, and the browser's
cycles, store identity and "All hops"."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from lucille.scan.api import STORE_DATASET, STORE_DB2, STORE_VSAM, scan_repository
from lucille.workspace.floorplan import serve
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.lineage import build_lineage, lineage_of
from lucille.workspace.floorplan.scan_data import (
    ScanData,
    ScanDataRelation,
    ScanFile,
    ScanLink,
    load_scan,
)

UI = Path(serve.__file__).parent / "ui"


def _link(
    source_id: int,
    source: str,
    type_: str,
    target: str,
    target_kind: str,
    detail: dict[str, Any],
    source_kind: str = "job",
    target_id: int | None = None,
) -> ScanLink:
    return ScanLink(
        source_id,
        source,
        type_,
        target,
        target_kind,
        target_id,
        "external" if target_id is None else "resolved",
        1,
        detail,
        source_kind,
    )


def test_the_older_scan_fallback_keeps_an_ims_programs_online_lineage() -> None:
    # An IMS program (no CSD transaction) also run by a batch job: its
    # stored ``ims`` trait keeps its own program-level edge.
    files = [
        ScanFile(1, "j/J1.jcl", "jcl", "job", "J1", "ok"),
        ScanFile(2, "c/P1.cbl", "cobol", "program", "P1", "ok", traits={"ims": True}),
    ]
    links = [
        _link(1, "J1", "executes", "P1", "program", {"step": "S1"}, target_id=2),
        _link(2, "P1", "reads_table", "T.IN", "table", {}, "program"),
        _link(
            2,
            "P1",
            "writes_table",
            "T.OUT",
            "table",
            {"write_verb": "INSERT"},
            "program",
        ),
    ]
    built = build_lineage(
        {"nodes": [], "crud": {"stores": []}},
        ScanData("", "", files, links, version=11),
    )
    vias = sorted(e["v"] for e in built["edges"])
    assert vias == ["batch_program", "program"]
    online = next(e for e in built["edges"] if e["v"] == "program")
    assert online["d"]["online"] is True


def _rel(src: str, dst: str, **kw: Any) -> ScanDataRelation:
    return ScanDataRelation(src, STORE_DATASET, dst, STORE_DATASET, **kw)


def test_store_counts_are_neighbouring_stores_not_relations() -> None:
    rels = [
        _rel("A", "B", program="P1", via="batch_program"),
        _rel("A", "B", program="P2", via="batch_program"),
        _rel("C", "B", program="P3", via="batch_program"),
    ]
    scan = ScanData("", "", [], [], version=12, data_relations=rels)
    built = build_lineage({"nodes": [], "crud": {"stores": []}}, scan)
    by_name = {s["name"]: s for s in built["stores"]}
    assert by_name["B"]["in"] == 2
    assert by_name["A"]["out"] == 1


def test_two_job_files_with_one_job_name_keep_their_own_links() -> None:
    files = [
        ScanFile(1, "a/SAME.jcl", "jcl", "job", "SAME", "ok"),
        ScanFile(2, "b/SAME.jcl", "jcl", "job", "SAME", "ok"),
    ]
    rels = [
        _rel("A", "B", job="SAME", job_file_id=fid, step="S1", via="jcl_utility")
        for fid in (1, 2)
    ]
    graph: dict[str, Any] = {"nodes": [], "crud": {"stores": []}}
    graph["lineage"] = build_lineage(
        graph, ScanData("", "", files, [], version=12, data_relations=rels)
    )
    result = lineage_of(graph, "B")
    assert sorted(e["job_ref"] for e in result["upstream_edges"]) == [
        "f:a/SAME.jcl",
        "f:b/SAME.jcl",
    ]


def test_the_api_answers_from_the_published_graph(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "J.jcl").write_text(
        "//J        JOB (ACCT),'X'\n"
        "//S1       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=APP.SRC,DISP=SHR\n"
        "//SYSUT2   DD DSN=APP.DST,DISP=(NEW,CATLG,DELETE)\n"
        "//SYSIN    DD DUMMY\n",
        encoding="utf-8",
    )
    db = tmp_path / "scan.db"
    scan_repository(repo, db)
    graph = build_graph(load_scan(db), repo)
    out_dir = tmp_path / "map"
    out_dir.mkdir()
    (out_dir / "graph.json").write_text(json.dumps(graph), encoding="utf-8")
    dst = next(
        i for i, s in enumerate(graph["lineage"]["stores"]) if s["name"] == "APP.DST"
    )
    state = serve.MapServer(repo, out_dir, None)
    http = serve.start(state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        # a rebuild under way: graph.json is not readable for a moment
        (out_dir / "graph.json").write_text("{", encoding="utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{state.port}/api/lineage?store=s:{dst}",
            headers={"x-floorplan-token": state.token},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            one = json.loads(resp.read().decode())
        assert one["store"]["name"] == "APP.DST"
        assert [p["name"] for p in one["predecessors"]] == ["APP.SRC"]
    finally:
        http.stopping.set()
        http.shutdown()
        http.server_close()


def _node(script: str) -> Any:
    node = shutil.which("node")
    if node is None:
        pytest.skip("no node here")
    done = subprocess.run(
        [node, "-e", script], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


def _lineage_js(
    stores: list[dict[str, Any]], edges: list[dict[str, Any]], body: str
) -> Any:
    from tests.workspace.floorplan._ui_helpers import load_ui_bundle

    graph = {"lineage": {"stores": stores, "edges": edges}}
    stub = (
        "globalThis.location = { hash: '' };\n"
        "globalThis.document = { createElement: () => ({}), "
        "head: { appendChild() {} } };\n"
        "const fp = { graph: " + json.dumps(graph) + ", h: (s) => s, hk: (s) => s };\n"
        "globalThis.window = { Floorplan: fp };\n"
    )
    script = (
        stub
        + load_ui_bundle("97-lineage")
        + "\nconst { components, bfsDirection } = window.ZL_LINEAGE;\n"
        + body
    )
    return _node(script)


def _stores(*names: tuple[str, str]) -> list[dict[str, Any]]:
    return [{"name": n, "kind": k, "in": 0, "out": 0} for n, k in names]


def test_the_browser_finds_no_cycle_in_a_dag_that_joins_again() -> None:
    stores = _stores(("A", "dataset"), ("B", "dataset"), ("C", "dataset"))
    dag = [{"s": 0, "t": 1}, {"s": 0, "t": 2}, {"s": 2, "t": 1}]
    body = (
        "\nconst adj = (es) => { const m = new Map();"
        " for (const e of es) { if (!m.has(e.s)) m.set(e.s, []); m.get(e.s).push(e); }"
        " return m; };"
        "\nconst dag = " + json.dumps(dag) + ";"
        "\nconst loop = [...dag, { s: 1, t: 0 }];"
        "\nprocess.stdout.write(JSON.stringify(["
        "bfsDirection(0, adj(dag), false, Infinity).cycles,"
        "bfsDirection(0, adj(loop), false, Infinity).cycles,"
        "bfsDirection(0, adj([0,1,2,3,4,5,6,7,8,9,10,11].map((i) => ({ s: i, t: i + 1 }))),"
        " false, Infinity).nodes.length]));"
    )
    no_cycle, cycle, deep = _lineage_js(
        stores + _stores(*((f"D{i}", "dataset") for i in range(3, 13))), dag, body
    )
    assert no_cycle == []
    # A->C->B->A: every edge back into the loop is part of it
    assert ["B", "A"] in cycle
    # "All hops" (no limit) walks past ten hops
    assert deep == 12


def test_the_browser_keeps_store_identity_when_names_collide() -> None:
    stores = _stores(
        ("APP.MASTER", STORE_DB2),
        ("APP.MASTER", STORE_VSAM),
        ("APP.ONLY", STORE_DATASET),
    )
    body = (
        "\nprocess.stdout.write(JSON.stringify(["
        "window.ZL_LINEAGE_SUMMARY('APP.MASTER', 'dataset')?.kind,"
        "window.ZL_LINEAGE_SUMMARY('APP.MASTER', 'db2_table')?.kind,"
        "window.ZL_LINEAGE_SUMMARY('APP.MASTER') ?? null,"
        "window.ZL_LINEAGE_SUMMARY('APP.ONLY')?.kind,"
        "]));"
    )
    as_dataset, as_db2, bare, unique = _lineage_js(stores, [], body)
    assert (as_dataset, as_db2) == (STORE_VSAM, STORE_DB2)
    assert bare is None  # two stores have that name
    assert unique == STORE_DATASET


def test_the_picker_commits_a_store_only_on_a_pick_enter_or_change() -> None:
    from tests.workspace.floorplan._ui_helpers import load_ui_text

    shared = load_ui_text("00-shared/01-utils.js")
    view = load_ui_text("97-lineage/40-view.js")
    handler = shared[shared.index("input.addEventListener('input'") :]
    handler = handler[: handler.index("});") + 3]
    assert "insertReplacementText" in handler
    assert "findStoreIndexByName" not in handler
    assert "input.addEventListener('keydown'" in shared
    assert "U.bindDatalistPicker" in view
    assert "bindDatalistPicker(input," in view
    assert '<option value="all"' in view
    resources = load_ui_text("95-shell/33-view-resources.js")
    assert resources.count("ZL_OPEN_LINEAGE?.(") == 2
    assert resources.count("lineageKind(") == 3
