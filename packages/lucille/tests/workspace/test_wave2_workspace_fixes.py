"""Unit tests for Wave 2 fixes in ``lucille.workspace``.

Covers:
- ``lu docs --out <dir>`` symlink containment on explicit ``--out``.
- ``lu testdata`` symlink containment on default ``.lucille/testdata`` and explicit ``--out``.
- Unicode superscript digit guards in ``floorplan`` (``lineage``, ``impact``, ``cli``, ``serve``).
- Updatable DB2 view writes in ``docs/markdown.py``, ``floorplan/scan_facts.py``,
  and ``floorplan/crud.py`` (plus read views in ``crud.py``).
- Multi-job JCL enrichment & independent caching in ``docs/enrich.py``.
- Read-only ``lu defs`` allowance in ``workspace/agent/tools/commands.py`` (``READ_COMMANDS``)
  while ``-o``/``--output`` remains blocked by ``WRITE_FLAGS``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.scan import api as scan_api
from lucille.workspace import api as ws_api
from lucille.workspace.agent import CobolTools, ToolError, Workspace
from lucille.workspace.agent.tools.commands import READ_COMMANDS
from lucille.workspace.docs import book as book_module
from lucille.workspace.docs import markdown as md_module
from lucille.workspace.floorplan import cli as fp_cli
from lucille.workspace.floorplan import crud as fp_crud
from lucille.workspace.floorplan import impact as fp_impact
from lucille.workspace.floorplan import lineage as fp_lineage
from lucille.workspace.floorplan import scan_facts as fp_facts
from lucille.workspace.floorplan.scan_data import ScanLink


def _write(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_docs_explicit_out_refuses_escaping_symlinks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _write(
        repo,
        "cobol/P1.cbl",
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. P1.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
    )
    db = tmp_path / "scan.db"
    scan_api.scan_repository(repo, db, store_results=False)

    outside = tmp_path / "outside"
    outside.mkdir()
    out_dir = tmp_path / "explicit_docs"
    out_dir.mkdir()
    (out_dir / "programs").symlink_to(outside)

    rc = ws_api.docs_main([str(repo), "--db", str(db), "--out", str(out_dir)])
    assert rc == 2
    err = capsys.readouterr().err
    assert "leads out of it" in err and "symlink" in err.lower()
    assert list(outside.iterdir()) == []


def test_testdata_refuses_default_and_explicit_escaping_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _write(
        repo,
        "cobol/P1.cbl",
        (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. P1.\n"
            "       ENVIRONMENT DIVISION.\n"
            "       INPUT-OUTPUT SECTION.\n"
            "       FILE-CONTROL.\n"
            "           SELECT F1 ASSIGN TO DD1 ORGANIZATION IS SEQUENTIAL.\n"
            "       DATA DIVISION.\n"
            "       FILE SECTION.\n"
            "       FD  F1.\n"
            "       01  R1.\n"
            "           05  K1 PIC X(4).\n"
            "           05  V1 PIC 9(4).\n"
            "       PROCEDURE DIVISION.\n"
            "           OPEN INPUT F1.\n"
            "           READ F1.\n"
            "           CLOSE F1.\n"
            "           STOP RUN.\n"
        ),
    )
    _write(
        repo,
        "jcl/J1.jcl",
        "//J1       JOB (1),CLASS=A\n//S1       EXEC PGM=P1\n//DD1      DD DSN=PROD.DATA,DISP=SHR\n",
    )
    db = repo / ".lucille" / "lucille-connections.db"
    scan_api.scan_repository(repo, db, store_results=True)

    # 1. Symlinked default .lucille/testdata -> outside
    outside = tmp_path / "outside_td"
    outside.mkdir()
    (repo / ".lucille" / "testdata").symlink_to(outside)
    monkeypatch.chdir(repo)
    rc_def = ws_api.testdata_main(["--rows", "2"])
    assert rc_def == 2
    assert "leads out of" in capsys.readouterr().err
    assert list(outside.iterdir()) == []
    (repo / ".lucille" / "testdata").unlink()

    # 2. Explicit --out with symlinked readable/ -> outside
    explicit_out = tmp_path / "explicit_td"
    explicit_out.mkdir()
    (explicit_out / "readable").symlink_to(outside)
    rc_exp = ws_api.testdata_main(["--out", str(explicit_out), "--rows", "2"])
    assert rc_exp == 2
    assert "leads out of it" in capsys.readouterr().err
    assert list(outside.iterdir()) == []
    (explicit_out / "readable").unlink()

    # 3. Explicit --out with symlinked output dataset file -> outside
    outside_file = tmp_path / "outside_data.bin"
    (explicit_out / "PROD.DATA").symlink_to(outside_file)
    rc_file = ws_api.testdata_main(["--out", str(explicit_out), "--rows", "2"])
    assert rc_file == 2
    assert "leads out of it" in capsys.readouterr().err
    assert not outside_file.exists()


def test_floorplan_unicode_digit_guards(tmp_path: Path) -> None:
    stores = [{"name": "PROD.A", "kind": "dataset", "ref": "n:ds.a"}]
    assert fp_lineage._find_store_index(stores, "s:\u00b2") == []
    assert fp_lineage._find_store_index(stores, "s:0") == 0

    graph = {
        "nodes": [],
        "files": [],
        "links": [],
        "routes": [{"p": "TRN1", "f": "cobol/P1.cbl"}],
        "crud": {"stores": [{"name": "PROD.A", "ref": ""}], "members": [], "cells": []},
    }
    ix = fp_impact._Index(graph)
    assert ix.store_index("s:\u00b2") is None
    assert ix.store_index("s:0") == 0

    # cli._scan_name guards r:<unicode-digit> without raising ValueError
    repo = tmp_path / "fp_scan"
    _write(repo, "defs/A.csd", "DEFINE PROGRAM(P1) GROUP(G1)\n")
    db = tmp_path / "scan.db"
    scan_api.scan_repository(repo, db, store_results=False)
    facts = fp_facts.ScanFacts(db)
    try:
        assert fp_cli._scan_name(graph, "r:\u00b2", facts) == "r:\u00b2"
        assert fp_cli._scan_name(graph, "r:0", facts) == "TRN1"
    finally:
        facts.close()


def test_updatable_view_in_docs_markdown_scan_facts_and_crud(tmp_path: Path) -> None:
    # 1. docs/markdown.data_use
    write_view = book_module.Link(
        source=1,
        source_name="VWPGM",
        source_kind="program",
        type="uses_view",
        target="APP.UPD_VIEW",
        target_kind="view",
        target_id=2,
        resolution="resolved",
        line=10,
        detail={"table_type": "writes_table", "write_verb": "INSERT"},
    )
    read_view = book_module.Link(
        source=1,
        source_name="VWPGM",
        source_kind="program",
        type="uses_view",
        target="APP.RD_VIEW",
        target_kind="view",
        target_id=2,
        resolution="resolved",
        line=8,
        detail={"table_type": "reads_table"},
    )
    assert md_module.data_use(write_view) == ("view", "writes")
    assert md_module.data_use(read_view) == ("view", "reads")

    # 2. floorplan/scan_facts._role
    assert (
        fp_facts._role("uses_view", "program", {"table_type": "writes_table"})
        == "writes"
    )
    assert (
        fp_facts._role("uses_view", "program", {"table_type": "reads_table"}) == "reads"
    )
    assert fp_facts._role("uses_view", "program") == "reads"

    # 3. floorplan/crud._sql_letter & _program_access for views
    scan_write_view = ScanLink(
        source_id=1,
        source_name="VWPGM",
        source_kind="program",
        type="uses_view",
        target_name="APP.UPD_VIEW",
        target_kind="view",
        target_id=2,
        resolution="resolved",
        line=10,
        detail={"table_type": "writes_table", "write_verb": "INSERT"},
    )
    scan_read_view = ScanLink(
        source_id=1,
        source_name="VWPGM",
        source_kind="program",
        type="uses_view",
        target_name="APP.RD_VIEW",
        target_kind="view",
        target_id=2,
        resolution="resolved",
        line=8,
        detail={"table_type": "reads_table"},
    )
    assert fp_crud._program_access(scan_write_view, {}, {}) == (
        ("APP.UPD_VIEW", "table"),
        "C",
    )
    assert fp_crud._program_access(scan_read_view, {}, {}) == (
        ("APP.RD_VIEW", "table"),
        "R",
    )

    # 4. End-to-end build_crud + ScanFacts on a real scan DB
    repo = tmp_path / "view_repo"
    _write(
        repo,
        "defs/V.ddl",
        (
            "CREATE TABLE APP.BASE_TBL (ID INT);\n"
            "CREATE VIEW APP.UPD_VIEW AS SELECT ID FROM APP.BASE_TBL;\n"
            "CREATE VIEW APP.RD_VIEW AS SELECT ID FROM APP.BASE_TBL;\n"
        ),
    )
    _write(
        repo,
        "cobol/VWPGM.cbl",
        (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. VWPGM.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01  WS-ID PIC 9(4).\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           EXEC SQL SELECT ID INTO :WS-ID\n"
            "                FROM APP.RD_VIEW END-EXEC.\n"
            "           EXEC SQL UPDATE APP.UPD_VIEW SET ID = :WS-ID END-EXEC.\n"
            "           STOP RUN.\n"
        ),
    )
    db = tmp_path / "view.db"
    scan_api.scan_repository(repo, db, store_results=False)
    facts = fp_facts.ScanFacts(db)
    try:
        about = facts.about("VWPGM")
        assert any(
            e["object"] == "APP.UPD_VIEW" for e in about["uses"].get("writes", [])
        )
        assert any(e["object"] == "APP.RD_VIEW" for e in about["uses"].get("reads", []))
    finally:
        facts.close()

    fp_out = tmp_path / "fp"
    assert (
        ws_api.floorplan_main(
            ["build", str(repo), "--db", str(db), "--out", str(fp_out), "--no-progress"]
        )
        == 0
    )
    graph = json.loads((fp_out / "graph.json").read_text(encoding="utf-8"))
    crud_res = fp_crud.crud_of(graph, "VWPGM")
    by_name = {s["name"]: s["access"] for s in crud_res["stores"]}
    assert by_name["APP.RD_VIEW"] == "R"
    assert "U" in by_name["APP.UPD_VIEW"]


def test_docs_enrich_multijob_jcl_enriches_and_caches_both_jobs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "multi_repo"
    _write(
        repo,
        "cobol/P1.cbl",
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P1.\n       PROCEDURE DIVISION.\n           STOP RUN.\n",
    )
    _write(
        repo,
        "jcl/MULTI.jcl",
        (
            "//JOB1     JOB (1),CLASS=A\n"
            "//S1       EXEC PGM=P1\n"
            "//JOB2     JOB (1),CLASS=A\n"
            "//S2       EXEC PGM=P1\n"
        ),
    )
    db = tmp_path / "multi.db"
    scan_api.scan_repository(repo, db, store_results=False)

    # Test with qualified headings echoed verbatim AND bare duplicate paths
    for label, script_body in (
        (
            "qualified",
            (
                "import json, re, sys\n"
                "prompt = sys.stdin.read()\n"
                "keys = re.findall(r'^###\\s+(.+?)\\s*$', prompt, re.M)\n"
                "members = [{'path': k, 'summary': f'Summary for {k}', 'rules': []} for k in keys]\n"
                "print(json.dumps({'type': 'result', 'structured_output': {'members': members}}))\n"
            ),
        ),
        (
            "bare",
            (
                "import json\n"
                "members = [\n"
                "  {'path': 'cobol/P1.cbl', 'summary': 'P1 sum', 'rules': []},\n"
                "  {'path': 'jcl/MULTI.jcl', 'summary': 'JOB1 sum', 'rules': []},\n"
                "  {'path': 'jcl/MULTI.jcl', 'summary': 'JOB2 sum', 'rules': []},\n"
                "]\n"
                "print(json.dumps({'type': 'result', 'structured_output': {'members': members}}))\n"
            ),
        ),
    ):
        fake = tmp_path / f"fake_{label}.py"
        fake.write_text(script_body, encoding="utf-8")
        out = tmp_path / f"docs_{label}"
        args = [
            str(repo),
            "--db",
            str(db),
            "--out",
            str(out),
            "--enrich",
            "--engine",
            "claude",
            "--claude",
            str(fake),
            "--format",
            "json",
        ]
        assert ws_api.docs_main(args) == 0
        rep1 = json.loads(capsys.readouterr().out)
        assert rep1["enrichment"]["enriched"] == 3
        assert "Plain-language overview" in (out / "jobs" / "JOB1.md").read_text(
            "utf-8"
        )
        assert "Plain-language overview" in (out / "jobs" / "JOB2.md").read_text(
            "utf-8"
        )

        assert ws_api.docs_main(args) == 0
        rep2 = json.loads(capsys.readouterr().out)
        assert rep2["enrichment"]["batches"] == 0
        assert rep2["enrichment"]["cached"] == 3


def test_agent_run_command_allows_readonly_defs_and_blocks_output_flag(
    tmp_path: Path,
) -> None:
    assert "defs" in READ_COMMANDS
    _write(tmp_path, "sample.csd", "DEFINE PROGRAM(P1) GROUP(G1)\n")
    tools = CobolTools(Workspace(tmp_path))

    ok = tools.run_command(["defs", "sample.csd"])
    assert ok["answer"]["exit_code"] == 0

    for flag in ("-o", "--output"):
        with pytest.raises(ToolError, match="run_write_command"):
            tools.run_command(["defs", "sample.csd", flag, "out.json"])
        assert not (tmp_path / "out.json").exists()
