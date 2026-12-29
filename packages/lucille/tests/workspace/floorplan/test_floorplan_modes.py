"""The map's three modes: Analyst, Developer and Architect (``modes.py``,
``ui/10-modes.js``, ``ui/15-architect.js``)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import agents, page, serve
from lucille.workspace.floorplan.cli import main
from lucille.workspace.floorplan.datasets import _collect
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.modes import (
    MODES,
    build_architect,
    build_code,
    default_mode,
)
from lucille.workspace.floorplan.query import READERS, ask_instructions
from lucille.workspace.floorplan.scan_data import (
    ScanData,
    ScanFile,
    ScanLink,
    access_type,
    load_scan,
)


def test_the_default_mode_follows_the_flag_then_the_audience() -> None:
    assert MODES[0] == "analyst"
    assert default_mode(None) == "analyst"
    assert default_mode("architect", "developers") == "architect"
    assert default_mode(None, "developers") == "developer"
    assert default_mode(None, "everyone") == "analyst"
    assert default_mode("bogus") == "analyst"


def test_code_facts_list_calls_copies_and_lines(db: Path, repo: Path) -> None:
    code = build_code(load_scan(db))
    main_facts = code["cbl/ORDMAIN.cbl"]
    calls = {c[0]: c for c in main_facts["calls"]}
    assert calls["ORDCALC"][2] == "cbl/ORDCALC.cbl"
    assert calls["NOWHERE"][2] == ""
    assert all(c[1] for c in calls.values())  # the CALL lines
    assert [c[0] for c in main_facts["copies"]] == ["ORDREC"]
    assert "cpy/ORDREC.cpy" not in code  # only programs


def _file(i: int, path: str, kind: str) -> ScanFile:
    name = Path(path).stem
    return ScanFile(i, path, "cobol" if kind == "program" else "jcl", kind, name, "ok")


def _link(
    src: int,
    type_: str,
    target: str,
    kind: str,
    to: int | None = None,
    line: int | None = None,
) -> ScanLink:
    return ScanLink(src, "", type_, target, kind, to, "resolved", line)


def test_code_facts_merge_reads_and_writes_of_one_name() -> None:
    scan = ScanData(
        "/r",
        "t",
        [_file(1, "a/PGM.cbl", "program")],
        [
            _link(1, "reads_file", "ACCTDAT", "cics_file", line=30),
            _link(1, "writes_file", "ACCTDAT", "cics_file", line=10),
            _link(1, "reads_table", "CUST", "table", line=5),
            _link(1, "uses_ims_segment", "SEG", "ims_segment"),
            _link(1, "calls", "SUB", "program", line=7),
        ],
    )
    facts = build_code(scan)["a/PGM.cbl"]
    assert facts["data"] == [
        ["ACCTDAT", "cics_file", "read, write", [10, 30]],
        ["CUST", "table", "read", [5]],
        ["SEG", "ims_segment", "use", []],
    ]
    assert facts["calls"] == [["SUB", [7], "", ""]]


def _graph() -> dict[str, Any]:
    """Online program ON (a transaction) and batch program BAT (run by JOB)
    share the dataset P.ACCT; P.LIB is named only by the job."""

    def node(
        i: str, parent: str | None, label: str, kind: str, **more: Any
    ) -> dict[str, Any]:
        stats = {"files": 1, "loc": 10, "langs": {}, "repos": ["."]}
        return {
            "id": i,
            "parent": parent,
            "label": label,
            "kind": kind,
            "summary": label + ".",
            "stats": stats,
            **more,
        }

    return {
        "routes": [{"f": "c/ON.cbl", "p": "T1"}],
        "files": [
            {
                "p": "c/ON.cbl",
                "n": "area.acct",
                "l": "COBOL",
                "loc": 900,
                "name": "ON",
                "d": "online",
            },
            {
                "p": "c/BAT.cbl",
                "n": "programs",
                "l": "COBOL",
                "loc": 300,
                "name": "BAT",
                "d": "batch",
            },
            {
                "p": "j/JOB.jcl",
                "n": "batch",
                "l": "JCL",
                "loc": 20,
                "name": "JOB",
                "d": "Job",
            },
        ],
        "nodes": [
            node("area.acct", None, "Accounts", "ui"),
            node("batch", None, "Batch jobs", "worker"),
            node("batch.j", "batch", "j", "feature"),
            node("ext.datasets", None, "Datasets", "external"),
            node(
                "ext.datasets.P.ACCT",
                "ext.datasets",
                "P.ACCT",
                "external",
                dataset="P.ACCT",
            ),
            node(
                "ext.datasets.P.LIB",
                "ext.datasets",
                "P.LIB",
                "external",
                dataset="P.LIB",
            ),
        ],
        "links": [
            {"a": "f:c/ON.cbl", "b": "n:ext.datasets.P.ACCT", "k": "data", "w": 1},
            {"a": "f:c/BAT.cbl", "b": "n:ext.datasets.P.ACCT", "k": "data", "w": 1},
            {"a": "f:j/JOB.jcl", "b": "f:c/BAT.cbl", "k": "call", "w": 1},
        ],
        "datasets": [
            {
                "name": "P.ACCT",
                "readers": ["c/BAT.cbl"],
                "writers": ["c/ON.cbl", "c/BAT.cbl"],
            },
            {"name": "P.LIB", "readers": ["j/JOB.jcl"], "writers": ["j/JOB.jcl"]},
        ],
        "flows": [],
    }


def _scan() -> ScanData:
    return ScanData(
        "/r",
        "t",
        [
            _file(1, "c/ON.cbl", "program"),
            _file(2, "c/BAT.cbl", "program"),
            _file(3, "j/JOB.jcl", "job"),
        ],
        [_link(3, "executes", "BAT", "program", to=2)],
    )


def test_the_architect_board_splits_online_from_batch() -> None:
    board = build_architect(_graph(), _scan())
    assert [a["ref"] for a in board["online"]] == ["n:area.acct"]
    assert [b["ref"] for b in board["batch"]] == [
        "n:batch.j"
    ]  # no schedule: job groups
    [acct] = board["data"]  # P.LIB: only a job names it
    assert acct["ref"] == "n:ext.datasets.P.ACCT" and acct["both"]
    assert acct["writers"] == {"online": ["f:c/ON.cbl"], "batch": ["f:c/BAT.cbl"]}
    assert acct["readers"] == {"online": [], "batch": ["f:c/BAT.cbl"]}
    assert [h["label"] for h in board["hot"]] == ["ON", "BAT"]
    assert board["hot"][0]["sides"] == ["online"]
    assert board["counts"] == {
        "online_programs": 1,
        "batch_programs": 1,
        "jobs": 1,
        "shared": 1,
    }


def test_an_area_s_batch_members_stay_on_the_batch_side() -> None:
    """A business area holds a screen's program and also the job and batch
    programs of the same subject: only the screen's side is online."""
    graph = _graph()
    graph["files"][1]["n"] = "area.acct"  # BAT, run by JOB
    graph["files"][2]["n"] = "area.acct"  # JOB itself
    graph["files"].append(
        {"p": "c/SUB.cbl", "n": "area.acct", "l": "COBOL", "loc": 5, "name": "SUB"}
    )
    scan = _scan()
    scan.files.append(_file(4, "c/SUB.cbl", "program"))
    scan.links.append(_link(2, "calls", "SUB", "program", to=4))  # BAT -> SUB
    board = build_architect(graph, scan)
    [acct] = board["data"]
    assert acct["writers"] == {"online": ["f:c/ON.cbl"], "batch": ["f:c/BAT.cbl"]}
    assert acct["readers"] == {"online": [], "batch": ["f:c/BAT.cbl"]}
    assert board["counts"]["online_programs"] == 1  # not BAT, SUB or JOB
    assert board["counts"]["batch_programs"] == 2


def test_a_dd_a_utility_loads_is_a_write_whatever_its_disp() -> None:
    """IDCAMS REPRO OUTFILE(dd) into a DISP=SHR cluster: the scan keeps the
    DD a ``depends_on_dataset`` marked ``written_by``; the map counts the
    job as the dataset's writer."""
    loaded = ScanLink(
        3,
        "JOB",
        "depends_on_dataset",
        "P.ACCT",
        "dataset",
        None,
        "external",
        9,
        {"ddname": "VSAM", "disp": "SHR", "written_by": "IDCAMS REPRO OUTFILE"},
    )
    assert access_type(loaded) == "creates_dataset"
    plain = ScanLink(3, "JOB", "depends_on_dataset", "P.ACCT", "dataset", None, "x", 9)
    assert access_type(plain) == "depends_on_dataset"
    scan = _scan()
    scan.links.append(loaded)
    by_id = {f.id: f for f in scan.files}
    found = _collect(scan, by_id, lambda n: n)
    assert found["P.ACCT"].writers == ["j/JOB.jcl"] and not found["P.ACCT"].readers


def test_schedules_fill_the_batch_lane() -> None:
    graph = _graph()
    graph["flows"] = [
        {
            "id": "sched.NIGHT",
            "title": "Schedule NIGHT (CA-7)",
            "description": "d",
            "steps": [{"ref": "f:j/JOB.jcl"}],
        },
        {"id": "online.T1", "title": "Online: x", "steps": []},
    ]
    [lane] = build_architect(graph, _scan())["batch"]
    assert lane == {
        "flow": "sched.NIGHT",
        "label": "NIGHT (CA-7)",
        "summary": "d",
        "jobs": 1,
        "refs": ["f:j/JOB.jcl"],
    }


def test_a_transaction_a_job_defines_is_not_batch_work() -> None:
    scan = _scan()
    scan.links.append(
        ScanLink(
            3, "T1", "executes", "ON", "program", 1, "resolved", None, {}, "transaction"
        )
    )
    board = build_architect(_graph(), scan)
    assert board["counts"]["batch_programs"] == 1  # BAT only
    assert board["hot"][0]["sides"] == ["online"]


def test_tables_get_writers_and_readers_from_the_scan() -> None:
    graph = _graph()
    graph["nodes"].append(
        {
            "id": "ext.db2",
            "parent": None,
            "label": "DB2",
            "kind": "external",
            "summary": "",
            "stats": {},
        }
    )
    graph["nodes"].append(
        {
            "id": "ext.db2.CUST",
            "parent": "ext.db2",
            "label": "CUST",
            "kind": "external",
            "summary": "Table CUST.",
            "stats": {},
        }
    )
    graph["links"] += [
        {
            "a": "f:c/ON.cbl",
            "b": "n:ext.db2.CUST",
            "k": "data",
            "w": 1,
            "names": ["CUST"],
        },
        {
            "a": "f:c/BAT.cbl",
            "b": "n:ext.db2.CUST",
            "k": "data",
            "w": 1,
            "names": ["CUST"],
        },
    ]
    scan = _scan()
    scan.links += [
        _link(1, "writes_table", "CUST", "table"),
        _link(2, "reads_table", "CUST", "table"),
    ]
    cust = next(d for d in build_architect(graph, scan)["data"] if d["label"] == "CUST")
    assert cust["writers"] == {"online": ["f:c/ON.cbl"], "batch": []}
    assert cust["readers"] == {"online": [], "batch": ["f:c/BAT.cbl"]}


def test_the_shared_count_is_not_capped_by_the_cards() -> None:
    graph = _graph()
    for i in range(15):
        name = f"P.D{i:02d}"
        graph["nodes"].append(
            {
                "id": "ext.datasets." + name,
                "parent": "ext.datasets",
                "label": name,
                "kind": "external",
                "summary": "",
                "stats": {},
                "dataset": name,
            }
        )
        graph["datasets"].append(
            {"name": name, "readers": ["c/BAT.cbl"], "writers": ["c/ON.cbl"]}
        )
    board = build_architect(graph, _scan())
    assert len(board["data"]) == 12
    assert board["counts"]["shared"] == 16


def test_jobs_with_no_schedule_or_groups_still_fill_the_batch_lane() -> None:
    graph = _graph()
    graph["nodes"] = [n for n in graph["nodes"] if not n["id"].startswith("batch")]
    [job] = build_architect(graph, _scan())["batch"]
    assert job["ref"] == "f:j/JOB.jcl" and job["label"] == "JOB"
    graph["nodes"].append(
        {
            "id": "batch",
            "parent": None,
            "label": "Batch jobs",
            "kind": "worker",
            "summary": "",
            "stats": {"files": 1},
        }
    )
    assert [b["ref"] for b in build_architect(graph, _scan())["batch"]] == ["n:batch"]


def test_the_graph_carries_the_mode_and_both_parts(db: Path, repo: Path) -> None:
    graph = build_graph(load_scan(db), repo, mode="developer")
    assert graph["meta"]["mode"] == "developer"
    assert "cbl/ORDMAIN.cbl" in graph["code"]
    assert {"online", "batch", "data", "hot", "counts"} <= set(graph["architect"])
    assert build_graph(load_scan(db), repo)["meta"]["mode"] == "analyst"


def test_build_mode_flag(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "map"
    assert (
        main(
            [
                "build",
                str(repo),
                "--out",
                str(out),
                "--mode",
                "architect",
                "--no-progress",
            ]
        )
        == 0
    )
    assert json.loads((out / "graph.json").read_text())["meta"]["mode"] == "architect"
    assert main(["build", str(repo), "--out", str(out), "--mode", "boss"]) == 2


def test_the_page_has_the_mode_switch_and_board() -> None:
    template = page.viewer_template()
    assert "window.ZL_TECHNICAL" in template and "window.ZL_HIDDEN" in template
    assert "rebuildModel" in template and "techStats" in template
    assert "const tops = visibleKids('root');" in template
    assert "isMappedDataset" in template and "langNodes" in template
    assert "G.devres" in template and "devresUsers" in template
    assert "function fileIconOf(f)" in template and "function nodeIconOf(n)" in template
    assert "function fileKindLabel(f)" in template
    assert (
        "function businessRole(f)" in template
        and "function businessDesc(t)" in template
    )
    assert "function groupByNamePattern(list)" in template
    for lang_icon in (
        "cobol:",
        "pl1:",
        "asm:",
        "rexx:",
        "jcl:",
        "proc:",
        "copybook:",
        "bms:",
        "csd:",
        "sql:",
        "ims:",
        "psb:",
        "code:",
    ):
        assert lang_icon in template
    assert "audience: window.ZL_MODE" in template
    assert "L.appendChild(techRow());" not in template  # the switch replaces the toggle
    scripts = page._ui_scripts()
    assert "ui/10-modes.js" in scripts and "ui/15-architect.js" in scripts
    assert "TECH_BUCKETS" in scripts and "n:area." in scripts
    assert "MODES.length > 1" in scripts
    assert scripts.index("ui/10-modes.js") < scripts.index("ui/80-ask.js")


def test_devres_lists_ims_segments_and_db2_tables(tmp_path: Path) -> None:
    from lucille.workspace.floorplan.graph import _devres

    (tmp_path / "ims").mkdir()
    (tmp_path / "ddl").mkdir()
    (tmp_path / "ims" / "A.dbd").write_text(
        "       DBD     NAME=DBA\n"
        "       SEGM    NAME=SEGA,PARENT=0,BYTES=100\n"
        "       FIELD   NAME=(KEYA,SEQ,U),START=1,BYTES=6,TYPE=P\n"
        "       SEGM    NAME=SEGB,PARENT=SEGA,BYTES=50\n"
        "       DBDGEN\n"
    )
    (tmp_path / "ims" / "P.psb").write_text(
        "P1     PCB     TYPE=DB,DBDNAME=DBA,PROCOPT=AP\n"
        "       SENSEG  NAME=SEGA,PARENT=0\n"
        "       PSBGEN  LANG=COBOL,PSBNAME=PSBA\n"
    )
    (tmp_path / "ddl" / "T.ddl").write_text(
        "CREATE TABLE S.T1 (ID CHAR(4) NOT NULL, AMT DECIMAL(9,2), PRIMARY KEY(ID));\n"
    )
    scan = ScanData(
        str(tmp_path),
        "t",
        [
            ScanFile(
                1,
                "ims/A.dbd",
                "defs",
                "dbd",
                "A",
                "ok",
                defines={"ims_segment": ["SEGA", "SEGB"]},
            ),
            ScanFile(2, "ims/P.psb", "defs", "psb", "P", "ok"),
            ScanFile(
                3,
                "ddl/T.ddl",
                "defs",
                "ddl",
                "T",
                "ok",
                defines={"table": ["S.T1", "SYSIBM.SYSDUMMY1"]},
            ),
        ],
        [],
    )
    rows = _devres(scan, tmp_path)
    found = {(r["kind"], r["name"], r["parent"]) for r in rows}
    assert found == {
        ("ims_segment", "SEGA", "ims_databases"),
        ("ims_segment", "SEGB", "ims_databases"),
        ("db2_table", "S.T1", "db2_databases"),
    }
    sega = next(r for r in rows if r["name"] == "SEGA")
    assert sega["schema"]["bytes"] == 100
    assert sega["schema"]["fields"][0]["n"] == "KEYA"
    assert sega["schema"]["psbs"][0]["psb"] == "PSBA"
    t1 = next(r for r in rows if r["name"] == "S.T1")
    assert [c["n"] for c in t1["schema"]["columns"]] == ["ID", "AMT"]
    assert t1["schema"]["pk"] == ["ID"]


def test_bms_screens_link_to_their_programs(tmp_path: Path) -> None:
    (tmp_path / "bms").mkdir()
    (tmp_path / "cbl").mkdir()
    (tmp_path / "bms" / "COUSR00.bms").write_text("COUSR00 DFHMSD TYPE=MAP\n")
    (tmp_path / "cbl" / "COUSR00C.cbl").write_text(
        "       EXEC CICS SEND MAP('COUSR0A') MAPSET('COUSR00') END-EXEC.\n"
    )
    scan = ScanData(
        str(tmp_path),
        "t",
        [
            ScanFile(1, "bms/COUSR00.bms", "defs", "bms", "COUSR00", "ok"),
            ScanFile(2, "cbl/COUSR00C.cbl", "cobol", "program", "COUSR00C", "ok"),
        ],
        [],
    )
    graph = build_graph(scan, tmp_path)
    # the program uses its map (bug hunt 2026-12-09: no call from the map)
    assert any(
        link["a"] == "f:cbl/COUSR00C.cbl"
        and link["b"] == "f:bms/COUSR00.bms"
        and link["k"] == "import"
        for link in graph["links"]
    )


def test_the_ask_bar_words_answers_for_the_mode() -> None:
    graph = {"project": {"name": "shop"}}
    plain = ask_instructions(graph, "q")
    assert all(text not in plain for text in READERS.values())
    assert READERS["architect"] in ask_instructions(graph, "q", audience="architect")
    assert ask_instructions(graph, "q", audience="boss") == plain


def test_the_served_map_passes_the_mode_to_the_agent(
    repo: Path, tmp_path: Path
) -> None:
    if sys.platform == "win32":
        pytest.skip("the stand-in CLI is a Python script run by path")
    assert main(["build", str(repo), "--no-progress"]) == 0
    fake = tmp_path / "claude.py"
    fake.write_text("import sys\nprint('2.0.0 (Claude Code)')\n")
    command = agents.find_cli("claude", str(fake))
    state = serve.MapServer(
        repo, repo / ".lucille" / "floorplan", command, None, "claude"
    )
    ask = state._ask({"question": "who writes it?", "audience": "developer"})
    assert READERS["developer"] in ask.instructions
    flow = state._ask({"question": "x", "mode": "flow", "audience": "developer"})
    assert READERS["developer"] not in flow.instructions


def test_a_db2_schema_qualifier_is_no_ims_database(tmp_path: Path) -> None:
    """``FROM CARDDEMO.TRANSACTION_TYPE``: the scan adds a ``reads_database``
    row for the schema with its tables in the detail. The table is drawn;
    the schema is no card of its own and never an IMS database. A DB2
    subsystem a job names (no tables) is a DB2 card."""
    scan = ScanData(
        "/r",
        "t",
        [_file(1, "c/PGM.cbl", "program"), _file(2, "j/JOB.jcl", "job")],
        [
            ScanLink(1, "PGM", "reads_table", "SCH.T1", "table", None, "external", 5),
            ScanLink(
                1,
                "PGM",
                "reads_database",
                "SCH",
                "database",
                None,
                "external",
                5,
                {"tables": ["SCH.T1"]},
            ),
            ScanLink(  # CONNECT TO a location
                1, "PGM", "connects_to", "LOC1", "database", None, "external", 7
            ),
            ScanLink(  # a job's DSN SYSTEM(DB2P): the scan resolves it to system
                2, "JOB", "accesses_database", "DB2P", "database", None, "system", 3
            ),
        ],
    )
    graph = build_graph(scan, tmp_path)
    ids = {n["id"] for n in graph["nodes"]}
    assert not any(i.startswith("ext.ims") for i in ids)
    assert "ext.db2.SCH.T1" in ids and "ext.db2.LOC1" in ids
    assert "ext.db2.SCH" not in ids and "ext.db2.DB2P" not in ids
    assert {"a": "f:j/JOB.jcl", "b": "n:ext.system"} in [
        {"a": x["a"], "b": x["b"]} for x in graph["links"]
    ]


def test_members_that_only_share_a_dataset_are_listed_apart() -> None:
    """The page lists a file-to-file ``data`` link under "Shares data with",
    not "Used by" / "Depends on"."""
    template = page.viewer_template()
    assert "listSec('Shares data with'" in template
    assert "const shared = (l) => l.k === 'data' && l.handoff;" in template
    assert "const via = (l) => h(" in template  # names are text, not markup


def test_only_dataset_handoffs_are_marked(tmp_path: Path) -> None:
    """A writer-to-reader link carries ``handoff``; a program's link to the
    DDL member defining a table it reads does not."""
    scan = ScanData(
        "/r",
        "t",
        [
            _file(1, "c/W.cbl", "program"),
            _file(2, "c/R.cbl", "program"),
            ScanFile(3, "d/T1.ddl", "sql", "ddl", "T1", "ok"),
        ],
        [
            ScanLink(1, "W", "COBOL_DATASET_WRITES", "P.D", "dataset", None, "x", 4),
            ScanLink(2, "R", "COBOL_DATASET_READS", "P.D", "dataset", None, "x", 4),
            ScanLink(2, "R", "reads_table", "SCH.T1", "table", 3, "resolved", 9),
        ],
    )
    links = {(x["a"], x["b"]): x for x in build_graph(scan, tmp_path)["links"]}
    assert links[("f:c/W.cbl", "f:c/R.cbl")].get("handoff") is True
    assert "handoff" not in links[("f:c/R.cbl", "f:d/T1.ddl")]


def test_a_handoff_stays_apart_from_a_direct_link() -> None:
    """A direct data link and a dataset handoff between the same two files are
    two links, so the handoff does not hide the direct dependency."""
    from lucille.workspace.floorplan.graph import _Links

    links = _Links()
    links.add("f:a", "f:b", "data", name="F", label="F")
    links.add("f:a", "f:b", "data", name="P.D", label="P.D", handoff=True)
    out = links.as_json()
    assert [(x["names"], x.get("handoff", False)) for x in out] == [
        (["F"], False),
        (["P.D"], True),
    ]


def test_the_shared_data_card_counts_a_member_once() -> None:
    """A program that reads and writes a store is one online user, not two."""
    from tests.workspace.floorplan._ui_helpers import load_ui_text

    shell = load_ui_text("95-shell/37-view-metrics.js")
    assert "new Set([...(d.readers?.online || []), ...(d.writers?.online || [])])" in (
        shell
    )
