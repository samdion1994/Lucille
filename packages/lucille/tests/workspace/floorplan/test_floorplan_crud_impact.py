"""The CRUD matrix (``crud.py``) and the impact of a change (``impact.py``,
``ui/96-crud-impact.js``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from lucille.workspace.floorplan.cli import main
from lucille.workspace.floorplan.crud import build_crud, crud_of
from lucille.workspace.floorplan.impact import impact_of
from lucille.workspace.floorplan.query import GraphQuery
from lucille.workspace.floorplan.scan_data import ScanData, ScanFile, ScanLink


def _file(i: int, path: str, kind: str) -> ScanFile:
    return ScanFile(i, path, "cobol", kind, Path(path).stem, "ok")


def _link(
    src: int,
    type_: str,
    target: str,
    kind: str,
    detail: dict[str, Any] | None = None,
    to: int | None = None,
    line: int | None = 10,
    resolution: str = "external",
) -> ScanLink:
    return ScanLink(src, "", type_, target, kind, to, resolution, line, detail or {})


def _scan() -> ScanData:
    """POST (batch, run by JOB step S1) updates ACCT through an I-O FD and
    creates TRAN; ONL (CICS) reads and rewrites ACCT through file ACCTDAT and
    inserts into table T1; JOB's IDCAMS step S2 deletes, defines and loads
    ACCT; a DL/I program inserts a segment."""
    files = [
        _file(1, "c/POST.cbl", "program"),
        _file(2, "c/ONL.cbl", "program"),
        _file(3, "j/JOB.jcl", "job"),
        _file(4, "d/CSD.csd", "csd"),
        _file(5, "c/IMSP.cbl", "program"),
    ]
    acct = "P.ACCT.KSDS"
    links = [
        _link(1, "reads_file", "ACCT-FILE", "file", {"operations": ["I-O"]}),
        _link(1, "writes_file", "ACCT-FILE", "file", {"operations": ["I-O"]}),
        _link(1, "writes_file", "TRAN-FILE", "file", {"operations": ["OUTPUT"]}),
        _link(
            1, "COBOL_DATASET_READS", acct, "dataset", {"cobol_file_name": "ACCT-FILE"}
        ),
        _link(
            1, "COBOL_DATASET_WRITES", acct, "dataset", {"cobol_file_name": "ACCT-FILE"}
        ),
        _link(
            1,
            "COBOL_DATASET_WRITES",
            "P.TRAN(+1)",
            "dataset",
            {"cobol_file_name": "TRAN-FILE"},
        ),
        _link(2, "reads_file", "ACCTDAT", "cics_file", {"cics_command": "READ"}),
        _link(2, "writes_file", "ACCTDAT", "cics_file", {"cics_command": "REWRITE"}),
        _link(2, "writes_table", "SCH.T1", "table", {"statement_type": "INSERT"}),
        _link(2, "reads_table", "SYSIBM.SYSDUMMY1", "table", resolution="system"),
        ScanLink(
            4,
            "ACCTDAT",
            "depends_on_dataset",
            acct,
            "dataset",
            None,
            "external",
            3,
            {"definition": "CSD"},
            "cics_file",
        ),
        _link(3, "executes", "POST", "program", {"step": "S1"}, to=1),
        _link(3, "executes", "IDCAMS", "program", {"step": "S2"}, resolution="system"),
        _link(
            3,
            "depends_on_dataset",
            acct,
            "dataset",
            {"step": "S1", "ddname": "ACCT", "disp": "SHR"},
        ),
        _link(3, "names_dataset", acct, "dataset", {"step": "S2", "use": "delete"}),
        _link(3, "names_dataset", acct, "dataset", {"step": "S2", "use": "define"}),
        _link(
            3,
            "depends_on_dataset",
            acct,
            "dataset",
            {
                "step": "S2",
                "ddname": "VSAM",
                "disp": "SHR",
                "written_by": "IDCAMS REPRO OUTFILE",
            },
        ),
        _link(
            3,
            "depends_on_dataset",
            "P.ACCT.FLAT",
            "dataset",
            {"step": "S2", "ddname": "FLAT", "disp": "SHR"},
        ),
        _link(
            3,
            "depends_on_dataset",
            "SYS1.LOADLIB",
            "dataset",
            {"step": "S2", "ddname": "STEPLIB", "disp": "SHR"},
        ),
        _link(
            3,
            "depends_on_dataset",
            "P.LIB(CARD)",
            "dataset",
            {"step": "S2", "ddname": "CARDS", "disp": "SHR"},
        ),
        _link(
            5, "uses_ims_segment", "SEGA", "ims_segment", {"dli_function_code": "ISRT"}
        ),
        _link(
            5, "uses_ims_segment", "SEGA", "ims_segment", {"dli_function_code": "GU"}
        ),
    ]
    return ScanData("/r", "t", files, links)


def _cells(crud: dict[str, Any]) -> dict[tuple[str, str], str]:
    return {
        (crud["members"][m]["name"], crud["stores"][s]["name"]): letters
        for m, s, letters, _ in crud["cells"]
    }


def test_the_matrix_letters_follow_the_access() -> None:
    crud = build_crud({"links": [], "nodes": []}, _scan())
    assert _cells(crud) == {
        ("POST", "P.ACCT.KSDS"): "RU",  # OPEN I-O
        ("POST", "P.TRAN(+1)"): "C",  # OPEN OUTPUT, the GDG generation kept
        ("ONL", "P.ACCT.KSDS"): "RU",  # READ, REWRITE through the CSD's file
        ("ONL", "SCH.T1"): "C",  # INSERT; the DB2 catalog left out
        ("JOB", "P.ACCT.KSDS"): "CD",  # IDCAMS DELETE, DEFINE, REPRO load
        ("JOB", "P.ACCT.FLAT"): "R",  # the REPRO source
        ("JOB", "P.LIB(CARD)"): "R",  # PDS member preserved (issue #157)
        ("IMSP", "SEGA"): "CR",
    }
    # the job's S1 DD is POST's work; STEPLIB is excluded, P.LIB(CARD) is kept
    kinds = {m["name"]: m["kind"] for m in crud["members"]}
    assert kinds == {
        "IMSP": "program",
        "JOB": "job",
        "ONL": "program",
        "POST": "program",
    }


def test_a_store_s_ref_is_its_card_on_the_map() -> None:
    graph = {
        "nodes": [
            {"id": "ext.datasets", "parent": None},
            {
                "id": "ext.datasets.P.ACCT.KSDS",
                "parent": "ext.datasets",
                "dataset": "P.ACCT.KSDS",
            },
            {"id": "ext.db2", "parent": None},
        ],
        "links": [
            {"a": "f:c/ONL.cbl", "b": "f:d/T1.ddl", "k": "data", "names": ["SCH.T1"]},
            {"a": "f:c/IMSP.cbl", "b": "n:ext.db2", "k": "data", "names": ["SEGA"]},
        ],
    }
    refs = {s["name"]: s["ref"] for s in build_crud(graph, _scan())["stores"]}
    assert refs["P.ACCT.KSDS"] == "n:ext.datasets.P.ACCT.KSDS"
    assert refs["SCH.T1"] == "f:d/T1.ddl"
    assert refs["SEGA"] == ""  # a whole part is no card


def test_crud_of_gives_a_row_or_a_column() -> None:
    graph: dict[str, Any] = {"links": [], "nodes": []}
    graph["crud"] = build_crud(graph, _scan())
    row = crud_of(graph, "POST")
    assert [(s["name"], s["access"]) for s in row["stores"]] == [
        ("P.ACCT.KSDS", "RU"),
        ("P.TRAN(+1)", "C"),
    ]
    col = crud_of(graph, "p.acct.ksds")
    assert {m["name"]: m["access"] for m in col["members"]} == {
        "JOB": "CD",
        "ONL": "RU",
        "POST": "RU",
    }
    assert "error" in crud_of(graph, "NOPE")


def _graph() -> dict[str, Any]:
    """CPY is copied by A (called by B, which T1 starts) and by NEST (a
    copybook copied by C, which JOB runs through PROC). MENU only XCTLs to
    B. A writes D1, which R reads."""

    def f(path: str, kind: str) -> dict[str, Any]:
        return {"p": path, "name": Path(path).stem, "kind": kind}

    links = [
        ("c/A.cbl", "x/CPY.cpy", "import"),
        ("x/NEST.cpy", "x/CPY.cpy", "import"),
        ("c/C.cbl", "x/NEST.cpy", "import"),
        ("c/B.cbl", "c/A.cbl", "call"),
        ("c/MENU.cbl", "c/B.cbl", "call"),
        ("p/PROC.prc", "c/C.cbl", "call"),
        ("j/JOB.jcl", "p/PROC.prc", "call"),
    ]
    return {
        "files": [
            f("x/CPY.cpy", "copybook"),
            f("x/NEST.cpy", "copybook"),
            f("c/A.cbl", "program"),
            f("c/B.cbl", "program"),
            f("c/C.cbl", "program"),
            f("c/MENU.cbl", "program"),
            f("c/R.cbl", "program"),
            f("p/PROC.prc", "proc"),
            f("j/JOB.jcl", "job"),
        ],
        "links": [{"a": "f:" + a, "b": "f:" + b, "k": k} for a, b, k in links],
        "routes": [{"f": "c/B.cbl", "m": "TRAN", "p": "T1"}],
        "code": {"c/MENU.cbl": {"calls": [["B", [5], "c/B.cbl", "XCTL"]]}},
        "crud": {
            "stores": [{"ref": "n:ext.datasets.D1", "name": "D1", "kind": "dataset"}],
            "members": [
                {"ref": "f:c/A.cbl", "name": "A", "kind": "program"},
                {"ref": "f:c/R.cbl", "name": "R", "kind": "program"},
            ],
            "cells": [[0, 0, "CU", [3]], [1, 0, "R", [4]]],
        },
    }


def _names(result: dict[str, Any]) -> dict[str, list[str]]:
    return {g["key"]: [i["name"] for i in g["items"]] for g in result["groups"]}


def test_a_copybook_change_reaches_copiers_callers_jobs_and_transactions() -> None:
    result = impact_of(_graph(), "CPY")
    assert result["target"]["kind"] == "copybook"
    assert _names(result) == {
        "copied_by": ["A", "C", "NEST"],
        "callers": ["B"],  # not MENU: an XCTL runs none of B's code
        "jobs": ["JOB", "PROC"],
        "transactions": ["TRAN T1"],
    }


def test_a_program_change_reaches_its_data_and_who_reads_it_next() -> None:
    assert _names(impact_of(_graph(), "c/A.cbl")) == {
        "callers": ["B"],
        "transactions": ["TRAN T1"],
        "changes": ["D1"],
        "read_next": ["R"],
    }


def test_a_store_change_reaches_its_writers_and_readers() -> None:
    result = impact_of(_graph(), "n:ext.datasets.D1")
    assert _names(result) == {
        "readers_store": ["R"],
        "writers_store": ["A"],
        "callers": ["B"],
        "transactions": ["TRAN T1"],
    }
    assert result["total"] == 4
    assert "error" in impact_of(_graph(), "NOWHERE")


def test_query_runs_impact_and_crud(tmp_path: Path, capsys: Any) -> None:
    graph = {**_graph(), "nodes": []}
    assert GraphQuery(graph).run("impact", ["CPY"])["target"]["name"] == "CPY"
    assert GraphQuery(graph).run("crud", ["D1"])["store"]["name"] == "D1"
    (tmp_path / "graph.json").write_text(json.dumps(graph), "utf-8")
    assert main(["query", str(tmp_path), "impact", "A"]) == 0
    assert json.loads(capsys.readouterr().out)["total"] == 4


def test_the_page_has_the_crud_and_impact_views() -> None:
    from tests.workspace.floorplan._ui_helpers import load_ui_bundle

    source = load_ui_bundle("96-crud-impact")
    assert (
        "window.ZL_EXTRA_VIEWS = Object.assign("
        "window.ZL_EXTRA_VIEWS || {}, { crud: renderCrud, impact: renderImpact })"
    ) in source
    shell = load_ui_bundle("95-shell", include_shared=False)
    assert 'data-view="crud"' in shell and 'data-view="impact"' in shell
    assert "window.ZL_EXTRA_VIEWS?.[view]" in shell


def test_sql_letters_follow_the_table_not_only_the_statement() -> None:
    """A table an INSERT only selects from is read; a table a SELECT changes
    (``FROM FINAL TABLE (INSERT ...)``) is written."""
    files = [_file(1, "c/P.cbl", "program")]
    insert = {
        "statement_type": "INSERT",
        "sql_text": "INSERT INTO HIST SELECT * FROM LIVE",
    }
    final = {
        "statement_type": "SELECT_SINGLE",
        "sql_text": "SELECT ID INTO :ID FROM FINAL TABLE (INSERT INTO T8 (ID) VALUES (1))",
    }
    stored = {**final, "write_verb": "INSERT", "sql_text": "SELECT 'UPDATE' ..."}
    literal = {**final, "sql_text": "SELECT 'UPDATE' FROM FINAL TABLE (INSERT INTO T9)"}
    links = [
        _link(1, "writes_table", "HIST", "table", insert),
        _link(1, "reads_table", "LIVE", "table", insert),
        _link(1, "writes_table", "T8", "table", final),
        _link(1, "writes_table", "T7", "table", stored),  # the scan's write_verb
        _link(1, "writes_table", "T9", "table", literal),  # older scan: literal skipped
    ]
    cells = _cells(
        build_crud({"links": [], "nodes": []}, ScanData("/r", "t", files, links))
    )
    assert cells == {
        ("P", "HIST"): "C",
        ("P", "LIVE"): "R",
        ("P", "T8"): "C",
        ("P", "T7"): "C",
        ("P", "T9"): "C",
    }


def test_a_temporary_allocation_is_created_and_deleted() -> None:
    files = [_file(1, "j/J.jcl", "job")]

    def dd(name: str, disp: str) -> ScanLink:
        return _link(
            1,
            "creates_dataset",
            name,
            "dataset",
            {"step": "S", "ddname": name[2:], "disp": disp},
        )

    links = [
        _link(1, "executes", "SORT", "program", {"step": "S"}, resolution="system"),
        dd("P.WORK", "(NEW,DELETE,DELETE)"),
        dd("P.KEEP", "(NEW,CATLG,DELETE)"),
    ]
    cells = _cells(
        build_crud({"links": [], "nodes": []}, ScanData("/r", "t", files, links))
    )
    assert cells == {("J", "P.WORK"): "CD", ("J", "P.KEEP"): "C"}


def test_a_call_and_an_xctl_to_one_program_keep_both_kinds() -> None:
    from lucille.workspace.floorplan.modes import _program_facts

    links = [
        _link(1, "calls", "B", "program", to=2),
        _link(1, "calls", "B", "program", {"cics_command": "XCTL"}, to=2, line=20),
        _link(1, "calls", "M", "program", {"cics_command": "XCTL"}, to=3),
    ]
    calls = _program_facts(links, {2: "c/B.cbl", 3: "c/M.cbl"})["calls"]
    assert [c[3] for c in calls] == ["CALL/XCTL", "XCTL"]
    graph = _graph()
    graph["code"]["c/MENU.cbl"]["calls"][0][3] = "CALL/XCTL"
    assert "MENU" in _names(impact_of(graph, "CPY"))["callers"]


def test_a_proc_that_changes_a_store_brings_the_jobs_that_run_it() -> None:
    graph = _graph()
    graph["crud"]["members"].append(
        {"ref": "f:p/PROC.prc", "name": "PROC", "kind": "proc"}
    )
    graph["crud"]["cells"].append([2, 0, "C", []])
    store = _names(impact_of(graph, "D1"))
    assert store["writers_store"] == ["A", "PROC"]
    assert store["jobs"] == ["JOB"]
    assert _names(impact_of(graph, "p/PROC.prc"))["jobs"] == ["JOB"]


def test_a_store_on_a_ddl_card_is_found_by_its_card_only_when_alone() -> None:
    graph = _graph()
    graph["files"].append({"p": "d/T.ddl", "name": "T", "kind": "ddl"})
    graph["crud"]["stores"] = [
        {"ref": "f:d/T.ddl", "name": "T1", "kind": "table"},
        {"ref": "f:d/T.ddl", "name": "T2", "kind": "table"},
        {"ref": "f:d/U.ddl", "name": "U1", "kind": "table"},
    ]
    graph["files"].append({"p": "d/U.ddl", "name": "U", "kind": "ddl"})
    assert impact_of(graph, "f:d/U.ddl")["target"]["name"] == "U1"
    # two tables on one card: the card is the DDL member, the tables by name or s:<n>
    assert impact_of(graph, "f:d/T.ddl")["target"]["kind"] == "ddl"
    assert impact_of(graph, "s:1")["target"]["name"] == "T2"
    assert impact_of(graph, "T1")["target"]["name"] == "T1"


def test_a_lookup_that_finds_nothing_fails(tmp_path: Path, capsys: Any) -> None:
    graph = {**_graph(), "nodes": []}
    (tmp_path / "graph.json").write_text(json.dumps(graph), "utf-8")
    for command in ("impact", "crud"):
        assert main(["query", str(tmp_path), command, "NOWHERE"]) == 1
        assert "NOWHERE" in json.loads(capsys.readouterr().out)["error"]


def test_a_dataset_and_a_table_of_one_name_keep_their_own_cards() -> None:
    files = [_file(1, "c/P.cbl", "program"), _file(2, "j/DAILY.jcl", "job")]
    files[1] = ScanFile(2, "j/DAILY.jcl", "jcl", "job", "COMMON", "ok")
    links = [
        _link(1, "writes_table", "ACCOUNT", "table", {"statement_type": "INSERT"}),
        _link(1, "COBOL_DATASET_READS", "ACCOUNT", "dataset"),
        _link(2, "executes", "IEBGENER", "program", {"step": "S"}, resolution="system"),
        _link(
            2,
            "depends_on_dataset",
            "ACCOUNT",
            "dataset",
            {"step": "S", "ddname": "IN", "disp": "SHR"},
        ),
    ]
    graph: dict[str, Any] = {
        "files": [{"p": "d/A.ddl", "kind": "ddl"}],
        "nodes": [
            {"id": "ext.datasets", "parent": None},
            {
                "id": "ext.datasets.ACCOUNT",
                "parent": "ext.datasets",
                "dataset": "ACCOUNT",
            },
        ],
        "links": [
            {"a": "f:c/P.cbl", "b": "f:d/A.ddl", "k": "data", "names": ["ACCOUNT"]}
        ],
    }
    crud = build_crud(graph, ScanData("/r", "t", files, links))
    refs = {(s["name"], s["kind"]): s["ref"] for s in crud["stores"]}
    assert refs == {
        ("ACCOUNT", "dataset"): "n:ext.datasets.ACCOUNT",
        ("ACCOUNT", "table"): "f:d/A.ddl",
    }
    # a job row is named by its JCL member, not its JOB card
    assert [m["name"] for m in crud["members"]] == ["DAILY", "P"]
    graph["crud"] = crud
    graph["files"] += [
        {"p": "c/P.cbl", "name": "P", "kind": "program"},
        {"p": "j/DAILY.jcl", "name": "DAILY", "kind": "job"},
    ]
    assert crud_of(graph, "DAILY")["member"]["ref"] == "f:j/DAILY.jcl"
    assert "more than one" in impact_of(graph, "ACCOUNT")["error"]
    assert impact_of(graph, "n:ext.datasets.ACCOUNT")["target"]["kind"] == "dataset"


def _disp_table(crud: dict[str, Any]) -> dict[tuple[str, str], list[list[Any]]]:
    return {
        (crud["members"][m]["name"], crud["stores"][s]["name"]): uses
        for m, s, uses in crud["disp"]
    }


def test_disp_table_covers_program_and_utility_steps_from_scan() -> None:
    crud = build_crud({"links": [], "nodes": []}, _scan())
    assert _cells(crud) == {
        ("POST", "P.ACCT.KSDS"): "RU",
        ("POST", "P.TRAN(+1)"): "C",
        ("ONL", "P.ACCT.KSDS"): "RU",
        ("ONL", "SCH.T1"): "C",
        ("JOB", "P.ACCT.KSDS"): "CD",
        ("JOB", "P.ACCT.FLAT"): "R",
        ("JOB", "P.LIB(CARD)"): "R",
        ("IMSP", "SEGA"): "CR",
    }
    disp = _disp_table(crud)
    assert set(disp) == {
        ("JOB", "P.ACCT.KSDS"),
        ("JOB", "P.ACCT.FLAT"),
        ("JOB", "P.LIB(CARD)"),
    }
    assert disp[("JOB", "P.ACCT.KSDS")] == [
        ["S1", "ACCT", "SHR", "SHR,KEEP,KEEP", 10],
        ["S2", "", "IDCAMS DELETE", "", 10],
        ["S2", "", "IDCAMS DEFINE", "", 10],
        ["S2", "VSAM", "SHR", "SHR,KEEP,KEEP", 10],
    ]
    assert disp[("JOB", "P.ACCT.FLAT")] == [
        ["S2", "FLAT", "SHR", "SHR,KEEP,KEEP", 10],
    ]
    assert disp[("JOB", "P.LIB(CARD)")] == [
        ["S2", "CARDS", "SHR", "SHR,KEEP,KEEP", 10],
    ]
    # STEPLIB is still excluded
    assert all(store != "SYS1.LOADLIB" for _, store in disp)


def test_program_step_only_dataset_gets_empty_letters_and_disp() -> None:
    files = [_file(1, "c/POST.cbl", "program"), _file(2, "j/JOB.jcl", "job")]
    links = [
        _link(2, "executes", "POST", "program", {"step": "S1"}, to=1),
        _link(
            2,
            "creates_dataset",
            "P.NEW",
            "dataset",
            {"step": "S1", "ddname": "OUT", "disp": "(NEW,CATLG,DELETE)"},
            line=10,
        ),
        _link(1, "COBOL_DATASET_WRITES", "P.NEW", "dataset"),
    ]
    graph: dict[str, Any] = {
        "files": [
            {"p": "c/POST.cbl", "name": "POST", "kind": "program"},
            {"p": "j/JOB.jcl", "name": "JOB", "kind": "job"},
        ],
        "links": [{"a": "f:j/JOB.jcl", "b": "f:c/POST.cbl", "k": "call"}],
        "nodes": [],
    }
    crud = build_crud(graph, ScanData("/r", "t", files, links))
    graph["crud"] = crud
    assert _cells(crud) == {("JOB", "P.NEW"): "", ("POST", "P.NEW"): "C"}
    assert _disp_table(crud) == {
        ("JOB", "P.NEW"): [["S1", "OUT", "NEW,CATLG,DELETE", "NEW,CATLG,DELETE", 10]]
    }
    # Impact counts POST as writer, not JOB twice
    impact = _names(impact_of(graph, "P.NEW"))
    assert impact["writers_store"] == ["POST"]
    assert impact["jobs"] == ["JOB"]


def test_disp_normalization_coded_vs_effective() -> None:
    files = [_file(1, "j/J.jcl", "job")]
    links = [
        _link(1, "executes", "SORT", "program", {"step": "S1"}, resolution="system"),
        _link(
            1,
            "creates_dataset",
            "P.NODISP",
            "dataset",
            {"step": "S1", "ddname": "DD1"},
            line=11,
        ),
        _link(
            1,
            "creates_dataset",
            "P.OMITSTAT",
            "dataset",
            {"step": "S1", "ddname": "DD2", "disp": "(,CATLG)"},
            line=12,
        ),
        _link(
            1,
            "depends_on_dataset",
            "P.SHR",
            "dataset",
            {"step": "S1", "ddname": "DD3", "disp": "SHR"},
            line=13,
        ),
        _link(
            1,
            "creates_dataset",
            "P.MOD",
            "dataset",
            {"step": "S1", "ddname": "DD4", "disp": "(MOD)"},
            line=14,
        ),
        _link(
            1,
            "creates_dataset",
            "P.LIST",
            "dataset",
            {"step": "S1", "ddname": "DD5", "disp": ["new", "catlg", ""]},
            line=15,
        ),
    ]
    disp = _disp_table(
        build_crud({"links": [], "nodes": []}, ScanData("/r", "t", files, links))
    )
    assert disp[("J", "P.NODISP")] == [["S1", "DD1", "", "NEW,DELETE,DELETE", 11]]
    assert disp[("J", "P.OMITSTAT")] == [["S1", "DD2", ",CATLG", "NEW,CATLG,CATLG", 12]]
    assert disp[("J", "P.SHR")] == [["S1", "DD3", "SHR", "SHR,KEEP,KEEP", 13]]
    assert disp[("J", "P.MOD")] == [["S1", "DD4", "MOD", "MOD,KEEP,KEEP", 14]]
    assert disp[("J", "P.LIST")] == [["S1", "DD5", "NEW,CATLG", "NEW,CATLG,CATLG", 15]]


def test_two_steps_two_disps_kept_in_line_order_and_deduplicated() -> None:
    files = [_file(1, "j/J.jcl", "job")]
    links = [
        _link(
            1,
            "depends_on_dataset",
            "P.DATA",
            "dataset",
            {"step": "S2", "ddname": "IN", "disp": "SHR"},
            line=25,
        ),
        _link(
            1,
            "creates_dataset",
            "P.DATA",
            "dataset",
            {"step": "S1", "ddname": "OUT", "disp": "(NEW,CATLG,DELETE)"},
            line=12,
        ),
        # Duplicate of S1/OUT on the same line appears only once
        _link(
            1,
            "creates_dataset",
            "P.DATA",
            "dataset",
            {"step": "S1", "ddname": "OUT", "disp": "(NEW,CATLG,DELETE)"},
            line=12,
        ),
        _link(
            1,
            "names_dataset",
            "P.DATA",
            "dataset",
            {"step": "S3", "command": "IDCAMS DEFINE CLUSTER", "use": "define"},
            line=30,
        ),
    ]
    disp = _disp_table(
        build_crud({"links": [], "nodes": []}, ScanData("/r", "t", files, links))
    )
    assert disp[("J", "P.DATA")] == [
        ["S1", "OUT", "NEW,CATLG,DELETE", "NEW,CATLG,DELETE", 12],
        ["S2", "IN", "SHR", "SHR,KEEP,KEEP", 25],
        ["S3", "", "IDCAMS DEFINE CLUSTER", "", 30],
    ]


def test_crud_of_adds_disp_only_to_job_entries() -> None:
    graph: dict[str, Any] = {"links": [], "nodes": []}
    graph["crud"] = build_crud(graph, _scan())

    job_row = crud_of(graph, "JOB")
    by_store = {s["name"]: s for s in job_row["stores"]}
    assert by_store["P.ACCT.KSDS"]["access"] == "CD"
    assert by_store["P.ACCT.KSDS"]["disp"] == [
        {
            "step": "S1",
            "ddname": "ACCT",
            "disp": "SHR",
            "effective": "SHR,KEEP,KEEP",
            "line": 10,
        },
        {
            "step": "S2",
            "ddname": "",
            "disp": "IDCAMS DELETE",
            "effective": "",
            "line": 10,
        },
        {
            "step": "S2",
            "ddname": "",
            "disp": "IDCAMS DEFINE",
            "effective": "",
            "line": 10,
        },
        {
            "step": "S2",
            "ddname": "VSAM",
            "disp": "SHR",
            "effective": "SHR,KEEP,KEEP",
            "line": 10,
        },
    ]

    prog_row = crud_of(graph, "POST")
    assert all("disp" not in s for s in prog_row["stores"])

    col = crud_of(graph, "P.ACCT.KSDS")
    by_member = {m["name"]: m for m in col["members"]}
    assert "disp" in by_member["JOB"]
    assert "disp" not in by_member["POST"]
    assert "disp" not in by_member["ONL"]


def test_crud_of_tolerates_old_graph_without_disp_key() -> None:
    graph = _graph()
    assert "disp" not in graph["crud"]
    assert crud_of(graph, "A")["stores"][0]["access"] == "CU"
    assert "disp" not in crud_of(graph, "A")["stores"][0]
    assert crud_of(graph, "D1")["members"][0]["name"] == "A"


def test_the_page_renders_job_disp_chips() -> None:
    from tests.workspace.floorplan._ui_helpers import load_ui_bundle

    source = load_ui_bundle("96-crud-impact")
    assert "function dispChips(" in source
    assert "crud.disp || []" in source
    assert "Jobs: the DISP their DDs code (hover for the steps)" in source
    assert "no DISP coded: the JCL default" in source
    assert "zl-disp-default" in source


# -- Issue #157: grouped step rows, dataset types, members, IDCAMS, risks ----


def test_steps_group_job_step_program_disp_crud_and_risk() -> None:
    crud = build_crud({"links": [], "nodes": []}, _scan())
    stores = dict(enumerate(crud["stores"]))
    members = dict(enumerate(crud["members"]))

    # JOB has two steps in order: S1 (POST) and S2 (IDCAMS)
    job_steps = [st for st in crud["steps"] if members[st["member"]]["name"] == "JOB"]
    assert [(st["step"], st["program"], st["program_ref"]) for st in job_steps] == [
        ("S1", "POST", "f:c/POST.cbl"),
        ("S2", "IDCAMS", ""),
    ]

    # S1 (POST) updates VSAM P.ACCT.KSDS with DISP=SHR -> yellow (SHAREOPTIONS)
    s1_by_dsn = {stores[c["store"]]["name"]: c for c in job_steps[0]["cells"]}
    assert s1_by_dsn["P.ACCT.KSDS"]["disp"] == "SHR"
    assert s1_by_dsn["P.ACCT.KSDS"]["letters"] == "RU"
    assert s1_by_dsn["P.ACCT.KSDS"]["risk"] == "yellow"
    assert any("DISP=SHR" in r for r in s1_by_dsn["P.ACCT.KSDS"]["reasons"])

    # S2 (IDCAMS) loads VSAM P.ACCT.KSDS with DISP=SHR (REPRO OUTFILE) ->
    # yellow (SHAREOPTIONS decide); reads P.ACCT.FLAT and P.LIB(CARD) with
    # DISP=SHR -> safe
    s2_by_dsn = {stores[c["store"]]["name"]: c for c in job_steps[1]["cells"]}
    assert s2_by_dsn["P.ACCT.KSDS"]["disp"] == "SHR"
    assert s2_by_dsn["P.ACCT.KSDS"]["letters"] == "CD"
    assert s2_by_dsn["P.ACCT.KSDS"]["risk"] == "yellow"
    assert s2_by_dsn["P.ACCT.FLAT"]["disp"] == "SHR"
    assert s2_by_dsn["P.ACCT.FLAT"]["letters"] == "R"
    assert s2_by_dsn["P.ACCT.FLAT"]["risk"] == ""
    assert s2_by_dsn["P.LIB(CARD)"]["disp"] == "SHR"
    assert s2_by_dsn["P.LIB(CARD)"]["letters"] == "R"
    assert s2_by_dsn["P.LIB(CARD)"]["risk"] == ""


def test_store_dataset_types_and_pds_pdse_members() -> None:
    files = [
        _file(1, "j/TYPES.jcl", "job"),
        _file(2, "c/VSAMP.cbl", "program"),
    ]
    links = [
        _link(1, "executes", "IEFBR14", "program", {"step": "S1"}, resolution="system"),
        _link(1, "executes", "IEBCOPY", "program", {"step": "S2"}, resolution="system"),
        _link(1, "executes", "IDCAMS", "program", {"step": "S3"}, resolution="system"),
        _link(1, "executes", "VSAMP", "program", {"step": "S4"}, to=2),
        # PDSE via DSNTYPE=LIBRARY and a specific member of that PDSE
        _link(
            1,
            "creates_dataset",
            "A.MYLIB",
            "dataset",
            {
                "step": "S1",
                "ddname": "D1",
                "disp": "(NEW,CATLG,DELETE)",
                "dsntype": "LIBRARY,2",
            },
        ),
        _link(
            1,
            "depends_on_dataset",
            "A.MYLIB(MEM1)",
            "dataset",
            {"step": "S1", "ddname": "D2", "disp": "SHR"},
        ),
        # PDS via SPACE directory blocks and a specific member of a PDS
        _link(
            1,
            "creates_dataset",
            "A.OLDPDS",
            "dataset",
            {
                "step": "S1",
                "ddname": "D3",
                "disp": "(NEW,CATLG,DELETE)",
                "dir_blocks": 25,
            },
        ),
        _link(
            1,
            "depends_on_dataset",
            "A.OTHER(M2)",
            "dataset",
            {"step": "S1", "ddname": "D4", "disp": "SHR"},
        ),
        # Sequential via DSORG=PS
        _link(
            1,
            "creates_dataset",
            "A.FLATOUT",
            "dataset",
            {
                "step": "S1",
                "ddname": "D5",
                "disp": "(NEW,CATLG,DELETE)",
                "dsorg": "PS",
            },
        ),
        # VSAM via RECORG=KS and via AMP=
        _link(
            1,
            "creates_dataset",
            "A.VSAM1",
            "dataset",
            {
                "step": "S1",
                "ddname": "D6",
                "disp": "(NEW,CATLG,DELETE)",
                "recorg": "KS",
            },
        ),
        _link(
            1,
            "depends_on_dataset",
            "A.VSAM2",
            "dataset",
            {"step": "S1", "ddname": "D7", "disp": "SHR", "amp": True},
        ),
        # PDS via IEBCOPY utility
        _link(
            1,
            "depends_on_dataset",
            "A.COPYLIB1",
            "dataset",
            {"step": "S2", "ddname": "SYSUT1", "disp": "SHR"},
        ),
        # VSAM via IDCAMS DEFINE CLUSTER
        _link(
            1,
            "names_dataset",
            "A.CLUST",
            "dataset",
            {"step": "S3", "command": "IDCAMS DEFINE CLUSTER", "use": "define"},
        ),
        # VSAM via COBOL file_io_manifest ORGANIZATION IS INDEXED
        _link(
            2,
            "file_io_manifest",
            "VSAMP",
            "program",
            {
                "files": {
                    "IDXF": {
                        "definition": {"organization": "INDEXED"},
                        "operations": [{"verb": "READ"}],
                    },
                    "SEQF": {
                        "definition": {"organization": "SEQUENTIAL"},
                        "operations": [{"verb": "WRITE"}],
                    },
                }
            },
        ),
        _link(
            2,
            "COBOL_DATASET_READS",
            "A.COBOLIDX",
            "dataset",
            {
                "cobol_file_name": "IDXF",
                "jcl_file": "j/TYPES.jcl",
                "step": "S4",
                "dd_name": "IDXDD",
            },
        ),
        _link(
            2,
            "COBOL_DATASET_WRITES",
            "A.COBOLSEQ",
            "dataset",
            {
                "cobol_file_name": "SEQF",
                "jcl_file": "j/TYPES.jcl",
                "step": "S4",
                "dd_name": "SEQDD",
            },
        ),
        _link(
            1,
            "depends_on_dataset",
            "A.COBOLIDX",
            "dataset",
            {"step": "S4", "ddname": "IDXDD", "disp": "SHR"},
        ),
        _link(
            1,
            "creates_dataset",
            "A.COBOLSEQ",
            "dataset",
            {"step": "S4", "ddname": "SEQDD", "disp": "(NEW,CATLG,DELETE)"},
        ),
        # Unknown dataset type stays empty
        _link(
            1,
            "depends_on_dataset",
            "A.MYSTERY",
            "dataset",
            {"step": "S1", "ddname": "D8", "disp": "SHR"},
        ),
        # Unresolved symbolic member and temporary still excluded
        _link(
            1,
            "depends_on_dataset",
            "A.MYLIB(&MEM)",
            "dataset",
            {"step": "S1", "ddname": "D9", "disp": "SHR"},
        ),
        _link(
            1,
            "creates_dataset",
            "&&WORK",
            "dataset",
            {"step": "S1", "ddname": "D10", "disp": "(NEW,PASS)"},
        ),
    ]
    crud = build_crud({"links": [], "nodes": []}, ScanData("/r", "t", files, links))
    by_name = {s["name"]: s for s in crud["stores"]}
    assert by_name["A.MYLIB"]["dataset_type"] == "PDSE/Library"
    assert by_name["A.MYLIB(MEM1)"]["dataset_type"] == "PDSE member"
    assert by_name["A.MYLIB(MEM1)"]["member"] == "MEM1"
    assert by_name["A.OLDPDS"]["dataset_type"] == "PDS"
    assert by_name["A.OTHER(M2)"]["dataset_type"] == "PDS member"
    assert by_name["A.OTHER(M2)"]["member"] == "M2"
    assert by_name["A.FLATOUT"]["dataset_type"] == "Sequential/PS"
    assert by_name["A.VSAM1"]["dataset_type"] == "VSAM"
    assert by_name["A.VSAM2"]["dataset_type"] == "VSAM"
    assert by_name["A.COPYLIB1"]["dataset_type"] == "PDS"
    assert by_name["A.CLUST"]["dataset_type"] == "VSAM"
    assert by_name["A.COBOLIDX"]["dataset_type"] == "VSAM"
    assert by_name["A.COBOLSEQ"]["dataset_type"] == "Sequential/PS"
    assert by_name["A.MYSTERY"]["dataset_type"] == ""
    assert "A.MYLIB(&MEM)" not in by_name
    assert "&&WORK" not in by_name


def test_assess_disp_crud_risk_covers_red_yellow_and_safe_combinations() -> None:
    from lucille.workspace.floorplan.crud import assess_disp_crud_risk

    # RED: C, U, or D with DISP=SHR
    for letters in ("C", "U", "D", "RU", "CD"):
        level, reasons = assess_disp_crud_risk("SHR", "SHR", "KEEP", "KEEP", letters)
        assert level == "red", letters
        assert reasons

    # RED: DISP=(SHR,DELETE)
    level, _ = assess_disp_crud_risk("SHR,DELETE", "SHR", "DELETE", "DELETE", "R")
    assert level == "red"

    # RED: reading a DISP=NEW dataset with no write
    level, _ = assess_disp_crud_risk("NEW,CATLG,DELETE", "NEW", "CATLG", "DELETE", "R")
    assert level == "red"

    # RED: updating a DISP=NEW dataset without creating records
    level, _ = assess_disp_crud_risk("NEW,CATLG,DELETE", "NEW", "CATLG", "DELETE", "U")
    assert level == "red"

    # RED: DISP=MOD writing to a PDS/PDSE member (SB14-0C / S013-14)
    level, _ = assess_disp_crud_risk(
        "MOD", "MOD", "KEEP", "KEEP", "C", dataset_type="PDS member"
    )
    assert level == "red"
    level, _ = assess_disp_crud_risk(
        "MOD", "MOD", "KEEP", "KEEP", "U", dataset_type="PDSE member"
    )
    assert level == "red"

    # YELLOW: R-only with DISP=OLD or DISP=MOD
    level, _ = assess_disp_crud_risk("OLD", "OLD", "KEEP", "KEEP", "R")
    assert level == "yellow"
    level, _ = assess_disp_crud_risk("MOD", "MOD", "KEEP", "KEEP", "R")
    assert level == "yellow"

    # YELLOW: DISP=MOD on VSAM (acts as OLD)
    level, _ = assess_disp_crud_risk(
        "MOD", "MOD", "KEEP", "KEEP", "C", dataset_type="VSAM"
    )
    assert level == "yellow"

    # YELLOW: DISP=MOD with in-place update U
    level, _ = assess_disp_crud_risk(
        "MOD", "MOD", "KEEP", "KEEP", "RU", dataset_type="Sequential/PS"
    )
    assert level == "yellow"

    # YELLOW: omitted DISP defaulting to (NEW,DELETE,DELETE) when writing
    level, _ = assess_disp_crud_risk("", "NEW", "DELETE", "DELETE", "CD")
    assert level == "yellow"

    # YELLOW: DISP=(NEW,CATLG) -> abnormal defaults to CATLG (NOT CATLGD 2)
    level, _ = assess_disp_crud_risk("NEW,CATLG", "NEW", "CATLG", "CATLG", "C")
    assert level == "yellow"

    # SAFE: standard IBM z/OS idioms
    assert assess_disp_crud_risk("SHR", "SHR", "KEEP", "KEEP", "R") == ("", [])
    assert assess_disp_crud_risk("OLD", "OLD", "KEEP", "KEEP", "RU") == ("", [])
    assert assess_disp_crud_risk("OLD", "OLD", "KEEP", "KEEP", "C") == ("", [])
    assert assess_disp_crud_risk("NEW,CATLG,DELETE", "NEW", "CATLG", "DELETE", "C") == (
        "",
        [],
    )
    assert assess_disp_crud_risk("MOD,DELETE", "MOD", "DELETE", "DELETE", "D") == (
        "",
        [],
    )
    assert assess_disp_crud_risk(
        "MOD", "MOD", "KEEP", "KEEP", "C", dataset_type="Sequential/PS"
    ) == ("", [])


def test_end_to_end_scan_idcams_types_members_and_risks(tmp_path: Path) -> None:
    from lucille.scan.api import scan_repository
    from lucille.workspace.floorplan.graph import build_graph
    from lucille.workspace.floorplan.scan_data import load_scan

    (tmp_path / "jcl").mkdir()
    (tmp_path / "jcl" / "DAILY.jcl").write_text(
        "//DAILY    JOB 1\n"
        "//S1       EXEC PGM=IDCAMS\n"
        "//INDD     DD DSN=APP.INPUT.FLAT,DISP=OLD\n"
        "//OUTDD    DD DSN=APP.MASTER.KSDS,DISP=SHR\n"
        "//SYSIN    DD *\n"
        "  DELETE APP.OLD.KSDS PURGE\n"
        "  DEFINE CLUSTER (NAME(APP.MASTER.KSDS) INDEXED KEYS(8 0))\n"
        "  REPRO INFILE(INDD) OUTFILE(OUTDD)\n"
        "  ALTER APP.TUNED.KSDS FREESPACE(10 10)\n"
        "  LISTCAT ENTRIES(APP.AUDIT.KSDS)\n"
        "/*\n"
        "//S2       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=APP.PARMS.LIB(CFG01),DISP=SHR\n"
        "//SYSUT2   DD DSN=APP.OUT.PDSE,DISP=(NEW,CATLG,DELETE),\n"
        "//            DSNTYPE=LIBRARY,SPACE=(TRK,(5,5))\n"
        "//SYSIN    DD DUMMY\n"
        "//SYSPRINT DD SYSOUT=*\n",
        encoding="utf-8",
    )
    db = tmp_path / "scan.db"
    scan_repository(tmp_path, db)
    graph = build_graph(load_scan(db), tmp_path)
    crud = graph["crud"]
    stores = dict(enumerate(crud["stores"]))
    by_name = {s["name"]: s for s in crud["stores"]}

    # Dataset types detected from JCL DD + IDCAMS DEFINE CLUSTER + member syntax
    assert by_name["APP.MASTER.KSDS"]["dataset_type"] == "VSAM"
    assert by_name["APP.OUT.PDSE"]["dataset_type"] == "PDSE/Library"
    assert by_name["APP.PARMS.LIB(CFG01)"]["dataset_type"] == "PDS member"
    assert by_name["APP.PARMS.LIB(CFG01)"]["member"] == "CFG01"
    assert by_name["APP.INPUT.FLAT"]["dataset_type"] == "Sequential/PS"

    # IDCAMS treated as a program step with SYSIN parsed
    daily_steps = [
        st for st in crud["steps"] if crud["members"][st["member"]]["name"] == "DAILY"
    ]
    assert [(st["step"], st["program"]) for st in daily_steps] == [
        ("S1", "IDCAMS"),
        ("S2", "IEBGENER"),
    ]
    s1 = {stores[c["store"]]["name"]: c for c in daily_steps[0]["cells"]}
    assert s1["APP.OLD.KSDS"]["letters"] == "D"
    assert s1["APP.OLD.KSDS"]["risk"] == ""  # SYSIN-only, no DD DISP conflict
    assert s1["APP.TUNED.KSDS"]["letters"] == "U"  # ALTER in-place update
    assert s1["APP.AUDIT.KSDS"]["letters"] == "R"  # LISTCAT ENTRIES
    assert s1["APP.INPUT.FLAT"]["disp"] == "OLD"
    assert s1["APP.INPUT.FLAT"]["letters"] == "R"
    assert s1["APP.INPUT.FLAT"]["risk"] == "yellow"  # R-only with DISP=OLD
    assert s1["APP.MASTER.KSDS"]["disp"] == "SHR"
    assert s1["APP.MASTER.KSDS"]["letters"] == "C"
    # REPRO OUTFILE into a VSAM cluster with DISP=SHR: SHAREOPTIONS decide
    assert s1["APP.MASTER.KSDS"]["risk"] == "yellow"

    s2 = {stores[c["store"]]["name"]: c for c in daily_steps[1]["cells"]}
    assert s2["APP.PARMS.LIB(CFG01)"]["disp"] == "SHR"
    assert s2["APP.PARMS.LIB(CFG01)"]["letters"] == "R"
    assert s2["APP.PARMS.LIB(CFG01)"]["risk"] == ""
    assert s2["APP.OUT.PDSE"]["letters"] == "C"
    assert s2["APP.OUT.PDSE"]["risk"] == ""


def test_crud_ui_renders_swappable_axes_horizontal_headers_and_risks() -> None:
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        return
    graph: dict[str, Any] = {
        "files": [
            {"p": "c/POST.cbl", "name": "POST", "kind": "program"},
            {"p": "c/ONL.cbl", "name": "ONL", "kind": "program"},
            {"p": "j/JOB.jcl", "name": "JOB", "kind": "job"},
            {"p": "c/IMSP.cbl", "name": "IMSP", "kind": "program"},
        ],
        "links": [],
        "nodes": [],
        "routes": [],
    }
    graph["crud"] = build_crud(graph, _scan())
    from tests.workspace.floorplan._ui_helpers import load_ui_bundle, load_ui_css

    source = load_ui_bundle("96-crud-impact")
    # Horizontal headers: no vertical-rl writing mode in the stylesheet
    assert "writing-mode: vertical-rl" not in load_ui_css("96-crud-impact")
    assert "writing-mode: vertical-rl" not in source
    script = (
        "globalThis.location = { hash: '' };\n"
        "globalThis.document = { createElement: () => ({}), head: { appendChild() {} } };\n"
        f"const fp = {{ graph: {json.dumps(graph)}, h: (s) => String(s), "
        "hk: (s) => String(s), exists: () => true };\n"
        "globalThis.window = { Floorplan: new Proxy(fp, "
        "{ get: (t, k) => (k in t ? t[k] : () => {}) }) };\n"
        + source
        + """
const listeners = [];
const makeEl = () => ({
  innerHTML: '',
  textContent: '',
  hidden: false,
  dataset: {},
  addEventListener(ev, fn) { listeners.push({ el: this, ev, fn }); },
  querySelectorAll() { return []; },
});
const wrap = makeEl();
const empty = makeEl();
const count = makeEl();
const axisBtns = [
  { dataset: { axis: 'job' }, addEventListener(ev, fn) { this.fn = fn; } },
  { dataset: { axis: 'dataset' }, addEventListener(ev, fn) { this.fn = fn; } },
];
const main = {
  innerHTML: '',
  querySelector(sel) {
    if (sel === '#zl-crud-wrap') return wrap;
    if (sel === '#zl-crud-empty') return empty;
    if (sel === '#zl-crud-count') return count;
    return makeEl();
  },
  querySelectorAll(sel) {
    if (sel === '[data-axis]') return axisBtns;
    return [];
  },
};
const api = { pageOf: (total, page, size) => ({ page: 1, pages: Math.max(1, Math.ceil(total / size)), start: 0, end: Math.min(total, size) }), pagerHtml: () => '', bindPager: () => {}, searchBoxHtml: () => '', bindSearchBox: () => {}, setView: () => {} };
window.ZL_EXTRA_VIEWS.crud(main, api);
const jobHtml = wrap.innerHTML;
axisBtns[1].fn();
const dsHtml = wrap.innerHTML;
process.stdout.write(JSON.stringify({ jobHtml, dsHtml, count: count.textContent }));
"""
    )
    done = subprocess.run(
        [node, "-e", script], capture_output=True, text=True, check=True
    )
    out = json.loads(done.stdout)
    # Job-focused: fused rowspan="2" for JOB, step+program rows, combined SHR+R+U, red risk, member name, types
    assert 'rowspan="2"' in out["jobHtml"]
    assert "POST" in out["jobHtml"]
    assert "IDCAMS" in out["jobHtml"]
    assert "P.LIB(CARD)" in out["jobHtml"]
    assert "PDS member" in out["jobHtml"]
    assert "VSAM" in out["jobHtml"]
    assert "zl-crud-risk-yellow" in out["jobHtml"]
    assert ">SHR<" in out["jobHtml"]
    # Dataset-focused: fused colspan="2" for JOB, Dataset / Store + Type columns
    assert 'colspan="' in out["dsHtml"]
    # PROC and DD columns between the job and the stores; every header resizes
    assert ">PROC<" in out["jobHtml"]
    assert ">DD<" in out["jobHtml"]
    assert 'data-grip="dd"' in out["jobHtml"]
    assert 'data-grip="ds"' in out["dsHtml"]
    assert "Dataset / Store" in out["dsHtml"]
    assert ">Type<" in out["dsHtml"]
    assert "P.LIB(CARD)" in out["dsHtml"]
    assert "PDS member" in out["dsHtml"]
    assert "zl-crud-risk-yellow" in out["dsHtml"]


def test_launcher_step_includes_program_db2_tables_and_type_priorities() -> None:
    files = [_file(1, "j/DB2JOB.jcl", "job"), _file(2, "c/DB2P.cbl", "program")]
    links = [
        _link(
            1, "executes", "IKJEFT01", "program", {"step": "S1"}, resolution="system"
        ),
        _link(
            1,
            "executes",
            "DB2P",
            "program",
            {"step": "S1", "via": "IKJEFT01 RUN"},
            to=2,
        ),
        _link(
            1,
            "creates_dataset",
            "A.UPGRADED",
            "dataset",
            {
                "step": "S1",
                "ddname": "D1",
                "disp": "(NEW,CATLG,DELETE)",
                "dsntype": "PDS",
            },
        ),
        _link(
            1,
            "creates_dataset",
            "A.UPGRADED",
            "dataset",
            {
                "step": "S1",
                "ddname": "D2",
                "disp": "(NEW,CATLG,DELETE)",
                "dsntype": "LIBRARY",
            },
        ),
        _link(
            1,
            "depends_on_dataset",
            "A.DSORGVS",
            "dataset",
            {"step": "S1", "ddname": "D3", "disp": "SHR", "dsorg": "VS"},
        ),
        _link(
            1,
            "depends_on_dataset",
            "A.MY.PDSE",
            "dataset",
            {"step": "S1", "ddname": "D4", "disp": "SHR"},
        ),
        _link(2, "writes_table", "SCH.ORDERS", "table", {"statement_type": "UPDATE"}),
    ]
    crud = build_crud({"links": [], "nodes": []}, ScanData("/r", "t", files, links))
    by_name = {s["name"]: s for s in crud["stores"]}
    assert by_name["A.UPGRADED"]["dataset_type"] == "PDSE/Library"
    assert by_name["A.DSORGVS"]["dataset_type"] == "VSAM"
    assert by_name["A.MY.PDSE"]["dataset_type"] == "PDSE/Library"

    assert len(crud["steps"]) == 1
    st = crud["steps"][0]
    assert st["step"] == "S1"
    assert st["program"] == "DB2P"
    assert st["program_ref"] == "f:c/DB2P.cbl"
    stores = dict(enumerate(crud["stores"]))
    cell_by_store = {stores[c["store"]]["name"]: c for c in st["cells"]}
    assert cell_by_store["SCH.ORDERS"]["letters"] == "U"
    assert cell_by_store["SCH.ORDERS"]["risk"] == ""


def _step_cells(crud: dict[str, Any], st: dict[str, Any]) -> dict[str, dict[str, Any]]:
    stores = crud["stores"]
    return {stores[c["store"]]["name"]: c for c in st["cells"]}


def test_an_unexpanded_proc_override_without_disp_is_not_defaulted_to_new() -> None:
    files = [_file(1, "j/J.jcl", "job"), _file(2, "c/RD.cbl", "program")]
    links = [
        _link(1, "executes", "RD", "program", {"step": "S1"}, to=2),
        _link(
            1,
            "depends_on_dataset",
            "P.IN",
            "dataset",
            {"step": "S1", "ddname": "IN", "disp": "", "disp_inherited": True},
        ),
        _link(2, "COBOL_DATASET_READS", "P.IN", "dataset"),
    ]
    crud = build_crud({"links": [], "nodes": []}, ScanData("/r", "t", files, links))
    [st] = crud["steps"]
    cell = _step_cells(crud, st)["P.IN"]
    assert cell["risk"] == ""
    assert cell["reasons"] == []
    assert cell["disp_default"] is False
    assert cell["disps"][0]["effective"] == ""
    assert cell["disps"][0]["inherited"] is True


def _two_dd_scan(job_name: str = "") -> list[ScanLink]:
    """RW reads P.X through IN (SHR) and writes it through OUT (OLD)."""
    where = {"jcl_file": "j/J.jcl", "job": job_name, "step": "S1"}
    return [
        ScanLink(
            1, job_name, "executes", "RW", "program", 2, "external", 5, {"step": "S1"}
        ),
        ScanLink(
            1,
            job_name,
            "depends_on_dataset",
            "P.X",
            "dataset",
            None,
            "external",
            6,
            {"step": "S1", "ddname": "IN", "disp": "SHR"},
        ),
        ScanLink(
            1,
            job_name,
            "depends_on_dataset",
            "P.X",
            "dataset",
            None,
            "external",
            7,
            {"step": "S1", "ddname": "OUT", "disp": "OLD"},
        ),
        _link(2, "reads_file", "IN-FILE", "file", {"operations": ["INPUT"]}),
        _link(2, "writes_file", "OUT-FILE", "file", {"operations": ["OUTPUT"]}),
        _link(
            2,
            "COBOL_DATASET_READS",
            "P.X",
            "dataset",
            {"cobol_file_name": "IN-FILE", "dd_name": "IN", **where},
        ),
        _link(
            2,
            "COBOL_DATASET_WRITES",
            "P.X",
            "dataset",
            {"cobol_file_name": "OUT-FILE", "dd_name": "OUT", **where},
        ),
    ]


def test_each_dd_is_checked_with_its_own_letters() -> None:
    files = [_file(1, "j/J.jcl", "job"), _file(2, "c/RW.cbl", "program")]
    crud = build_crud(
        {"links": [], "nodes": []}, ScanData("/r", "t", files, _two_dd_scan())
    )
    [st] = crud["steps"]
    cell = _step_cells(crud, st)["P.X"]
    assert cell["letters"] == "CR"
    assert cell["risk"] == ""  # the SHR DD only reads


def test_a_job_that_only_reaches_tables_keeps_its_steps() -> None:
    files = [_file(1, "j/TJOB.jcl", "job"), _file(2, "c/TP.cbl", "program")]
    links = [
        _link(1, "executes", "TP", "program", {"step": "S1"}, to=2),
        _link(2, "writes_table", "SCH.T", "table", {"statement_type": "UPDATE"}),
    ]
    crud = build_crud({"links": [], "nodes": []}, ScanData("/r", "t", files, links))
    names = [m["name"] for m in crud["members"]]
    assert "TJOB" in names
    [st] = crud["steps"]
    assert crud["members"][st["member"]]["name"] == "TJOB"
    assert _step_cells(crud, st)["SCH.T"]["letters"] == "U"


def test_table_letters_combine_across_the_programs_a_step_runs() -> None:
    files = [
        _file(1, "j/J.jcl", "job"),
        _file(2, "c/A.cbl", "program"),
        _file(3, "c/B.cbl", "program"),
    ]
    links = [
        _link(1, "executes", "A", "program", {"step": "S1"}, to=2),
        _link(1, "executes", "B", "program", {"step": "S1"}, to=3),
        _link(2, "reads_table", "SCH.T", "table", {"statement_type": "SELECT"}),
        _link(3, "writes_table", "SCH.T", "table", {"statement_type": "UPDATE"}),
    ]
    crud = build_crud({"links": [], "nodes": []}, ScanData("/r", "t", files, links))
    [st] = crud["steps"]
    assert _step_cells(crud, st)["SCH.T"]["letters"] == "RU"


def test_a_dataset_the_program_names_itself_is_on_its_step() -> None:
    files = [_file(1, "j/J.jcl", "job"), _file(2, "c/LIT.cbl", "program")]
    links = [
        _link(1, "executes", "LIT", "program", {"step": "S1"}, to=2),
        _link(
            1,
            "depends_on_dataset",
            "P.OTHER",
            "dataset",
            {"step": "S1", "ddname": "OTHER", "disp": "SHR"},
        ),
        _link(2, "reads_file", "LIT-FILE", "file", {"operations": ["INPUT"]}),
        _link(
            2,
            "COBOL_DATASET_READS",
            "PROD.LIT.DATA",
            "dataset",
            {"cobol_file_name": "LIT-FILE", "resolution_method": "literal_dsn"},
        ),
    ]
    crud = build_crud({"links": [], "nodes": []}, ScanData("/r", "t", files, links))
    [st] = crud["steps"]
    cell = _step_cells(crud, st)["PROD.LIT.DATA"]
    assert cell["letters"] == "R"
    assert cell["disp"] == ""


def test_steps_of_two_jobs_in_one_deck_stay_apart() -> None:
    files = [
        _file(1, "j/DECK.jcl", "job"),
        _file(2, "c/P1.cbl", "program"),
        _file(3, "c/P2.cbl", "program"),
    ]
    links = [
        ScanLink(
            1, "JOB1", "executes", "P1", "program", 2, "external", 2, {"step": "S1"}
        ),
        ScanLink(
            1,
            "JOB1",
            "depends_on_dataset",
            "A.IN",
            "dataset",
            None,
            "external",
            3,
            {"step": "S1", "ddname": "IN", "disp": "SHR"},
        ),
        ScanLink(
            1, "JOB2", "executes", "P2", "program", 3, "external", 8, {"step": "S1"}
        ),
        ScanLink(
            1,
            "JOB2",
            "depends_on_dataset",
            "B.IN",
            "dataset",
            None,
            "external",
            9,
            {"step": "S1", "ddname": "IN", "disp": "SHR"},
        ),
    ]
    crud = build_crud({"links": [], "nodes": []}, ScanData("/r", "t", files, links))
    by_job = {st["job"]: st for st in crud["steps"]}
    assert set(by_job) == {"JOB1", "JOB2"}
    assert by_job["JOB1"]["program"] == "P1"
    assert set(_step_cells(crud, by_job["JOB1"])) == {"A.IN"}
    assert by_job["JOB2"]["program"] == "P2"
    assert set(_step_cells(crud, by_job["JOB2"])) == {"B.IN"}


def test_an_expanded_proc_step_keeps_the_proc_name_apart_from_the_program() -> None:
    files = [_file(1, "j/J.jcl", "job"), _file(2, "c/PG.cbl", "program")]
    links = [
        _link(
            1, "executes", "PG", "program", {"step": "CALL.S1", "proc": "PROC1"}, to=2
        ),
        _link(
            1,
            "depends_on_dataset",
            "A.IN",
            "dataset",
            {"step": "CALL.S1", "proc": "PROC1", "ddname": "IN", "disp": "SHR"},
        ),
    ]
    crud = build_crud({"links": [], "nodes": []}, ScanData("/r", "t", files, links))
    [st] = crud["steps"]
    assert st["proc"] == "PROC1"
    assert st["program"] == "PG"


def _render_crud_ui(graph: dict[str, Any], query: str = "") -> str | None:
    """The job-focused CRUD table the page draws for *graph*, after typing
    *query* in its search box (None without node)."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        return None
    from tests.workspace.floorplan._ui_helpers import load_ui_bundle

    source = load_ui_bundle("96-crud-impact")
    script = (
        "globalThis.location = { hash: '' };\n"
        "globalThis.document = { createElement: () => ({}), head: { appendChild() {} } };\n"
        f"const fp = {{ graph: {json.dumps(graph)}, h: (s) => String(s), "
        "hk: (s) => String(s), exists: () => true };\n"
        "globalThis.window = { Floorplan: new Proxy(fp, "
        "{ get: (t, k) => (k in t ? t[k] : () => {}) }) };\n"
        + source
        + """
const makeEl = () => ({ innerHTML: '', textContent: '', hidden: false, dataset: {},
  addEventListener() {}, querySelectorAll() { return []; } });
const wrap = makeEl();
const main = { innerHTML: '', querySelector(sel) { return sel === '#zl-crud-wrap' ? wrap : makeEl(); },
  querySelectorAll() { return []; } };
let search = null;
const api = { pageOf: (total, page, size) => ({ page: 1, pages: Math.max(1, Math.ceil(total / size)), start: 0, end: Math.min(total, size) }), pagerHtml: () => '', bindPager: () => {}, searchBoxHtml: () => '', bindSearchBox: (id, fn) => { search = fn; }, setView: () => {} };
window.ZL_EXTRA_VIEWS.crud(main, api);
if (QUERY) search(QUERY);
process.stdout.write(wrap.innerHTML);
""".replace("QUERY", json.dumps(query))
    )
    done = subprocess.run(
        [node, "-e", script], capture_output=True, text=True, check=True
    )
    return done.stdout


def test_a_program_cell_stays_when_search_hides_the_job_row_showing_it() -> None:
    files = [_file(1, "j/J.jcl", "job"), _file(2, "c/READER.cbl", "program")]
    files[1] = ScanFile(2, "c/READER.cbl", "cobol", "program", "PAYREAD", "ok")
    links = [
        _link(1, "executes", "READER", "program", {"step": "S1"}, to=2),
        _link(
            1,
            "depends_on_dataset",
            "P.IN",
            "dataset",
            {"step": "S1", "ddname": "IN", "disp": "SHR"},
        ),
        _link(2, "COBOL_DATASET_READS", "P.IN", "dataset"),
    ]
    graph: dict[str, Any] = {"files": [], "links": [], "nodes": [], "routes": []}
    graph["crud"] = build_crud(graph, ScanData("/r", "t", files, links))
    html = _render_crud_ui(graph, "PAYREAD")
    if html is None:
        return
    assert "PAYREAD" in html
    assert "zl-crud-cell" in html  # the program's own row and cell
    full = _render_crud_ui(graph)
    assert full is not None and full.count('data-prog="f:c/READER.cbl"') == 1


def test_an_old_graph_does_not_give_each_step_the_job_s_letters() -> None:
    graph: dict[str, Any] = {
        "files": [],
        "links": [],
        "nodes": [],
        "routes": [],
        "crud": {
            "stores": [{"ref": "", "name": "P.KSDS", "kind": "dataset"}],
            "members": [{"ref": "f:j/J.jcl", "name": "J", "kind": "job"}],
            "cells": [[0, 0, "CD", [3, 7]]],
            "disp": [[0, 0, [["DEL", "", "", "", 3], ["DEF", "", "", "", 7]]]],
        },
    }
    html = _render_crud_ui(graph)
    if html is None:
        return
    assert "zl-crud-C" not in html
    assert "zl-crud-D" not in html
    assert "CRUD of the whole job" in html


def test_shr_writes_on_vsam_and_library_members_are_warnings_not_dangers() -> None:
    from lucille.workspace.floorplan.crud import assess_disp_crud_risk

    level, reasons = assess_disp_crud_risk("SHR", "SHR", "KEEP", "KEEP", "U", "VSAM")
    assert level == "yellow"
    assert "SHAREOPTIONS" in reasons[0]
    level, _ = assess_disp_crud_risk("SHR", "SHR", "KEEP", "KEEP", "C", "PDS member")
    assert level == "yellow"
    level, _ = assess_disp_crud_risk("SHR", "SHR", "KEEP", "KEEP", "U", "Sequential/PS")
    assert level == "red"


def test_a_precompile_step_creates_its_dbrm_member() -> None:
    files = [_file(1, "j/COMP.jcl", "job")]
    links = [
        _link(1, "executes", "DSNHPC", "program", {"step": "PC"}, resolution="system"),
        _link(
            1,
            "depends_on_dataset",
            "APP.DBRMLIB(PROG1)",
            "dataset",
            {
                "step": "PC",
                "ddname": "DBRMLIB",
                "disp": "SHR",
                "written_by": "DSNHPC",
            },
        ),
    ]
    crud = build_crud({"links": [], "nodes": []}, ScanData("/r", "t", files, links))
    [st] = crud["steps"]
    cell = _step_cells(crud, st)["APP.DBRMLIB(PROG1)"]
    assert cell["letters"] == "C"
    assert cell["risk"] == "yellow"


def _gdg_scan() -> ScanData:
    files = [_file(1, "j/WRITE.jcl", "job"), _file(2, "j/READ.jcl", "job")]
    links = [
        _link(1, "executes", "SORT", "program", {"step": "S1"}, resolution="system"),
        _link(
            1,
            "creates_dataset",
            "P.HIST(+1)",
            "dataset",
            {"step": "S1", "ddname": "SORTOUT", "disp": "(NEW,CATLG,DELETE)"},
        ),
        _link(2, "executes", "SORT", "program", {"step": "S1"}, resolution="system"),
        _link(
            2,
            "depends_on_dataset",
            "P.HIST(0)",
            "dataset",
            {"step": "S1", "ddname": "SORTIN", "disp": "SHR"},
        ),
    ]
    return ScanData("/r", "t", files, links)


def test_gdg_generations_keep_their_names_and_stay_one_dataset_for_impact() -> None:
    graph: dict[str, Any] = {
        "files": [
            {"p": "j/WRITE.jcl", "name": "WRITE", "kind": "job"},
            {"p": "j/READ.jcl", "name": "READ", "kind": "job"},
        ],
        "links": [],
        "nodes": [],
    }
    graph["crud"] = crud = build_crud(graph, _gdg_scan())
    by_name = {s["name"]: s for s in crud["stores"]}
    assert set(by_name) == {"P.HIST(+1)", "P.HIST(0)"}
    assert by_name["P.HIST(+1)"]["gdg_base"] == "P.HIST"
    assert by_name["P.HIST(+1)"]["generation"] == "+1"
    # the job writing the next generation feeds the one reading the current
    impact = _names(impact_of(graph, "WRITE"))
    assert impact["read_next"] == ["READ"]
    # asked by its base, the GDG answers for every generation
    found = crud_of(graph, "P.HIST")
    assert found["store"]["generations"] == ["P.HIST(+1)", "P.HIST(0)"]
    assert {(m["name"], m["store"]) for m in found["members"]} == {
        ("WRITE", "P.HIST(+1)"),
        ("READ", "P.HIST(0)"),
    }


def test_each_dd_of_a_step_cell_keeps_its_own_disp_letters_and_risk() -> None:
    files = [_file(1, "j/J.jcl", "job"), _file(2, "c/RW.cbl", "program")]
    crud = build_crud(
        {"links": [], "nodes": []}, ScanData("/r", "t", files, _two_dd_scan())
    )
    [st] = crud["steps"]
    dds = {d["dd"]: d for d in _step_cells(crud, st)["P.X"]["dds"]}
    assert (dds["IN"]["disp"], dds["IN"]["letters"], dds["IN"]["risk"]) == (
        "SHR",
        "R",
        "",
    )
    assert (dds["OUT"]["disp"], dds["OUT"]["letters"]) == ("OLD", "C")


def test_the_matrix_shows_a_row_per_dd_and_procs_inside_their_jobs() -> None:
    files = [
        _file(1, "j/J.jcl", "job"),
        _file(2, "c/RW.cbl", "program"),
        _file(3, "p/MYPROC.prc", "proc"),
    ]
    links = [
        *_two_dd_scan(),
        _link(
            3,
            "depends_on_dataset",
            "P.PROCDS",
            "dataset",
            {"step": "PS1", "ddname": "IN", "disp": "SHR"},
        ),
        _link(3, "executes", "IEBGENER", "program", {"step": "PS1"}),
    ]
    graph: dict[str, Any] = {"files": [], "links": [], "nodes": [], "routes": []}
    graph["crud"] = build_crud(graph, ScanData("/r", "t", files, links))
    html = _render_crud_ui(graph)
    if html is None:
        return
    # one row for IN, one for OUT; the step's PROC, Step and Program cells
    # span both
    assert ">IN<" in html and ">OUT<" in html
    assert 'zl-crud-pin-step" scope="row" rowspan="2"' in html
    # a PROC's own rows only when asked
    assert "MYPROC" not in html


def test_crud_impact_ui_round3_fixes() -> None:
    """Verify Round 3 CRUD/Impact UI fixes: Enter/Escape search, 24-item copy,
    panel [data-go] single reveal & non-navigable rows, letter validation,
    datalist cap, focus preservation, and showOnMap empty guard."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        return
    from tests.workspace.floorplan._ui_helpers import load_ui_bundle

    source = load_ui_bundle("96-crud-impact")
    assert 'spellcheck="false"' in source
    assert "MAX_PICKER_OPTIONS = 100" in source
    assert "window.addEventListener('blur', up)" in source
    assert 'id="zl-crud-count" class="zl-crud-count" aria-live="polite"' in source
    assert 'id="zl-crud-empty" aria-live="polite" hidden' in source

    script = (
        """
const assert = require('assert');
const files = [{ p: 'c/T24.cbl', name: 'T24', kind: 'program' }];
const links = [];
for (let i = 1; i <= 24; i++) {
  const p = `c/C${i}.cbl`;
  files.push({ p, name: `C${i}`, kind: 'program' });
  links.push({ a: 'f:' + p, b: 'f:c/T24.cbl', k: 'call' });
}
for (let i = 1; i <= 110; i++) files.push({ p: `c/E${i}.cbl`, name: `E${i}`, kind: 'program' });
const graph = {
  files, links, routes: [],
  crud: {
    stores: [{ ref: '', name: 'UNMAPPED.DS', kind: 'dataset' }],
    members: [{ ref: 'f:c/T24.cbl', name: 'T24', kind: 'program' }],
    cells: [[0, 0, 'RX<script>']],
  },
};
const existsSet = new Set(files.map((f) => 'f:' + f.p));
const boards = [];
let panelFn = null;
const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
globalThis.location = { hash: '' };
globalThis.document = { createElement: () => ({}), head: { appendChild() {} } };
globalThis.window = {
  ZL_EXTRA_VIEWS: { kept: () => 1 },
  Floorplan: {
    graph, h: esc, hk: esc,
    exists: (id) => existsSet.has(id),
    reveal: () => {},
    showBoard: (b) => boards.push(b),
    addPanelSection: (w, fn) => { if (w === 'item') panelFn = fn; },
  },
};
"""
        + source
        + """
assert.strictEqual(typeof window.ZL_EXTRA_VIEWS.kept, 'function');
const sec = panelFn('f:c/T24.cbl');
assert(sec.html.includes('<div class="row" style="cursor:default">'));
assert(!sec.html.includes('<script>') && !sec.html.includes('zl-crud-X'));
let mapClick = null;
sec.bind({
  querySelectorAll: () => [],
  querySelector: (s) => (s === '[data-zl-impact-map]' ? { addEventListener: (_, fn) => { mapClick = fn; } } : null),
});
mapClick();
assert.strictEqual(boards[0].question, '24 items it may reach');

const makeEl = () => {
  const evs = {};
  return {
    innerHTML: '', textContent: '', value: '', hidden: false, dataset: {}, isConnected: true,
    addEventListener(ev, fn) { (evs[ev] ||= []).push(fn); },
    fire(ev, e = {}) { (evs[ev] || []).forEach((fn) => fn(e)); },
    querySelectorAll: () => [],
  };
};
const outEl = makeEl(), mapBtn = makeEl(), clearBtn = makeEl(), inputEl = makeEl(), listEl = makeEl();
const main = {
  innerHTML: '',
  querySelector(s) {
    if (s === '#zl-impact-out') return outEl;
    if (s === '#zl-impact-map') return mapBtn;
    if (s === '#zl-impact-clear') return clearBtn;
    if (s === '#zl-impact-input') return inputEl;
    if (s === '#zl-impact-list') return listEl;
    return makeEl();
  },
  querySelectorAll: () => [],
};
let setViews = 0;
window.ZL_EXTRA_VIEWS.impact(main, { setView: () => { setViews += 1; }, openInMap: () => {} });
assert.strictEqual((main.innerHTML.match(/<option /g) || []).length, 100);
inputEl.value = 'UNKNOWN_NAME';
inputEl.fire('keydown', { key: 'Enter', preventDefault() {} });
assert(outEl.innerHTML.includes('No single item is named UNKNOWN_NAME'));
inputEl.value = '';
inputEl.fire('input', {});
assert(!outEl.innerHTML.includes('No single item') && clearBtn.hidden === true);
existsSet.clear();
inputEl.value = 'UNMAPPED.DS';
inputEl.fire('keydown', { key: 'Enter', preventDefault() {} });
assert.strictEqual(mapBtn.hidden, true);
mapBtn.onclick();
assert.strictEqual(setViews, 0);
"""
    )
    subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)


def test_crud_impact_show_on_map_stops_flow_and_guards_empty_panel() -> None:
    """Verify P2-1: showOnMap calls SC.stopFlow() and setView('map', { skipFit: true }),
    and Map Inspector panel omits 'Show on map' when collectMapItems is empty."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        return
    from tests.workspace.floorplan._ui_helpers import load_ui_bundle

    source = load_ui_bundle("96-crud-impact")
    script = (
        """
const assert = require('assert');
const graph = {
  files: [
    { p: 'c/TARGET.cbl', name: 'TARGET', kind: 'program' },
    { p: 'c/CALLER.cbl', name: 'CALLER', kind: 'program' },
  ],
  links: [{ a: 'f:c/CALLER.cbl', b: 'f:c/TARGET.cbl', k: 'call' }],
  routes: [],
  crud: { stores: [], members: [], cells: [] },
};
const existsSet = new Set(['f:c/TARGET.cbl', 'f:c/CALLER.cbl']);
const events = [];
let panelFn = null;
const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
globalThis.location = { hash: '' };
globalThis.document = { createElement: () => ({}), head: { appendChild() {} } };
globalThis.window = {
  Floorplan: {
    graph, h: esc, hk: esc,
    exists: (id) => existsSet.has(id),
    reveal: () => {},
    stopFlow: () => events.push('stopFlow'),
    showBoard: (b) => events.push(['showBoard', b.kind]),
    addPanelSection: (w, fn) => { if (w === 'item') panelFn = fn; },
  },
};
"""
        + source
        + """
// 1. Map Inspector panel renders Show on map when items exist and calls stopFlow before showBoard.
const secWithItems = panelFn('f:c/TARGET.cbl');
assert(secWithItems.html.includes('data-zl-impact-map'));
assert(secWithItems.html.includes('data-zl-impact-page'));
let panelMapClick = null;
secWithItems.bind({
  querySelectorAll: () => [],
  querySelector: (s) => (s === '[data-zl-impact-map]' ? { addEventListener: (_, fn) => { panelMapClick = fn; } } : null),
});
panelMapClick();
assert.deepStrictEqual(events, ['stopFlow', ['showBoard', 'Impact']]);

// 2. Impact view Show on map calls setView('map', { skipFit: true }), stopFlow, then showBoard.
events.length = 0;
const makeEl = () => {
  const evs = {};
  return {
    innerHTML: '', textContent: '', value: '', hidden: false, dataset: {}, isConnected: true,
    addEventListener(ev, fn) { (evs[ev] ||= []).push(fn); },
    fire(ev, e = {}) { (evs[ev] || []).forEach((fn) => fn(e)); },
    querySelectorAll: () => [],
  };
};
const outEl = makeEl(), mapBtn = makeEl(), clearBtn = makeEl(), inputEl = makeEl(), listEl = makeEl();
const main = {
  innerHTML: '',
  querySelector(s) {
    if (s === '#zl-impact-out') return outEl;
    if (s === '#zl-impact-map') return mapBtn;
    if (s === '#zl-impact-clear') return clearBtn;
    if (s === '#zl-impact-input') return inputEl;
    if (s === '#zl-impact-list') return listEl;
    return makeEl();
  },
  querySelectorAll: () => [],
};
window.ZL_EXTRA_VIEWS.impact(main, {
  setView: (v, opts) => events.push(['setView', v, opts]),
  openInMap: () => {},
});
inputEl.value = 'TARGET';
inputEl.fire('keydown', { key: 'Enter', preventDefault() {} });
assert.strictEqual(mapBtn.hidden, false);
mapBtn.onclick();
assert.deepStrictEqual(events, [
  ['setView', 'map', { skipFit: true }],
  'stopFlow',
  ['showBoard', 'Impact'],
]);

// 3. Map Inspector panel omits Show on map when collectMapItems(reach).items is empty.
existsSet.clear();
const secEmpty = panelFn('f:c/TARGET.cbl');
assert(!secEmpty.html.includes('data-zl-impact-map'));
assert(secEmpty.html.includes('data-zl-impact-page'));
"""
    )
    subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
