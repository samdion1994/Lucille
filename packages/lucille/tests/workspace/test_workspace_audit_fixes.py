"""Regression tests for confirmed bugs in ``lucille.workspace``, ``ai/``, and ``actions/``."""

from __future__ import annotations

import argparse
import concurrent.futures
import io
import json
import os
import pickle
import shutil
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol.api import JclParser, ProjectConfig
from lucille.scan import scan_repository
from lucille.workspace.agent import FactsStore, Workspace
from lucille.workspace.agent import workspace as ws_mod
from lucille.workspace.agent.languages import LanguagesIndex, SourceFacts
from lucille.workspace.agent.tools.callers import CallersTools
from lucille.workspace.agent.tools.jcl_index import JclFile, JclIndex, Libraries
from lucille.workspace.agent.tools.jcl_programs import FLOW_CONTROL_LINES, jobs_running
from lucille.workspace.cli import ask, questions
from lucille.workspace.floorplan import agents, architecture, serve
from lucille.workspace.testdata import cli as testdata_cli
from lucille.workspace.testdata import plan as testdata_plan

# -- Bug 1: FactsStore.load_extra() uses _RestrictedUnpickler -----------------


class _MaliciousPayload:
    def __reduce__(self) -> tuple[Any, tuple[str, ...]]:
        return (os.system, ("echo PWNED",))


def test_facts_store_load_extra_rejects_unsafe_pickle_and_allows_indexes(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    ws = Workspace(root, ProjectConfig())
    store = FactsStore(ws, workers=1, cache_dir=cache_dir)

    cache_file = store._cache_file()
    assert cache_file is not None
    evil_target = cache_file.with_name(f"{cache_file.stem}-evil.pickle")
    evil_target.write_bytes(
        pickle.dumps({"key": store.config_key(), "value": _MaliciousPayload()})
    )
    assert store.load_extra("evil") is None

    # Legitimate JclIndex and LanguagesIndex still round-trip cleanly.
    parsed = JclParser().parse(
        "//J1 JOB CLASS=A\n//S1 EXEC PGM=PROG1\n//IN DD DSN=A.B,DISP=SHR\n"
    )
    jcl_idx = JclIndex(
        files=[JclFile(path=root / "j1.jcl", display="j1.jcl", result=parsed)],
        libraries=Libraries(configured=[root]),
    )
    store.save_extra("jcl", jcl_idx)
    loaded_jcl = store.load_extra("jcl")
    assert isinstance(loaded_jcl, JclIndex)
    assert len(loaded_jcl.files) == 1

    lang_idx = LanguagesIndex(
        sources=[
            SourceFacts(
                path=str(root / "a.pli"),
                display="a.pli",
                language="PL/I",
                stamp=(1, 2),
            )
        ]
    )
    store.save_extra("languages", lang_idx)
    loaded_lang = store.load_extra("languages")
    assert isinstance(loaded_lang, LanguagesIndex)
    assert len(loaded_lang.sources) == 1


# -- Bug 2: REFUSED_SYSTEM_DIRS guard on symlinked system dirs ----------------


def test_refusal_blocks_symlinked_system_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    real_sys = tmp_path / "private_etc"
    real_sys.mkdir()
    link_sys = tmp_path / "etc_link"
    link_sys.symlink_to(real_sys)

    monkeypatch.setattr(ws_mod, "REFUSED_SYSTEM_DIRS", (str(link_sys),))
    ws = Workspace(root, ProjectConfig())
    reason = ws._refusal(real_sys.resolve())
    assert reason is not None
    assert "system directory" in reason
    # A subdirectory inside the resolved target is also refused.
    sub = real_sys / "ssl"
    sub.mkdir()
    assert ws._refusal(sub.resolve()) is not None


# -- Bug 3: CallersTools._held_as_value() guards ------------------------------


def test_held_as_value_enforces_workspace_guards(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    copy_dir = root / "copy"
    copy_dir.mkdir(parents=True)
    ext_copy = tmp_path / "ext_copy"
    ext_copy.mkdir()
    outside_secret = tmp_path / "outside_secret.cpy"
    outside_secret.write_text("       01 WS-SECRET PIC X(9) VALUE 'SECRETMOD'.\n")

    # Symlink inside copy/ pointing outside workspace -> must be ignored.
    (copy_dir / "LINK.cpy").symlink_to(outside_secret)
    # Hidden file inside copy/ -> must be ignored.
    (copy_dir / ".hidden.cpy").write_text("       01 X PIC X(9) VALUE 'SECRETMOD'.\n")
    # Hidden subdirectory inside copy/ -> must be ignored.
    (copy_dir / ".git").mkdir()
    (copy_dir / ".git" / "config").write_text("VALUE 'SECRETMOD'\n")
    # Non-copybook suffix in external copybook dir -> must be ignored.
    (ext_copy / "notes.txt").write_text("       01 X PIC X(9) VALUE 'SECRETMOD'.\n")

    cfg = ProjectConfig(copybook_path=(str(copy_dir), str(ext_copy)))
    ws = Workspace(root, cfg)
    tools = CallersTools(ws)

    assert tools._held_as_value("SECRETMOD") is False

    # A valid in-workspace copybook holding the literal is detected.
    valid = copy_dir / "VALID.cpy"
    valid.write_text("       01 WS-VALID PIC X(9) VALUE 'VALIDMOD'.\n")
    assert tools._held_as_value("VALIDMOD") is True

    # An oversize allowed file is conservatively treated as yes without reading it.
    ws.max_file_bytes = 5
    called = False

    def fail_read(*_a: Any, **_kw: Any) -> str:
        nonlocal called
        called = True
        return ""

    ws.read_text = fail_read  # type: ignore[method-assign]
    assert tools._held_as_value("ANYTHING") is True
    assert called is False


def test_held_as_value_preserves_star_gt_inside_quoted_literals(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "CALLER.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CALLER.\n"
        "       PROCEDURE DIVISION.\n"
        "           MOVE '*>' TO WS-A  MOVE 'TGT1' TO WS-PGM.\n"
        "           MOVE 'IT''S *>' TO WS-A  MOVE 'TGT2' TO WS-PGM.\n"
        '           DISPLAY "A""*>" MOVE "TGT3" TO WS-PGM.\n'
        "           MOVE '*>' TO WS-A *> 'INCOMM1'\n"
        "           CALL 'ONLYCALL' *> 'ONLYCALL'\n"
        "           *> MOVE 'INCOMM2' TO WS-PGM.\n"
        "           GOBACK.\n"
    )
    ws = Workspace(root, ProjectConfig())
    tools = CallersTools(ws)

    assert tools._held_as_value("TGT1") is True
    assert tools._held_as_value("TGT2") is True
    assert tools._held_as_value("TGT3") is True
    assert tools._held_as_value("INCOMM1") is False
    assert tools._held_as_value("ONLYCALL") is False
    assert tools._held_as_value("INCOMM2") is False


# -- Bug 4: CopilotAgent.prepare() Windows batch escaping ---------------------


def test_copilot_prepare_windows_escapes_percent_and_rejects_metachars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    out = tmp_path / "out %TEMP% dir"
    db = tmp_path / "scan %PATH%.db"
    repo.mkdir()
    out.mkdir()
    db.write_text("")

    monkeypatch.setattr(agents.os, "name", "nt")
    monkeypatch.setattr(
        agents, "lucille_command", lambda _r: ["C:\\Prog %1\\lu.exe", "-m", "lucille"]
    )
    agent = agents.CopilotAgent(["copilot"], repo, out, db=db)
    agent.prepare()
    batch = agent.wrapper().read_text("utf-8")
    assert "%%TEMP%%" in batch
    assert "%%PATH%%" in batch
    assert "%%1" in batch
    assert '"C:\\Prog %%1\\lu.exe"' in batch

    for bad in ('a"b', "a&b", "a|b", "a^b", "a<b", "a>b", "a\rb", "a\nb"):
        with pytest.raises(ValueError, match="Unsafe character"):
            agents._quote_batch_arg(bad)


# -- Bug 8: FactsStore._db(write=False) read-only without DDL -----------------


def test_facts_store_db_read_only_no_ddl_and_handles_missing_scope(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    ws = Workspace(root, ProjectConfig())
    store = FactsStore(ws, workers=1, cache_dir=cache_dir)
    cache_file = store._cache_file()
    assert cache_file is not None

    # Create a legacy cache DB without the `scope` column.
    con = sqlite3.connect(cache_file)
    try:
        con.execute("CREATE TABLE meta (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
        con.execute(
            "CREATE TABLE facts (path TEXT PRIMARY KEY, core BLOB NOT NULL, heavy BLOB)"
        )
        con.execute("INSERT INTO meta VALUES ('key', ?)", (store.config_key(),))
        con.commit()
    finally:
        con.close()

    # Make the file strictly read-only; write=False must succeed without DDL.
    cache_file.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    try:
        with store._db(cache_file, write=False) as db:
            cols = {row[1] for row in db.execute("PRAGMA table_info(facts)")}
            assert "scope" not in cols
            with pytest.raises(sqlite3.OperationalError):
                db.execute("CREATE TABLE should_fail (x INT)")

        assert store.load_cached() == {}
        from lucille.workspace.agent.facts import FileFacts

        dummy = FileFacts(path=str(root / "A.cbl"), display="A.cbl", stamps={})
        assert store._load_scope_rows(dummy) is None
    finally:
        cache_file.chmod(stat.S_IRUSR | stat.S_IWUSR)

    # write=True migrates the schema inside BEGIN IMMEDIATE.
    with store._db(cache_file, write=True) as db:
        cols = {row[1] for row in db.execute("PRAGMA table_info(facts)")}
        assert "scope" in cols


# -- Bug 14: lu ask treats exit status 1 from change-scope --to as findings ---


def test_ask_preserves_hook_preamble_on_change_scope_to_findings_exit_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "P1.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. P1.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  OUT-B PIC 9(4).\n"
        "       PROCEDURE DIVISION.\n"
        "           GOBACK.\n"
    )
    monkeypatch.setattr(
        ask,
        "run_command",
        lambda *_a, **_kw: (1, "OUT-B -> PIC 9(6)\nSummary:\n  findings: 1\n"),
    )
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(
            json.dumps(
                {
                    "prompt": "What breaks if I widen OUT-B to 6 digits?",
                    "cwd": str(tmp_path),
                }
            )
        ),
    )
    args = argparse.Namespace(
        hook=True,
        root=str(tmp_path),
        max_lines=80,
        question=[],
        _config_explicit=False,
        _project_config=None,
    )
    ask._cmd_ask(args)
    payload = json.loads(capsys.readouterr().out)
    ctx = payload["hookSpecificOutput"]["additionalContext"]
    assert "already completed" in ctx
    assert "failed with exit status 1" not in ctx
    assert "OUT-B -> PIC 9(6)" in ctx


# -- Bug 15: change-scope --to forwards config and cache flags ----------------


def test_widen_argv_forwards_config_and_cache_flags(tmp_path: Path) -> None:
    cfg_file = tmp_path / "custom.toml"
    cfg_file.write_text("[cobol]\nversion = 1\n")
    cache_dir = tmp_path / "my-cache"

    ns_cfg = argparse.Namespace(
        field="CUST-ID",
        root=str(tmp_path),
        to="9(9)",
        program=None,
        copybook_path=[],
        workers=None,
        usage=None,
        jcl=[],
        proc_path=[],
        cache_dir=str(cache_dir),
        no_disk_cache=False,
        _config_explicit=True,
        _project_config=ProjectConfig(source=cfg_file),
    )
    argv_cfg = questions._widen_argv(ns_cfg, str(tmp_path / "out.json"))
    assert "--config" in argv_cfg
    assert str(cfg_file.resolve()) in argv_cfg
    assert "--cache-dir" in argv_cfg
    assert str(cache_dir) in argv_cfg
    assert "--no-disk-cache" not in argv_cfg

    ns_nocfg = argparse.Namespace(
        field="CUST-ID",
        root=str(tmp_path),
        to="9(9)",
        program=None,
        copybook_path=[],
        workers=None,
        usage=None,
        jcl=[],
        proc_path=[],
        cache_dir=None,
        no_disk_cache=True,
        _config_explicit=True,
        _project_config=ProjectConfig(source=None),
    )
    argv_nocfg = questions._widen_argv(ns_nocfg, str(tmp_path / "out.json"))
    assert "--no-config" in argv_nocfg
    assert "--no-disk-cache" in argv_nocfg


# -- Bug 16: workspace/testdata/ fixes ----------------------------------------


def test_testdata_cli_honors_explicit_repo_with_db(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    orig = tmp_path / "orig"
    (orig / "src").mkdir(parents=True)
    (orig / "jcl").mkdir()
    (orig / "src" / "READER.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. READER.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT INFILE ASSIGN TO INDD.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD  INFILE.\n"
        "       01  IN-REC.\n"
        "           05  CUST-ID PIC 9(6).\n"
        "           05  CUST-NAME PIC X(10).\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-REC.\n"
        "           05  WS-ID PIC 9(6).\n"
        "           05  WS-NAME PIC X(10).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           OPEN INPUT INFILE.\n"
        "           READ INFILE INTO WS-REC.\n"
        "           CLOSE INFILE.\n"
        "           GOBACK.\n"
    )
    (orig / "jcl" / "RUN.jcl").write_text(
        "//RUN      JOB CLASS=A\n"
        "//S1       EXEC PGM=READER\n"
        "//INDD     DD DSN=APP.CUST.DATA,DISP=SHR\n"
    )
    db = tmp_path / "scan.db"
    scan_repository(orig, db, jobs=1, store_results=True)

    # Relocate the repo so the scan DB's recorded repo_root no longer exists.
    moved = tmp_path / "moved"
    shutil.move(str(orig), str(moved))
    out_dir = tmp_path / "out"

    rc = testdata_cli.main(
        ["--db", str(db), "--repo", str(moved), "--out", str(out_dir), "--rows", "3"]
    )
    assert rc == 0
    assert (out_dir / "APP.CUST.DATA").is_file()
    _ = capsys.readouterr()


def test_repro_pairs_keeps_distinct_idcams_steps_separate(tmp_path: Path) -> None:
    jcl_path = tmp_path / "LOAD.jcl"
    jcl_path.write_text(
        "//LOADJOB  JOB CLASS=A\n"
        "//STEP1    EXEC PGM=IDCAMS\n"
        "//INDD     DD DSN=FLAT.FILE1,DISP=SHR\n"
        "//OUTDD    DD DSN=VSAM.FILE1,DISP=SHR\n"
        "//SYSIN    DD *\n"
        "  REPRO INFILE(INDD) OUTFILE(OUTDD)\n"
        "/*\n"
        "//STEP2    EXEC PGM=IDCAMS\n"
        "//INDD     DD DSN=FLAT.FILE2,DISP=SHR\n"
        "//OUTDD    DD DSN=VSAM.FILE2,DISP=SHR\n"
        "//SYSIN    DD *\n"
        "  REPRO INFILE(INDD) OUTFILE(OUTDD)\n"
        "/*\n"
    )
    con = sqlite3.connect(":memory:")
    con.executescript(
        "CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT);"
        "CREATE TABLE dataset_touches ("
        "  id INTEGER PRIMARY KEY, file_id INT, job TEXT, step TEXT,"
        "  ddname TEXT, dataset TEXT, program TEXT"
        ");"
    )
    con.execute("INSERT INTO files VALUES (1, 'LOAD.jcl')")
    con.executemany(
        "INSERT INTO dataset_touches (file_id, job, step, ddname, dataset, program)"
        " VALUES (1, 'LOADJOB', ?, ?, ?, 'IDCAMS')",
        [
            ("STEP1", "INDD", "FLAT.FILE1"),
            ("STEP1", "OUTDD", "VSAM.FILE1"),
            ("STEP2", "INDD", "FLAT.FILE2"),
            ("STEP2", "OUTDD", "VSAM.FILE2"),
        ],
    )
    pairs = list(testdata_plan._repro_pairs(con, tmp_path))
    con.close()
    assert pairs == [
        ("LOADJOB", "FLAT.FILE1", "VSAM.FILE1"),
        ("LOADJOB", "FLAT.FILE2", "VSAM.FILE2"),
    ]


def test_load_programs_preserves_duplicate_program_ids() -> None:
    con = sqlite3.connect(":memory:")
    con.executescript(
        "CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT);"
        "CREATE TABLE connections ("
        "  id INTEGER PRIMARY KEY, source_file_id INT, source_name TEXT,"
        "  type TEXT, target_name TEXT, detail_json TEXT"
        ");"
        "CREATE TABLE data_items ("
        "  file_id INT, qualified_name TEXT, name TEXT, record TEXT,"
        "  offset INT, length INT, is_group INT"
        ");"
        "CREATE TABLE field_flows ("
        "  id INTEGER PRIMARY KEY, file_id INT, source_kind TEXT, source TEXT,"
        "  target_kind TEXT, target TEXT, statement TEXT, paragraph TEXT, exact INT"
        ");"
    )
    con.executemany(
        "INSERT INTO files VALUES (?, ?)", [(1, "v1/DUP.cbl"), (2, "v2/DUP.cbl")]
    )
    con.executemany(
        "INSERT INTO connections (source_file_id, source_name, type, target_name, detail_json)"
        " VALUES (?, 'DUP', 'COBOL_DATASET_READS', ?, ?)",
        [
            (1, "APP.V1.DATA", json.dumps({"cobol_file_name": "IN1"})),
            (2, "APP.V2.DATA", json.dumps({"cobol_file_name": "IN2"})),
        ],
    )
    con.executemany(
        "INSERT INTO data_items VALUES (?, ?, ?, ?, 0, 10, 0)",
        [
            (1, "R1.F1", "F1", "R1"),
            (2, "R2.F2", "F2", "R2"),
        ],
    )
    programs = testdata_plan._load_programs(con)
    con.close()
    assert set(programs.keys()) == {1, 2}
    assert programs[1].path == "v1/DUP.cbl"
    assert programs[2].path == "v2/DUP.cbl"
    assert "R1.F1" in programs[1].items
    assert "R2.F2" in programs[2].items


# -- Bug 17: MapServer thread-safety ------------------------------------------


def test_floorplan_serve_thread_safety_flows_dismissed_and_load(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    out = tmp_path / "out"
    repo.mkdir()
    out.mkdir()
    graph = {
        "meta": {"version": 1},
        "project": {"name": "demo"},
        "nodes": [],
        "edges": [],
        "files": [],
        "flows": [],
        "tour": [],
        "datasets": [],
    }
    (out / "graph.json").write_text(json.dumps(graph))
    server = serve.MapServer(repo, out, None, engine="none")

    def add_flow(i: int) -> None:
        server.flows("POST", {"flow": {"id": f"f{i}", "steps": []}})

    def add_dismissed(i: int) -> None:
        server.dismissed("POST", {"id": f"d{i}", "reason": "ok"})

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(add_flow, i) for i in range(20)]
        futs += [pool.submit(add_dismissed, i) for i in range(20)]
        futs += [pool.submit(server.load) for _ in range(5)]
        for fut in futs:
            fut.result()

    flows = server.flows("GET", {})["flows"]
    assert len({f["id"] for f in flows}) == 20
    dismissed = server.dismissed("GET", {})
    assert dismissed is not None
    assert len({d["id"] for d in dismissed["dismissed"]}) == 20


# -- Bug 18: jobs_running full SYSIN into _sort_layout() ----------------------


def test_jobs_running_passes_full_sysin_beyond_12_lines_to_sort_layout(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "src" / "PAYPGM.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PAYPGM.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT IN-F ASSIGN TO INDD.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD  IN-F.\n"
        "       01  PAY-REC.\n"
        "           05  CUST-ID   PIC X(6).\n"
        "           05  CUST-AMT  PIC 9(6).\n"
        "       PROCEDURE DIVISION.\n"
        "           OPEN INPUT IN-F.\n"
        "           READ IN-F.\n"
        "           CLOSE IN-F.\n"
        "           GOBACK.\n"
    )
    comments = "\n".join(
        f"* COMMENT LINE {i}" for i in range(1, FLOW_CONTROL_LINES + 4)
    )
    (tmp_path / "jcl" / "SORTJOB.jcl").write_text(
        "//SORTJOB  JOB CLASS=A\n"
        "//S1       EXEC PGM=SORT\n"
        "//SORTIN   DD DSN=APP.PAY.DATA,DISP=SHR\n"
        "//SORTOUT  DD DSN=APP.PAY.SORTED,DISP=(NEW,CATLG)\n"
        "//SYSIN    DD *\n"
        f"{comments}\n"
        "  SORT FIELDS=(1,6,CH,A)\n"
        "/*\n"
        "//S2       EXEC PGM=PAYPGM\n"
        "//INDD     DD DSN=APP.PAY.DATA,DISP=SHR\n"
    )
    ws = Workspace(tmp_path, ProjectConfig())
    result = jobs_running(ws, "PAYPGM")
    flow = result["answer"]["jobs"][0]
    sort_step = next(s for s in flow["steps"] if s["step"] == "S1")
    # Displayed control lines remain truncated to FLOW_CONTROL_LINES.
    assert len(sort_step["control"][0]["lines"]) == FLOW_CONTROL_LINES
    assert sort_step["control"][0]["line_count"] > FLOW_CONTROL_LINES
    # Yet sort_layout received the full SYSIN including SORT FIELDS past line 12.
    assert "sort_layout" in sort_step
    assert sort_step["sort_layout"]["sort_keys"][0]["fields"] == "CUST-ID"


def test_jobs_running_accumulates_concatenated_sysin_control_members(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "ctl").mkdir()
    (tmp_path / "src" / "PAYPGM.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PAYPGM.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT IN-F ASSIGN TO INDD.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD  IN-F.\n"
        "       01  PAY-REC.\n"
        "           05  CUST-ID   PIC X(6).\n"
        "           05  CUST-AMT  PIC 9(6).\n"
        "       PROCEDURE DIVISION.\n"
        "           OPEN INPUT IN-F.\n"
        "           READ IN-F.\n"
        "           CLOSE IN-F.\n"
        "           GOBACK.\n"
    )
    extra_opts = "\n".join(
        f"  OPTION DYNALLOC=({i})" for i in range(1, FLOW_CONTROL_LINES + 3)
    )
    (tmp_path / "ctl" / "PART1.ctl").write_text(
        f"{extra_opts}\n  INCLUDE COND=(7,6,ZD,GT,0)\n"
    )
    (tmp_path / "ctl" / "PART2.ctl").write_text("  SORT FIELDS=(1,6,CH,A)\n")
    (tmp_path / "jcl" / "SORTJOB.jcl").write_text(
        "//SORTJOB  JOB CLASS=A\n"
        "//S1       EXEC PGM=SORT\n"
        "//SORTIN   DD DSN=APP.PAY.DATA,DISP=SHR\n"
        "//SORTOUT  DD DSN=APP.PAY.SORTED,DISP=(NEW,CATLG)\n"
        "//SYSIN    DD DSN=APP.CNTL(PART1),DISP=SHR\n"
        "//         DD DSN=APP.CNTL(PART2),DISP=SHR\n"
        "//S2       EXEC PGM=PAYPGM\n"
        "//INDD     DD DSN=APP.PAY.DATA,DISP=SHR\n"
    )
    ws = Workspace(tmp_path, ProjectConfig())
    result = jobs_running(ws, "PAYPGM")
    flow = result["answer"]["jobs"][0]
    sort_step = next(s for s in flow["steps"] if s["step"] == "S1")
    # Each concatenated member's displayed control entry is capped separately.
    assert len(sort_step["control"]) == 2
    assert sort_step["control"][0]["member"] == "APP.CNTL(PART1)"
    assert len(sort_step["control"][0]["lines"]) == FLOW_CONTROL_LINES
    assert sort_step["control"][1]["member"] == "APP.CNTL(PART2)"
    assert sort_step["control"][1]["lines"] == ["SORT FIELDS=(1,6,CH,A)"]
    # _sort_layout receives accumulated lines from BOTH members in order.
    assert "sort_layout" in sort_step
    assert sort_step["sort_layout"]["sort_keys"][0]["fields"] == "CUST-ID"
    assert any(
        "CUST-AMT" in t.get("fields", "")
        for t in sort_step["sort_layout"]["record_tests"]
    )


# -- Bug 19: architecture.compile_glob() re.error -> ValueError ---------------


def test_compile_glob_invalid_char_range_raises_value_error() -> None:
    with pytest.raises(ValueError):
        architecture.compile_glob("src/[z-a]*.cbl")

    problems: list[str] = []
    globs = architecture._globs(["src/[z-a]*.cbl"], "nodes[0].paths", problems)
    assert globs == []
    assert len(problems) == 1
    assert "not a valid pattern" in problems[0]


# -- Bug 20: ask-prompt.sh stdin buffering & actions/jcl-lint/action.yml ------


def test_ask_prompt_sh_buffers_stdin_for_fallback(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[4]
    hook = repo_root / "ai" / "plugins" / "cobol" / "hooks" / "ask-prompt.sh"
    assert hook.is_file()

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    # Fake uvx consumes stdin and exits non-zero to trigger fallback.
    uvx = fake_bin / "uvx"
    uvx.write_text("#!/bin/sh\ncat >/dev/null\nexit 1\n")
    uvx.chmod(0o755)
    # Fake lu echoes whatever stdin it received.
    lu = fake_bin / "lu"
    lu.write_text("#!/bin/sh\ncat\n")
    lu.chmod(0o755)

    payload = '{"prompt":"check CUST-ID","cwd":"/tmp"}'
    env = {
        "PATH": f"{fake_bin}:/usr/bin:/bin",
        "CLAUDE_PLUGIN_ROOT": str(repo_root),
        "CLAUDE_PROJECT_DIR": str(tmp_path),
    }
    proc = subprocess.run(
        ["/bin/sh", str(hook)],
        input=payload,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stdout == payload


def test_jcl_lint_action_yml_hardening() -> None:
    repo_root = Path(__file__).resolve().parents[4]
    action_yml = repo_root / "actions" / "jcl-lint" / "action.yml"
    text = action_yml.read_text("utf-8")
    assert "set -euo pipefail" in text
    assert "steps.lint.outcome == 'success' || steps.lint.outcome == 'failure'" in text
    assert "steps.lint.outputs.status != ''" in text
