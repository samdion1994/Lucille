"""Regression tests for the floorplan findings of the second 2026-12-09 bug
hunt (BMS and PROC impact, export dismissals, the 3270 preview)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import saved, serve
from lucille.workspace.floorplan.cli import main
from lucille.workspace.floorplan.crud import crud_of
from lucille.workspace.floorplan.impact import impact_of
from lucille.workspace.floorplan.mocks import copybook_dirs

UI = Path(serve.__file__).parent / "ui"

PROG1 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG1.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-FILE ASSIGN TO OUTDD.
       DATA DIVISION.
       FILE SECTION.
       FD  OUT-FILE.
       01  OUT-REC            PIC X(80).
       PROCEDURE DIVISION.
           OPEN OUTPUT OUT-FILE
           WRITE OUT-REC
           CLOSE OUT-FILE
           GOBACK.
"""
J1 = "//J1      JOB (ACCT),CLASS=A\n//S1      EXEC PROC=P1\n"
J2 = "//J2      JOB (ACCT),CLASS=A\n//S1      EXEC P1\n"
P1 = """\
//P1      PROC
//STEP1   EXEC PGM=PROG1
//OUTDD   DD DSN=PROD.P1.OUT,DISP=(NEW,CATLG)
//STEP2   EXEC PGM=IEBGENER
//SYSUT1  DD DSN=PROD.P1.OUT,DISP=SHR
//SYSUT2  DD DSN=PROD.P1.COPY,DISP=(NEW,CATLG)
//SYSIN   DD DUMMY
//SYSPRINT DD SYSOUT=*
//        PEND
"""
SCREEN = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SCRN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           COPY SCRNCPY.
       PROCEDURE DIVISION.
           EXEC CICS SEND MAP('SCRNMAP') MAPSET('SCRNSET') END-EXEC
           GOBACK.
"""
CPY = "       01  WS-X PIC X.\n"
BMS = """\
SCRNSET  DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
SCRNMAP  DFHMDI SIZE=(24,80)
         DFHMDF POS=(1,1),LENGTH=5,ATTRB=ASKIP,INITIAL='HELLO'
         DFHMSD TYPE=FINAL
         END
"""


@pytest.fixture
def built(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    root = tmp_path / "shop"
    for folder, name, text in (
        ("cbl", "PROG1.cbl", PROG1),
        ("cbl", "SCRN.cbl", SCREEN),
        ("cpy", "SCRNCPY.cpy", CPY),
        ("bms", "SCRNSET.bms", BMS),
        ("jcl", "J1.jcl", J1),
        ("jcl", "J2.jcl", J2),
        ("proc", "P1.prc", P1),
    ):
        (root / folder).mkdir(parents=True, exist_ok=True)
        (root / folder / name).write_text(text)
    assert main(["build", str(root), "--no-progress"]) == 0
    graph = json.loads(
        (root / ".lucille" / "floorplan" / "graph.json").read_text("utf-8")
    )
    return root, graph


def _groups(result: dict[str, Any]) -> dict[str, list[str]]:
    return {g["key"]: sorted(i["name"] for i in g["items"]) for g in result["groups"]}


def test_a_procs_impact_names_the_jobs_that_run_it(
    built: tuple[Path, dict[str, Any]],
) -> None:
    # 2: EXEC PROC= is an import link; impact found no job for the PROC.
    found = _groups(impact_of(built[1], "proc/P1.prc"))
    assert found["jobs"] == ["J1", "J2"]
    assert found["changes"] == ["PROD.P1.COPY", "PROD.P1.OUT"]


def test_a_job_running_a_proc_changes_what_the_proc_writes(
    built: tuple[Path, dict[str, Any]],
) -> None:
    found = _groups(impact_of(built[1], "jcl/J1.jcl"))
    assert "PROD.P1.COPY" in found["changes"]


def test_crud_names_a_proc_as_a_proc(built: tuple[Path, dict[str, Any]]) -> None:
    assert crud_of(built[1], "proc/P1.prc")["member"]["kind"] == "proc"
    assert crud_of(built[1], "jcl/J1.jcl")["member"]["kind"] == "job"


def test_a_bms_maps_impact_reaches_the_program_sending_it(
    built: tuple[Path, dict[str, Any]],
) -> None:
    # 1: PR 140 made the program -> map link an import, so the map's impact
    # was empty.
    found = _groups(impact_of(built[1], "bms/SCRNSET.bms"))
    assert "SCRN" in sum(found.values(), [])


def test_mock_copybook_folders_leave_out_the_bms_folder(
    built: tuple[Path, dict[str, Any]],
) -> None:
    dirs = copybook_dirs(built[1], "cbl/SCRN.cbl")
    assert "cpy" in dirs and "bms" not in dirs


def test_an_export_with_health_keeps_dismissals_saved_since_the_build(
    built: tuple[Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 3: the export used the build's health block, without the new dismissals.
    root, _ = built
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(
        serve, "render_page", lambda g, *_a, **_k: seen.append(g) or "page"
    )
    out = root / ".lucille" / "floorplan"
    state = serve.MapServer(root, out, None, cache=False)
    state.graph = dict(state.graph)
    issue = {"id": "x1", "severity": "medium", "locations": [], "count": 1}
    state.graph["health"] = {"issues": [issue], "summary": {"medium": 1}}
    saved.write_json(
        out / saved.DISMISSED,
        {"dismissed": [{"id": "x1", "severity": "medium", "locations": []}]},
    )
    seen.clear()
    state.export({"include": ["health"]})
    [exported] = seen
    assert exported["health"]["dismissed"][0]["id"] == "x1"
    assert exported["health"]["summary"]["medium"] == 0


def _node(script: str) -> Any:
    node = shutil.which("node")
    if node is None:
        pytest.skip("no node here")
    done = subprocess.run(
        [node, "-e", script], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


def test_the_impact_view_matches_impact_py_on_procs_and_maps(
    built: tuple[Path, dict[str, Any]],
) -> None:
    from tests.workspace.floorplan._ui_helpers import load_ui_bundle

    graph = built[1]
    stub = (
        "globalThis.location = { hash: '' };\n"
        "globalThis.document = { createElement: () => ({}), "
        "head: { appendChild() {} } };\n"
        "const fp = { graph: "
        + json.dumps(graph)
        + ", h: (s) => s, hk: (s) => s, exists: () => true };\n"
        "globalThis.window = { Floorplan: new Proxy(fp, "
        "{ get: (t, k) => (k in t ? t[k] : () => {}) }) };\n"
    )
    targets = ["f:proc/P1.prc", "f:jcl/J1.jcl", "f:bms/SCRNSET.bms"]
    script = (
        stub
        + load_ui_bundle("96-crud-impact")
        + f"\nconst r = {json.dumps(targets)}.map((t) => window.ZL_IMPACT(t));"
        + "\nprocess.stdout.write(JSON.stringify(r));"
    )
    for target, js in zip(targets, _node(script), strict=True):
        assert _groups(js) == _groups(impact_of(graph, target[2:])), target


def _preview_pieces(field: dict[str, Any], r: int, c: int) -> Any:
    from tests.workspace.floorplan._ui_helpers import load_ui_files

    stub = (
        "globalThis.location = { hash: '' };\n"
        "globalThis.window = { Floorplan: { graph: {}, h: (s) => String(s), "
        "hk: (s) => String(s) } };\n"
    )
    script = (
        stub
        + load_ui_files("95-shell", ["00-context.js", "35b-screen-3270.js"])
        + f"\nconst f = {json.dumps(field)};"
        + f"\nprocess.stdout.write(JSON.stringify(window.ZL_SHELL.screen3270.pieces(f, 'AB', f.l, {r}, {c}, 24, 80)));"
    )
    return _node(script)


def test_the_3270_preview_repeats_occurs_fields_and_wraps_long_ones() -> None:
    # 4: OCCURS=4 drew one field; a field at column 75 ran past column 80.
    occurs = _preview_pieces({"l": 20, "occ": 4}, 15, 1)
    assert [(p["r"], p["c"], p["n"]) for p in occurs] == [
        (15, 1, 20),
        (15, 22, 20),
        (15, 43, 20),
        (15, 64, 17),
        (16, 1, 3),
    ]
    wrapped = _preview_pieces({"l": 12}, 20, 75)
    assert [(p["r"], p["c"], p["n"]) for p in wrapped] == [(20, 75, 6), (21, 1, 6)]


def test_the_3270_preview_grid_reaches_a_map_placed_with_line() -> None:
    # 4: a 10-row map at LINE=13 drew its fields below a 10-row grid.
    from tests.workspace.floorplan._ui_helpers import load_ui_text

    source = load_ui_text("95-shell/35b-screen-3270.js")
    assert "Math.max(24, ol - 1 + (m ? (m.rows || 24) : 24))" in source


def test_a_jobs_purpose_skips_commented_out_jcl() -> None:
    # install/CLI hunt 4b: "Mylibs jcllib order=sys1.my.proclib" as a purpose.
    from lucille.workspace.floorplan.purpose import _comment

    assert _comment("//*MYLIBS JCLLIB ORDER=SYS1.MY.PROCLIB", "jcl") == ""
    assert _comment("//*RESTART=STEP30", "jcl") == ""
    assert _comment("//* STEP2 EXEC PGM=X", "jcl") == ""
    assert _comment("//* Process the daily file", "jcl") == "Process the daily file"
    assert _comment("//* DD names below are fixed", "jcl") == (
        "DD names below are fixed"
    )


def test_the_3270_preview_bounds_a_huge_length_or_occurs() -> None:
    # CodeRabbit on PR 142: LENGTH=1e9 or OCCURS=1e9 drew pieces forever.
    huge = _preview_pieces({"l": 10**9, "occ": 10**9}, 1, 1)
    assert sum(p["n"] for p in huge) <= 24 * 80
    assert len(huge) <= 24 * 80
    junk = _preview_pieces({"l": "x", "occ": None}, 1, 1)
    assert [(p["r"], p["c"], p["n"]) for p in junk] == [(1, 1, 1)]
