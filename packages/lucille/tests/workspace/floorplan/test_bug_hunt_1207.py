"""Regression tests for the floorplan, docs and summary findings of the
2026-12-07 bug hunt."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from lucille.scan.api import scan_repository
from lucille.workspace.docs import book as book_module
from lucille.workspace.docs import pages as pages_module
from lucille.workspace.floorplan import page
from lucille.workspace.floorplan.cli import main
from lucille.workspace.floorplan.query import GraphQuery

from .test_floorplan_crud_impact import _graph

HISTW = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. HISTW.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-FILE ASSIGN TO HISTOUT.
       DATA DIVISION.
       FILE SECTION.
       FD OUT-FILE.
       01 OUT-REC PIC X(80).
       PROCEDURE DIVISION.
           OPEN OUTPUT OUT-FILE
           WRITE OUT-REC
           CLOSE OUT-FILE
           GOBACK.
"""
HISTJOB = """\
//HISTJOB  JOB (ACCT),'H',CLASS=A
//STEP1    EXEC PGM=HISTW
//HISTOUT  DD DSN=P.HIST(+1),DISP=(NEW,CATLG),SPACE=(TRK,1)
"""


@pytest.fixture
def gdg(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "cbl").mkdir(parents=True)
    (root / "jcl").mkdir()
    (root / "cbl" / "HISTW.cbl").write_text(HISTW)
    (root / "jcl" / "HISTJOB.jcl").write_text(HISTJOB)
    scan_repository(root, tmp_path / "scan.db", jobs=1)
    return tmp_path / "scan.db"


def test_a_program_summary_names_the_gdg_not_a_generation(gdg: Path) -> None:
    with closing(sqlite3.connect(gdg)) as con:
        texts = [t for (t,) in con.execute("SELECT text FROM summaries")]
    assert any(t.startswith("HISTW:") and "Writes P.HIST." in t for t in texts)
    assert not any("(+1)" in t for t in texts)


def test_a_program_doc_page_names_the_gdg(gdg: Path) -> None:
    with closing(sqlite3.connect(gdg)) as con:
        pages = pages_module.build(book_module.load(con))
    assert "(+1)" not in pages["programs/HISTW.md"]
    assert "`P.HIST`" in pages["programs/HISTW.md"]


def test_every_query_verb_takes_names_paths_and_transactions() -> None:
    query = GraphQuery({**_graph(), "nodes": []})
    # show and path take a bare name as impact and crud do
    assert query.norm_id("B") == "f:c/B.cbl"
    assert query.norm_id("b.cbl") == "f:c/B.cbl"
    assert query.run("path", ["B", "A"]) is not None
    # impact and crud take a transaction as show does
    impact = query.run("impact", ["TRAN T1"])
    assert impact["target"]["name"] == "B"
    assert query.run("impact", ["tran t1"])["target"]["name"] == "B"
    assert query.run("crud", ["c/A.cbl"])["member"]["name"] == "A"


def test_a_name_two_members_share_is_not_guessed() -> None:
    graph = {**_graph(), "nodes": []}
    graph["files"].append({"p": "z/B.cbl", "name": "B", "kind": "program"})
    assert GraphQuery(graph).norm_id("B") == "B"


def test_floorplan_query_runs_in_the_current_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    graph = {**_graph(), "nodes": []}
    (tmp_path / "graph.json").write_text(json.dumps(graph), "utf-8")
    monkeypatch.chdir(tmp_path)
    assert main(["query", ".", "impact", "TRAN T1"]) == 0
    assert json.loads(capsys.readouterr().out)["target"]["name"] == "B"


def test_the_impact_view_takes_a_typed_name_and_hides_its_button() -> None:
    source = (Path(page.__file__).parent / "ui" / "96-crud-impact.js").read_text(
        "utf-8"
    )
    # a bare or lower-case name finds "CVACT01Y (copybook)"
    assert "function pickOption(options, typed)" in source
    assert "pickOption(options, input.value)" in source
    # a bare name two options share picks neither
    assert "return bare.length === 1 ? bare[0] : null;" in source
    # [hidden] wins over the button class's display
    assert ".zl-impact-pick [hidden] { display:none !important; }" in source
    # the picker fits a narrow box
    assert "min-width: min(320px, 100%)" in source
    # CRUD headers grow until two columns differ
    assert "const heads = headers(shown);" in source
