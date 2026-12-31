"""Tests for Floorplan schema v13, runtime stats surfacing, mock runner APIs,
and code-viewer-gated live platform APIs (/api/field-impact, /api/slice, /api/spec)."""

from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from lucille.core.db import DB_URL_ENV
from lucille.scan import api as scan_api
from lucille.workspace.floorplan import graph as fp_graph
from lucille.workspace.floorplan import health as fp_health
from lucille.workspace.floorplan import mocks, scan_data, serve
from lucille.workspace.floorplan.cli import main as floorplan_main
from lucille.workspace.floorplan.query import load_graph

from ...scan.test_postgres import _FakePgServer
from ...scan.test_postgres_relations import _DSN


def _write(root: Path, rel: str, text: str) -> Path:
    dest = root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text.lstrip("\n"), encoding="utf-8")
    return dest


def _make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    _write(
        repo,
        "cpy/ORDREC.cpy",
        """
       01  ORD-RECORD.
           05  ORD-ID               PIC X(10).
           05  ORD-AMT              PIC S9(7)V99.
           05  ORD-STATUS           PIC X(1).
               88  ORD-OPEN         VALUE 'O'.
               88  ORD-CLOSED       VALUE 'C'.
        """,
    )
    _write(
        repo,
        "cbl/ORDMAIN.cbl",
        """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ORDMAIN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY ORDREC.
       01  WS-CALLEE                PIC X(8) VALUE 'ORDCALC'.
       01  WS-RC                    PIC 9(2) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF ORD-AMT > 0
               CALL 'ORDCALC' USING ORD-RECORD
           ELSE
               MOVE 12 TO WS-RC
           END-IF.
           GOBACK.
        """,
    )
    _write(
        repo,
        "cbl/ORDCALC.cbl",
        """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ORDCALC.
       DATA DIVISION.
       LINKAGE SECTION.
       COPY ORDREC.
       PROCEDURE DIVISION USING ORD-RECORD.
       CALC-PARA.
           IF ORD-OPEN
               MOVE 'C' TO ORD-STATUS
           END-IF.
           GOBACK.
        """,
    )
    _write(
        repo,
        "cbl/OLDDEAD.cbl",
        """
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OLDDEAD.
       PROCEDURE DIVISION.
       MAIN-PARA.
           GOBACK.
        """,
    )
    _write(
        repo,
        "jcl/ORDJOB.jcl",
        """
//ORDJOB   JOB (ACCT),'ORDER BATCH'
//STEP1    EXEC PGM=ORDMAIN
//SYSPRINT DD SYSOUT=*
        """,
    )
    _write(
        repo,
        "tests/ORDMAIN.cut",
        """
*> Comment line to skip
TESTSUITE "ORDMAIN order suite"
PROGRAM "../cbl/ORDMAIN.cbl"

MOCK CALL "ORDCALC"
MOCK SQL "SELECT"
MOCK READ ORD-FILE ROWS

TESTCASE "positive order passes"
    EXPECT ORD-STATUS TO BE 'C'

TESTCASE "zero order rejects"
    EXPECT WS-RC TO BE 12
        """,
    )
    return repo


def _http_json(
    state: serve.MapServer,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    token: bool = True,
) -> tuple[int, Any]:
    headers: dict[str, str] = {}
    if token:
        headers["x-floorplan-token"] = state.token
    data = None
    if body is not None:
        headers["content-type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{state.port}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        exc.close()
        return exc.code, json.loads(raw) if raw else {}


@pytest.fixture
def built_repo(tmp_path: Path) -> Path:
    repo = _make_repo(tmp_path)
    assert floorplan_main(["build", str(repo), "--no-progress"]) == 0
    return repo


@pytest.fixture
def live_server_cv_on(built_repo: Path) -> Iterator[serve.MapServer]:
    state = serve.MapServer(
        built_repo,
        built_repo / ".lucille" / "floorplan",
        None,
        code_viewer=True,
    )
    http = serve.start(state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        yield state
    finally:
        http.stopping.set()
        http.shutdown()
        http.server_close()


@pytest.fixture
def live_server_cv_off(built_repo: Path) -> Iterator[serve.MapServer]:
    state = serve.MapServer(
        built_repo,
        built_repo / ".lucille" / "floorplan",
        None,
        code_viewer=False,
    )
    http = serve.start(state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        yield state
    finally:
        http.stopping.set()
        http.shutdown()
        http.server_close()


# ---------------------------------------------------------------------------
# 1. Schema v13 & runtime_stats loading + graph/health surfacing
# ---------------------------------------------------------------------------


def test_static_scan_without_runtime_stats_has_no_runtime_keys(
    built_repo: Path,
) -> None:
    db_path = scan_data.map_scan_db(built_repo / ".lucille" / "floorplan")
    loaded = scan_data.load_scan(db_path)
    assert loaded.version == 13
    assert loaded.runtime_stats == []

    g = load_graph(built_repo / ".lucille" / "floorplan" / "graph.json")
    assert "runtime" not in g
    assert all("runtime" not in f for f in g["files"])
    assert all(i["kind"] != "dead_in_prod" for i in g["health"]["issues"])


def test_runtime_stats_load_tiers_dynamic_targets_and_dead_in_prod(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    db_path = tmp_path / "scan.db"
    scan_api.scan_repository(repo, db_path, jobs=1, store_results=False)

    con = scan_api.connect_database(db_path)
    try:
        scan_api.write_runtime_stats(
            con,
            [
                scan_api.RuntimeStatRow(
                    name="ORDMAIN",
                    kind="program",
                    executions=5000,
                    avg_ms=12.5,
                    cpu_ms=420.0,
                    last_run="2026-12-30",
                    period_days=30,
                    dynamic_targets=("SUBA", "SUBB"),
                    source="SMF30",
                ),
                scan_api.RuntimeStatRow(
                    name="ORDCALC",
                    kind="program",
                    executions=400,
                    avg_ms=3.2,
                    cpu_ms=50.0,
                    last_run="2026-12-29",
                    period_days=30,
                    source="CICS",
                ),
                scan_api.RuntimeStatRow(
                    name="ORDJOB",
                    kind="job",
                    executions=5,
                    avg_ms=900.0,
                    period_days=30,
                    source="JCL",
                ),
                scan_api.RuntimeStatRow(
                    name="ORDMAIN",
                    kind="transaction",
                    executions=9000,
                    source="CICS",
                ),
            ],
        )
        con.commit()
    finally:
        con.close()

    loaded = scan_data.load_scan(db_path)
    assert len(loaded.runtime_stats) == 4

    g = fp_graph.build_graph(loaded, repo, datasets=False)
    rt = g["runtime"]
    assert rt["hasStats"] is True
    assert rt["totalRecords"] == 4
    assert rt["totalExecutions"] == 14405
    assert rt["periodDays"] == 30
    assert rt["sources"] == ["CICS", "JCL", "SMF30"]
    assert rt["byKind"] == {"job": 1, "program": 2, "transaction": 1}
    assert rt["hotProgramCount"] == 1
    assert rt["deadProgramCount"] == 1

    # Program entry wins byName over transaction with same name
    assert rt["byName"]["ORDMAIN"]["kind"] == "program"
    assert rt["byName"]["ORDMAIN"]["tier"] == "hot"
    assert rt["byName"]["ORDMAIN"]["dynamicTargets"] == ["SUBA", "SUBB"]
    assert rt["byName"]["ORDMAIN"]["dead"] is False

    by_path = {f["p"]: f for f in g["files"]}
    assert by_path["cbl/ORDMAIN.cbl"]["runtime"]["tier"] == "hot"
    assert by_path["cbl/ORDMAIN.cbl"]["runtime"]["dynamicTargets"] == ["SUBA", "SUBB"]
    assert by_path["cbl/ORDCALC.cbl"]["runtime"]["tier"] == "warm"
    assert by_path["jcl/ORDJOB.jcl"]["runtime"]["tier"] == "cold"

    # OLDDEAD was absent from imported program stats -> marked dead in prod
    dead_rt = by_path["cbl/OLDDEAD.cbl"]["runtime"]
    assert dead_rt["dead"] is True
    assert dead_rt["tier"] == "dead"
    assert dead_rt["executions"] == 0
    assert dead_rt["periodDays"] == 30
    assert "OLDDEAD" in rt["byName"]

    issues = {i["id"]: i for i in g["health"]["issues"]}
    assert "runtime:dead_in_prod" in issues
    dead_issue = issues["runtime:dead_in_prod"]
    assert dead_issue["kind"] == "dead_in_prod"
    assert "f:cbl/OLDDEAD.cbl" in dead_issue["items"]
    assert "30 days" in dead_issue["notes"]["f:cbl/OLDDEAD.cbl"]


def test_runtime_tier_thresholds_small_and_large_sets() -> None:
    # >= 5 non-zero records: top 20% hot, bottom 25% or <10 cold, middle warm
    large = [5, 20, 100, 200, 500, 1000]
    assert fp_graph._runtime_tier(0, large) == "dead"
    assert fp_graph._runtime_tier(5, large) == "cold"
    assert fp_graph._runtime_tier(20, large) == "cold"
    assert fp_graph._runtime_tier(100, large) == "warm"
    assert fp_graph._runtime_tier(500, large) == "hot"
    assert fp_graph._runtime_tier(1000, large) == "hot"

    # < 5 non-zero records (4 items): >= 25% max is hot, lowest is cold
    four = [20, 80, 150, 1000]
    assert fp_graph._runtime_tier(1000, four) == "hot"
    assert fp_graph._runtime_tier(250, four) == "hot"
    assert fp_graph._runtime_tier(150, four) == "warm"
    assert fp_graph._runtime_tier(20, four) == "cold"
    assert fp_graph._runtime_tier(9, four) == "cold"


def test_job_only_runtime_stats_do_not_mark_programs_dead(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    db_path = tmp_path / "scan.db"
    scan_api.scan_repository(repo, db_path, jobs=1, store_results=False)
    con = scan_api.connect_database(db_path)
    try:
        scan_api.write_runtime_stats(
            con,
            [scan_api.RuntimeStatRow(name="ORDJOB", kind="job", executions=100)],
        )
        con.commit()
    finally:
        con.close()

    g = fp_graph.build_graph(scan_data.load_scan(db_path), repo, datasets=False)
    by_path = {f["p"]: f for f in g["files"]}
    assert by_path["jcl/ORDJOB.jcl"]["runtime"]["tier"] == "hot"
    assert "runtime" not in by_path["cbl/OLDDEAD.cbl"]
    assert g["runtime"]["deadProgramCount"] == 0
    assert all(i["kind"] != "dead_in_prod" for i in g["health"]["issues"])


def test_health_dead_in_prod_without_period_days(tmp_path: Path) -> None:
    scan = scan_data.ScanData(
        repo_root=str(tmp_path), scanned_at="", files=[], links=[]
    )
    graph_without_period = {
        "runtime": {"hasStats": True, "periodDays": None},
        "files": [
            {"p": "cbl/DEAD1.cbl", "kind": "program", "runtime": {"dead": True}},
            {"p": "cbl/ALIVE.cbl", "kind": "program", "runtime": {"dead": False}},
            {"p": "cpy/REC.cpy", "kind": "copybook", "runtime": {"dead": True}},
            {"p": "", "kind": "program", "runtime": {"dead": True}},
        ],
    }
    res = fp_health.build_health(scan, tmp_path, graph=graph_without_period)
    issues = {i["id"]: i for i in res["issues"]}
    assert "runtime:dead_in_prod" in issues
    assert "runtime stats" in issues["runtime:dead_in_prod"]["notes"]["f:cbl/DEAD1.cbl"]
    assert fp_health._dead_in_prod_issue(None) is None
    assert fp_health._dead_in_prod_issue({"runtime": {"hasStats": False}}) is None


def test_postgres_load_scan_without_runtime_stats_table_and_guarded_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _FakePgServer(tmp_path, deny_create_schema=False)
    monkeypatch.setitem(sys.modules, "psycopg", server)
    monkeypatch.delenv(DB_URL_ENV, raising=False)
    repo = _make_repo(tmp_path)
    scan_api.scan_repository(repo, _DSN, store_results=False)
    con = scan_api.connect_database(_DSN)
    try:
        con.execute("DROP TABLE runtime_stats")
        con.commit()
    finally:
        con.close()

    before = len(server.connections)
    loaded = scan_data.load_scan(_DSN)
    assert loaded.runtime_stats == []
    assert loaded.files
    sent = [sql for c in server.connections[before:] for sql in c.executed]
    assert not any("FROM runtime_stats" in sql for sql in sent)

    # Guarded read error path returns [] cleanly
    monkeypatch.setattr(scan_api, "has_table", lambda _c, name: True)
    monkeypatch.setattr(
        scan_api,
        "read_runtime_stats",
        lambda _c: (_ for _ in ()).throw(scan_api.DatabaseError("boom")),
    )
    con2 = scan_api.connect_database(_DSN, readonly=True)
    try:
        assert scan_data._runtime_stats(con2) == []
    finally:
        con2.close()


# ---------------------------------------------------------------------------
# 2. Interactive Mock Runner backend (mocks.suites & mocks.run)
# ---------------------------------------------------------------------------


def test_mocks_suites_discovery_filtering_and_toolchain_status(
    built_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    g = load_graph(built_repo / ".lucille" / "floorplan" / "graph.json")
    # Add a second suite inferred by stem without explicit PROGRAM line
    _write(
        built_repo,
        "cbl/ORDCALC.cut",
        """
TESTSUITE 'ORDCALC calc suite'
TEST 'closes open order'
    MOCK CICS "RETURN"
        """,
    )

    monkeypatch.setattr(
        mocks.shutil, "which", lambda cmd: "/usr/bin/cobc" if cmd == "cobc" else None
    )
    all_suites = mocks.suites(built_repo, g, {})
    assert all_suites["toolchainReady"] is True
    assert "cobc" in all_suites["toolchainNote"]
    by_cut = {s["cutFile"]: s for s in all_suites["suites"]}
    assert set(by_cut) == {"tests/ORDMAIN.cut", "cbl/ORDCALC.cut"}
    ordmain = by_cut["tests/ORDMAIN.cut"]
    assert ordmain["program"] == "cbl/ORDMAIN.cbl"
    assert ordmain["programName"] == "ORDMAIN"
    assert ordmain["suiteName"] == "ORDMAIN order suite"
    assert ordmain["testCases"] == 2
    assert ordmain["boundaries"] == ["CALL ORDCALC", "READ ORD-FILE", "SQL SELECT"]

    # Filter by program path and by program name
    filtered = mocks.suites(built_repo, g, {"program": "cbl/ORDCALC.cbl"})
    assert [s["cutFile"] for s in filtered["suites"]] == ["cbl/ORDCALC.cut"]
    assert filtered["suites"][0]["boundaries"] == ["CICS RETURN"]

    # Reject traversal in program filter
    with pytest.raises(mocks.MockError, match="valid program path"):
        mocks.suites(built_repo, g, {"program": "../escape.cbl"})

    # Toolchain fallback branches
    monkeypatch.setattr(mocks.shutil, "which", lambda cmd: None)
    monkeypatch.setenv("LUCILLE_MOCK_GNUCOBOL_HOME", "/opt/gnucobol")
    assert mocks._toolchain_status()[0] is True
    monkeypatch.delenv("LUCILLE_MOCK_GNUCOBOL_HOME", raising=False)
    monkeypatch.setattr(
        mocks.shutil,
        "which",
        lambda cmd: "/usr/bin/docker" if cmd == "docker" else None,
    )
    assert "Docker" in mocks._toolchain_status()[1]
    monkeypatch.setattr(mocks.shutil, "which", lambda cmd: None)
    ready, note = mocks._toolchain_status()
    assert ready is False
    assert "lu mock setup" in note


def test_mocks_run_normalizes_reports_failures_and_errors(
    built_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    g = load_graph(built_repo / ".lucille" / "floorplan" / "graph.json")
    captured: list[list[str]] = []

    def fake_run(
        repo: Path, argv: list[str], timeout: int
    ) -> tuple[int, dict[str, Any]]:
        captured.append(argv)
        assert timeout == mocks.RUN_TIMEOUT
        return (
            1,
            {
                "version": 1,
                "command": "run",
                "ok": False,
                "exitCode": 1,
                "problems": [],
                "messages": ["== tests/ORDMAIN.cut ==", "1 passed, 1 failed"],
                "reports": [
                    {
                        "cases": [
                            {
                                "name": "positive order passes",
                                "status": "passed",
                                "durationMs": 14.5,
                                "failures": [],
                            },
                            {
                                "name": "zero order rejects",
                                "status": "failed",
                                "failures": [
                                    {
                                        "message": "expected WS-RC = 12, got 00",
                                        "kind": "expect",
                                        "expected": "12",
                                        "actual": "00",
                                    }
                                ],
                            },
                            {
                                "name": "crashed case",
                                "status": "crashed",
                                "crashDetail": "SIGSEGV",
                                "failures": [],
                            },
                        ]
                    }
                ],
            },
        )

    monkeypatch.setattr(mocks, "_run", fake_run)
    res = mocks.run(built_repo, g, {"cutFile": "tests/ORDMAIN.cut"})
    assert captured[0] == [
        "mock",
        "run",
        "cbl/ORDMAIN.cbl",
        "--cut",
        "tests/ORDMAIN.cut",
        "--extra-copybook-path",
        "cpy",
        "--json",
    ]
    assert res["ok"] is False
    assert res["passed"] == 1
    assert res["failed"] == 2
    assert res["total"] == 3
    assert res["cutFile"] == "tests/ORDMAIN.cut"
    assert res["program"] == "cbl/ORDMAIN.cbl"
    assert res["command"].startswith(
        "lu mock run cbl/ORDMAIN.cbl --cut tests/ORDMAIN.cut"
    )
    assert res["cases"][0]["status"] == "passed"
    assert res["cases"][0]["durationMs"] == 14.5
    assert res["cases"][1]["assertions"] == [
        {
            "label": "expected WS-RC = 12, got 00",
            "expected": "12",
            "actual": "00",
            "passed": False,
        }
    ]
    assert res["cases"][2]["status"] == "error"
    assert res["cases"][2]["error"] == "SIGSEGV"
    assert "1 passed, 1 failed" in res["output"]

    # Missing toolchain / setup problem case
    monkeypatch.setattr(
        mocks,
        "_run",
        lambda repo, argv, timeout: (
            1,
            {
                "ok": False,
                "problems": [
                    {
                        "code": None,
                        "message": "No GnuCOBOL toolchain found",
                        "detail": ["Run lu mock setup"],
                    }
                ],
                "messages": ["No GnuCOBOL toolchain found"],
                "reports": [],
            },
        ),
    )
    err_res = mocks.run(
        built_repo, g, {"cutFile": "tests/ORDMAIN.cut", "program": "cbl/ORDMAIN.cbl"}
    )
    assert err_res["ok"] is False
    assert err_res["total"] == 0
    assert "No GnuCOBOL toolchain found" in err_res["error"]

    # Direct pre-structured assertions shape
    monkeypatch.setattr(
        mocks,
        "_run",
        lambda repo, argv, timeout: (
            0,
            {
                "ok": True,
                "cases": [
                    {
                        "name": "happy",
                        "status": "passed",
                        "assertions": [
                            {
                                "label": "ORD-STATUS",
                                "expected": "C",
                                "actual": "C",
                                "passed": True,
                            }
                        ],
                    }
                ],
            },
        ),
    )
    ok_res = mocks.run(built_repo, g, {"cutFile": "tests/ORDMAIN.cut"})
    assert ok_res["ok"] is True
    assert ok_res["passed"] == 1
    assert ok_res["failed"] == 0
    assert ok_res["cases"][0]["assertions"][0]["passed"] is True


@pytest.mark.parametrize(
    ("body", "pattern"),
    [
        ({}, "valid .cut suite path"),
        ({"cutFile": "../outside.cut"}, "valid .cut suite path"),
        ({"cutFile": "/etc/passwd.cut"}, "valid .cut suite path"),
        ({"cutFile": "cbl/ORDMAIN.cbl"}, "valid .cut suite path"),
        ({"cutFile": "tests/MISSING.cut"}, "does not exist inside this repository"),
    ],
)
def test_mocks_run_rejects_bad_cut_files(
    built_repo: Path, body: dict[str, Any], pattern: str
) -> None:
    g = load_graph(built_repo / ".lucille" / "floorplan" / "graph.json")
    with pytest.raises(mocks.MockError, match=pattern):
        mocks.run(built_repo, g, body)


def test_mocks_run_rejects_symlink_escaping_repo(
    built_repo: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.cut"
    outside.write_text('TESTSUITE "OUTSIDE"\n', encoding="utf-8")
    link = built_repo / "tests" / "ESCAPE.cut"
    link.symlink_to(outside)
    g = load_graph(built_repo / ".lucille" / "floorplan" / "graph.json")
    with pytest.raises(mocks.MockError, match="does not exist inside this repository"):
        mocks.run(built_repo, g, {"cutFile": "tests/ESCAPE.cut"})

    # suites() silently skips broken symlinks, escaped symlinks, and handles
    # name-resolved / unresolved suites cleanly
    broken = built_repo / "tests" / "BROKEN.cut"
    broken.symlink_to(tmp_path / "does-not-exist.cut")
    _write(
        built_repo,
        "tests/NAMED.cut",
        """
TESTSUITE "Named by program id"
PROGRAM "ORDCALC"
TESTCASE "one"
        """,
    )
    _write(
        built_repo,
        "tests/ORPHAN.cut",
        """
TESTSUITE "No matching program"
TESTCASE "orphan"
        """,
    )
    # Graph with malformed file entries + program where stem != member name
    extra_graph: dict[str, Any] = {
        "files": [
            "not-a-dict",
            {"l": "COBOL", "kind": "program", "p": ""},
            {"l": "COBOL", "kind": "program", "p": "a/b/CUSTOM.cbl", "name": "ORDCALC"},
            *g["files"],
        ]
    }
    discovered = mocks.suites(built_repo, extra_graph, {})
    by_cut = {s["cutFile"]: s for s in discovered["suites"]}
    assert "tests/ESCAPE.cut" not in by_cut
    assert "tests/BROKEN.cut" not in by_cut
    assert by_cut["tests/NAMED.cut"]["program"] in ("cbl/ORDCALC.cbl", "a/b/CUSTOM.cbl")
    assert by_cut["tests/ORPHAN.cut"]["program"] == ""
    assert by_cut["tests/ORPHAN.cut"]["programName"] == "ORPHAN"


def test_mocks_run_error_and_fallback_branches(
    built_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    g = load_graph(built_repo / ".lucille" / "floorplan" / "graph.json")
    _write(built_repo, "tests/ORPHAN2.cut", 'TESTSUITE "Orphan"\nTESTCASE "c1"\n')

    # Error status case with failure message fallback + document["error"]
    monkeypatch.setattr(
        mocks,
        "_run",
        lambda repo, argv, timeout: (
            1,
            {
                "ok": False,
                "error": "compile failed",
                "reports": [
                    "ignore-non-dict",
                    {
                        "cases": [
                            {
                                "name": "err case",
                                "status": "not_run",
                                "failures": [{"message": "setup failed"}],
                            }
                        ]
                    },
                ],
            },
        ),
    )
    res = mocks.run(built_repo, g, {"cutFile": "tests/ORPHAN2.cut"})
    assert res["ok"] is False
    assert res["program"] == ""
    assert res["error"] == "compile failed"
    assert res["cases"][0]["status"] == "error"
    assert res["cases"][0]["error"] == "setup failed"

    # Non-zero exit with no problems/error and 0 failed cases -> exit code message
    monkeypatch.setattr(
        mocks,
        "_run",
        lambda repo, argv, timeout: (
            2,
            {"ok": False, "problems": ["bad"], "reports": []},
        ),
    )
    res2 = mocks.run(built_repo, g, {"cutFile": "tests/ORPHAN2.cut"})
    assert res2["ok"] is False
    assert "exited with code 2" in res2["error"]


# ---------------------------------------------------------------------------
# 3. Live HTTP endpoints (mock runner + code-viewer-gated platform APIs)
# ---------------------------------------------------------------------------


def test_http_mock_suites_and_run_and_settings(
    live_server_cv_on: serve.MapServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert live_server_cv_on.settings()["mockRunner"] is True

    # Missing token -> 403
    status, _ = _http_json(
        live_server_cv_on, "POST", "/api/mock/suites", {}, token=False
    )
    assert status == 403

    status, payload = _http_json(live_server_cv_on, "POST", "/api/mock/suites", {})
    assert status == 200
    assert any(s["cutFile"] == "tests/ORDMAIN.cut" for s in payload["suites"])
    assert isinstance(payload["toolchainReady"], bool)

    monkeypatch.setattr(
        mocks,
        "_run",
        lambda repo, argv, timeout: (
            0,
            {
                "ok": True,
                "messages": ["All 2 tests passed"],
                "reports": [
                    {
                        "cases": [
                            {"name": "case1", "status": "passed", "failures": []},
                            {"name": "case2", "status": "passed", "failures": []},
                        ]
                    }
                ],
            },
        ),
    )
    status, run_out = _http_json(
        live_server_cv_on,
        "POST",
        "/api/mock/run",
        {"cutFile": "tests/ORDMAIN.cut"},
    )
    assert status == 200
    assert run_out["ok"] is True
    assert run_out["passed"] == 2
    assert run_out["failed"] == 0

    status, err_out = _http_json(
        live_server_cv_on,
        "POST",
        "/api/mock/run",
        {"cutFile": "../bad.cut"},
    )
    assert status == 200
    assert "error" in err_out


@pytest.mark.parametrize(
    "url",
    [
        "/api/field-impact?field=ORD-AMT",
        "/api/slice?by=domain",
        "/api/spec?target=ORDMAIN&format=json",
    ],
)
def test_platform_get_endpoints_return_404_when_code_viewer_disabled(
    live_server_cv_off: serve.MapServer, url: str
) -> None:
    status, payload = _http_json(live_server_cv_off, "GET", url)
    assert status == 404
    assert payload["code"] == "disabled"


def test_http_field_impact_endpoint(live_server_cv_on: serve.MapServer) -> None:
    qs = urllib.parse.urlencode(
        {"field": "ORD-AMT", "new_pic": "PIC S9(9)V99", "copybook": "ORDREC.cpy"}
    )
    status, payload = _http_json(live_server_cv_on, "GET", f"/api/field-impact?{qs}")
    assert status == 200
    assert payload["field"] == "ORD-AMT"
    assert payload["oldBytes"] == 9
    assert payload["newBytes"] == 11
    assert payload["deltaBytes"] == 2
    assert payload["summary"]["programsAffected"] >= 1

    # Missing field -> 400
    status, err = _http_json(live_server_cv_on, "GET", "/api/field-impact")
    assert status == 400
    assert err["code"] == "bad_request"

    # Invalid PIC -> 400
    status, err = _http_json(
        live_server_cv_on, "GET", "/api/field-impact?field=ORD-AMT&new_pic=NOTAPIC"
    )
    assert status == 400
    assert err["code"] == "bad_request"


def test_http_slice_endpoint(live_server_cv_on: serve.MapServer) -> None:
    status, payload = _http_json(
        live_server_cv_on, "GET", "/api/slice?by=domain&openapi=1"
    )
    assert status == 200
    assert payload["groupBy"] == "domain"
    assert isinstance(payload["slices"], list)
    if payload["selected"] is not None:
        assert payload["openapi"] is not None

    # Batch mode
    status, batch_payload = _http_json(live_server_cv_on, "GET", "/api/slice?by=batch")
    assert status == 200
    assert batch_payload["groupBy"] == "batch"

    # Bad group_by -> 400
    status, err = _http_json(live_server_cv_on, "GET", "/api/slice?by=invalid")
    assert status == 400
    assert err["code"] == "bad_request"

    # Bad openapi flag -> 400
    status, err = _http_json(live_server_cv_on, "GET", "/api/slice?openapi=2")
    assert status == 400
    assert err["code"] == "bad_request"

    # Unknown target -> 404
    status, err = _http_json(
        live_server_cv_on, "GET", "/api/slice?by=domain&target=no-such-slice"
    )
    assert status == 404


def test_http_spec_endpoint_json_and_markdown(
    live_server_cv_on: serve.MapServer,
) -> None:
    status, spec_json = _http_json(
        live_server_cv_on, "GET", "/api/spec?target=ORDMAIN&format=json"
    )
    assert status == 200
    assert spec_json["schema"] == "lucille/spec@1"
    assert spec_json["overview"]["target"] == "ORDMAIN"

    status, spec_md = _http_json(
        live_server_cv_on, "GET", "/api/spec?target=ORDMAIN&format=markdown"
    )
    assert status == 200
    assert spec_md["target"] == "ORDMAIN"
    assert isinstance(spec_md["markdown"], str)
    assert "ORDMAIN" in spec_md["markdown"]
    assert spec_md["spec"]["schema"] == "lucille/spec@1"

    # Missing target -> 400
    status, err = _http_json(live_server_cv_on, "GET", "/api/spec")
    assert status == 400

    # Bad format -> 400
    status, err = _http_json(
        live_server_cv_on, "GET", "/api/spec?target=ORDMAIN&format=xml"
    )
    assert status == 400

    # Unknown target -> 404
    status, err = _http_json(
        live_server_cv_on, "GET", "/api/spec?target=NO_SUCH_PROGRAM"
    )
    assert status == 404
