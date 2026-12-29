"""lucille.scan entry points and call trees (``lu entry-points`` and
``lu call-tree``), on a small repository written into a temporary
directory: batch jobs, CSD transactions, CICS programs, IMS message programs
and MQ listeners, as the LandParty backend's entry point detector finds them."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from lucille.cli import main as lucille_main
from lucille.scan import api, runner, store, traits
from lucille.scan import jcl as jcl_scan
from lucille.scan.call_tree import Node
from lucille.scan.entry_points import (
    BATCH_JOB,
    CICS_PROGRAM,
    CICS_TRANSACTION,
    IMS_TRANSACTION,
    MQ_LISTENER,
)
from lucille.scan.map_cli import format_tree
from lucille.scan.model import ScannedFile


def _cobol(name: str, body: str, data: str = "", linkage: str = "") -> str:
    lines = [
        "       IDENTIFICATION DIVISION.",
        f"       PROGRAM-ID. {name}.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01  WS-X     PIC X(8).",
        *data.splitlines(),
    ]
    if linkage:
        lines += ["       LINKAGE SECTION.", *linkage.splitlines()]
    using = " USING IOPCB DBPCB" if linkage else ""
    lines += [
        f"       PROCEDURE DIVISION{using}.",
        *body.splitlines(),
        "           GOBACK.",
    ]
    return "\n".join(lines) + "\n"


IMS_LINKAGE = """\
       01  IOPCB    PIC X(32).
       01  DBPCB    PIC X(32).
"""
IMS_DATA = """\
       01  GU-FUNC  PIC X(4) VALUE 'GU  '.
       01  GN-FUNC  PIC X(4) VALUE 'GN  '.
       01  ISRT-FUNC PIC X(4) VALUE 'ISRT'.
       01  MSG-AREA PIC X(80).
       01  SSA      PIC X(9) VALUE 'CUSTSEG  '.
"""
MQ_DATA = """\
       01  HCONN    PIC S9(9) BINARY.
       01  HOBJ     PIC S9(9) BINARY.
"""

FILES = {
    "src/PAYPGM.cbl": _cobol(
        "PAYPGM",
        "           CALL 'SUBPGM'.\n           CALL 'MISSING'.",
        "       COPY PAYREC.",
    ),
    "src/SUBPGM.cbl": _cobol("SUBPGM", "           CALL 'PAYPGM'."),
    "copy/PAYREC.cpy": "       01  PAY-REC  PIC X(80).\n",
    "src/INQPGM.cbl": _cobol(
        "INQPGM",
        "           EXEC CICS LINK PROGRAM('SUBCICS') END-EXEC.\n"
        "           EXEC CICS READ FILE('CUSTFIL') INTO(WS-X) END-EXEC.\n"
        "           EXEC CICS RETURN TRANSID('TINQ') END-EXEC.",
    ),
    "src/SUBCICS.cbl": _cobol("SUBCICS", "           EXEC CICS RETURN END-EXEC."),
    "src/ORPHAN.cbl": _cobol(
        "ORPHAN",
        "           EXEC CICS SEND TEXT FROM(WS-X) END-EXEC.\n"
        "           EXEC CICS RETURN TRANSID('ORPH') END-EXEC.\n"
        "           EXEC CICS START TRANSID(WS-X) END-EXEC.\n"
        "           EXEC CICS RETURN TRANSID(NXTX) END-EXEC.",
        "       01  NXTX     PIC X(4).",
    ),
    "src/LOADER.cbl": _cobol(
        "LOADER", "           EXEC CICS LOAD PROGRAM('LOADED') END-EXEC."
    ),
    "src/LOADED.cbl": _cobol("LOADED", "           EXEC CICS RETURN END-EXEC."),
    "src/INQ2.cbl": _cobol("INQ2", "           EXEC CICS RETURN END-EXEC."),
    "src/DEPA.cbl": _cobol("DEPA", "           CALL 'DEPC'."),
    "src/DEPC.cbl": _cobol("DEPC", "           CALL 'DEPB'."),
    "src/DEPB.cbl": _cobol("DEPB", "", "       COPY PAYREC."),
    "src/IMSMPP.cbl": _cobol(
        "IMSMPP",
        "           CALL 'CBLTDLI' USING GU-FUNC IOPCB MSG-AREA.\n"
        "           CALL 'CBLTDLI' USING ISRT-FUNC IOPCB MSG-AREA.",
        IMS_DATA,
        IMS_LINKAGE,
    ),
    "src/IMSDLI.cbl": _cobol(
        "IMSDLI",
        "           CALL 'CBLTDLI' USING GU-FUNC IOPCB MSG-AREA SSA.",
        IMS_DATA,
        IMS_LINKAGE,
    ),
    "src/IMSBMP.cbl": _cobol(
        "IMSBMP",
        "           CALL 'CBLTDLI' USING GU-FUNC IOPCB MSG-AREA.\n"
        "           CALL 'CBLTDLI' USING ISRT-FUNC IOPCB MSG-AREA.",
        IMS_DATA,
        IMS_LINKAGE,
    ),
    # DL/I batch: the first PCB is a database PCB, read sequentially.
    "src/IMSGN.cbl": _cobol(
        "IMSGN",
        "           CALL 'CBLTDLI' USING GN-FUNC IOPCB MSG-AREA.",
        IMS_DATA,
        IMS_LINKAGE,
    ),
    "src/MQLSN.cbl": _cobol(
        "MQLSN", "           CALL 'MQGET' USING HCONN HOBJ.", MQ_DATA
    ),
    "src/MQPUTR.cbl": _cobol(
        "MQPUTR", "           CALL 'MQPUT' USING HCONN HOBJ.", MQ_DATA
    ),
    "defs/APP.csd": (
        "DEFINE TRANSACTION(TINQ) GROUP(APPGRP) PROGRAM(INQPGM)\n"
        "DEFINE PROGRAM(INQPGM) GROUP(APPGRP) LANGUAGE(COBOL)\n"
        "DEFINE TRANSACTION(TINQ) GROUP(ALTGRP) PROGRAM(INQ2)\n"
    ),
    "jcl/DEPJOB.jcl": (
        "//DEPJOB   JOB (ACCT),'DEP',CLASS=A\n"
        "//STEP1    EXEC PGM=DEPA\n"
        "//STEP2    EXEC PGM=DEPB\n"
    ),
    "jcl/PAYJOB.jcl": (
        "//PAYJOB   JOB (ACCT),'PAY',CLASS=A\n"
        "//CLEAN    EXEC PGM=IEFBR14\n"
        "//STEP1    EXEC PGM=PAYPGM\n"
        "//IN       DD  DSN=PROD.PAY.IN,DISP=SHR\n"
        "//OUT      DD  DSN=PROD.PAY.OUT,DISP=(NEW,CATLG)\n"
    ),
    "jcl/UTILJOB.jcl": (
        "//UTILJOB  JOB (ACCT),'UTIL',CLASS=A\n"
        "//STEP1    EXEC PGM=IEFBR14\n"
        "//DD1      DD  DSN=PROD.X,DISP=(NEW,CATLG)\n"
    ),
    "jcl/TSOJOB.jcl": (
        "//TSOJOB   JOB (ACCT),'TSO',CLASS=A\n"
        "//STEP1    EXEC PGM=IKJEFT01\n"
        "//SYSTSIN  DD  DSN=PROD.CNTL(RUNIT),DISP=SHR\n"
    ),
    "jcl/BMPJOB.jcl": (
        "//BMPJOB   JOB (ACCT),'BMP',CLASS=A\n"
        "//STEP1    EXEC PGM=DFSRRC00,PARM='BMP,IMSBMP,IMSPSB'\n"
    ),
}


@pytest.fixture(scope="module")
def db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("repo")
    for rel, text in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    db_path = root / "scan.db"
    runner.scan_repository(root, db_path, jobs=1)
    return db_path


def _graph(db: Path) -> api.ScanGraph:
    with closing(sqlite3.connect(db)) as con:
        return api.load_graph(con)


def _entries(db: Path) -> dict[tuple[str, str], api.EntryPoint]:
    return {(e.kind, e.name): e for e in api.find_entry_points(_graph(db))}


def _tree(db: Path, kind: str, name: str) -> api.CallTree:
    graph = _graph(db)
    entry = _entries(db)[(kind, name)]
    return api.build_tree(graph, entry)


def test_the_traits_are_stored_per_program(db: Path) -> None:
    with closing(sqlite3.connect(db)) as con:
        traits = {
            name: json.loads(text)
            for name, text in con.execute("SELECT name, traits_json FROM files")
        }
    assert traits["ORPHAN"]["cics"] == {
        "commands": ["RETURN", "SEND", "START"],
        "transids": ["ORPH"],
        "pseudo_conversational": True,
        "startup": ["return_transid"],
    }
    assert traits["IMSMPP"] == {"ims": {"io_pcb": "IOPCB", "receives_messages": True}}
    # A GU with an SSA reads the database, not a message; an unqualified GN
    # with no reply on the PCB is DL/I batch reading its database.
    assert traits["IMSDLI"] == {}
    assert traits["IMSGN"] == {}
    assert traits["MQLSN"] == {"mq": {"basis": ["get"]}}
    assert traits["MQPUTR"] == {}
    assert traits["PAYPGM"] == {}


def _kinds(db: Path) -> list[tuple[str, str]]:
    return sorted((e.kind, e.name) for e in api.find_entry_points(_graph(db)))


def test_the_entry_points_follow_the_backend_rules(db: Path) -> None:
    # LOADED is only loaded (EXEC CICS LOAD), never started by LOADER.
    assert _kinds(db) == sorted(
        [
            (BATCH_JOB, "DEPJOB"),
            (BATCH_JOB, "PAYJOB"),
            (BATCH_JOB, "TSOJOB"),
            (BATCH_JOB, "BMPJOB"),
            (BATCH_JOB, "UTILJOB"),  # it executes a program: utilities count
            (CICS_TRANSACTION, "TINQ"),
            (CICS_TRANSACTION, "TINQ"),
            (CICS_PROGRAM, "LOADED"),
            (CICS_PROGRAM, "LOADER"),
            (CICS_PROGRAM, "ORPHAN"),
            (IMS_TRANSACTION, "IMSMPP"),
            (MQ_LISTENER, "MQLSN"),
        ]
    )


def test_a_job_lists_its_application_programs_and_utilities(db: Path) -> None:
    entries = _entries(db)
    pay = entries[(BATCH_JOB, "PAYJOB")]
    assert pay.programs == ["PAYPGM"]
    assert pay.detail == {"utilities": ["IEFBR14"]}
    # The TSO commands are in a dataset: the TSO program stands for them.
    tso = entries[(BATCH_JOB, "TSOJOB")]
    assert tso.programs == ["IKJEFT01"]
    assert tso.detail["tso_commands_unread"] == ["IKJEFT01"]
    # The region program a BMP runs is the job's, not an IMS transaction.
    assert entries[(BATCH_JOB, "BMPJOB")].programs == ["IMSBMP"]


def _transactions(db: Path) -> dict[str, api.EntryPoint]:
    return {
        e.detail["group"]: e
        for e in api.find_entry_points(_graph(db))
        if e.kind == CICS_TRANSACTION
    }


def test_a_transaction_names_its_program(db: Path) -> None:
    entry = _transactions(db)["APPGRP"]
    assert entry.programs == ["INQPGM"]
    assert entry.path == "defs/APP.csd"
    # The same TRANSID in another group is another entry point, with its own tree.
    other = _transactions(db)["ALTGRP"]
    assert other.programs == ["INQ2"]
    tree = api.build_tree(_graph(db), other)
    assert tree.summary() == {"programs": ["INQ2"]}


def test_a_job_tree_walks_programs_and_copybooks(db: Path) -> None:
    tree = _tree(db, BATCH_JOB, "PAYJOB")
    summary = tree.summary()
    assert summary["programs"] == ["PAYPGM", "SUBPGM"]
    assert summary["copybooks"] == ["PAYREC"]
    assert summary["utilities"] == ["IEFBR14"]
    assert summary["unresolved"] == ["MISSING"]
    assert summary["datasets"] == ["PROD.PAY.IN", "PROD.PAY.OUT"]
    # SUBPGM calls PAYPGM back: the second mention is not walked again.
    seen = [n for n in tree.root.walk() if n.seen]
    assert [(n.name, n.children) for n in seen] == [("PAYPGM", [])]


def test_a_transaction_tree_follows_links(db: Path) -> None:
    tree = api.build_tree(_graph(db), _transactions(db)["APPGRP"])
    assert tree.root.kind == "transaction"
    summary = tree.summary()
    assert summary["programs"] == ["INQPGM", "SUBCICS"]
    assert summary["cics_files"] == ["CUSTFIL"]
    text = format_tree(tree)
    assert text.splitlines()[0] == "cics_transaction TINQ  (defs/APP.csd)"
    assert "`-- executes INQPGM [program]  src/INQPGM.cbl" in text


def test_the_depth_limit_stops_the_walk(db: Path) -> None:
    graph = _graph(db)
    entry = _entries(db)[(BATCH_JOB, "PAYJOB")]
    tree = api.build_tree(graph, entry, depth=1)
    assert "SUBPGM" not in tree.summary().get("programs", [])
    # Depth 0 is the root alone, whatever the root.
    assert api.build_tree(graph, entry, depth=0).root.children == []
    [subpgm] = [f for f in graph.files.values() if f.name == "SUBPGM"]
    program = api.EntryPoint("program", "SUBPGM", subpgm.id, subpgm.path)
    assert api.build_tree(graph, program, depth=0).root.children == []


def test_a_file_the_depth_limit_cut_is_walked_from_higher_up(db: Path) -> None:
    # DEPJOB runs DEPA then DEPB; DEPA calls DEPC, which calls DEPB. With two
    # levels DEPB is cut under DEPC, then walked as the job's own step.
    tree = _tree(db, BATCH_JOB, "DEPJOB")
    entry = tree.entry
    tree = api.build_tree(_graph(db), entry, depth=2)
    assert tree.summary()["copybooks"] == ["PAYREC"]
    step = [n for n in tree.root.children if n.name == "DEPB"]
    assert [(n.seen, [c.name for c in n.children]) for n in step] == [
        (False, ["PAYREC"])
    ]


def test_node_to_dict_leaves_out_empty_fields() -> None:
    node = Node("A", "program", children=[Node("B", "table", "reads_table")])
    assert node.to_dict() == {
        "name": "A",
        "kind": "program",
        "resolution": "resolved",
        "children": [
            {
                "name": "B",
                "kind": "table",
                "via": "reads_table",
                "resolution": "resolved",
            }
        ],
    }


def _run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    code = lucille_main(argv)
    out, err = capsys.readouterr()
    return code, out, err


def test_entry_points_command(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = _run(["entry-points", "--db", str(db)], capsys)
    assert code == 0
    assert out.splitlines()[-1] == (
        "12 entry points: batch_job 5, cics_transaction 2, cics_program 3,"
        " ims_transaction 1, mq_listener 1"
    )
    code, out, _ = _run(
        ["entry-points", "--db", str(db), "--kind", MQ_LISTENER, "--format", "json"],
        capsys,
    )
    assert code == 0
    assert json.loads(out) == [
        {
            "kind": MQ_LISTENER,
            "name": "MQLSN",
            "path": "src/MQLSN.cbl",
            "programs": ["MQLSN"],
            "detail": {"basis": ["get"]},
        }
    ]


def test_call_tree_command(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = _run(["call-tree", "PAYJOB", "--db", str(db), "--summary"], capsys)
    assert code == 0
    assert "  programs (2): PAYPGM, SUBPGM" in out
    assert "|--" not in out
    # A program that is no entry point is walked from itself.
    code, out, _ = _run(
        ["call-tree", "subpgm", "--db", str(db), "--format", "json"], capsys
    )
    assert code == 0
    [tree] = json.loads(out)
    assert tree["entry"]["kind"] == "program"
    assert tree["summary"]["programs"] == ["PAYPGM"]
    code, out, _ = _run(
        ["call-tree", "--all", "--kind", BATCH_JOB, "--db", str(db)], capsys
    )
    assert code == 0
    assert out.count("batch_job ") == 5


def test_call_tree_errors(
    db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = _run(["call-tree", "NOPE", "PAYJOB", "--db", str(db)], capsys)
    assert code == 2
    assert "no entry point or program named 'NOPE'" in err
    assert "batch_job PAYJOB" in out
    code, _, err = _run(["call-tree", "--db", str(db)], capsys)
    assert code == 2
    assert "name a job, transaction or program, or pass --all" in err
    missing = tmp_path / "none.db"
    for argv in (["entry-points"], ["call-tree", "X"]):
        code, _, err = _run(
            [*argv, "--db", str(missing), "--repo", str(tmp_path / "nowhere")], capsys
        )
        assert code == 2
        assert "no database at" in err
        assert "is not a directory" in err
        assert not missing.exists()
    bad = tmp_path / "bad.db"
    bad.write_text("not a database")
    code, _, err = _run(["entry-points", "--db", str(bad)], capsys)
    assert code == 2
    assert "cannot read" in err


def test_an_older_database_reads_without_traits(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    with closing(sqlite3.connect(db)) as con:
        con.executescript(
            "CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT, language TEXT,"
            " kind TEXT, name TEXT);"
            "CREATE TABLE connections (id INTEGER PRIMARY KEY, source_file_id INT,"
            " source_name TEXT, source_kind TEXT, type TEXT, target_name TEXT,"
            " target_kind TEXT, target_file_id INT, resolution TEXT, line INT,"
            " detail_json TEXT);"
            "INSERT INTO files VALUES (1, 'J.jcl', 'jcl', 'job', 'J');"
            "INSERT INTO connections VALUES (1, 1, 'J', 'job', 'executes', 'P',"
            " 'program', NULL, 'unresolved', 2, '{\"step\": \"S\"}');"
        )
        graph = api.load_graph(con)
    [entry] = api.find_entry_points(graph)
    assert (entry.kind, entry.name, entry.programs) == (BATCH_JOB, "J", ["P"])


def test_an_incremental_scan_keeps_the_traits(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "MQLSN.cbl").write_text(FILES["src/MQLSN.cbl"])
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    summary = runner.scan_repository(root, db, incremental=True, jobs=1)
    assert summary.detail["reused"] == 1
    with closing(sqlite3.connect(db)) as con:
        [(text,)] = con.execute("SELECT traits_json FROM files").fetchall()
    assert json.loads(text) == {"mq": {"basis": ["get"]}}


def test_the_extract_round_trips_the_traits() -> None:
    record: Any = api.ScannedFile("a.cbl", "cobol", "program", "A", "x", 0.0)
    record.traits = {"cics": {"commands": ["RETURN"]}}
    text = store.dump_extract(record, "")
    loaded = store.load_extract(store.StoredFile("a.cbl", "cobol", "x", "", text))
    assert loaded is not None
    assert loaded.traits == record.traits


def test_the_scan_stores_every_entry_point(db: Path) -> None:
    with closing(sqlite3.connect(db)) as con:
        stored = sorted(con.execute("SELECT kind, name FROM entry_points"))
        [(programs, detail, path)] = con.execute(
            "SELECT programs_json, e.detail_json, f.path FROM entry_points e"
            " JOIN files f ON f.id = e.file_id WHERE e.name = 'PAYJOB'"
        ).fetchall()
    assert stored == _kinds(db)
    assert json.loads(programs) == ["PAYPGM"]
    assert json.loads(detail) == {"utilities": ["IEFBR14"]}
    assert path == "jcl/PAYJOB.jcl"


def _members(con: sqlite3.Connection, name: str) -> list[tuple[str, str]]:
    return sorted(
        con.execute(
            "SELECT m.category, m.name FROM entry_point_members m"
            " JOIN entry_points e ON e.id = m.entry_point_id WHERE e.name = ?",
            (name,),
        )
    )


def test_the_scan_stores_each_flow(db: Path) -> None:
    with closing(sqlite3.connect(db)) as con:
        nodes = con.execute(
            "SELECT n.id, n.parent_id, n.depth, n.name, n.via, n.seen, n.category,"
            " f.path FROM flow_nodes n JOIN entry_points e ON e.id = n.entry_point_id"
            " LEFT JOIN files f ON f.id = n.file_id WHERE e.name = 'PAYJOB'"
            " ORDER BY n.id"
        ).fetchall()
        members = _members(con, "PAYJOB")
        reaching = sorted(
            row[0]
            for row in con.execute(
                "SELECT DISTINCT e.name FROM entry_point_members m"
                " JOIN entry_points e ON e.id = m.entry_point_id"
                " WHERE m.name = 'PAYREC'"
            )
        )
    root = nodes[0]
    assert root[1:4] == (None, 0, "PAYJOB")
    assert root[7] == "jcl/PAYJOB.jcl"
    by_id = {n[0]: n for n in nodes}
    # Depth-first order: every parent comes before its children.
    for node in nodes[1:]:
        parent = by_id[node[1]]
        assert parent[0] < node[0] and node[2] == parent[2] + 1
    paypgm = [n for n in nodes if n[3] == "PAYPGM" and not n[5]]
    assert [(n[4], n[6], n[7]) for n in paypgm] == [
        ("executes", "programs", "src/PAYPGM.cbl")
    ]
    assert members == [
        ("copybooks", "PAYREC"),
        ("datasets", "PROD.PAY.IN"),
        ("datasets", "PROD.PAY.OUT"),
        ("programs", "PAYPGM"),
        ("programs", "SUBPGM"),
        ("unresolved", "MISSING"),
        ("utilities", "IEFBR14"),
    ]
    assert reaching == ["DEPJOB", "PAYJOB"]


def test_the_stored_members_leave_out_the_root(db: Path) -> None:
    with closing(sqlite3.connect(db)) as con:
        # A program entry point reaching nothing has no members, not itself.
        assert _members(con, "ORPHAN") == []
        assert _members(con, "TINQ") == [
            ("cics_files", "CUSTFIL"),
            ("programs", "INQ2"),
            ("programs", "INQPGM"),
            ("programs", "SUBCICS"),
        ]


def test_the_scan_summary_counts_the_entry_points(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = db.parent
    out_db = repo / "again.db"
    assert lucille_main(["scan", str(repo), "--db", str(out_db), "--no-progress"]) == 0
    out = capsys.readouterr().out
    assert (
        "entry points: 12 (batch_job 5, cics_transaction 2, cics_program 3,"
        " ims_transaction 1, mq_listener 1)"
    ) in out
    out_db.unlink()


def _synthetic(edges: list[tuple[str, str]]) -> api.ScanGraph:
    from lucille.scan.entry_points import ConnectionRow, FileRow

    names = sorted({n for edge in edges for n in edge})
    ids = {name: i + 1 for i, name in enumerate(names)}
    files = {
        ids[n]: FileRow(ids[n], f"{n}.cbl", "cobol", "program", n, {}) for n in names
    }
    rows = [
        ConnectionRow(
            ids[a], a, "program", "calls", b, "program", ids[b], "resolved", 1, {}
        )
        for a, b in edges
    ]
    return api.ScanGraph(files, rows)


def test_an_incomplete_walk_carries_up_to_the_parent() -> None:
    # K is first walked at level 3 and cut; under Y (level 3) it is seen. Y
    # must count as cut too, so R -> Y at level 1 walks it again and D2,
    # within four levels through R -> Y -> K -> D1 -> D2, is in the tree.
    edges = [
        ("R", "P"),
        ("P", "Q"),
        ("Q", "K"),
        ("K", "D1"),
        ("D1", "D2"),
        ("R", "A"),
        ("A", "B"),
        ("B", "Y"),
        ("Y", "K"),
        ("R", "Y"),
    ]
    graph = _synthetic(edges)
    [root] = [f for f in graph.files.values() if f.name == "R"]
    entry = api.EntryPoint("program", "R", root.id, root.path)
    tree = api.build_tree(graph, entry, depth=4)
    assert tree.summary()["programs"] == ["A", "B", "D1", "D2", "K", "P", "Q", "Y"]


def test_a_transaction_program_is_no_listener_too(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "MQLSN.cbl").write_text(FILES["src/MQLSN.cbl"])
    (root / "APP.csd").write_text("DEFINE TRANSACTION(MQTX) GROUP(G) PROGRAM(MQLSN)\n")
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    assert _kinds(db) == [(CICS_TRANSACTION, "MQTX")]


def test_a_flow_failure_keeps_the_rest_of_the_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from lucille.scan import flows

    def boom(*_args: Any) -> Any:
        raise ValueError("broken tree")

    monkeypatch.setattr(flows, "build_tree", boom)
    root = tmp_path / "repo"
    root.mkdir()
    (root / "PAYJOB.jcl").write_text(FILES["jcl/PAYJOB.jcl"])
    db = tmp_path / "scan.db"
    # the scan is kept, but the exit code says part of it was not stored
    assert lucille_main(["scan", str(root), "--db", str(db), "--no-progress"]) == 1
    assert (
        "entry points: not stored (ValueError: broken tree)" in capsys.readouterr().out
    )
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT count(*) FROM entry_points").fetchone() == (0,)
        assert con.execute("SELECT count(*) FROM flow_nodes").fetchone() == (0,)
        assert con.execute("SELECT count(*) FROM connections").fetchone()[0] > 0


def test_parallel_tree_walking_stores_the_same_rows_as_serial(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "jcl").mkdir()
    for i in range(20):
        (root / "src" / f"P{i:02d}.cbl").write_text(
            _cobol(f"P{i:02d}", f"           CALL 'P{(i + 1) % 20:02d}'.")
        )
        (root / "jcl" / f"J{i:02d}.jcl").write_text(
            f"//J{i:02d}     JOB (ACCT),'T',CLASS=A\n"
            f"//STEP1    EXEC PGM=P{i:02d}\n"
            f"//IN       DD  DSN=PROD.P{i:02d}.IN,DISP=SHR\n"
        )
    serial = tmp_path / "serial.db"
    parallel = tmp_path / "parallel.db"
    runner.scan_repository(root, serial, jobs=1)
    runner.scan_repository(root, parallel, jobs=2)
    for table in ("entry_points", "flow_nodes"):
        with closing(sqlite3.connect(serial)) as con:
            serial_rows = con.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
        with closing(sqlite3.connect(parallel)) as con:
            parallel_rows = con.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
        assert parallel_rows == serial_rows, table
    with closing(sqlite3.connect(parallel)) as con:
        assert con.execute("SELECT count(*) FROM entry_points").fetchone()[0] >= 20


def test_parallel_metrics_store_the_same_rows_as_serial(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "jcl").mkdir()
    for i in range(20):
        (root / "src" / f"P{i:02d}.cbl").write_text(
            _cobol(f"P{i:02d}", f"           CALL 'P{(i + 1) % 20:02d}'.")
        )
        (root / "jcl" / f"J{i:02d}.jcl").write_text(
            f"//J{i:02d}     JOB (ACCT),'T',CLASS=A\n"
            f"//STEP1    EXEC PGM=P{i:02d}\n"
            f"//IN       DD  DSN=PROD.P{i:02d}.IN,DISP=SHR\n"
        )
    serial = tmp_path / "serial.db"
    parallel = tmp_path / "parallel.db"
    runner.scan_repository(root, serial, jobs=1)
    runner.scan_repository(root, parallel, jobs=2)
    for table in ("file_metrics", "unused_code"):
        with closing(sqlite3.connect(serial)) as con:
            serial_rows = con.execute(
                f"SELECT * FROM {table} ORDER BY rowid"
            ).fetchall()
        with closing(sqlite3.connect(parallel)) as con:
            parallel_rows = con.execute(
                f"SELECT * FROM {table} ORDER BY rowid"
            ).fetchall()
        assert parallel_rows == serial_rows, table
    with closing(sqlite3.connect(parallel)) as con:
        assert con.execute("SELECT count(*) FROM file_metrics").fetchone()[0] >= 20


def test_an_older_database_warns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "old.db"
    with closing(sqlite3.connect(db)) as con:
        con.executescript(
            "PRAGMA user_version = 2;"
            "CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT, language TEXT,"
            " kind TEXT, name TEXT);"
            "CREATE TABLE connections (id INTEGER PRIMARY KEY, source_file_id INT,"
            " source_name TEXT, source_kind TEXT, type TEXT, target_name TEXT,"
            " target_kind TEXT, target_file_id INT, resolution TEXT, line INT,"
            " detail_json TEXT);"
        )
    code, out, err = _run(["entry-points", "--db", str(db)], capsys)
    assert code == 0
    assert "schema version 2 database" in err
    assert out.strip() == "0 entry points"


def test_names_and_all_together_are_a_usage_error(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = _run(["call-tree", "PAYJOB", "--all", "--db", str(db)], capsys)
    assert code == 2
    assert "pass names or --all, not both" in err


def test_an_instream_proc_is_a_leaf_of_its_job(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "JOBP.jcl").write_text(
        "//JOBP     JOB (ACCT),'P',CLASS=A\n"
        "//MYPROC   PROC\n"
        "//PS1      EXEC PGM=PAYPGM\n"
        "//         PEND\n"
        "//S1       EXEC MYPROC\n"
    )
    (root / "PAYPGM.cbl").write_text(_cobol("PAYPGM", "           CONTINUE."))
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    tree = _tree(db, BATCH_JOB, "JOBP")
    assert tree.summary() == {"procs": ["MYPROC"], "programs": ["PAYPGM"]}
    assert not any(n.seen for n in tree.root.walk())


def test_a_repeated_call_is_one_node() -> None:
    graph = _synthetic([("R", "S"), ("R", "S"), ("S", "T")])
    [root] = [f for f in graph.files.values() if f.name == "R"]
    tree = api.build_tree(graph, api.EntryPoint("program", "R", root.id, root.path))
    assert [(n.name, n.seen) for n in tree.root.children] == [("S", False)]


def test_a_trait_failure_keeps_the_connections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.scan import traits

    def boom(*_args: Any) -> Any:
        raise AttributeError("odd AST")

    monkeypatch.setattr(traits, "cobol_traits", boom)
    root = tmp_path / "repo"
    root.mkdir()
    (root / "PAYPGM.cbl").write_text(FILES["src/PAYPGM.cbl"])
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    with closing(sqlite3.connect(db)) as con:
        [(status, text)] = con.execute(
            "SELECT parse_status, traits_json FROM files"
        ).fetchall()
        calls = con.execute(
            "SELECT count(*) FROM connections WHERE type = 'calls'"
        ).fetchone()[0]
    assert (text, calls) == ("{}", 2)
    assert status != "error"


def test_a_flow_failure_that_ends_the_transaction_keeps_the_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.scan import flows

    def full_disk(con: sqlite3.Connection, *_args: Any, **_kwargs: Any) -> Any:
        con.execute("ROLLBACK")  # what SQLite does itself on SQLITE_FULL
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(flows, "_store", full_disk)
    root = tmp_path / "repo"
    root.mkdir()
    (root / "PAYJOB.jcl").write_text(FILES["jcl/PAYJOB.jcl"])
    db = tmp_path / "scan.db"
    summary = runner.scan_repository(root, db, jobs=1)
    assert summary.flows_error == "OperationalError: database or disk is full"
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT count(*) FROM connections").fetchone()[0] > 0


def test_programs_that_only_start_each_other_count_once() -> None:
    # MENU and SUB1 XCTL to each other (PF3 back to the menu), nothing else
    # starts them: the first by path is the entry point, the other in its tree.
    graph = _synthetic([("MENU", "SUB1"), ("SUB1", "MENU")])
    for f in graph.files.values():
        f.traits = {"cics": {"commands": ["XCTL"]}}
    entries = api.find_entry_points(graph)
    assert [(e.kind, e.name) for e in entries] == [(CICS_PROGRAM, "MENU")]
    tree = api.build_tree(graph, entries[0])
    assert tree.summary() == {"programs": ["SUB1"]}


def test_a_program_only_a_non_entry_program_starts_is_one() -> None:
    # X has no trait and nothing runs it: B's flow would be nowhere.
    graph = _synthetic([("X", "B")])
    [b] = [f for f in graph.files.values() if f.name == "B"]
    b.traits = {"mq": {"basis": ["get"]}}
    assert [(e.kind, e.name) for e in api.find_entry_points(graph)] == [
        (MQ_LISTENER, "B")
    ]


def test_job_datasets_stay_with_their_own_member(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    for env in ("prod", "test"):
        (root / env).mkdir(parents=True)
        (root / env / "CUSTJOB.jcl").write_text(
            "//CUSTJOB  JOB (ACCT),'C',CLASS=A\n"
            "//STEP1    EXEC PGM=CUSTEXT\n"
            f"//CUSTIN   DD  DSN={env.upper()}.CUST.IN,DISP=SHR\n"
        )
    (root / "CUSTEXT.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CUSTEXT.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT CUST-IN ASSIGN TO CUSTIN.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD  CUST-IN.\n"
        "       01  CUST-REC PIC X(80).\n"
        "       PROCEDURE DIVISION.\n"
        "           OPEN INPUT CUST-IN.\n"
        "           CLOSE CUST-IN.\n"
        "           GOBACK.\n"
    )
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    graph = _graph(db)
    by_path = {e.path: e for e in api.find_entry_points(graph) if e.kind == BATCH_JOB}
    for env in ("prod", "test"):
        tree = api.build_tree(graph, by_path[f"{env}/CUSTJOB.jcl"])
        bound = {n.name for n in tree.root.walk() if n.via == "COBOL_DATASET_READS"}
        assert bound == {f"{env.upper()}.CUST.IN"}


def test_multiple_jobs_sharing_program_and_dataset_keep_all_bindings(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    for job in ("JOB1", "JOB2"):
        (root / f"{job}.jcl").write_text(
            f"//{job:<8} JOB (ACCT),'C',CLASS=A\n"
            "//STEP1    EXEC PGM=CUSTEXT\n"
            "//CUSTIN   DD  DSN=PROD.CUST.IN,DISP=SHR\n"
        )
    (root / "CUSTEXT.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CUSTEXT.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT CUST-IN ASSIGN TO CUSTIN.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD  CUST-IN.\n"
        "       01  CUST-REC PIC X(80).\n"
        "       PROCEDURE DIVISION.\n"
        "           OPEN INPUT CUST-IN.\n"
        "           CLOSE CUST-IN.\n"
        "           GOBACK.\n"
    )
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    graph = _graph(db)
    by_name = {e.name: e for e in api.find_entry_points(graph) if e.kind == BATCH_JOB}
    for job in ("JOB1", "JOB2"):
        tree = api.build_tree(graph, by_name[job])
        bound = {n.name for n in tree.root.walk() if n.via == "COBOL_DATASET_READS"}
        assert bound == {"PROD.CUST.IN"}


def test_a_repeated_transaction_definition_is_one_entry(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "INQ.cbl").write_text(
        _cobol("INQ", "           EXEC CICS RETURN END-EXEC.")
    )
    (root / "APP.csd").write_text(
        "DEFINE TRANSACTION(CT01) GROUP(G1) PROGRAM(INQ)\n"
        "DEFINE TRANSACTION(CT01) GROUP(G1) PROGRAM(INQ)\n"
    )
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    assert _kinds(db) == [(CICS_TRANSACTION, "CT01")]


def test_a_program_a_later_group_starts_is_in_that_tree() -> None:
    # C and D start each other, C also starts B; B sorts first by path.
    graph = _synthetic([("C", "B"), ("C", "D"), ("D", "C")])
    for f in graph.files.values():
        f.path = {"B": "a/B.cbl"}.get(f.name, f"z/{f.name}.cbl")
        f.traits = {"cics": {"commands": ["LINK"]}}
    assert [e.name for e in api.find_entry_points(graph)] == ["C"]


def test_a_program_with_two_traits_is_one_entry_point() -> None:
    graph = _synthetic([("X", "Y")])
    [x] = [f for f in graph.files.values() if f.name == "X"]
    x.traits = {"cics": {"commands": ["RETURN"]}, "mq": {"basis": ["get"]}}
    [entry] = api.find_entry_points(graph)
    assert (entry.kind, entry.name) == (CICS_PROGRAM, "X")
    assert entry.detail == {"commands": ["RETURN"], "also": {"mq": {"basis": ["get"]}}}


def test_a_rewalk_after_a_cut_is_not_repeated() -> None:
    # A is cut at the limit under P -> Q -> A, then walked from R at level 1,
    # where it calls itself back through B. The later mentions of A are seen,
    # not walked a third time.
    edges = [("R", "P"), ("P", "Q"), ("Q", "A"), ("R", "A"), ("A", "B"), ("B", "A")]
    edges += [("R", "S"), ("S", "A")]
    graph = _synthetic(edges)
    [root] = [f for f in graph.files.values() if f.name == "R"]
    tree = api.build_tree(
        graph, api.EntryPoint("program", "R", root.id, root.path), depth=3
    )
    walked = [n for n in tree.root.walk() if n.name == "A" and n.children]
    assert len(walked) == 1


def test_call_tree_of_a_utility_job(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    # The member is named after another job: JOB1 is found by its job name.
    (root / "OTHER.jcl").write_text(
        "//JOB1     JOB (ACCT),'U',CLASS=A\n"
        "//S1       EXEC PGM=IDCAMS\n"
        "//OUT      DD  DSN=PROD.X,DISP=(NEW,CATLG)\n"
    )
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    code, out, _ = _run(["call-tree", "JOB1", "--db", str(db)], capsys)
    assert code == 0
    assert out.splitlines()[0] == "batch_job JOB1  (OTHER.jcl)"
    assert "utilities (1): IDCAMS" in out


def test_a_transaction_with_an_empty_group_walks_its_program(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "P1.cbl").write_text(_cobol("P1", "           EXEC CICS RETURN END-EXEC."))
    (root / "APP.csd").write_text("DEFINE TRANSACTION(T1) GROUP() PROGRAM(P1)\n")
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    tree = _tree(db, CICS_TRANSACTION, "T1")
    assert tree.summary() == {"programs": ["P1"]}


def test_call_tree_all_with_nothing_to_map(
    db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "empty"
    root.mkdir()
    (root / "A.cbl").write_text(_cobol("A", "           CONTINUE."))
    empty = tmp_path / "e.db"
    runner.scan_repository(root, empty, jobs=1)
    code, out, err = _run(["call-tree", "--all", "--db", str(empty)], capsys)
    assert (code, out) == (0, "")
    assert "no entry point to map" in err
    code, out, _ = _run(["call-tree", "NOSUCH", "--db", str(db)], capsys)
    assert (code, out) == (2, "")


_CSDUP_JOB = """\
//GENACSD  JOB (ACCT)
//CSDDEFS  EXEC PGM=DFHCSDUP,REGION=1M
//DFHCSD   DD DSN=CICS.CSD,DISP=SHR
//SYSIN    DD *
Define Transaction(SSC1) Group(GENASAT)
       Program(INQ) TaskDataLoc(Any)
Define File(KSDSCUST) Group(GENASAF)
       Dsname(GENAPP.KSDSCUST)
/*
"""


def test_an_instream_csd_deck_defines_its_transactions(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "INQ.cbl").write_text(
        _cobol("INQ", "           EXEC CICS RETURN END-EXEC.")
    )
    (root / "cdef121.jcl").write_text(_CSDUP_JOB)
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    # The DFHCSDUP job is a batch job (it executes a program); its transaction
    # is an entry point too and INQ, in that tree, is no CICS program entry
    # point of its own.
    assert _kinds(db) == [(BATCH_JOB, "GENACSD"), (CICS_TRANSACTION, "SSC1")]
    entry = _transactions(db)["GENASAT"]
    assert entry.path == "cdef121.jcl"
    assert entry.programs == ["INQ"]
    with closing(sqlite3.connect(db)) as con:
        rows = con.execute(
            "SELECT source_kind, type, target_name, line, detail_json"
            " FROM connections WHERE source_kind != 'job'"
        ).fetchall()
        defines = con.execute(
            "SELECT defines_json FROM files WHERE path = 'cdef121.jcl'"
        ).fetchone()[0]
    found = {(r[0], r[1], r[2]): (r[3], json.loads(r[4])) for r in rows}
    line, detail = found[("transaction", "executes", "INQ")]
    assert line == 5  # the job's line, not the deck's
    assert detail["step"] == "CSDDEFS"
    assert ("cics_file", "depends_on_dataset", "GENAPP.KSDSCUST") in found
    assert json.loads(defines) == {
        "cics_file": ["KSDSCUST"],
        "transaction": ["SSC1"],
    }


@pytest.mark.parametrize(
    "program", ["DFHCSDUP", "DFHSIP", "EYU9XDUT", "DSNTIAUL", "FTP", "ITPENTER"]
)
def test_an_ibm_product_program_is_no_application(tmp_path: Path, program: str) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "JOB1.jcl").write_text(f"//JOB1     JOB (ACCT)\n//S1 EXEC PGM={program}\n")
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    # the job executes a program, so it is a batch job, of utilities only
    [job] = api.find_entry_points(_graph(db))
    assert (job.kind, job.name, job.programs) == (BATCH_JOB, "JOB1", [program])
    assert job.detail == {"utilities": [program]}
    with closing(sqlite3.connect(db)) as con:
        resolution, detail = con.execute(
            "SELECT resolution, detail_json FROM connections WHERE target_name = ?",
            (program,),
        ).fetchone()
    assert resolution == "system"
    # A name no list holds says it is IBM's by its prefix alone.
    by_prefix = program not in ("FTP", "ITPENTER")
    assert ("system_prefix" in json.loads(detail)) is by_prefix


def test_a_repository_program_with_an_ibm_prefix_is_still_its_own(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "DFHUAINS.cbl").write_text(_cobol("DFHUAINS", "           DISPLAY 'X'."))
    (root / "JOB1.jcl").write_text("//JOB1     JOB (ACCT)\n//S1 EXEC PGM=DFHUAINS\n")
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    assert _kinds(db) == [(BATCH_JOB, "JOB1")]


@pytest.mark.parametrize(
    ("jcl", "line"),
    [
        # An implicit SYSIN: the DD's line is the deck's first record.
        (
            "//J JOB\n//CSD EXEC PGM=DFHCSDUP\nDEFINE TRANSACTION(T1) GROUP(G) PROGRAM(P1)\n",
            3,
        ),
        # A continued DD: the deck starts past its last card.
        (
            "//J JOB\n//CSD EXEC PGM=DFHCSDUP\n//SYSIN DD DATA,\n//  DLM=$$\n"
            "DEFINE TRANSACTION(T1) GROUP(G) PROGRAM(P1)\n$$\n",
            5,
        ),
    ],
)
def test_an_instream_csd_row_keeps_its_job_line(jcl: str, line: int) -> None:
    out = jcl_scan.extract_job(jcl, "x.jcl", "X", {})
    rows = [c for c in out.connections if c.source_kind == "transaction"]
    assert [(c.source_name, c.line) for c in rows] == [("T1", line)]


def test_a_job_walked_from_elsewhere_lists_only_its_steps(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "INQ.cbl").write_text(
        _cobol("INQ", "           EXEC CICS RETURN END-EXEC.")
    )
    # The transaction shares the job's name, and the job runs a program too.
    (root / "CSDJOB.jcl").write_text(
        "//CSDJOB   JOB (ACCT)\n//RUN  EXEC PGM=BATCH1\n"
        "//CSD  EXEC PGM=DFHCSDUP\n//SYSIN DD *\n"
        "DEFINE TRANSACTION(CSDJOB) GROUP(G) PROGRAM(INQ)\n/*\n"
    )
    (root / "BATCH1.cbl").write_text(_cobol("BATCH1", "           DISPLAY 'X'."))
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    tree = _tree(db, BATCH_JOB, "CSDJOB")
    assert [c.name for c in tree.root.children] == ["BATCH1", "DFHCSDUP"]
    graph = _graph(db)
    job_id = next(f.id for f in graph.files.values() if f.kind == "job")
    walked = api.build_tree(
        graph, api.EntryPoint(CICS_PROGRAM, "X", job_id, "CSDJOB.jcl")
    )
    assert "INQ" not in {c.name for c in walked.root.children}


def test_a_csd_deck_program_is_no_step_for_the_dataset_pass(tmp_path: Path) -> None:
    from lucille.scan.datasets import _index_jcl

    out = jcl_scan.extract_job(_CSDUP_JOB, "cdef.jcl", "CDEF", {})
    for conn in out.connections:
        conn.target_path = "INQ.cbl" if conn.target_name == "INQ" else None
    record = ScannedFile("cdef.jcl", "jcl", "job", "GENACSD", "", 0.0, "ok", None)
    record.connections = out.connections
    _dds, runs = _index_jcl([record])
    assert "INQ.cbl" not in runs


def test_an_incremental_scan_extracts_an_older_extraction_again(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "cdef.jcl").write_text(_CSDUP_JOB)
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    with closing(sqlite3.connect(db)) as con:  # as an older lucille stored it
        con.execute(
            "UPDATE files SET context = substr(context, instr(context, ':') + 1),"
            " extract_json = json_set(extract_json, '$.connections', json('[]'))"
        )
        con.commit()
    summary = runner.scan_repository(root, db, incremental=True, jobs=1)
    assert summary.detail["reused"] == 0
    assert _kinds(db) == [(BATCH_JOB, "GENACSD"), (CICS_TRANSACTION, "SSC1")]


def test_opening_code_marks_transactions_and_entries(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    # MENU starts SCREEN (XCTL) and no CSD names either: SCREEN's opening
    # tests EIBCALEN, so it is a transaction program of its own. SUBR only
    # issues a command, so it stays in MENU's tree.
    (root / "MENU.cbl").write_text(
        _cobol(
            "MENU",
            "       MAIN-PARA.\n"
            "           EXEC CICS XCTL PROGRAM('SCREEN') END-EXEC.\n"
            "           EXEC CICS LINK PROGRAM('SUBR') END-EXEC.\n",
        )
    )
    (root / "SCREEN.cbl").write_text(
        _cobol(
            "SCREEN",
            "       MAIN-PARA.\n"
            "           IF EIBCALEN = 0\n"
            "               EXEC CICS XCTL PROGRAM('MENU') END-EXEC\n"
            "           END-IF.\n"
            "       OTHER-PARA.\n"
            "           EXEC CICS RECEIVE MAP('M') END-EXEC.\n",
        )
    )
    (root / "SUBR.cbl").write_text(
        _cobol(
            "SUBR",
            "       MAIN-PARA.\n"
            "           MOVE 1 TO WS-X.\n"
            "       LATER-PARA.\n"
            "           IF EIBCALEN = 0 MOVE 2 TO WS-X END-IF.\n"
            "           EXEC CICS ASKTIME END-EXEC.\n",
        )
    )
    (root / "LOADER.cbl").write_text(
        _cobol(
            "LOADER",
            "       MAIN-PARA.\n"
            "           ENTRY 'DLITCBL' USING IOPCB DBPCB.\n"
            "           DISPLAY 'START'.\n",
            linkage=IMS_LINKAGE,
        )
    )
    db = tmp_path / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    found = {(e.kind, e.name): e for e in api.find_entry_points(_graph(db))}
    assert found[(CICS_PROGRAM, "SCREEN")].detail["startup"] == ["eibcalen"]
    assert (CICS_PROGRAM, "SUBR") not in found  # its test is not in the opening
    entry = found[("program_entry", "LOADER")]
    assert entry.detail == {
        "entry": "DLITCBL",
        "dli_batch": True,
        "ims_region": "DLI",
        "ims_region_basis": "code",
        "ims_evidence": ["ENTRY 'DLITCBL'"],
    }


def test_the_opening_ends_at_the_second_paragraph() -> None:
    text = (
        "       PROCEDURE DIVISION.\n"
        "       0000-MAIN.\n"
        "      * IF EIBCALEN = 0 (a comment)\n"
        "           PERFORM 1000-INIT.\n"
        "       1000-INIT.\n"
        "           IF EIBCALEN = 0 CONTINUE END-IF.\n"
    )
    assert traits.opening(text).split() == ["PERFORM", "1000-INIT."]


def test_the_opening_skips_declaratives_and_reads_free_format() -> None:
    fixed = (
        "       PROCEDURE DIVISION.\n"
        "       DECLARATIVES.\n"
        "       ERR SECTION.\n"
        "           USE AFTER ERROR PROCEDURE ON F1.\n"
        "       END DECLARATIVES.\n"
        "       MAIN SECTION 10.\n"
        "           ENTRY 'DLITCBL' USING IOPCB.\n"
        "       GOBACK.\n"
        "       NEXT-PARA.\n"
        "           DISPLAY 'X'.\n"
    )
    assert traits.opening(fixed).split() == [
        "ENTRY",
        "'DLITCBL'",
        "USING",
        "IOPCB.",
        "GOBACK.",
    ]
    free = ">>SOURCE FORMAT FREE\nPROCEDURE DIVISION.\nMAIN.\n  ENTRY 'DLITCBL'. *> x\n"
    found: dict[str, Any] = {}
    traits.opening_traits(free, found)
    assert found == {"entries": ["DLITCBL"]}


def test_startup_code_is_a_test_not_any_mention() -> None:
    found: dict[str, Any] = {"cics": {}}
    traits.opening_traits(
        "       PROCEDURE DIVISION.\n"
        "           EXEC CICS HANDLE ABEND LABEL(ERR) END-EXEC.\n"
        "           MOVE DFHCOMMAREA TO WS-X.\n",
        found,
    )
    assert found == {"cics": {}}


def test_a_userdefine_deck_defines_its_resources_issue_436(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "CUSTPGM.cbl").write_text(
        _cobol("CUSTPGM", "           EXEC CICS RETURN END-EXEC.")
    )
    # Only USERDEFINE commands: the member must still be read as a CSD.
    (root / "APP.csd").write_text(
        " USERDEFINE PROGRAM(CUSTPGM) GROUP(CUSTG)\n"
        " USERDEFINE TRANSACTION(CUST) GROUP(CUSTG) PROGRAM(CUSTPGM)\n"
        " USERDEFINE FILE(CUSTFIL) GROUP(CUSTG) DSNAME(PROD.CUST)\n"
    )
    db = tmp_path / "scan.db"
    assert lucille_main(["scan", str(root), "--db", str(db), "--no-progress"]) == 0
    assert _kinds(db) == [(CICS_TRANSACTION, "CUST")]
    entry = _transactions(db)["CUSTG"]
    assert (entry.path, entry.programs) == ("APP.csd", ["CUSTPGM"])
    with closing(sqlite3.connect(db)) as con:
        rows = con.execute(
            "SELECT c.source_kind, c.type, c.target_name FROM connections c"
            " JOIN files f ON f.id = c.source_file_id WHERE f.path = 'APP.csd'"
        ).fetchall()
    assert ("cics_file", "depends_on_dataset", "PROD.CUST") in rows
    assert ("transaction", "executes", "CUSTPGM") in rows


def test_entry_points_scans_first_when_there_is_no_database(
    db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fresh = tmp_path / "fresh.db"
    argv = ["entry-points", "--db", str(fresh), "--repo", str(db.parent)]
    code, out, err = _run(argv, capsys)
    assert code == 0
    assert "scanning" in err
    assert fresh.is_file()
    _, recorded, _ = _run(["entry-points", "--db", str(db)], capsys)
    assert out == recorded
    # The database is there now: it is read, not scanned again.
    code, again, err = _run(argv, capsys)
    assert (code, again, err) == (0, out, "")


# -- the default database is brought up to date before it is read -------------


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for rel, text in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def test_the_default_database_follows_an_edit(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _repo(tmp_path)
    monkeypatch.chdir(root)
    code, before, _ = _run(["entry-points", "--format", "json"], capsys)
    assert code == 0
    job = next(e for e in json.loads(before) if e["kind"] == "batch_job")
    path = root / job["path"]
    text = path.read_text()
    path.unlink()
    code, after, err = _run(["entry-points", "--format", "json"], capsys)
    assert code == 0 and "warning" not in err
    assert job["name"] not in {e["name"] for e in json.loads(after)}
    # A database named with --db is read as it is.
    path.write_text(text)
    code, named, _ = _run(
        ["entry-points", "--db", ".lucille/lucille-connections.db", "--format", "json"],
        capsys,
    )
    assert job["name"] not in {e["name"] for e in json.loads(named)}
    code, default, _ = _run(["entry-points", "--format", "json"], capsys)
    assert job["name"] in {e["name"] for e in json.loads(default)}


def test_a_database_whose_repository_is_gone_is_read_with_a_warning(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    root = _repo(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    runner.scan_repository(
        root, elsewhere / ".lucille" / "lucille-connections.db", jobs=1
    )
    shutil.rmtree(root)
    monkeypatch.chdir(elsewhere)
    code, out, err = _run(["entry-points"], capsys)
    assert code == 0 and out
    assert "could not be brought up to date" in err


def test_a_refresh_that_fails_reads_the_database_as_it_is(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _repo(tmp_path)
    monkeypatch.chdir(root)
    assert _run(["entry-points"], capsys)[0] == 0

    def fails(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(runner, "scan_repository", fails)
    changed = next(root.rglob("*.cbl"))
    changed.write_text(changed.read_text() + "      * edited\n")
    os.utime(changed, (2_000_000_000, 2_000_000_000))
    code, out, err = _run(["entry-points"], capsys)
    assert code == 0 and out
    assert "disk full" in err


def test_a_database_that_matches_the_files_is_not_scanned_again(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _repo(tmp_path)
    monkeypatch.chdir(root)
    assert _run(["entry-points"], capsys)[0] == 0

    def fails(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("scanned again although no file changed")

    monkeypatch.setattr(runner, "scan_repository", fails)
    code, out, err = _run(["entry-points"], capsys)
    assert code == 0 and out and not err


def test_an_unreadable_default_database_is_reported(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".lucille").mkdir(exist_ok=True)
    (tmp_path / ".lucille" / "lucille-connections.db").write_text("not a database")
    code, _, err = _run(["entry-points"], capsys)
    assert code == 2
    assert "cannot read" in err
