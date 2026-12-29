"""Regression tests for the floorplan findings of the 2026-12-09 bug hunt
(the browser Impact view, finding 1, was fixed in PR 138)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import serve
from lucille.workspace.floorplan.cli import main
from lucille.workspace.floorplan.crud import crud_of
from lucille.workspace.floorplan.health import _Issue
from lucille.workspace.floorplan.impact import impact_of
from lucille.workspace.floorplan.query import GraphQuery, QueryError
from lucille.workspace.floorplan.saved import dismissal_for

MAINT = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT MAST-FILE ASSIGN TO MASTFILE
               ORGANIZATION IS INDEXED
               ACCESS MODE IS DYNAMIC
               RECORD KEY IS MAST-KEY
               FILE STATUS IS WS-STAT.
       DATA DIVISION.
       FILE SECTION.
       FD  MAST-FILE.
       01  MAST-REC.
           05 MAST-KEY        PIC X(8).
           05 MAST-DATA       PIC X(72).
       WORKING-STORAGE SECTION.
       01  WS-STAT            PIC XX.
       PROCEDURE DIVISION.
           OPEN I-O MAST-FILE
           MOVE 'NEWKEY01' TO MAST-KEY
           WRITE MAST-REC
           MOVE 'OLDKEY01' TO MAST-KEY
           DELETE MAST-FILE RECORD
           CLOSE MAST-FILE
           GOBACK.
"""
MAINTJ = """\
//MAINTJ   JOB (ACCT),'MAINT',CLASS=A
//STEP01   EXEC PGM=MAINT
//MASTFILE DD DSN=PROD.MASTER.KSDS,DISP=SHR
"""
#: a job named like the program: two members called MAINT
MAINT_JOB = MAINTJ.replace("MAINTJ   JOB", "MAINT    JOB")
SCREEN = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SCRN.
       PROCEDURE DIVISION.
           EXEC CICS SEND MAP('SCRNMAP') MAPSET('SCRNSET') END-EXEC
           GOBACK.
"""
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
        ("cbl", "MAINT.cbl", MAINT),
        ("cbl", "SCRN.cbl", SCREEN),
        ("bms", "SCRNSET.bms", BMS),
        ("jcl", "MAINTJ.jcl", MAINTJ),
        ("jcl", "MAINT.jcl", MAINT_JOB),
    ):
        (root / folder).mkdir(parents=True, exist_ok=True)
        (root / folder / name).write_text(text)
    assert main(["build", str(root), "--no-progress"]) == 0
    graph = json.loads(
        (root / ".lucille" / "floorplan" / "graph.json").read_text("utf-8")
    )
    return root, graph


def test_crud_letters_come_from_the_programs_io_statements(
    built: tuple[Path, dict[str, Any]],
) -> None:
    # 3: OPEN I-O + WRITE + DELETE was RU; it is C and D, and no R.
    found = crud_of(built[1], "cbl/MAINT.cbl")
    [store] = [s for s in found["stores"] if s["name"] == "PROD.MASTER.KSDS"]
    assert store["access"] == "CD"


def test_a_name_two_members_share_is_named_in_the_error(
    built: tuple[Path, dict[str, Any]],
) -> None:
    # 6: "no member or store named" although there are two, and "Unknown id".
    graph = built[1]
    said = impact_of(graph, "MAINT")["error"]
    assert "more than one member named 'MAINT'" in said
    assert "f:cbl/MAINT.cbl" in said and "f:jcl/MAINT.jcl" in said
    assert "f:cbl/MAINT.cbl" in crud_of(graph, "MAINT")["error"]
    with pytest.raises(QueryError, match="More than one member is named"):
        GraphQuery(graph).show("MAINT")


def test_a_bms_map_is_used_by_its_program_not_calling_it(
    built: tuple[Path, dict[str, Any]],
) -> None:
    # 7: the map was drawn as calling the program that sends it.
    links = [(x["a"], x["b"], x["k"]) for x in built[1]["links"]]
    assert ("f:cbl/SCRN.cbl", "f:bms/SCRNSET.bms", "import") in links
    assert not any(a == "f:bms/SCRNSET.bms" and k == "call" for a, _, k in links)


def test_an_export_keeps_the_datasets_without_their_source_lines(
    built: tuple[Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 2: the export dropped every dataset (Resources: Datasets 0).
    root, _ = built
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(
        serve, "render_page", lambda g, *_a, **_k: seen.append(g) or "page"
    )
    state = serve.MapServer(root, root / ".lucille" / "floorplan", None, cache=False)
    seen.clear()
    state.export({"include": ["flows"]})
    [exported] = seen
    [dataset] = [d for d in exported["datasets"] if d["name"] == "PROD.MASTER.KSDS"]
    assert dataset["layouts"]
    assert all("text" not in layout["source"] for layout in dataset["layouts"])


def test_drop_source_text_keeps_layouts() -> None:
    g: dict[str, Any] = {
        "datasets": [
            {"name": "D", "layouts": [{"source": {"path": "x", "text": "01 R."}}]}
        ],
        "devres": [{"name": "T", "schema": {"source": "t.ddl", "text": "CREATE"}}],
    }
    serve._drop_source_text(g)
    assert g["datasets"][0]["layouts"][0]["source"] == {"path": "x"}
    assert g["devres"][0]["schema"] == {"source": "t.ddl"}


def test_a_dismissed_issue_comes_back_past_the_listed_locations() -> None:
    # 4: issues keep at most 40 locations, so a 41st finding never showed.
    issue = _Issue("unused", "lint", "medium", "unused", "", "")
    for n in range(60):
        issue.add(f"cbl/P{n:02d}.cbl", "x", n)
    before = issue.as_json()
    assert before["count"] == 60 and len(before["locations"]) == 40
    dismissed = [
        {
            "id": "unused",
            "severity": "medium",
            "locations": [f"{x['file']}:{x['line']}" for x in before["locations"]],
            "file_counts": before["file_counts"],
        }
    ]
    assert dismissal_for(before, dismissed)
    issue.add("cbl/NEW.cbl", "x", 1)
    assert not dismissal_for(issue.as_json(), dismissed)


def test_the_shell_counts_findings_and_says_health_was_left_out() -> None:
    # 5 and 2: Metrics counted files (capped at 40) and said "Clean" when
    # the export left Health out; 8: search put an exact name below.
    from tests.workspace.floorplan._ui_helpers import load_ui_bundle

    text = load_ui_bundle("95-shell", include_shared=False)
    assert "findingsOf" in text and "SC.healthDismissed" in text
    assert "left out of this copy of the map" in text
    assert "cmdRank" in text


def _link(kind: str, target: str, detail: dict[str, Any], tkind: str = "file") -> Any:
    from lucille.workspace.floorplan.scan_data import ScanLink

    return ScanLink(1, "P", kind, target, tkind, None, "internal", 5, detail)


def test_a_sort_giving_file_read_later_keeps_its_create() -> None:
    from lucille.workspace.floorplan.crud import _fd_modes

    links = [
        _link("reads_file", "OUT-FILE", {"operations": ["OUTPUT", "INPUT"]}),
        _link(
            "sorts_file",
            "SORT-WORK",
            {
                "statement": "SORT",
                "using_files": ["IN-FILE"],
                "giving_files": ["OUT-FILE"],
            },
        ),
        _link(
            "file_io_manifest",
            "P",
            {"files": {"OUT-FILE": {"operations": [{"verb": "READ"}]}}},
            "program",
        ),
    ]
    assert _fd_modes(links)[(1, "OUT-FILE")] == {"C", "R"}


def test_verb_names_are_not_read_as_crud_letters() -> None:
    from lucille.workspace.floorplan.crud import _mode_letters

    assert _mode_letters("WRITE") == "C"  # not W, R, I, T, E
    assert _mode_letters("READ") == "R"
    assert _mode_letters("UPDATE") == "RU"
    assert _mode_letters("U") == "U"
    assert _mode_letters("SEQUENTIAL") == ""


def test_a_saved_dismissal_keeps_its_file_counts() -> None:
    record = {
        "id": "unused",
        "severity": "medium",
        "locations": ["cbl/P00.cbl:1"],
        "file_counts": {"cbl/P00.cbl": 1, "cbl/P59.cbl": 3},
    }
    clean = serve._clean_dismissal(record)
    assert clean["file_counts"] == {"cbl/P00.cbl": 1, "cbl/P59.cbl": 3}
    record["file_counts"] = {"cbl/P00.cbl": "lots"}
    assert "file_counts" not in serve._clean_dismissal(record)


def test_a_dismissal_with_every_file_count_fits_the_request_limit() -> None:
    """CodeRabbit on PR 140 (second review): the whole file_counts map was
    refused with 413 past 100 KB (about 1,500 files)."""
    import json

    counts = {f"app/{n:05d}/{'x' * 100}.cbl": 99 for n in range(20_000)}
    record = {"id": "i" * 2000, "locations": list(counts)[:40], "file_counts": counts}
    assert len(json.dumps(record)) <= serve._LIMITS["/api/dismissed"]
