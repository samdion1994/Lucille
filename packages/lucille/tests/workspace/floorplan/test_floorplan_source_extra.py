"""Tests for floorplan source analysis, workspace grep, and git diff endpoints."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import serve, source_extra
from lucille.workspace.floorplan.cli import main


@pytest.fixture
def built(repo: Path) -> Path:
    assert main(["build", str(repo), "--no-progress"]) == 0
    return repo / ".lucille" / "floorplan"


@pytest.fixture
def live_server(repo: Path, built: Path) -> Iterator[serve.MapServer]:
    state = serve.MapServer(repo, built, cli=None, code_viewer=True)
    http = serve.start(state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield state
    http.stopping.set()
    http.shutdown()
    http.server_close()


def _get(
    state: serve.MapServer,
    url_path: str,
    *,
    token: str | None | bool = None,
    host: str | None = None,
    origin: str | None = None,
) -> tuple[int, dict[str, Any] | str, dict[str, str]]:
    headers: dict[str, str] = {}
    if token is not False:
        headers["X-Floorplan-Token"] = token if isinstance(token, str) else state.token
    if host is not None:
        headers["Host"] = host
    if origin is not None:
        headers["Origin"] = origin
    req = urllib.request.Request(
        f"http://127.0.0.1:{state.port}{url_path}",
        headers=headers,
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as res:
            body = res.read().decode("utf-8")
            ct = res.headers.get("Content-Type", "")
            hdrs = {k.lower(): v for k, v in res.headers.items()}
            return res.status, (json.loads(body) if "json" in ct else body), hdrs
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        hdrs = {k.lower(): v for k, v in exc.headers.items()}
        try:
            parsed: dict[str, Any] | str = json.loads(body) if body else ""
        except ValueError:
            parsed = body
        return exc.code, parsed, hdrs


def _git(repo: Path, *args: str) -> None:
    if shutil.which("git") is None:
        pytest.skip("git executable not available")
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, f"git {args} failed: {proc.stderr}"


# ---- Capabilities in MapServer.settings() ----


def test_settings_exposes_source_grep_and_git_flags(
    repo: Path,
    live_server: serve.MapServer,
    built: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = live_server.settings()
    assert settings["codeViewer"] is True
    assert settings["source"] is True
    assert settings["sourceGrep"] is True
    assert settings["sourceGit"] is True
    assert settings["sourceContract"] is True
    status, page, _ = _get(live_server, "/")
    assert status == 200 and isinstance(page, str)
    assert '"codeViewer":true' in page
    assert '"sourceGrep":true' in page
    assert '"sourceGit":true' in page
    assert '"sourceContract":true' in page
    static_html = (built / "index.html").read_text("utf-8")
    assert '"sourceGrep":true' not in static_html
    assert '"sourceContract":true' not in static_html

    # Default MapServer (without flag) disables /api/source/{grep,git,contract}
    monkeypatch.delenv("LUCILLE_FLOORPLAN_CODE_VIEWER", raising=False)
    default_state = serve.MapServer(repo, built, cli=None)
    assert default_state.settings()["codeViewer"] is False
    assert default_state.settings()["sourceGrep"] is False
    assert default_state.settings()["sourceGit"] is False
    assert default_state.settings()["sourceContract"] is False
    http = serve.start(default_state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        for url in (
            "/api/source/grep?q=ORD",
            "/api/source/git?path=cbl/ORDMAIN.cbl",
            "/api/source/contract?left=cbl/ORDMAIN.cbl&right=cbl/ORDCALC.cbl",
        ):
            st_off, data_off, _ = _get(default_state, url)
            assert st_off == 404
            assert isinstance(data_off, dict) and data_off["code"] == "disabled"
    finally:
        http.stopping.set()
        http.shutdown()
        http.server_close()


# ---- Lightweight analysis in GET /api/source ----


def test_cobol_analysis_paragraphs_callers_complexity_and_assigns(
    repo: Path, live_server: serve.MapServer
) -> None:
    cobol = "\n".join(
        [
            "       IDENTIFICATION DIVISION.",
            "       PROGRAM-ID. ANADEMO.",
            "       ENVIRONMENT DIVISION.",
            "       INPUT-OUTPUT SECTION.",
            "       FILE-CONTROL.",
            "           SELECT ORD-FILE ASSIGN TO UT-S-ORDMAST.",
            "           SELECT OPTIONAL RPT-FILE",
            "               ASSIGN DA-S-RPTOUT",
            "               ORGANIZATION IS SEQUENTIAL.",
            "           SELECT NO-ASSIGN-FILE.",
            "           SELECT TMP-FILE ASSIGN TO S-TMPDD.",
            "           SELECT IDX-FILE ASSIGN TO DA-I-CUSTIDX.",
            "           SELECT VSAM-FILE ASSIGN TO AS-ACCTVSAM.",
            "           SELECT PRT-FILE ASSIGN TO UR-S-SYSPRT.",
            "       DATA DIVISION.",
            "       WORKING-STORAGE SECTION.",
            "       01  WS-EOF PIC X VALUE 'N'.",
            "       PROCEDURE DIVISION.",
            "           PERFORM 1000-INIT.",
            "       MAIN-SEC SECTION.",
            "           PERFORM 2000-WORK.",
            "       0000-MAIN.",
            "           PERFORM 1000-INIT THRU 1000-INIT-EXIT.",
            "           PERFORM 2000-WORK UNTIL WS-EOF = 'Y'.",
            "           PERFORM UNTIL WS-EOF = 'Y'",
            "               DISPLAY 'IF WHEN PERFORM 2000-WORK'",
            "           END-PERFORM.",
            "           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > 5",
            "               CONTINUE",
            "           END-PERFORM.",
            "           PERFORM 5 TIMES",
            "               CONTINUE",
            "           END-PERFORM.",
            "           PERFORM EXIT.",
            "           GOBACK.",
            "       1000-INIT.",
            "           IF WS-EOF = 'N'",
            "               EVALUATE WS-EOF",
            "                   WHEN 'A' CONTINUE",
            "                   WHEN OTHER CONTINUE",
            "               END-EVALUATE",
            "           END-IF.",
            "           READ ORD-FILE AT END MOVE 'Y' TO WS-EOF.",
            "       1000-INIT-EXIT.",
            "           EXIT.",
            "       2000-WORK.",
            "           READ ORD-FILE INVALID KEY CONTINUE.",
            "           ADD 1 TO WS-I ON SIZE ERROR CONTINUE.",
            "           STRING 'A' INTO WS-EOF ON OVERFLOW CONTINUE.",
            "           CALL 'SUB' ON EXCEPTION CONTINUE.",
            "           EXEC SQL SELECT X FROM T END-EXEC.",
            "           GOBACK.",
        ]
    )
    (repo / "cbl" / "ANADEMO.cbl").write_text(cobol + "\n", encoding="utf-8")

    st, data, _ = _get(live_server, "/api/source?path=cbl/ANADEMO.cbl")
    assert st == 200 and isinstance(data, dict)
    analysis = data["analysis"]
    assert set(analysis.keys()) == {
        "paragraphs",
        "assigns",
        "linkageLine",
        "procLine",
        "procUsingLine",
        "fds",
        "calls",
        "sqlOps",
        "fileOps",
        "dynamics",
    }
    assert analysis["dynamics"] == []
    assert analysis["linkageLine"] is None
    assert analysis["procLine"] == 18
    assert analysis["procUsingLine"] is None
    assert analysis["fds"] == []
    assert analysis["calls"] == [{"target": "SUB", "kind": "CALL", "line": 50}]
    assert analysis["sqlOps"] == [{"table": "T", "op": "SELECT", "line": 51}]
    assert analysis["fileOps"] == [
        {"fileName": "ORD-FILE", "op": "READ", "line": 43},
        {"fileName": "ORD-FILE", "op": "READ", "line": 47},
    ]

    assigns = analysis["assigns"]
    assert assigns == [
        {"dd": "ORDMAST", "fileName": "ORD-FILE", "line": 6},
        {"dd": "RPTOUT", "fileName": "RPT-FILE", "line": 8},
        {"dd": "TMPDD", "fileName": "TMP-FILE", "line": 11},
        {"dd": "CUSTIDX", "fileName": "IDX-FILE", "line": 12},
        {"dd": "ACCTVSAM", "fileName": "VSAM-FILE", "line": 13},
        {"dd": "SYSPRT", "fileName": "PRT-FILE", "line": 14},
    ]

    paras = {p["name"]: p for p in analysis["paragraphs"]}
    assert list(paras.keys()) == [
        "0000-MAIN",
        "1000-INIT",
        "1000-INIT-EXIT",
        "2000-WORK",
    ]
    # 0000-MAIN: 1 base + 3 UNTIL (line 24, 25, 28) = 4; string literal ignored
    assert paras["0000-MAIN"]["line"] == 22
    assert paras["0000-MAIN"]["complexity"] == 4
    assert paras["0000-MAIN"]["performedBy"] == []

    # 1000-INIT: 1 base + IF + EVALUATE + 2 WHEN + AT END = 6 (END-IF/END-EVALUATE ignored)
    assert paras["1000-INIT"]["line"] == 36
    assert paras["1000-INIT"]["complexity"] == 6
    assert paras["1000-INIT"]["performedBy"] == [
        {"name": "PROCEDURE DIVISION", "line": 19},
        {"name": "0000-MAIN", "line": 23},
    ]

    # 1000-INIT-EXIT: THRU target recorded from 0000-MAIN
    assert paras["1000-INIT-EXIT"]["complexity"] == 1
    assert paras["1000-INIT-EXIT"]["performedBy"] == [
        {"name": "0000-MAIN", "line": 23},
    ]

    # 2000-WORK: 1 base + INVALID KEY + ON SIZE ERROR + ON OVERFLOW + ON EXCEPTION = 5
    assert paras["2000-WORK"]["complexity"] == 5
    assert paras["2000-WORK"]["performedBy"] == [
        {"name": "MAIN-SEC", "line": 21},
        {"name": "0000-MAIN", "line": 24},
    ]


def test_jcl_analysis_and_other_language_analysis(
    repo: Path, live_server: serve.MapServer
) -> None:
    jcl = "\n".join(
        [
            "//NIGHTLY  JOB (ACCT),'NIGHTLY',CLASS=A",
            "//* COMMENTED DD DSN=SHOULD.NOT.APPEAR",
            "//JOBLIB   DD  DSN=PROD.LOADLIB,DISP=SHR",
            "//STEP010  EXEC PGM=ORDMAIN,PARM='RUN'",
            "//STEPLIB  DD  DSN=PROD.STEPLIB,DISP=SHR",
            "//ORDMAST  DD  DSN=PROD.ORDERS.MASTER,DISP=SHR",
            "//RPTOUT   DD  DISP=(NEW,CATLG),",
            "//             UNIT=SYSDA,",
            "//             DSNAME='PROD.ORDERS.RPT(+1)'",
            "//         DD  DSN=PROD.CONCAT.EXTRA,DISP=SHR",
            "//SYSOUT   DD  SYSOUT=*",
            "//SYSIN    DD  *",
            "INLINE DATA LINE",
            "/*",
            "//STEP020  EXEC PROC=UTILPROC",
            "//PROCIN   DD  DSN=PROD.PROC.INPUT,DISP=SHR",
            "//STEP1.CUSTDD DD DSN=PROD.CUST.OVERRIDE,DISP=SHR",
            "//STEP1.SYSOUT DD SYSOUT=*",
            "//STEP030  EXEC PGM=ORDCALC",
            "//PENDING  DD  DISP=SHR",
            "//NEXTSTEP EXEC PGM=IEFBR14",
            "//FINAL    DD  DISP=SHR",
            "NON-JCL LINE BREAKS CONTINUATION",
        ]
    )
    (repo / "jcl" / "NIGHTLY.jcl").write_text(jcl + "\n", encoding="utf-8")
    st, data, _ = _get(live_server, "/api/source?path=jcl/NIGHTLY.jcl")
    assert st == 200 and isinstance(data, dict)
    assert data["analysis"] == {
        "dds": [
            {
                "step": "STEP010",
                "pgm": "ORDMAIN",
                "dd": "ORDMAST",
                "dsn": "PROD.ORDERS.MASTER",
                "line": 6,
            },
            {
                "step": "STEP010",
                "pgm": "ORDMAIN",
                "dd": "RPTOUT",
                "dsn": "PROD.ORDERS.RPT(+1)",
                "line": 7,
            },
            {
                "step": "STEP020",
                "pgm": "",
                "dd": "PROCIN",
                "dsn": "PROD.PROC.INPUT",
                "line": 16,
            },
            {
                "step": "STEP020",
                "pgm": "",
                "dd": "CUSTDD",
                "dsn": "PROD.CUST.OVERRIDE",
                "line": 17,
            },
        ],
        "steps": [
            {
                "step": "STEP010",
                "pgm": "ORDMAIN",
                "proc": "",
                "line": 4,
                "dds": [
                    {
                        "dd": "ORDMAST",
                        "dsn": "PROD.ORDERS.MASTER",
                        "disp": "SHR",
                        "mode": "read",
                        "line": 6,
                    },
                    {
                        "dd": "RPTOUT",
                        "dsn": "PROD.ORDERS.RPT(+1)",
                        "disp": "(NEW,CATLG)",
                        "mode": "write",
                        "line": 7,
                    },
                ],
            },
            {
                "step": "STEP020",
                "pgm": "",
                "proc": "UTILPROC",
                "line": 15,
                "dds": [
                    {
                        "dd": "PROCIN",
                        "dsn": "PROD.PROC.INPUT",
                        "disp": "SHR",
                        "mode": "read",
                        "line": 16,
                    },
                    {
                        "dd": "CUSTDD",
                        "dsn": "PROD.CUST.OVERRIDE",
                        "disp": "SHR",
                        "mode": "read",
                        "line": 17,
                    },
                ],
            },
            {
                "step": "STEP030",
                "pgm": "ORDCALC",
                "proc": "",
                "line": 19,
                "dds": [
                    {
                        "dd": "PENDING",
                        "dsn": "",
                        "disp": "SHR",
                        "mode": "read",
                        "line": 20,
                    }
                ],
            },
            {
                "step": "NEXTSTEP",
                "pgm": "IEFBR14",
                "proc": "",
                "line": 21,
                "dds": [
                    {
                        "dd": "FINAL",
                        "dsn": "",
                        "disp": "SHR",
                        "mode": "read",
                        "line": 22,
                    }
                ],
            },
        ],
        "dynamics": [],
    }

    # Non-COBOL / non-JCL returns empty analysis dict
    (repo / "notes.txt").write_text("hello world\n", encoding="utf-8")
    st2, data2, _ = _get(live_server, "/api/source?path=notes.txt")
    assert st2 == 200 and isinstance(data2, dict)
    assert data2["analysis"] == {}


# ---- Workspace-wide grep (GET /api/source/grep) ----


def test_workspace_grep_literal_regex_case_filters_and_ebcdic(
    repo: Path, live_server: serve.MapServer
) -> None:
    # Literal case-insensitive search across live repo
    qs = urllib.parse.urlencode({"q": "ordcalc"})
    st, data, hdrs = _get(live_server, f"/api/source/grep?{qs}")
    assert st == 200 and isinstance(data, dict)
    assert hdrs.get("cache-control") == "no-store"
    assert data["query"] == "ordcalc"
    assert data["caseSensitive"] is False
    assert data["regex"] is False
    assert data["truncated"] is False
    assert data["filesScanned"] >= 5
    paths = [r["path"] for r in data["results"]]
    assert "cbl/ORDMAIN.cbl" in paths
    assert "cbl/ORDCALC.cbl" in paths
    assert data["filesMatched"] == len(data["results"])
    assert data["totalMatches"] >= 2

    # Case-sensitive search distinguishes case
    qs_cs = urllib.parse.urlencode({"q": "ordcalc", "case": "1"})
    st_cs, data_cs, _ = _get(live_server, f"/api/source/grep?{qs_cs}")
    assert st_cs == 200 and isinstance(data_cs, dict)
    assert data_cs["caseSensitive"] is True
    assert data_cs["totalMatches"] == 0

    # Regex search
    qs_re = urllib.parse.urlencode({"q": r"STEP0[12]0", "regex": "1"})
    st_re, data_re, _ = _get(live_server, f"/api/source/grep?{qs_re}")
    assert st_re == 200 and isinstance(data_re, dict)
    assert data_re["regex"] is True
    assert all(r["language"] == "JCL" for r in data_re["results"])
    assert data_re["totalMatches"] >= 3

    # Language filter (by language and by kind)
    qs_lang = urllib.parse.urlencode({"q": "ORD", "lang": "JCL"})
    st_l, data_l, _ = _get(live_server, f"/api/source/grep?{qs_lang}")
    assert st_l == 200 and isinstance(data_l, dict)
    assert data_l["lang"] == "JCL"
    assert data_l["results"]
    assert all(r["language"] == "JCL" for r in data_l["results"])

    qs_kind = urllib.parse.urlencode({"q": "ORD", "lang": "copybook"})
    st_k, data_k, _ = _get(live_server, f"/api/source/grep?{qs_kind}")
    assert st_k == 200 and isinstance(data_k, dict)
    assert [r["path"] for r in data_k["results"]] == ["cpy/ORDREC.cpy"]


def test_workspace_grep_domain_filtering_caps_snippets_and_security(
    tmp_path: Path,
) -> None:
    (tmp_path / "cbl").mkdir()
    (tmp_path / "asm").mkdir()
    (tmp_path / "out").mkdir()

    # Long line (> 240 chars) with match near start and match past 240 chars
    long_line = ("A" * 20) + "NEEDLE" + ("B" * 260) + "NEEDLE" + ("C" * 50)
    (tmp_path / "cbl" / "LONG.cbl").write_text(long_line + "\n", encoding="utf-8")

    # Many matches in one file (> 25 per-file cap)
    (tmp_path / "cbl" / "MANY.cbl").write_text(
        "\n".join(f"       MOVE NEEDLE TO WS-{i:03d}." for i in range(40)) + "\n",
        encoding="utf-8",
    )

    # EBCDIC file in another domain/language
    ebcdic_src = "MYMOD    CSECT\n         DC C'NEEDLE'\n"
    (tmp_path / "asm" / "MOD1.asm").write_bytes(
        ebcdic_src.replace("\n", "\x85").encode("cp037")
    )

    # Forbidden secret, excluded dir file, binary file, missing file
    (tmp_path / ".env").write_text("SECRET=NEEDLE\n", encoding="utf-8")
    (tmp_path / "out" / "graph.json").write_text('{"x":"NEEDLE"}', encoding="utf-8")
    (tmp_path / "cbl" / "BIN.cbl").write_bytes(b"\x00\x01NEEDLE\x00\x02")

    graph: dict[str, Any] = {
        "nodes": [
            {"id": "area.billing", "parent": None, "label": "Billing"},
            {"id": "area.billing.core", "parent": "area.billing", "label": "Core"},
            {"id": "area.asm", "parent": None, "label": "Assembler"},
            {"id": "broken", "parent": "nonexistent_parent", "label": "Broken"},
            "not-a-dict",
        ],
        "files": [
            "not-a-dict",
            {"p": ""},
            {
                "p": "cbl/LONG.cbl",
                "name": "LONG",
                "l": "COBOL",
                "kind": "program",
                "n": "area.billing.core",
            },
            # Duplicate entry should be deduplicated
            {
                "p": "cbl/LONG.cbl",
                "name": "LONG",
                "l": "COBOL",
                "kind": "program",
                "n": "area.billing.core",
            },
            {
                "p": "cbl/MANY.cbl",
                "name": "MANY",
                "l": "COBOL",
                "kind": "program",
                "n": "area.billing.core",
            },
            {
                "p": "asm/MOD1.asm",
                "name": "MOD1",
                "l": "assembler",
                "kind": "program",
                "n": "area.asm",
            },
            {"p": ".env", "name": ".env", "l": "text", "kind": "file", "n": "area.asm"},
            {
                "p": "out/graph.json",
                "name": "graph",
                "l": "text",
                "kind": "file",
                "n": "area.asm",
            },
            {
                "p": "cbl/BIN.cbl",
                "name": "BIN",
                "l": "COBOL",
                "kind": "program",
                "n": "area.billing",
            },
            {
                "p": "cbl/MISSING.cbl",
                "name": "MISSING",
                "l": "COBOL",
                "kind": "program",
                "n": "area.billing",
            },
            {
                "p": "cbl/NOOWNER.cbl",
                "name": "NOOWNER",
                "l": "COBOL",
                "kind": "program",
                "n": "",
            },
        ],
    }

    # Full search skips .env, out/graph.json, binary, missing; decodes EBCDIC; caps MANY at 25
    res = source_extra.grep_workspace_sources(
        tmp_path, graph, "NEEDLE", exclude_dirs=(tmp_path / "out",)
    )
    by_path = {r["path"]: r for r in res["results"]}
    assert set(by_path.keys()) == {"cbl/LONG.cbl", "cbl/MANY.cbl", "asm/MOD1.asm"}
    assert res["filesScanned"] == 3
    assert res["truncated"] is True
    assert len(by_path["cbl/MANY.cbl"]["matches"]) == source_extra.MAX_MATCHES_PER_FILE
    assert (
        by_path["cbl/MANY.cbl"]["totalInFile"] == source_extra.MAX_MATCHES_PER_FILE + 1
    )

    # Verify snippet trimming & adjusted [start, end] offsets on LONG.cbl
    long_matches = by_path["cbl/LONG.cbl"]["matches"]
    assert len(long_matches) == 2
    for m in long_matches:
        assert len(m["text"]) <= source_extra.MAX_SNIPPET_CHARS
        assert m["text"][m["start"] : m["end"]] == "NEEDLE"

    # Domain filter by parent label ("Billing") matches child node files
    res_dom = source_extra.grep_workspace_sources(
        tmp_path, graph, "NEEDLE", domain="Billing", exclude_dirs=(tmp_path / "out",)
    )
    assert [r["path"] for r in res_dom["results"]] == ["cbl/LONG.cbl", "cbl/MANY.cbl"]

    # Language alias ("HLASM") matches "assembler"
    res_asm = source_extra.grep_workspace_sources(
        tmp_path, graph, "NEEDLE", lang="HLASM", exclude_dirs=(tmp_path / "out",)
    )
    assert [r["path"] for r in res_asm["results"]] == ["asm/MOD1.asm"]

    # Global limit stops early and marks truncated
    res_lim = source_extra.grep_workspace_sources(
        tmp_path, graph, "NEEDLE", limit=3, exclude_dirs=(tmp_path / "out",)
    )
    assert res_lim["totalMatches"] == 3
    assert res_lim["truncated"] is True

    # file_limit stops scanning after 1 file and marks truncated
    res_flim = source_extra.grep_workspace_sources(
        tmp_path, graph, "NEEDLE", file_limit=1, exclude_dirs=(tmp_path / "out",)
    )
    assert res_flim["filesScanned"] == 1
    assert res_flim["truncated"] is True

    # Zero-length regex guard does not infinite-loop
    res_zl = source_extra.grep_workspace_sources(
        tmp_path, graph, "^", use_regex=True, lang="HLASM", limit=5
    )
    assert res_zl["totalMatches"] == 2


def test_workspace_grep_language_alias_normalization_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "asm").mkdir()
    (tmp_path / "pl1").mkdir()
    (tmp_path / "asm" / "A1.asm").write_text("M1 CSECT\n DC C'TOK'\n", encoding="utf-8")
    (tmp_path / "pl1" / "P1.pli").write_text(
        "P1: PROC;\n /* TOK */\n", encoding="utf-8"
    )
    graph: dict[str, Any] = {
        "files": [
            {"p": "asm/A1.asm", "name": "A1", "l": "HLASM", "kind": "program"},
            {"p": "pl1/P1.pli", "name": "P1", "l": "PL1", "kind": "program"},
        ]
    }

    # Graph stores alias labels ("HLASM", "PL1"); filtering by canonical or alias works
    for q_lang in ("HLASM", "assembler", "asm"):
        res = source_extra.grep_workspace_sources(tmp_path, graph, "TOK", lang=q_lang)
        assert [r["path"] for r in res["results"]] == ["asm/A1.asm"]
    for q_lang in ("PL1", "PL/I"):
        res = source_extra.grep_workspace_sources(tmp_path, graph, "TOK", lang=q_lang)
        assert [r["path"] for r in res["results"]] == ["pl1/P1.pli"]

    # Zero timeout stops immediately before scanning any file
    res_zero = source_extra.grep_workspace_sources(
        tmp_path, graph, "TOK", timeout_s=0.0
    )
    assert res_zero["truncated"] is True
    assert res_zero["filesScanned"] == 0

    # Advancing monotonic clock mid-file stops _scan_file_matches cleanly
    ticks = iter([10.0, 10.1, 10.2, 20.0])
    monkeypatch.setattr(source_extra.time, "monotonic", lambda: next(ticks, 20.0))
    res_mid = source_extra.grep_workspace_sources(tmp_path, graph, "TOK", timeout_s=5.0)
    assert res_mid["truncated"] is True
    assert res_mid["filesScanned"] == 1


def test_workspace_grep_http_validation_and_auth(live_server: serve.MapServer) -> None:
    assert _get(live_server, "/api/source/grep?q=ORD", token=False)[0] == 403
    assert (
        _get(live_server, "/api/source/grep?q=ORD", host="evil.example:4378")[0] == 403
    )
    assert (
        _get(live_server, "/api/source/grep?q=ORD", origin="http://evil.example")[0]
        == 403
    )
    assert _get(live_server, "/api/source/grep?q=")[0] == 400
    st, data, _ = _get(live_server, "/api/source/grep?q=%5Bbad&regex=1")
    assert st == 400 and isinstance(data, dict) and data["code"] == "bad_request"
    assert _get(live_server, "/api/source/grep?q=ORD&limit=0")[0] == 400
    assert _get(live_server, "/api/source/grep?q=ORD&case=yes")[0] == 400


# ---- Per-file git diff gutter (GET /api/source/git) ----


def test_git_diff_non_git_repo_and_live_http_guards(
    live_server: serve.MapServer,
) -> None:
    # Fixture repo is not a git repo -> available: False
    st, data, hdrs = _get(live_server, "/api/source/git?path=cbl/ORDMAIN.cbl")
    assert st == 200 and isinstance(data, dict)
    assert hdrs.get("cache-control") == "no-store"
    assert data == {"available": False, "reason": "not_git_repo"}

    # Auth, host, origin guards
    assert (
        _get(live_server, "/api/source/git?path=cbl/ORDMAIN.cbl", token=False)[0] == 403
    )
    assert (
        _get(
            live_server, "/api/source/git?path=cbl/ORDMAIN.cbl", host="evil.example:1"
        )[0]
        == 403
    )
    assert (
        _get(
            live_server,
            "/api/source/git?path=cbl/ORDMAIN.cbl",
            origin="http://evil.example",
        )[0]
        == 403
    )

    # Forbidden & bad paths
    assert _get(live_server, "/api/source/git?path=.git/config")[0] == 403
    assert _get(live_server, "/api/source/git?path=../outside")[0] == 400

    # Invalid base refs
    for bad_base in ("-n", "--ext-diff", "HEAD..main", "HEAD;id", "A" * 121):
        qs = urllib.parse.urlencode({"path": "cbl/ORDMAIN.cbl", "base": bad_base})
        st_b, data_b, _ = _get(live_server, f"/api/source/git?{qs}")
        assert (
            st_b == 400 and isinstance(data_b, dict) and data_b["code"] == "bad_request"
        )


def test_git_diff_real_repo_clean_modified_added_deleted_untracked_and_base(
    repo: Path,
) -> None:
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    target = repo / "cbl" / "DEMO.cbl"
    target.write_text(
        "LINE-1\nLINE-2\nLINE-3\nLINE-4\nLINE-5\nLINE-6\n", encoding="utf-8"
    )
    _git(repo, "add", ".")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "initial")

    # 1. Clean tracked file
    clean = source_extra.read_source_git_diff(repo, "cbl/DEMO.cbl")
    assert clean == {
        "available": True,
        "path": "cbl/DEMO.cbl",
        "base": "HEAD",
        "status": "clean",
        "added": [],
        "modified": [],
        "deletedAfter": [],
        "hunks": [],
    }

    # 2. Modified file: delete line 1, modify line 3 (now 2), delete line 5, add 2 lines at end
    target.write_text(
        "LINE-2\nLINE-3-MOD\nLINE-4\nLINE-6\nLINE-7-ADD\nLINE-8-ADD\n",
        encoding="utf-8",
    )
    diff = source_extra.read_source_git_diff(repo, "cbl/DEMO.cbl")
    assert diff["available"] is True
    assert diff["status"] == "modified"
    assert diff["base"] == "HEAD"
    assert diff["added"] == [5, 6]
    assert diff["modified"] == [2]
    assert diff["deletedAfter"] == [0, 3]
    assert len(diff["hunks"]) == 4
    assert diff["hunks"][0]["newStart"] == 0
    assert diff["hunks"][0]["newCount"] == 0
    assert diff["hunks"][0]["oldLines"] == ["LINE-1"]
    assert diff["hunks"][0]["newLines"] == []
    assert diff["hunks"][1]["oldLines"] == ["LINE-3"]
    assert diff["hunks"][1]["newLines"] == ["LINE-3-MOD"]
    assert diff["hunks"][3]["newLines"] == ["LINE-7-ADD", "LINE-8-ADD"]

    # 3. Commit change and diff against HEAD~1
    _git(repo, "add", "cbl/DEMO.cbl")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "edit demo")
    prev_diff = source_extra.read_source_git_diff(repo, "cbl/DEMO.cbl", base="HEAD~1")
    assert prev_diff["available"] is True
    assert prev_diff["base"] == "HEAD~1"
    assert prev_diff["status"] == "modified"
    assert prev_diff["added"] == [5, 6]
    assert prev_diff["deletedAfter"] == [0, 3]

    # 4. Unknown git base ref -> diff_failed
    bad_ref = source_extra.read_source_git_diff(
        repo, "cbl/DEMO.cbl", base="no_such_ref_xyz"
    )
    assert bad_ref == {"available": False, "reason": "diff_failed"}

    # 5. Untracked text file -> all lines marked added
    new_file = repo / "cbl" / "BRANDNEW.cbl"
    new_file.write_text("NEW-1\nNEW-2\nNEW-3\n", encoding="utf-8")
    untracked = source_extra.read_source_git_diff(repo, "cbl/BRANDNEW.cbl")
    assert untracked["available"] is True
    assert untracked["status"] == "untracked"
    assert untracked["added"] == [1, 2, 3]
    assert untracked["modified"] == []
    assert untracked["deletedAfter"] == []
    assert len(untracked["hunks"]) == 1
    assert untracked["hunks"][0]["newLines"] == ["NEW-1", "NEW-2", "NEW-3"]

    # 6. Untracked binary file handled cleanly without raising
    (repo / "cbl" / "NEWBIN.cbl").write_bytes(b"\x00\x01\x02\x03")
    untracked_bin = source_extra.read_source_git_diff(repo, "cbl/NEWBIN.cbl")
    assert untracked_bin["available"] is True
    assert untracked_bin["status"] == "untracked"
    assert untracked_bin["added"] == []
    assert untracked_bin["hunks"] == []

    # 7. Live HTTP test against the real git repo
    assert main(["build", str(repo), "--no-progress"]) == 0
    out_dir = repo / ".lucille" / "floorplan"
    state = serve.MapServer(repo, out_dir, cli=None, code_viewer=True)
    http = serve.start(state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        st, body, _ = _get(state, "/api/source/git?path=cbl/DEMO.cbl&base=HEAD~1")
        assert st == 200 and isinstance(body, dict)
        assert body["available"] is True
        assert body["status"] == "modified"
        # Excluded --out dir path is forbidden
        st_ex, _, _ = _get(state, "/api/source/git?path=.lucille/floorplan/graph.json")
        assert st_ex == 403
    finally:
        http.stopping.set()
        http.shutdown()
        http.server_close()


def test_git_diff_subdirectory_repo_and_utf8_encoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test User")
    sub = tmp_path / "apps" / "billing"
    (sub / "cbl").mkdir(parents=True)
    target = sub / "cbl" / "UTF8.cbl"
    target.write_text("      * CAF\u00c9 \u2014 \u20ac100\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "-c", "commit.gpgsign=false", "commit", "-m", "utf8 initial")

    target.write_text("      * R\u00c9SUM\u00c9 \u2013 \u20ac200\n", encoding="utf-8")
    seen_encodings: list[Any] = []
    real_run = subprocess.run

    def spy_run(*args: Any, **kwargs: Any) -> Any:
        seen_encodings.append((kwargs.get("encoding"), kwargs.get("errors")))
        return real_run(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy_run)
    diff = source_extra.read_source_git_diff(sub, "cbl/UTF8.cbl")
    assert diff["available"] is True
    assert diff["status"] == "modified"
    assert diff["path"] == "cbl/UTF8.cbl"
    assert diff["modified"] == [1]
    assert diff["hunks"][0]["oldLines"] == ["      * CAF\u00c9 \u2014 \u20ac100"]
    assert diff["hunks"][0]["newLines"] == ["      * R\u00c9SUM\u00c9 \u2013 \u20ac200"]
    assert seen_encodings and all(
        enc == "utf-8" and err == "replace" for enc, err in seen_encodings
    )

    # Untracked file inside served subdirectory also works
    (sub / "cbl" / "NEW.cbl").write_text("NEW-LINE\n", encoding="utf-8")
    untracked = source_extra.read_source_git_diff(sub, "cbl/NEW.cbl")
    assert untracked["available"] is True
    assert untracked["status"] == "untracked"
    assert untracked["added"] == [1]


def test_git_diff_edge_cases_and_subprocess_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / "a.cbl").write_text("X\n", encoding="utf-8")

    # Subprocess TimeoutExpired / OSError -> git_unavailable
    def raise_timeout(*_a: Any, **_kw: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd="git", timeout=5)

    monkeypatch.setattr(subprocess, "run", raise_timeout)
    assert source_extra.read_source_git_diff(tmp_path, "a.cbl") == {
        "available": False,
        "reason": "git_unavailable",
    }

    # rev-parse non-zero -> not_git_repo
    monkeypatch.setattr(
        source_extra,
        "_run_git",
        lambda _repo, args: subprocess.CompletedProcess(
            args, returncode=128, stdout="", stderr="fatal"
        ),
    )
    assert source_extra.read_source_git_diff(tmp_path, "a.cbl") == {
        "available": False,
        "reason": "not_git_repo",
    }

    # status failure / None and diff None
    calls = {"n": 0}

    def scripted_status_none(_repo: Path, args: list[str]) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            return subprocess.CompletedProcess(args, 0, "true\n", "")
        return None

    monkeypatch.setattr(source_extra, "_run_git", scripted_status_none)
    assert source_extra.read_source_git_diff(tmp_path, "a.cbl") == {
        "available": False,
        "reason": "git_unavailable",
    }

    calls["n"] = 0

    def scripted_status_fail(_repo: Path, args: list[str]) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            return subprocess.CompletedProcess(args, 0, "true\n", "")
        return subprocess.CompletedProcess(args, 1, "", "err")

    monkeypatch.setattr(source_extra, "_run_git", scripted_status_fail)
    assert source_extra.read_source_git_diff(tmp_path, "a.cbl") == {
        "available": False,
        "reason": "not_git_repo",
    }

    calls["n"] = 0

    def scripted_diff_none(_repo: Path, args: list[str]) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            return subprocess.CompletedProcess(args, 0, "true\n", "")
        if calls["n"] == 2:
            return subprocess.CompletedProcess(args, 0, " M a.cbl\n", "")
        return None

    monkeypatch.setattr(source_extra, "_run_git", scripted_diff_none)
    assert source_extra.read_source_git_diff(tmp_path, "a.cbl") == {
        "available": False,
        "reason": "git_unavailable",
    }

    # Diff parser caps and multi-header handling
    monkeypatch.setattr(source_extra, "MAX_DIFF_HUNKS", 2)
    synthetic = "\n".join(
        [
            "diff --git a/a.cbl b/a.cbl",
            "--- a/a.cbl",
            "+++ b/a.cbl",
            "@@ malformed",
            "@@ -1 +1 @@",
            "-OLD1",
            "+NEW1",
            "\\ No newline at end of file",
            "diff --git a/b.cbl b/b.cbl",
            "@@ -2,0 +2 @@",
            "+ADD2",
            "@@ -5 +5 @@",
            "-SKIP",
            "+SKIP",
        ]
    )
    added, modified, deleted_after, hunks = source_extra._parse_unified0_diff(synthetic)
    assert len(hunks) == 2
    assert modified == [1]
    assert added == [2]
    assert deleted_after == []


def test_git_diff_uses_safe_find_executable_flags_and_404_for_missing_or_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / "sub").mkdir()
    (tmp_path / "a.cbl").write_text("X\n", encoding="utf-8")

    # Missing file and directory raise 404 not_found before touching git
    for missing in ("nope.cbl", "sub"):
        with pytest.raises(source_extra.source.SourceError) as exc_info:
            source_extra.read_source_git_diff(tmp_path, missing)
        assert exc_info.value.status == 404
        assert exc_info.value.code == "not_found"

    # find_executable returning None yields git_unavailable without running subprocess
    find_calls: list[tuple[str, list[Path]]] = []

    def fake_find_none(name: str, *, exclude: Any = ()) -> str | None:
        find_calls.append((name, list(exclude)))
        return None

    def must_not_run(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("subprocess.run should not run when git is unavailable")

    monkeypatch.setattr(source_extra, "find_executable", fake_find_none)
    monkeypatch.setattr(subprocess, "run", must_not_run)
    assert source_extra.read_source_git_diff(tmp_path, "a.cbl") == {
        "available": False,
        "reason": "git_unavailable",
    }
    assert find_calls == [("git", [tmp_path])]

    # find_executable excludes repo and _run_git passes -c core.fsmonitor=false + --no-textconv
    find_calls.clear()
    seen_cmds: list[list[str]] = []

    def fake_find_git(name: str, *, exclude: Any = ()) -> str | None:
        find_calls.append((name, list(exclude)))
        return "/usr/bin/git"

    def fake_run(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        seen_cmds.append(list(cmd))
        if "rev-parse" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "true\n", "")
        if "status" in cmd:
            return subprocess.CompletedProcess(cmd, 0, " M a.cbl\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(source_extra, "find_executable", fake_find_git)
    monkeypatch.setattr(subprocess, "run", fake_run)
    res = source_extra.read_source_git_diff(tmp_path, "a.cbl")
    assert res["available"] is True
    assert res["status"] == "clean"
    assert len(find_calls) == 3
    assert all(name == "git" and ex == [tmp_path] for name, ex in find_calls)
    assert len(seen_cmds) == 3
    for cmd in seen_cmds:
        assert cmd[:3] == ["/usr/bin/git", "-c", "core.fsmonitor=false"]
    diff_cmd = seen_cmds[2]
    assert "diff" in diff_cmd
    assert "--no-ext-diff" in diff_cmd
    assert "--no-textconv" in diff_cmd


def test_git_diff_http_missing_and_directory_return_404(
    live_server: serve.MapServer,
) -> None:
    for path in ("cbl/NO_SUCH_FILE.cbl", "cbl"):
        qs = urllib.parse.urlencode({"path": path})
        st, data, _ = _get(live_server, f"/api/source/git?{qs}")
        assert st == 404
        assert isinstance(data, dict) and data["code"] == "not_found"


# ---- Cross-file contract resolution (GET /api/source/contract) ----


def test_source_contract_call_jcl_data_copy_and_auto(tmp_path: Path) -> None:
    (tmp_path / "cbl").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "cpy").mkdir()

    # Caller program with CALL, CICS LINK, CICS XCTL, COPY, EXEC SQL INCLUDE
    (tmp_path / "cbl" / "CALLER.cbl").write_text(
        "\n".join(
            [
                "       IDENTIFICATION DIVISION.",
                "       PROGRAM-ID. CALLER.",
                "       DATA DIVISION.",
                "       WORKING-STORAGE SECTION.",
                "       COPY ORDREC.",
                "       EXEC SQL",
                "           INCLUDE DCLORD",
                "       END-EXEC.",
                "       PROCEDURE DIVISION.",
                "       0000-MAIN.",
                "           CALL 'TAXCALC' USING WS-A.",
                "           EXEC CICS LINK PROGRAM('CICSMOD') END-EXEC.",
                "           EXEC CICS XCTL PROGRAM('XCTLMOD') END-EXEC.",
                "           GOBACK.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    # Callee with PROCEDURE DIVISION USING
    (tmp_path / "cbl" / "TAXCALC.cbl").write_text(
        "\n".join(
            [
                "       IDENTIFICATION DIVISION.",
                "       PROGRAM-ID. TAXCALC.",
                "       DATA DIVISION.",
                "       LINKAGE SECTION.",
                "       01  LK-AMT PIC 9(5).",
                "       PROCEDURE DIVISION USING LK-AMT.",
                "           GOBACK.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    # Callee with LINKAGE SECTION but no PROCEDURE DIVISION USING
    (tmp_path / "cbl" / "CICSMOD.cbl").write_text(
        "\n".join(
            [
                "       IDENTIFICATION DIVISION.",
                "       PROGRAM-ID. CICSMOD.",
                "       DATA DIVISION.",
                "       LINKAGE SECTION.",
                "       01  DFHCOMMAREA PIC X(10).",
                "       PROCEDURE DIVISION.",
                "           GOBACK.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    # Callee with only PROCEDURE DIVISION
    (tmp_path / "cbl" / "XCTLMOD.cbl").write_text(
        "\n".join(
            [
                "       IDENTIFICATION DIVISION.",
                "       PROGRAM-ID. XCTLMOD.",
                "       PROCEDURE DIVISION.",
                "           GOBACK.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    # Plain text file (no COBOL markers)
    (tmp_path / "cbl" / "PLAIN.txt").write_text("PLAIN LINE 1\n", encoding="utf-8")

    # Copybooks
    (tmp_path / "cpy" / "ORDREC.cpy").write_text(
        "      * ORDER RECORD\n       01  ORD-RECORD.\n           05 ORD-ID PIC 9(5).\n",
        encoding="utf-8",
    )
    (tmp_path / "cpy" / "DCLORD.cpy").write_text(
        "      * EMPTY COPYBOOK WITHOUT 01\n", encoding="utf-8"
    )
    (tmp_path / "cpy" / "CUSTOM.txt").write_text("01  CUSTOM-REC.\n", encoding="utf-8")

    # Writer & reader COBOL programs (SQL + file ops + assigns + FDs)
    (tmp_path / "cbl" / "ORDWRT.cbl").write_text(
        "\n".join(
            [
                "       IDENTIFICATION DIVISION.",
                "       PROGRAM-ID. ORDWRT.",
                "       ENVIRONMENT DIVISION.",
                "       INPUT-OUTPUT SECTION.",
                "       FILE-CONTROL.",
                "           SELECT RPT-FILE ASSIGN TO UT-S-RPTOUT.",
                "           SELECT AUX-FILE ASSIGN TO AUXDD.",
                "       DATA DIVISION.",
                "       FILE SECTION.",
                "       FD  RPT-FILE.",
                "       01  RPT-REC PIC X(80).",
                "       FD  ONLYFD.",
                "       01  ONLY-REC PIC X(10).",
                "       PROCEDURE DIVISION.",
                "       0000-MAIN.",
                "           OPEN OUTPUT RPT-FILE.",
                "           WRITE RPT-REC.",
                "           EXEC SQL",
                "               INSERT INTO PROD.ORDERS (ID) VALUES (1)",
                "           END-EXEC.",
                "           GOBACK.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "cbl" / "ORDRDR.cbl").write_text(
        "\n".join(
            [
                "       IDENTIFICATION DIVISION.",
                "       PROGRAM-ID. ORDRDR.",
                "       ENVIRONMENT DIVISION.",
                "       INPUT-OUTPUT SECTION.",
                "       FILE-CONTROL.",
                "           SELECT RPT-FILE ASSIGN TO RPTOUT.",
                "           SELECT AUX-FILE ASSIGN TO AUXDD.",
                "       DATA DIVISION.",
                "       FILE SECTION.",
                "       FD  RPT-FILE.",
                "       01  RPT-REC PIC X(80).",
                "       FD  ONLYFD.",
                "       01  ONLY-REC PIC X(10).",
                "       PROCEDURE DIVISION.",
                "       0000-MAIN.",
                "           READ RPT-FILE AT END CONTINUE.",
                "           EXEC SQL SELECT ID FROM ORDERS END-EXEC.",
                "           GOBACK.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "cbl" / "OPENONLY.cbl").write_text(
        "\n".join(
            [
                "       IDENTIFICATION DIVISION.",
                "       PROGRAM-ID. OPENONLY.",
                "       PROCEDURE DIVISION.",
                "           OPEN INPUT LOG-FILE.",
                "           GOBACK.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # JCL files
    (tmp_path / "jcl" / "ORDJOB.jcl").write_text(
        "\n".join(
            [
                "//ORDJOB   JOB (ACCT),'ORD'",
                "//STEP010  EXEC PGM=OTHERPGM",
                "//RPTOUT   DD  DSN=PROD.OTHER.RPT,DISP=SHR",
                "//STEP020  EXEC PGM=ORDWRT",
                "//RPTOUT   DD  DSN=PROD.ORDERS.RPT(+1),DISP=(NEW,CATLG)",
                "//ONLYFD   DD  DSN=PROD.ONLY.FD,DISP=SHR",
                "//NOPGM    DD  DSN=PROD.NO.MATCH,DISP=SHR",
                "//STEP030  EXEC PROC=MYPROC",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "jcl" / "READJOB.jcl").write_text(
        "\n".join(
            [
                "//READJOB  JOB (ACCT),'READ'",
                "//STEP010  EXEC PGM=ORDRDR",
                "//RPTOUT   DD  DSN=PROD.ORDERS.RPT(0),DISP=SHR",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "jcl" / "FRAG.jcl").write_text(
        "//FRAGDD   DD  DSN=PROD.FRAG.DATA,DISP=SHR\n", encoding="utf-8"
    )

    graph: dict[str, Any] = {
        "files": [
            {
                "p": "cpy/CUSTOM.txt",
                "name": "CUSTOM",
                "l": "text",
                "kind": "copybook",
            }
        ]
    }

    # 1. CALL contract (auto + explicit, CALL + CICS_LINK + CICS_XCTL + fallbacks)
    c_call = source_extra.resolve_source_contract(
        tmp_path, graph, "cbl/CALLER.cbl", "cbl/TAXCALC.cbl"
    )
    assert c_call["kind"] == "call"
    assert c_call["target"] == "TAXCALC"
    assert c_call["title"] == "CALL 'TAXCALC' ↔ PROCEDURE DIVISION USING"
    assert c_call["left"] == {
        "path": "cbl/CALLER.cbl",
        "name": "CALLER",
        "language": "COBOL",
        "line": 11,
        "label": "CALL 'TAXCALC'",
    }
    assert c_call["right"] == {
        "path": "cbl/TAXCALC.cbl",
        "name": "TAXCALC",
        "language": "COBOL",
        "line": 6,
        "label": "PROCEDURE DIVISION USING",
    }
    assert "L11" in c_call["summary"] and "L6" in c_call["summary"]

    c_link = source_extra.resolve_source_contract(
        tmp_path, graph, "cbl/CALLER.cbl", "cbl/CICSMOD.cbl", target="CICSMOD"
    )
    assert c_link["kind"] == "call"
    assert c_link["left"]["line"] == 12
    assert c_link["left"]["label"] == "EXEC CICS LINK 'CICSMOD'"
    assert c_link["right"]["line"] == 4
    assert c_link["right"]["label"] == "LINKAGE SECTION"
    assert c_link["title"] == "EXEC CICS LINK 'CICSMOD' ↔ LINKAGE SECTION"

    c_xctl = source_extra.resolve_source_contract(
        tmp_path, graph, "cbl/CALLER.cbl", "cbl/XCTLMOD.cbl"
    )
    assert c_xctl["left"]["line"] == 13
    assert c_xctl["left"]["label"] == "EXEC CICS XCTL 'XCTLMOD'"
    assert c_xctl["right"]["line"] == 3
    assert c_xctl["right"]["label"] == "PROCEDURE DIVISION"

    c_call_fb = source_extra.resolve_source_contract(
        tmp_path, graph, "cbl/TAXCALC.cbl", "cbl/PLAIN.txt", kind="call"
    )
    assert c_call_fb["left"]["line"] == 1
    assert c_call_fb["right"]["line"] == 1

    # 2. JCL contract (DD preferred on matching step, DSN/GDG, fileName alias, FD, EXEC PGM/PROC, fragment, fallback)
    c_jcl_dd = source_extra.resolve_source_contract(
        tmp_path, graph, "jcl/ORDJOB.jcl", "cbl/ORDWRT.cbl", target="RPTOUT"
    )
    assert c_jcl_dd["kind"] == "jcl"
    assert c_jcl_dd["left"]["line"] == 5  # prefers STEP020 (PGM=ORDWRT) over STEP010
    assert c_jcl_dd["right"]["line"] == 6
    assert c_jcl_dd["title"] == "JCL DD RPTOUT ↔ ASSIGN TO RPTOUT"

    c_jcl_alias = source_extra.resolve_source_contract(
        tmp_path, graph, "jcl/ORDJOB.jcl", "cbl/ORDWRT.cbl", target="RPT-FILE"
    )
    assert c_jcl_alias["left"]["line"] == 5 and c_jcl_alias["right"]["line"] == 6

    c_jcl_fd = source_extra.resolve_source_contract(
        tmp_path, graph, "jcl/ORDJOB.jcl", "cbl/ORDWRT.cbl", target="ONLYFD"
    )
    assert c_jcl_fd["left"]["line"] == 6
    assert c_jcl_fd["right"]["line"] == 12
    assert c_jcl_fd["right"]["label"] == "FD ONLYFD"

    c_jcl_nomatch_dd = source_extra.resolve_source_contract(
        tmp_path, graph, "jcl/ORDJOB.jcl", "cbl/ORDWRT.cbl", target="NOPGM"
    )
    assert c_jcl_nomatch_dd["left"]["line"] == 7
    assert c_jcl_nomatch_dd["right"]["line"] == 14
    assert c_jcl_nomatch_dd["right"]["label"] == "PROCEDURE DIVISION"

    c_jcl_step = source_extra.resolve_source_contract(
        tmp_path, graph, "jcl/ORDJOB.jcl", "cbl/ORDWRT.cbl"
    )
    assert c_jcl_step["kind"] == "jcl"
    assert c_jcl_step["left"]["line"] == 4
    assert c_jcl_step["left"]["label"] == "EXEC PGM=ORDWRT"
    assert c_jcl_step["right"]["line"] == 14
    assert c_jcl_step["title"] == "EXEC PGM=ORDWRT ↔ PROCEDURE DIVISION"

    c_jcl_proc = source_extra.resolve_source_contract(
        tmp_path, graph, "jcl/ORDJOB.jcl", "cbl/PLAIN.txt", target="MYPROC"
    )
    assert c_jcl_proc["left"]["line"] == 8
    assert c_jcl_proc["left"]["label"] == "EXEC PROC=MYPROC"
    assert c_jcl_proc["right"]["line"] == 1

    c_jcl_frag = source_extra.resolve_source_contract(
        tmp_path, graph, "jcl/FRAG.jcl", "cbl/PLAIN.txt", target="FRAGDD"
    )
    assert c_jcl_frag["left"]["line"] == 1
    assert c_jcl_frag["right"]["line"] == 1

    c_jcl_fallback_dd = source_extra.resolve_source_contract(
        tmp_path, graph, "jcl/ORDJOB.jcl", "cbl/ORDRDR.cbl", target="RPTOUT"
    )
    # Neither STEP010 nor STEP020 executes ORDRDR -> falls back to first matching RPTOUT
    assert c_jcl_fallback_dd["left"]["line"] == 3
    assert c_jcl_fallback_dd["right"]["line"] == 6

    c_jcl_nostep = source_extra.resolve_source_contract(
        tmp_path, graph, "jcl/FRAG.jcl", "cbl/PLAIN.txt"
    )
    assert c_jcl_nostep["left"]["line"] == 1
    assert c_jcl_nostep["title"] == "EXEC PGM=PLAIN ↔ PLAIN"

    # 3. DATA contract (SQL INSERT<->SELECT, FD->01 WRITE<->READ, auto non-stem, empty target, JCL<->JCL, fallbacks)
    c_sql = source_extra.resolve_source_contract(
        tmp_path, graph, "cbl/ORDWRT.cbl", "cbl/ORDRDR.cbl", target="ORDERS"
    )
    assert c_sql["kind"] == "data"
    assert c_sql["title"] == "ORDERS: INSERT ↔ SELECT"
    assert c_sql["left"]["line"] == 18
    assert c_sql["right"]["line"] == 17

    c_file = source_extra.resolve_source_contract(
        tmp_path, graph, "cbl/ORDWRT.cbl", "cbl/ORDRDR.cbl", target="RPTOUT"
    )
    assert c_file["kind"] == "data"
    assert c_file["title"] == "RPTOUT: WRITE ↔ READ"
    assert c_file["left"]["line"] == 17  # WRITE RPT-REC expanded via FD RPT-FILE
    assert c_file["right"]["line"] == 16  # READ RPT-FILE

    c_data_nonstem = source_extra.resolve_source_contract(
        tmp_path, graph, "cbl/ORDWRT.cbl", "cbl/ORDRDR.cbl", target="PROD.EXT.DSN"
    )
    assert c_data_nonstem["kind"] == "data"
    assert c_data_nonstem["left"]["line"] == 1 and c_data_nonstem["right"]["line"] == 1

    c_data_inferred_tbl = source_extra.resolve_source_contract(
        tmp_path, graph, "cbl/ORDWRT.cbl", "cbl/ORDRDR.cbl", kind="data"
    )
    assert c_data_inferred_tbl["target"] == "PROD.ORDERS"
    assert c_data_inferred_tbl["left"]["line"] == 18
    assert c_data_inferred_tbl["right"]["line"] == 17

    c_data_assign_fb = source_extra.resolve_source_contract(
        tmp_path, graph, "cbl/ORDWRT.cbl", "cbl/ORDRDR.cbl", kind="data", target="AUXDD"
    )
    assert c_data_assign_fb["left"]["line"] == 7
    assert c_data_assign_fb["right"]["line"] == 7
    assert c_data_assign_fb["title"] == "AUXDD: ASSIGN ↔ ASSIGN"

    c_data_fd_fb = source_extra.resolve_source_contract(
        tmp_path,
        graph,
        "cbl/ORDWRT.cbl",
        "cbl/ORDRDR.cbl",
        kind="data",
        target="ONLYFD",
    )
    assert c_data_fd_fb["left"]["line"] == 12
    assert c_data_fd_fb["title"] == "ONLYFD: FD ↔ FD"

    c_data_open_fb = source_extra.resolve_source_contract(
        tmp_path,
        graph,
        "cbl/OPENONLY.cbl",
        "cbl/ORDRDR.cbl",
        kind="data",
        target="LOG-FILE",
    )
    assert c_data_open_fb["left"]["line"] == 4
    assert c_data_open_fb["title"] == "LOG-FILE: OPEN ↔ READ"

    c_data_sql_read_fb = source_extra.resolve_source_contract(
        tmp_path,
        graph,
        "cbl/ORDRDR.cbl",
        "cbl/ORDWRT.cbl",
        kind="data",
        target="ORDERS",
    )
    assert c_data_sql_read_fb["left"]["line"] == 17
    assert c_data_sql_read_fb["right"]["line"] == 18
    assert c_data_sql_read_fb["title"] == "ORDERS: SELECT ↔ INSERT"

    c_data_jcl = source_extra.resolve_source_contract(
        tmp_path,
        graph,
        "jcl/ORDJOB.jcl",
        "jcl/READJOB.jcl",
        target="PROD.ORDERS.RPT",
    )
    assert c_data_jcl["kind"] == "data"
    assert c_data_jcl["left"]["line"] == 5
    assert c_data_jcl["right"]["line"] == 3
    assert c_data_jcl["title"] == "PROD.ORDERS.RPT: WRITE ↔ READ"

    c_data_jcl_dd_fb = source_extra.resolve_source_contract(
        tmp_path,
        graph,
        "jcl/FRAG.jcl",
        "jcl/FRAG.jcl",
        kind="data",
        target="PROD.FRAG.DATA",
    )
    assert c_data_jcl_dd_fb["left"]["line"] == 1
    assert c_data_jcl_dd_fb["title"] == "PROD.FRAG.DATA: DD ↔ DD"

    c_data_shared_dd = source_extra.resolve_source_contract(
        tmp_path, graph, "cbl/OPENONLY.cbl", "cbl/PLAIN.txt", kind="data"
    )
    assert c_data_shared_dd["target"] == "DATA"

    # Shared DD inference when no SQL tables exist
    (tmp_path / "cbl" / "DD1.cbl").write_text(
        "       ENVIRONMENT DIVISION.\n       FILE-CONTROL.\n"
        "           SELECT F1 ASSIGN TO SHAREDD.\n",
        encoding="utf-8",
    )
    (tmp_path / "cbl" / "DD2.cbl").write_text(
        "       ENVIRONMENT DIVISION.\n       FILE-CONTROL.\n"
        "           SELECT F2 ASSIGN TO SHAREDD.\n",
        encoding="utf-8",
    )
    c_shared_dd = source_extra.resolve_source_contract(
        tmp_path, graph, "cbl/DD1.cbl", "cbl/DD2.cbl", kind="data"
    )
    assert c_shared_dd["target"] == "SHAREDD"
    assert c_shared_dd["left"]["line"] == 3 and c_shared_dd["right"]["line"] == 3

    # 4. COPY contract (COPY, multi-line EXEC SQL INCLUDE, graph copybook kind, fallback)
    c_copy = source_extra.resolve_source_contract(
        tmp_path, graph, "cbl/CALLER.cbl", "cpy/ORDREC.cpy"
    )
    assert c_copy["kind"] == "copy"
    assert c_copy["target"] == "ORDREC"
    assert c_copy["left"]["line"] == 5
    assert c_copy["left"]["label"] == "COPY ORDREC"
    assert c_copy["right"]["line"] == 2
    assert c_copy["right"]["label"] == "01 ORD-RECORD"
    assert c_copy["title"] == "COPY ORDREC ↔ ORDREC"

    c_inc = source_extra.resolve_source_contract(
        tmp_path, graph, "cbl/CALLER.cbl", "cpy/DCLORD.cpy"
    )
    assert c_inc["kind"] == "copy"
    assert c_inc["left"]["line"] == 7
    assert c_inc["left"]["label"] == "EXEC SQL INCLUDE DCLORD"
    assert c_inc["right"]["line"] == 1

    c_graph_cpy = source_extra.resolve_source_contract(
        tmp_path, graph, "cbl/PLAIN.txt", "cpy/CUSTOM.txt"
    )
    assert c_graph_cpy["kind"] == "copy"
    assert c_graph_cpy["left"]["line"] == 1
    assert c_graph_cpy["right"]["line"] == 1
    assert c_graph_cpy["right"]["label"] == "01 CUSTOM-REC"


def test_source_contract_http_live_and_security(
    repo: Path, live_server: serve.MapServer
) -> None:
    # Live call contract between fixture repo programs
    qs = urllib.parse.urlencode(
        {"left": "cbl/ORDMAIN.cbl", "right": "cbl/ORDCALC.cbl", "kind": "auto"}
    )
    st, data, hdrs = _get(live_server, f"/api/source/contract?{qs}")
    assert st == 200 and isinstance(data, dict)
    assert hdrs.get("cache-control") == "no-store"
    assert data["kind"] == "call"
    assert data["left"]["path"] == "cbl/ORDMAIN.cbl"
    assert data["right"]["path"] == "cbl/ORDCALC.cbl"
    assert data["left"]["line"] >= 1
    assert data["right"]["line"] >= 1
    assert "title" in data and "summary" in data and "target" in data

    # Live copy contract
    qs_cpy = urllib.parse.urlencode(
        {"left": "cbl/ORDMAIN.cbl", "right": "cpy/ORDREC.cpy"}
    )
    st_c, data_c, _ = _get(live_server, f"/api/source/contract?{qs_cpy}")
    assert st_c == 200 and isinstance(data_c, dict)
    assert data_c["kind"] == "copy"
    assert data_c["left"]["line"] >= 1
    assert data_c["right"]["line"] >= 1

    # Auth, host, origin guards
    assert _get(live_server, f"/api/source/contract?{qs}", token=False)[0] == 403
    assert (
        _get(live_server, f"/api/source/contract?{qs}", host="evil.example:4378")[0]
        == 403
    )
    assert (
        _get(live_server, f"/api/source/contract?{qs}", origin="http://evil.example")[0]
        == 403
    )

    # Validation errors -> 400
    for bad_qs in (
        "right=cbl/ORDCALC.cbl",
        "left=cbl/ORDMAIN.cbl",
        "left=cbl/ORDMAIN.cbl&right=cbl/ORDCALC.cbl&kind=invalid",
        "left=../outside.cbl&right=cbl/ORDCALC.cbl",
        "left=cbl/ORDMAIN.cbl&right=../outside.cbl",
    ):
        st_b, data_b, _ = _get(live_server, f"/api/source/contract?{bad_qs}")
        assert (
            st_b == 400 and isinstance(data_b, dict) and data_b["code"] == "bad_request"
        )

    # Secret / excluded dir -> 403
    (repo / ".env").write_text("SECRET=1\n", encoding="utf-8")
    assert (
        _get(
            live_server,
            "/api/source/contract?left=.env&right=cbl/ORDCALC.cbl",
        )[0]
        == 403
    )
    assert (
        _get(
            live_server,
            "/api/source/contract?left=cbl/ORDMAIN.cbl&right=.lucille/floorplan/graph.json",
        )[0]
        == 403
    )

    # Missing file -> 404
    assert (
        _get(
            live_server,
            "/api/source/contract?left=cbl/MISSING.cbl&right=cbl/ORDCALC.cbl",
        )[0]
        == 404
    )

    # Binary file -> 415
    (repo / "cbl" / "BIN.dat").write_bytes(b"\x00\x01\x02\x03")
    st_bin, data_bin, _ = _get(
        live_server,
        "/api/source/contract?left=cbl/ORDMAIN.cbl&right=cbl/BIN.dat",
    )
    assert (
        st_bin == 415
        and isinstance(data_bin, dict)
        and data_bin["code"] == "binary_file"
    )


def test_source_symbols_http_multi_language_and_ebcdic(
    repo: Path, live_server: serve.MapServer
) -> None:
    (repo / "pli").mkdir(exist_ok=True)
    (repo / "asm").mkdir(exist_ok=True)
    (repo / "ddl").mkdir(exist_ok=True)
    (repo / "bms").mkdir(exist_ok=True)
    (repo / "ims").mkdir(exist_ok=True)
    (repo / "csd").mkdir(exist_ok=True)
    (repo / "rexx").mkdir(exist_ok=True)

    (repo / "jcl" / "SYMTEST.jcl").write_text(
        "//SYMTEST  JOB (1),'SYM'\n"
        "//         SET ENV='PROD'\n"
        "//STEP1    EXEC PGM=ORDMAIN,COND=(0,NE)\n"
        "//ORDMAST  DD  DSN=PROD.ORDERS.MASTER,DISP=SHR\n",
        encoding="utf-8",
    )
    (repo / "pli" / "CALCPLI.pli").write_text(
        "CALCPLI: PROC(X) OPTIONS(MAIN);\n"
        "  DCL X FIXED DEC(9,2) INIT(0);\n"
        "END CALCPLI;\n",
        encoding="utf-8",
    )
    # EBCDIC HLASM source file to verify source_io decoding + symbol extraction
    asm_text = "EBCDMOD  CSECT\nR13      EQU   13\nSAVE18   DS    18F\n         END\n"
    (repo / "asm" / "EBCDMOD.asm").write_bytes(
        asm_text.replace("\n", "\x85").encode("cp037")
    )
    (repo / "ddl" / "CUST.sql").write_text(
        "CREATE TABLE PROD.CUSTOMERS (\n"
        "  CUST_ID CHAR(10) NOT NULL PRIMARY KEY,\n"
        "  CREDIT_LMT DECIMAL(11,2) DEFAULT 0\n"
        ");\n",
        encoding="utf-8",
    )
    (repo / "bms" / "CUSTMAP.bms").write_text(
        "CUSTSET  DFHMSD MODE=INOUT,LANG=COBOL\n"
        "CUSTM1   DFHMDI SIZE=(24,80),LINE=1,COLUMN=1\n"
        "CUSTFLD  DFHMDF POS=(3,10),LENGTH=10,ATTRB=(UNPROT,IC)\n"
        "         DFHMSD TYPE=FINAL\n",
        encoding="utf-8",
    )
    (repo / "ims" / "CUSTPSB.psb").write_text(
        "CUSTPCB  PCB   TYPE=DB,DBDNAME=CUSTDBD,PROCOPT=A\n"
        "         SENSEG NAME=CUSTSEG,PARENT=0\n"
        "         PSBGEN LANG=COBOL,PSBNAME=CUSTPSB\n",
        encoding="utf-8",
    )
    (repo / "csd" / "CUST.csd").write_text(
        "DEFINE TRANSACTION(CST1) GROUP(CSTGRP) PROGRAM(CUSTPGM)\n",
        encoding="utf-8",
    )
    (repo / "rexx" / "DRIVER.rexx").write_text(
        "/* REXX */\nrc_code = 0\nRUN_STEP: PROCEDURE EXPOSE rc_code\n  RETURN rc_code\n",
        encoding="utf-8",
    )

    cases = [
        ("jcl/SYMTEST.jcl", "STEP1", "jcl_step"),
        ("jcl/SYMTEST.jcl", "&ENV", "jcl_symbolic"),
        ("pli/CALCPLI.pli", "CALCPLI", "pli_proc"),
        ("pli/CALCPLI.pli", "X", "pli_var"),
        ("asm/EBCDMOD.asm", "SAVE18", "asm_label"),
        ("asm/EBCDMOD.asm", "R13", "asm_equ"),
        ("ddl/CUST.sql", "CUSTOMERS", "sql_table"),
        ("ddl/CUST.sql", "CUST_ID", "sql_column"),
        ("bms/CUSTMAP.bms", "CUSTFLD", "bms_field"),
        ("ims/CUSTPSB.psb", "CUSTPCB", "ims_pcb"),
        ("csd/CUST.csd", "CST1", "csd_define"),
        ("rexx/DRIVER.rexx", "RUN_STEP", "rexx_proc"),
    ]
    for rel_path, expected_sym, expected_kind in cases:
        qs = urllib.parse.urlencode({"path": rel_path})
        st, payload, hdrs = _get(live_server, f"/api/source/symbols?{qs}")
        assert st == 200 and isinstance(payload, dict), f"failed on {rel_path}"
        assert hdrs.get("cache-control") == "no-store"
        assert payload["path"] == rel_path
        assert payload["count"] == len(payload["symbols"])
        assert expected_sym in payload["symbols"]
        sym = payload["symbols"][expected_sym]
        assert sym["kind"] == expected_kind
        assert sym["source"] == rel_path
