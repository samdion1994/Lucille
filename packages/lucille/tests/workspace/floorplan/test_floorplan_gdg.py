"""GDG identification on the floorplan (cards, summaries, datasets uses, CRUD,
and ``ui/70-datasets.js``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lucille.scan.api import scan_repository
from lucille.workspace.floorplan import page
from lucille.workspace.floorplan.crud import build_crud
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.scan_data import (
    ScanData,
    ScanFile,
    ScanLink,
    load_scan,
)


def _file(i: int, path: str, kind: str) -> ScanFile:
    lang = "jcl" if kind in ("job", "proc") else "cobol"
    return ScanFile(i, path, lang, kind, Path(path).stem, "ok")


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


def _gdg_scan() -> ScanData:
    files = [
        _file(1, "jcl/DEFGDG.jcl", "job"),
        _file(2, "jcl/IEHGDG.jcl", "job"),
        _file(3, "jcl/WRITEGEN.jcl", "job"),
        _file(4, "jcl/READGEN.jcl", "job"),
        _file(5, "jcl/READALL.jcl", "job"),
        _file(6, "jcl/READABS.jcl", "job"),
    ]
    links = [
        _link(
            1, "executes", "IDCAMS", "program", {"step": "DEFINE"}, resolution="system"
        ),
        _link(
            1,
            "names_dataset",
            "PROD.SALES.HIST",
            "dataset",
            {
                "step": "DEFINE",
                "command": "IDCAMS DEFINE GDG",
                "use": "define",
                "gdg": {"limit": 5, "empty": False, "scratch": True},
            },
            line=2,
        ),
        _link(
            2, "executes", "IEHPROGM", "program", {"step": "BLDG"}, resolution="system"
        ),
        _link(
            2,
            "names_dataset",
            "PROD.AUDIT.LOG",
            "dataset",
            {
                "step": "BLDG",
                "command": "IEHPROGM BLDG",
                "use": "define",
                "gdg": {"limit": 3, "empty": True, "scratch": True},
            },
            line=2,
        ),
        _link(
            3, "executes", "IEBGENER", "program", {"step": "WRITE"}, resolution="system"
        ),
        _link(
            3,
            "creates_dataset",
            "PROD.SALES.HIST(+1)",
            "dataset",
            {
                "step": "WRITE",
                "ddname": "SYSUT2",
                "disp": "(NEW,CATLG,DELETE)",
                "gdg_base": "PROD.SALES.HIST",
                "generation": "+1",
            },
            line=4,
        ),
        _link(
            3,
            "creates_dataset",
            "PROD.AUDIT.LOG(+1)",
            "dataset",
            {
                "step": "WRITE",
                "ddname": "AUDIT",
                "disp": "(NEW,CATLG,DELETE)",
                "gdg_base": "PROD.AUDIT.LOG",
                "generation": "+1",
            },
            line=5,
        ),
        _link(
            4, "executes", "IEBGENER", "program", {"step": "READ"}, resolution="system"
        ),
        _link(
            4,
            "depends_on_dataset",
            "PROD.SALES.HIST(0)",
            "dataset",
            {
                "step": "READ",
                "ddname": "SALESIN",
                "disp": "SHR",
                "gdg_base": "PROD.SALES.HIST",
                "generation": "0",
            },
            line=3,
        ),
        _link(
            4,
            "depends_on_dataset",
            "PROD.SALES.HIST(-1)",
            "dataset",
            {
                "step": "READ",
                "ddname": "PREVIN",
                "disp": "SHR",
                "gdg_base": "PROD.SALES.HIST",
                "generation": "-1",
            },
            line=4,
        ),
        _link(
            5, "executes", "IEBGENER", "program", {"step": "COPY"}, resolution="system"
        ),
        _link(
            5,
            "depends_on_dataset",
            "PROD.SALES.HIST",
            "dataset",
            {"step": "COPY", "ddname": "SYSUT1", "disp": "SHR"},
            line=4,
        ),
        _link(
            6, "executes", "IEBGENER", "program", {"step": "COPY"}, resolution="system"
        ),
        _link(
            6,
            "depends_on_dataset",
            "PROD.SALES.HIST.G0001V00",
            "dataset",
            {
                "step": "COPY",
                "ddname": "SYSUT1",
                "disp": "SHR",
                "gdg_base": "PROD.SALES.HIST",
                "generation": "G0001V00",
            },
            line=4,
        ),
    ]
    return ScanData("/r", "t", files, links)


def test_floorplan_folds_absolute_generation_and_marks_gdg_cards(
    tmp_path: Path,
) -> None:
    graph = build_graph(_gdg_scan(), tmp_path)
    nodes = {n["id"]: n for n in graph["nodes"]}

    # T7: no separate card for absolute generation
    assert "ext.datasets.PROD.SALES.HIST.G0001V00" not in nodes
    hist = nodes["ext.datasets.PROD.SALES.HIST"]

    # T8: node carries gdg dict and GDG summary (not tags)
    assert hist["gdg"]["limit"] == 5
    assert hist["gdg"]["scratch"] is True
    assert hist["gdg"]["empty"] is False
    assert hist["gdg"]["defined_in"] == "jcl/DEFGDG.jcl"
    assert hist["summary"].startswith("Generation data group (GDG), LIMIT 5.")
    assert "GDG" not in hist.get("tags", [])

    # T11: IEHPROGM BLDG marks PROD.AUDIT.LOG as a GDG with limit 3
    audit = nodes["ext.datasets.PROD.AUDIT.LOG"]
    assert audit["gdg"]["limit"] == 3
    assert audit["gdg"]["empty"] is True
    assert audit["gdg"]["scratch"] is True
    assert audit["summary"].startswith("Generation data group (GDG), LIMIT 3.")


def test_floorplan_datasets_lists_gdg_uses_with_generations(tmp_path: Path) -> None:
    graph = build_graph(_gdg_scan(), tmp_path)
    by_name = {d["name"]: d for d in graph["datasets"]}
    assert "PROD.SALES.HIST.G0001V00" not in by_name

    hist = by_name["PROD.SALES.HIST"]
    assert hist["gdg"]["limit"] == 5
    uses = {(u["member"], u["generation"], u["mode"]) for u in hist["uses"]}
    assert ("jcl/DEFGDG.jcl", "", "define") in uses
    assert ("jcl/WRITEGEN.jcl", "+1", "write") in uses
    assert ("jcl/READGEN.jcl", "0", "read") in uses
    assert ("jcl/READGEN.jcl", "-1", "read") in uses
    assert ("jcl/READALL.jcl", "", "read") in uses
    assert ("jcl/READABS.jcl", "G0001V00", "read") in uses


def test_define_gdg_is_not_a_crud_writer() -> None:
    crud = build_crud({"links": [], "nodes": []}, _gdg_scan())
    cells = {
        (crud["members"][m]["name"], crud["stores"][s]["name"]): letters
        for m, s, letters, _ in crud["cells"]
    }
    # A GDG definition creates no data: no letter (impact never counts it as
    # a writer), only its control-card command in the DISP table.
    assert cells[("DEFGDG", "PROD.SALES.HIST")] == ""
    assert cells[("IEHGDG", "PROD.AUDIT.LOG")] == ""
    disp = {
        (crud["members"][m]["name"], crud["stores"][s]["name"]): [u[2] for u in uses]
        for m, s, uses in crud["disp"]
    }
    assert disp[("DEFGDG", "PROD.SALES.HIST")] == ["IDCAMS DEFINE GDG"]
    assert disp[("IEHGDG", "PROD.AUDIT.LOG")] == ["IEHPROGM BLDG"]
    # each generation keeps its name, as a library member does
    assert cells[("READABS", "PROD.SALES.HIST.G0001V00")] == "R"
    assert cells[("WRITEGEN", "PROD.SALES.HIST(+1)")] == "C"
    assert ("WRITEGEN", "PROD.SALES.HIST") not in cells


def test_floorplan_gdg_end_to_end_from_scan(tmp_path: Path) -> None:
    (tmp_path / "jcl").mkdir()
    (tmp_path / "jcl" / "DEF.jcl").write_text(
        "//DEF JOB 1\n//S1 EXEC PGM=IDCAMS\n//SYSIN DD *\n"
        "  DEFINE GDG (NAME(APP.HIST) LIMIT(7) SCRATCH)\n/*\n",
        encoding="utf-8",
    )
    (tmp_path / "jcl" / "WR.jcl").write_text(
        "//WR JOB 1\n//S1 EXEC PGM=IEBGENER\n"
        "//SYSUT2 DD DSN=APP.HIST(+1),DISP=(NEW,CATLG,DELETE)\n",
        encoding="utf-8",
    )
    (tmp_path / "jcl" / "RD.jcl").write_text(
        "//RD JOB 1\n//S1 EXEC PGM=IEBGENER\n"
        "//SYSUT1 DD DSN=APP.HIST.G0001V00,DISP=SHR\n",
        encoding="utf-8",
    )
    db = tmp_path / "scan.db"
    scan_repository(tmp_path, db)
    graph = build_graph(load_scan(db), tmp_path)
    nodes = {n["id"]: n for n in graph["nodes"]}
    assert "ext.datasets.APP.HIST" in nodes
    assert "ext.datasets.APP.HIST.G0001V00" not in nodes
    assert nodes["ext.datasets.APP.HIST"]["gdg"]["limit"] == 7


def test_datasets_ui_renders_gdg_details() -> None:
    source = (Path(page.__file__).parent / "ui" / "70-datasets.js").read_text("utf-8")
    assert "Generation data group" in source
    assert "every generation" in source
    assert "defines it" in source
