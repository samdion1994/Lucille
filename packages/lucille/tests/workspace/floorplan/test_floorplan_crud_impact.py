"""The CRUD matrix (``crud.py``) and the impact of a change (``impact.py``,
``ui/96-crud-impact.js``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from lucille.workspace.floorplan import page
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
        ("POST", "P.TRAN"): "C",  # OPEN OUTPUT, the GDG generation dropped
        ("ONL", "P.ACCT.KSDS"): "RU",  # READ, REWRITE through the CSD's file
        ("ONL", "SCH.T1"): "C",  # INSERT; the DB2 catalog left out
        ("JOB", "P.ACCT.KSDS"): "CD",  # IDCAMS DELETE, DEFINE, REPRO load
        ("JOB", "P.ACCT.FLAT"): "R",  # the REPRO source
        ("IMSP", "SEGA"): "CR",
    }
    # the job's S1 DD is POST's work; STEPLIB and a library member are not data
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
        ("P.TRAN", "C"),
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
    source = (Path(page.__file__).parent / "ui" / "96-crud-impact.js").read_text(
        "utf-8"
    )
    assert (
        "window.ZL_EXTRA_VIEWS = { crud: renderCrud, impact: renderImpact }" in source
    )
    shell = (Path(page.__file__).parent / "ui" / "95-stitch-shell.js").read_text(
        "utf-8"
    )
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
        ("POST", "P.TRAN"): "C",
        ("ONL", "P.ACCT.KSDS"): "RU",
        ("ONL", "SCH.T1"): "C",
        ("JOB", "P.ACCT.KSDS"): "CD",
        ("JOB", "P.ACCT.FLAT"): "R",
        ("IMSP", "SEGA"): "CR",
    }
    disp = _disp_table(crud)
    assert set(disp) == {("JOB", "P.ACCT.KSDS"), ("JOB", "P.ACCT.FLAT")}
    assert disp[("JOB", "P.ACCT.KSDS")] == [
        ["S1", "ACCT", "SHR", "SHR,KEEP,KEEP", 10],
        ["S2", "", "IDCAMS DELETE", "", 10],
        ["S2", "", "IDCAMS DEFINE", "", 10],
        ["S2", "VSAM", "SHR", "SHR,KEEP,KEEP", 10],
    ]
    assert disp[("JOB", "P.ACCT.FLAT")] == [
        ["S2", "FLAT", "SHR", "SHR,KEEP,KEEP", 10],
    ]
    # STEPLIB and P.LIB(CARD) are excluded
    assert all(store not in ("SYS1.LOADLIB", "P.LIB(CARD)") for _, store in disp)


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
    source = (Path(page.__file__).parent / "ui" / "96-crud-impact.js").read_text(
        "utf-8"
    )
    assert "function dispChips(" in source
    assert "crud.disp || []" in source
    assert "Jobs: the DISP their DDs code (hover for the steps)" in source
    assert "no DISP coded: the JCL default" in source
    assert "zl-disp-default" in source
