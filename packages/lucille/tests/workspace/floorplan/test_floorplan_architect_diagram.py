"""The Architect diagram (``architect_diagram.py``, ``ui/16-architect-diagram.js``):
lanes, columns, typed nodes and links, CICS files tied to datasets (proven or
not), copybooks, programs nothing starts, and crowded checkouts collapsing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lucille.workspace.floorplan import page
from lucille.workspace.floorplan.architect_diagram import (
    DENSE_NODES,
    build_diagram,
    online_evidence,
)
from lucille.workspace.floorplan.modes import TRANSFER_PROGRAMS, build_architect
from lucille.workspace.floorplan.scan_data import ScanData, ScanFile, ScanLink

Users = dict[str, dict[str, set[str]]]


def _file(i: int, path: str, kind: str) -> ScanFile:
    lang = {"program": "cobol", "copybook": "cobol"}.get(kind, "jcl")
    return ScanFile(i, path, lang, kind, Path(path).stem, "ok")


def _link(
    src: int,
    type_: str,
    target: str,
    kind: str,
    to: int | None = None,
    **detail: Any,
) -> ScanLink:
    resolution = str(detail.pop("resolution", "resolved"))
    source_kind = str(detail.pop("source_kind", ""))
    source_name = str(detail.pop("source_name", ""))
    return ScanLink(
        src, source_name, type_, target, kind, to, resolution, None, detail, source_kind
    )


def _store(node_id: str, label: str, parent: str, **more: Any) -> dict[str, Any]:
    return {"id": node_id, "parent": parent, "label": label, "kind": "external", **more}


def _graph(**more: Any) -> dict[str, Any]:
    graph: dict[str, Any] = {
        "routes": [{"f": "c/ON.cbl", "p": "T1"}],
        "files": [
            {
                "p": "c/ON.cbl",
                "n": "area.acct",
                "name": "ON",
                "d": "COBOL program: Online inquiry.",
                "loc": 900,
            },
            {"p": "c/SUB.cbl", "n": "programs", "name": "SUB", "loc": 40},
            {
                "p": "c/BAT.cbl",
                "n": "programs",
                "name": "BAT",
                "d": "Nightly posting",
                "loc": 300,
            },
            {"p": "c/LEAF.cbl", "n": "programs", "name": "LEAF", "loc": 20},
            {"p": "j/JOB.jcl", "n": "batch", "name": "JOB", "d": "Job"},
        ],
        "nodes": [
            _store("ext.datasets.P.ACCT", "P.ACCT", "ext.datasets", dataset="P.ACCT"),
            _store("ext.datasets.P.IN", "P.IN", "ext.datasets", dataset="P.IN"),
            _store("ext.datasets.P.OUT", "P.OUT", "ext.datasets", dataset="P.OUT"),
        ],
        "screens": [],
    }
    graph.update(more)
    return graph


def _scan(*extra_files: ScanFile, links: list[ScanLink] | None = None) -> ScanData:
    files = [
        _file(1, "c/ON.cbl", "program"),
        _file(2, "c/SUB.cbl", "program"),
        _file(3, "c/BAT.cbl", "program"),
        _file(4, "c/LEAF.cbl", "program"),
        _file(5, "j/JOB.jcl", "job"),
        *extra_files,
    ]
    base = [
        _link(1, "calls", "SUB", "program", 2, cics_command="XCTL"),
        _link(5, "executes", "BAT", "program", 3),
        _link(3, "calls", "LEAF", "program", 4),
    ]
    return ScanData("/r", "t", files, base + (links or []))


def _users() -> Users:
    return {
        "ext.datasets.P.ACCT": {
            "write": {"c/ON.cbl", "c/BAT.cbl"},
            "read": {"c/BAT.cbl"},
        },
        "ext.datasets.P.IN": {"read": {"c/BAT.cbl"}},
        "ext.datasets.P.OUT": {"write": {"c/BAT.cbl"}},
    }


def _nodes(d: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["id"]: n for n in d["nodes"]}


def _edges(d: dict[str, Any]) -> dict[tuple[str, str, str], dict[str, Any]]:
    return {(e["from"], e["to"], e["kind"]): e for e in d["edges"]}


def test_online_and_batch_fill_their_lanes() -> None:
    d = build_diagram(_graph(), _scan(), _users())
    nodes, edges = _nodes(d), _edges(d)
    assert [lane["id"] for lane in d["lanes"]] == ["cics", "batch"]
    assert [lane["n"] for lane in d["lanes"]] == [1, 2]
    assert d["columns"] == ["Entry", "Programs", "Data", "Out"]
    on = nodes["f:c/ON.cbl"]
    assert (on["lane"], on["col"], on["type"], on["tag"]) == (
        "cics",
        1,
        "program",
        "CICS program",
    )
    assert on["sub"] == "Online inquiry" and on["loc"] == 900
    assert nodes["f:c/SUB.cbl"]["lane"] == "cics"  # reached by XCTL
    assert edges[("f:c/ON.cbl", "f:c/SUB.cbl", "control")]["label"] == "XCTL"
    assert nodes["tran:T1"]["type"] == "channel"
    assert ("tran:T1", "f:c/ON.cbl", "starts") in edges
    job = nodes["f:j/JOB.jcl"]
    assert (job["lane"], job["type"], job["tag"]) == ("batch", "job", "Job")
    assert job["chips"] == [{"label": "BAT", "ref": "f:c/BAT.cbl", "calls": ["LEAF"]}]
    assert "f:c/BAT.cbl" not in nodes and "f:c/LEAF.cbl" not in nodes  # chips
    assert d["facts"]["programs"] == {"cics": 2, "ims": 0, "batch": 2}
    assert d["facts"]["unplaced"] == [] and d["dense"] is False


def test_stores_sit_by_their_first_writer_and_columns_follow_access() -> None:
    d = build_diagram(_graph(), _scan(), _users())
    nodes, edges = _nodes(d), _edges(d)
    acct = nodes["n:ext.datasets.P.ACCT"]
    assert (acct["lane"], acct["col"], acct["type"]) == ("cics", 2, "store")
    assert acct["ref"] == "n:ext.datasets.P.ACCT"
    assert nodes["n:ext.datasets.P.IN"]["col"] == 0  # only read: comes in
    assert nodes["n:ext.datasets.P.OUT"]["col"] == 3  # written, never read
    assert edges[("f:c/ON.cbl", "n:ext.datasets.P.ACCT", "writes")].get("label") is None
    # BAT reads and writes P.ACCT; JOB stands for it
    assert edges[("f:j/JOB.jcl", "n:ext.datasets.P.ACCT", "writes")]["label"] == (
        "read · write"
    )
    assert ("n:ext.datasets.P.IN", "f:j/JOB.jcl", "reads") in edges


def test_vsam_tables_and_groups() -> None:
    graph = _graph()
    graph["nodes"] += [
        _store("ext.datasets.P.A.KSDS", "P.A.KSDS", "ext.datasets", dataset="P.A.KSDS"),
        _store("ext.db2.CUST", "CUST", "ext.db2"),
        _store("ext.db2.ORD", "ORD", "ext.db2"),
        _store("ext.ims.DB1", "DB1", "ext.ims"),
    ]
    users = _users()
    users["ext.datasets.P.A.KSDS"] = {"write": {"c/BAT.cbl"}, "read": {"c/ON.cbl"}}
    users["ext.db2.CUST"] = {"read": {"c/BAT.cbl"}}
    users["ext.db2.ORD"] = {"use": {"c/BAT.cbl"}}
    users["ext.ims.DB1"] = {"use": {"c/ON.cbl"}}
    d = build_diagram(graph, _scan(), users)
    nodes, edges = _nodes(d), _edges(d)
    ksds = nodes["n:ext.datasets.P.A.KSDS"]
    assert (ksds["kind"], ksds["tag"]) == ("vsam", "KSDS")
    assert ksds["lane"] == "batch"  # its writer runs in batch
    assert (nodes["n:ext.db2.CUST"]["kind"], nodes["n:ext.db2.CUST"]["tag"]) == (
        "db2",
        "Table",
    )
    assert nodes["n:ext.ims.DB1"]["sub"] == "IMS database"
    assert ("f:j/JOB.jcl", "n:ext.db2.ORD", "uses") in edges
    assert {g["id"] for g in d["groups"]} == {"grp:batch:db2"}
    assert nodes["n:ext.db2.CUST"]["group"] == "grp:batch:db2"


def test_ims_and_mq_programs_get_their_own_lane_and_queues() -> None:
    # MPP reads and answers messages on its I/O PCB (the scan's ``ims`` trait).
    mpp = ScanFile(6, "c/MPP.cbl", "cobol", "program", "MPP", "ok", traits={"ims": {}})
    files = (mpp, _file(7, "c/MQL.cbl", "program"))
    links = [
        _link(6, "calls", "CBLTDLI", "program", resolution="system"),
        _link(7, "calls", "MQGET", "program", system_type="MQ", mq_api="MQGET"),
        _link(7, "calls", "MQPUT1", "program", system_type="MQ", mq_api="MQPUT1"),
    ]
    scan = _scan(*files, links=links)
    assert online_evidence(scan)["c/MQL.cbl"] == {"mq", "mq_get", "mq_put"}
    assert online_evidence(scan)["c/MPP.cbl"] == {"ims", "ims_online", "ims:MPP"}
    d = build_diagram(_graph(), scan, _users())
    nodes, edges = _nodes(d), _edges(d)
    assert [lane["id"] for lane in d["lanes"]] == ["cics", "ims", "batch"]
    assert nodes["f:c/MPP.cbl"]["tag"] == "IMS MPP"
    assert nodes["f:c/MQL.cbl"]["tag"] == "MQ program"
    assert edges[("queue:ims", "f:c/MPP.cbl", "messages")]["label"] == "GU"
    assert edges[("queue:mq-in:ims", "f:c/MQL.cbl", "messages")]["label"] == "MQGET"
    assert edges[("f:c/MQL.cbl", "queue:mq-out:ims", "messages")]["label"] == "MQPUT"
    assert nodes["queue:mq-out:ims"]["col"] == 3


def test_dli_calls_alone_do_not_make_an_ims_transaction() -> None:
    """A DL/I batch program (ENTRY 'DLITCBL') and one that only reads a
    database stay out of the IMS lane: batch programs make DL/I calls too."""
    dli = ScanFile(
        6,
        "c/DLIB.cbl",
        "cobol",
        "program",
        "DLIB",
        "ok",
        traits={"entries": ["DLITCBL"]},
    )
    files = (dli, _file(7, "c/DBREAD.cbl", "program"))
    links = [
        _link(6, "calls", "CBLTDLI", "program", resolution="system"),
        _link(7, "calls", "CBLTDLI", "program", resolution="system"),
    ]
    scan = _scan(*files, links=links)
    assert online_evidence(scan)["c/DLIB.cbl"] == {"ims", "ims_batch", "ims:DLI"}
    d = build_diagram(_graph(), scan, _users())
    nodes = _nodes(d)
    assert "ims" not in [lane["id"] for lane in d["lanes"]]
    assert nodes["f:c/DLIB.cbl"]["tag"] == "IMS DLI, no job here"
    assert nodes["f:c/DBREAD.cbl"]["tag"] == "No job here"
    assert "queue:ims" not in nodes


def test_a_job_s_bmp_is_batch_even_when_it_reads_messages() -> None:
    bmp = ScanFile(6, "c/BMP.cbl", "cobol", "program", "BMP", "ok", traits={"ims": {}})
    links = [
        _link(6, "calls", "CBLTDLI", "program", resolution="system"),
        _link(
            5,
            "executes",
            "BMP",
            "program",
            6,
            source_kind="job",
            source_name="JOB",
            region="BMP",
        ),
    ]
    scan = _scan(bmp, links=links)
    assert {"ims_batch", "ims:BMP"} <= online_evidence(scan)["c/BMP.cbl"]
    d = build_diagram(_graph(), scan, _users())
    assert "ims" not in [lane["id"] for lane in d["lanes"]]
    assert "f:c/BMP.cbl" not in _nodes(d)  # drawn as its job


def test_a_program_a_job_runs_stays_batch_whatever_it_calls() -> None:
    links = [_link(3, "calls", "MQGET", "program", system_type="MQ")]
    d = build_diagram(_graph(), _scan(links=links), _users())
    assert "f:c/BAT.cbl" not in _nodes(d)
    assert "ims" not in [lane["id"] for lane in d["lanes"]]


def test_dynamic_calls_and_steps_that_run_online_programs() -> None:
    links = [
        _link(1, "calls", "SUB", "program", 2, is_dynamic=True),
        _link(5, "executes", "ON", "program", 1),
    ]
    d = build_diagram(_graph(), _scan(links=links), _users())
    edges = _edges(d)
    assert ("f:c/ON.cbl", "f:c/SUB.cbl", "dynamic") in edges
    assert edges[("f:j/JOB.jcl", "f:c/ON.cbl", "control")]["label"] == "EXEC"


def _cics_graph(*stores: tuple[str, str]) -> tuple[dict[str, Any], Users]:
    graph = _graph()
    users = _users()
    graph["nodes"].append(_store("ext.cics.ACCTDAT", "ACCTDAT", "ext.cics"))
    users["ext.cics.ACCTDAT"] = {"read": {"c/ON.cbl"}}
    for node_id, dsn in stores:
        graph["nodes"].append(_store(node_id, dsn, "ext.datasets", dataset=dsn))
        users[node_id] = {"read": {"c/BAT.cbl"}}
    return graph, users


def test_a_csd_definition_proves_which_dataset_a_cics_file_is() -> None:
    graph, users = _cics_graph()
    csd = _link(
        8,
        "depends_on_dataset",
        "P.ACCT",
        "dataset",
        source_kind="cics_file",
        source_name="ACCTDAT",
        definition="CSD",
    )
    d = build_diagram(graph, _scan(_file(8, "csd/A.csd", "csd"), links=[csd]), users)
    edges = _edges(d)
    assert edges[("n:ext.cics.ACCTDAT", "n:ext.datasets.P.ACCT", "same")]["label"] == (
        "DSNAME"
    )
    assert _nodes(d)["n:ext.cics.ACCTDAT"]["sub"] == "P.ACCT"
    assert d["facts"]["unproven"] == 0


def test_a_job_dd_of_the_same_name_is_a_link_not_proven() -> None:
    graph, users = _cics_graph()
    dd = _link(5, "depends_on_dataset", "P.ACCT", "dataset", ddname="ACCTDAT")
    d = build_diagram(graph, _scan(links=[dd]), users)
    e = _edges(d)[("n:ext.cics.ACCTDAT", "n:ext.datasets.P.ACCT", "unproven")]
    assert e["label"] == "same file?"
    assert "Job JOB opens P.ACCT as DD ACCTDAT" in e["note"]
    assert _nodes(d)["n:ext.cics.ACCTDAT"]["sub"].endswith("dataset not defined here")
    assert d["facts"]["unproven"] == 1


def test_a_dataset_name_that_spells_the_file_is_a_link_not_proven() -> None:
    graph, users = _cics_graph(("ext.datasets.PROD.ACCT.DAT", "PROD.ACCT.DAT"))
    d = build_diagram(graph, _scan(), users)
    e = _edges(d)[("n:ext.cics.ACCTDAT", "n:ext.datasets.PROD.ACCT.DAT", "unproven")]
    assert "without its first qualifier spells ACCTDAT" in e["note"]


def test_an_undefined_cics_file_with_no_likely_dataset_has_no_link() -> None:
    graph, users = _cics_graph()
    d = build_diagram(graph, _scan(), users)
    assert not [e for e in d["edges"] if e["kind"] in ("same", "unproven")]


def test_copybooks_two_drawn_programs_share() -> None:
    files = (_file(9, "cpy/REC.cpy", "copybook"), _file(10, "cpy/ONE.cpy", "copybook"))
    links = [
        _link(1, "includes", "REC", "copybook", 9),
        _link(3, "includes", "REC", "copybook", 9),
        _link(1, "includes", "ONE", "copybook", 10),
    ]
    d = build_diagram(_graph(), _scan(*files, links=links), _users())
    nodes, edges = _nodes(d), _edges(d)
    rec = nodes["f:cpy/REC.cpy"]
    assert (rec["lane"], rec["type"], rec["tag"]) == ("copy", "copybook", "2 programs")
    assert ("f:cpy/REC.cpy", "f:c/ON.cbl", "copy") in edges
    assert ("f:cpy/REC.cpy", "f:j/JOB.jcl", "copy") in edges
    assert "f:cpy/ONE.cpy" not in nodes
    assert d["lanes"][-1]["id"] == "copy"


def test_programs_nothing_starts_sit_in_the_batch_lane() -> None:
    d = build_diagram(_graph(), _scan(_file(11, "c/ORPHAN.cbl", "program")), _users())
    node = _nodes(d)["f:c/ORPHAN.cbl"]
    assert (node["lane"], node["type"], node["tag"]) == (
        "batch",
        "program",
        "No job here",
    )
    assert d["facts"]["unplaced"] == ["ORPHAN"]


def test_a_transaction_defined_in_a_job_for_a_missing_program_starts_nothing() -> None:
    graph = _graph()
    graph["routes"].append({"f": "j/JOB.jcl", "p": "CCT1"})
    d = build_diagram(graph, _scan(), _users())
    assert "tran:CCT1" not in _nodes(d)


def test_screens_utilities_and_transfers() -> None:
    graph = _graph()
    graph["screens"] = [
        {"id": "screen:map:ONMAP", "file": "c/ON.cbl", "url": "MAPSET ONSET"},
        {"id": "screen:web:x", "file": "c/ON.cbl"},
    ]
    graph["files"].append({"p": "bms/ONSET.bms", "name": "ONSET"})
    links = [
        _link(5, "executes", "IEBGENER", "program", resolution="system"),
        _link(5, "executes", "FTP", "program", resolution="system"),
    ]
    d = build_diagram(graph, _scan(links=links), _users(), TRANSFER_PROGRAMS)
    nodes, edges = _nodes(d), _edges(d)
    screen = nodes["screen:map:ONMAP"]
    assert (screen["label"], screen["ref"]) == ("ONSET", "f:bms/ONSET.bms")
    assert edges[("screen:map:ONMAP", "f:c/ON.cbl", "starts")]["label"] == "3270"
    assert "screen:web:x" not in nodes
    assert nodes["outside:utilities"]["sub"] == "IEBGENER"
    assert edges[("f:j/JOB.jcl", "outside:transfer", "messages")]["label"] == "FTP"


def test_a_crowded_checkout_collapses_by_part() -> None:
    graph = _graph()
    files = []
    for i in range(DENSE_NODES + 10):
        path = f"x/P{i:03d}.cbl"
        box = "part.a" if i % 2 else "part.b"
        graph["files"].append({"p": path, "n": box, "name": f"P{i:03d}"})
        files.append(_file(100 + i, path, "program"))
    graph["nodes"] += [
        {"id": "part.a", "parent": None, "label": "Part A", "kind": "feature"},
        {"id": "part.b", "parent": None, "label": "Part B", "kind": "feature"},
    ]
    users = _users()
    for i in range(40):
        node_id = f"ext.datasets.D{i:02d}"
        graph["nodes"].append(
            _store(node_id, f"D{i:02d}", "ext.datasets", dataset=f"D{i:02d}")
        )
        users[node_id] = {"read": {f"x/P{i:03d}.cbl"}, "write": {"c/BAT.cbl"}}
    d = build_diagram(graph, _scan(*files), users)
    nodes = _nodes(d)
    assert d["dense"] is True
    group = nodes["group:batch:part.a"]
    assert (group["type"], group["tag"], group["ref"]) == (
        "program",
        "Group",
        "n:part.a",
    )
    assert group["sub"] == "65 programs" and len(group["members"]) == 40
    assert not any(n.startswith("f:x/") for n in nodes)
    # 42 batch stores (P.ACCT sits online, by its first writer): 30 kept
    assert nodes["more:batch"]["label"] == "+12 more"
    batch_stores = [
        n for n in d["nodes"] if n["lane"] == "batch" and n["type"] == "store"
    ]
    assert len(batch_stores) == 31
    assert len(d["facts"]["unplaced"]) == DENSE_NODES + 10


def test_crowded_entries_become_one_node() -> None:
    graph = _graph()
    graph["routes"] = [{"f": "c/ON.cbl", "p": f"T{i:02d}"} for i in range(13)]
    files = [_file(100 + i, f"x/P{i:03d}.cbl", "program") for i in range(DENSE_NODES)]
    d = build_diagram(graph, _scan(*files), _users())
    nodes = _nodes(d)
    assert nodes["channels:cics"]["label"] == "13 entry points"
    assert not any(n.startswith("tran:") for n in nodes)
    assert ("channels:cics", "f:c/ON.cbl", "starts") in _edges(d)


def test_an_empty_checkout_draws_nothing() -> None:
    d = build_diagram({"files": [], "nodes": []}, ScanData("/r", "t", [], []), {})
    assert d["lanes"] == [] and d["nodes"] == [] and d["edges"] == []
    assert d["facts"] == {
        "unplaced": [],
        "unproven": 0,
        "programs": {"cics": 0, "ims": 0, "batch": 0},
    }


def test_the_board_carries_the_diagram_and_counts_online_evidence() -> None:
    graph = _graph(links=[], datasets=[], flows=[])
    graph["routes"] = []
    graph["files"][0]["n"] = "programs"
    scan = _scan(links=[_link(1, "reads_file", "ACCTDAT", "cics_file")])
    board = build_architect(graph, scan)
    assert board["counts"]["online_programs"] == 2  # ON (EXEC CICS) and SUB
    assert board["diagram"]["nodes"][0]["lane"] == "cics"


def test_an_indexed_file_definition_tags_its_dataset_ksds() -> None:
    files = {"ACCT": {"definition": {"organization": "INDEXED", "ddname": "acctf"}}}
    links = [
        _link(3, "file_io_manifest", "BAT", "program", files=files),
        _link(3, "COBOL_DATASET_READS", "P.IN", "dataset", dd_name="ACCTF"),
    ]
    d = build_diagram(_graph(), _scan(links=links), _users())
    node = _nodes(d)["n:ext.datasets.P.IN"]
    assert (node["kind"], node["tag"]) == ("vsam", "KSDS")


def test_the_page_loads_the_diagram_after_the_board() -> None:
    scripts = page._ui_scripts()
    for part in (
        "ui/16-architect-diagram/00-styles.js",
        "ui/16-architect-diagram/10-layout.js",
        "ui/16-architect-diagram/20-svg-export.js",
        "ui/16-architect-diagram/30-controller.js",
    ):
        assert part in scripts
        assert scripts.index("ui/15-architect.js") < scripts.index(part)
    assert "window.ZL_ARCH_DIAGRAM" in scripts and "new window.ELK()" in scripts
