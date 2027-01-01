"""Tests for ``lucille.workspace.pr_impact`` (PR change-risk & CI gate)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.pr_impact import (
    RISK_LEVELS,
    PrImpactError,
    analyze_pr_impact,
    format_json,
    format_markdown,
    format_text,
    main,
)
from lucille.workspace.pr_impact import analyzer as analyzer_mod

GIT = shutil.which("git")
NEEDS_GIT = pytest.mark.skipif(GIT is None, reason="git not on PATH")


def _git(repo: Path, *args: str) -> str:
    assert GIT is not None
    done = subprocess.run(
        [
            GIT,
            "-c",
            "core.fsmonitor=false",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=Test User",
            "-c",
            "user.email=test@example.com",
            *args,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return done.stdout


def _init_git_repo(repo: Path) -> None:
    _git(repo, "init")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")


_COPYBOOK_V1 = """\
       01 CUST-REC.
          05 CUST-ID        PIC 9(6).
          05 CUST-AMT       PIC 9(5)V99.
          05 CUST-STATUS    PIC X(1).
"""

_COPYBOOK_V2 = """\
       01 CUST-REC.
          05 CUST-ID        PIC 9(8).
          05 CUST-AMT       PIC 9(7)V99.
          05 CUST-STATUS    PIC X(1).
"""

_PROG1_V1 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY CUSTREC.
       01 WS-FEE            PIC 9(5)V99 VALUE 0.
       01 WS-ERR            PIC X(30) VALUE SPACES.
       01 WS-FLAG           PIC X(1) VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF CUST-AMT > 1000
               MOVE 'AMOUNT EXCEEDS LIMIT' TO WS-ERR
           END-IF
           IF CUST-STATUS = 'X'
               MOVE 'ACCOUNT CLOSED' TO WS-ERR
           END-IF
           COMPUTE WS-FEE = CUST-AMT * 5 / 100
           EXEC SQL
               SELECT CUST_ID INTO :CUST-ID FROM ACCOUNTS
               WHERE CUST_ID = :CUST-ID
           END-EXEC
           EXEC CICS SEND MAP('CUSTM1') MAPSET('CUSTMAP') END-EXEC
           STOP RUN.
"""

_PROG1_V2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY CUSTREC.
       01 WS-FEE            PIC 9(5)V99 VALUE 0.
       01 WS-ERR            PIC X(30) VALUE SPACES.
       01 WS-FLAG           PIC X(1) VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF CUST-AMT > 2500
               MOVE 'AMOUNT EXCEEDS LIMIT' TO WS-ERR
           END-IF
           IF CUST-ID = 0
               MOVE 'CUSTOMER ID REQUIRED' TO WS-ERR
           END-IF
           COMPUTE WS-FEE = CUST-AMT * 8 / 100
           EXEC SQL
               SELECT CUST_ID INTO :CUST-ID FROM ACCOUNTS
               WHERE CUST_ID = :CUST-ID
           END-EXEC
           EXEC CICS SEND MAP('CUSTM1') MAPSET('CUSTMAP') END-EXEC
           STOP RUN.
"""

_PROG2 = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROG2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY CUSTREC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY CUST-ID
           STOP RUN.
"""

_DRIVER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DRIVER.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'PROG1'
           STOP RUN.
"""

_JCL_JOB = """\
//NIGHTLY  JOB (ACCT),'NIGHTLY RUN',CLASS=A
//STEP1    EXEC PGM=DRIVER
//INFILE   DD DSN=PROD.CUST.IN,DISP=SHR
//OUTFILE  DD DSN=PROD.CUST.OUT,DISP=(NEW,CATLG,DELETE)
"""

_CSD = """\
DEFINE TRANSACTION(CAUP) GROUP(APP) PROGRAM(PROG1)
"""

_BMS = """\
CUSTMAP  DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL
CUSTM1   DFHMDI SIZE=(24,80)
         DFHMDF POS=(1,1),LENGTH=12,INITIAL='CUSTOMER APP'
         DFHMSD TYPE=FINAL
"""

_CUT_PROG1 = """\
TESTSUITE 'PROG1 basic tests'
TESTCASE 'calculates fee'
  EXPECT WS-FEE = 50
END-TESTCASE
"""


def _build_sample_workspace(tmp_path: Path) -> Path:
    (tmp_path / "cpy").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "cics").mkdir()
    (tmp_path / "tests").mkdir()

    (tmp_path / "cpy" / "CUSTREC.cpy").write_text(_COPYBOOK_V1, encoding="utf-8")
    (tmp_path / "src" / "PROG1.cbl").write_text(_PROG1_V1, encoding="utf-8")
    (tmp_path / "src" / "PROG2.cbl").write_text(_PROG2, encoding="utf-8")
    (tmp_path / "src" / "DRIVER.cbl").write_text(_DRIVER, encoding="utf-8")
    (tmp_path / "jcl" / "NIGHTLY.jcl").write_text(_JCL_JOB, encoding="utf-8")
    (tmp_path / "cics" / "APP.csd").write_text(_CSD, encoding="utf-8")
    (tmp_path / "cics" / "CUSTMAP.bms").write_text(_BMS, encoding="utf-8")
    (tmp_path / "tests" / "PROG1.cut").write_text(_CUT_PROG1, encoding="utf-8")
    return tmp_path


# ---------------------------------------------------------------------------
# Blast radius & copybook propagation
# ---------------------------------------------------------------------------


def test_copybook_blast_radius_and_mock_coverage(tmp_path: Path) -> None:
    repo = _build_sample_workspace(tmp_path)
    report = analyze_pr_impact(repo, files=["cpy/CUSTREC.cpy"])

    assert report["schema"] == "pr-impact/report@1"
    assert report["changedFiles"] == ["cpy/CUSTREC.cpy"]
    blast = report["blastRadius"]
    assert "cpy/CUSTREC.cpy" in blast["copybooks"]
    assert "src/PROG1.cbl" in blast["programs"]
    assert "src/PROG2.cbl" in blast["programs"]
    assert "src/DRIVER.cbl" in blast["programs"]
    assert any("CAUP" in t for t in blast["transactions"])
    assert "jcl/NIGHTLY.jcl" in blast["batchJobs"]
    assert blast["screens"]
    assert any("ACCOUNTS" in t.upper() for t in blast["db2Tables"])
    assert any("PROD.CUST" in d.upper() for d in blast["datasets"])

    mock = report["mockCoverage"]
    assert mock["coveredPrograms"] == ["src/PROG1.cbl"]
    assert set(mock["uncoveredPrograms"]) == {"src/DRIVER.cbl", "src/PROG2.cbl"}
    assert mock["affectedSuites"] == ["tests/PROG1.cut"]
    assert mock["run"] is None
    assert report["riskLevel"] in ("HIGH", "CRITICAL")
    assert any("Shared copybook touches" in r for r in report["riskReasons"])


def test_suite_matched_by_program_directive(tmp_path: Path) -> None:
    repo = _build_sample_workspace(tmp_path)
    (repo / "tests" / "custom_driver.cut").write_text(
        "PROGRAM src/DRIVER.cbl\nTESTSUITE 'driver'\n", encoding="utf-8"
    )
    report = analyze_pr_impact(repo, files=["src/DRIVER.cbl"])
    assert report["mockCoverage"]["coveredPrograms"] == ["src/DRIVER.cbl"]
    assert report["mockCoverage"]["uncoveredPrograms"] == []
    assert report["mockCoverage"]["affectedSuites"] == ["tests/custom_driver.cut"]
    assert report["mockCoverage"]["coveragePercent"] == 100.0


# ---------------------------------------------------------------------------
# Real git diff & business-rule diff
# ---------------------------------------------------------------------------


@NEEDS_GIT
def test_real_git_diff_and_business_rule_diff(tmp_path: Path) -> None:
    repo = _build_sample_workspace(tmp_path)
    _init_git_repo(repo)

    # Modify PROG1: threshold changed (modified), CUST-STATUS check removed,
    # CUST-ID check added, WS-FEE formula modified.
    (repo / "src" / "PROG1.cbl").write_text(_PROG1_V2, encoding="utf-8")
    _git(repo, "add", "src/PROG1.cbl")
    _git(repo, "commit", "-m", "update PROG1 rules")

    report = analyze_pr_impact(repo, base="HEAD~1", head="HEAD")
    assert report["changedFiles"] == ["src/PROG1.cbl"]

    diff = report["businessRuleDiff"]
    assert diff["filesAnalyzed"] == ["src/PROG1.cbl"]
    assert len(diff["added"]) >= 1
    assert any("CUST-ID" in r["text"] for r in diff["added"])
    assert len(diff["removed"]) >= 1
    assert any("CUST-STATUS" in r["text"] for r in diff["removed"])
    assert len(diff["modified"]) >= 2
    assert any("1000" in r["before"] and "2500" in r["after"] for r in diff["modified"])
    assert any(
        "5 / 100" in r["before"] and "8 / 100" in r["after"] for r in diff["modified"]
    )
    for bucket in (diff["added"], diff["removed"], diff["modified"]):
        for item in bucket:
            assert item["file"] == "src/PROG1.cbl"
            assert item["kind"] in ("validation", "calculation", "decision")
            assert item["paragraph"] == "MAIN-PARA"
            assert isinstance(item["line"], int) and item["line"] > 0


@NEEDS_GIT
def test_git_working_tree_and_untracked_files(tmp_path: Path) -> None:
    repo = _build_sample_workspace(tmp_path)
    _init_git_repo(repo)

    (repo / "cpy" / "CUSTREC.cpy").write_text(_COPYBOOK_V2, encoding="utf-8")
    (repo / "src" / "NEWPGM.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. NEWPGM.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01 WS-X PIC 9(3).\n"
        "       01 WS-Y PIC 9(3).\n"
        "       PROCEDURE DIVISION.\n"
        "       START-PARA.\n"
        "           COMPUTE WS-Y = WS-X * 2\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )

    report = analyze_pr_impact(repo, base="HEAD", head=None)
    assert "cpy/CUSTREC.cpy" in report["changedFiles"]
    assert "src/NEWPGM.cbl" in report["changedFiles"]
    assert any(
        r["file"] == "src/NEWPGM.cbl" and "WS-Y" in r["text"]
        for r in report["businessRuleDiff"]["added"]
    )


@NEEDS_GIT
def test_procedural_copybook_business_rule_diff(tmp_path: Path) -> None:
    (tmp_path / "cpy").mkdir()
    cpy = tmp_path / "cpy" / "CALC.cpy"
    cpy.write_text(
        "           COMPUTE WS-TAX = WS-BASE * 10 / 100.\n", encoding="utf-8"
    )
    _init_git_repo(tmp_path)
    cpy.write_text(
        "           COMPUTE WS-TAX = WS-BASE * 15 / 100.\n", encoding="utf-8"
    )

    report = analyze_pr_impact(tmp_path, base="HEAD")
    diff = report["businessRuleDiff"]
    assert diff["filesAnalyzed"] == ["cpy/CALC.cpy"]
    assert len(diff["modified"]) == 1
    assert "10 / 100" in diff["modified"][0]["before"]
    assert "15 / 100" in diff["modified"][0]["after"]
    assert diff["modified"][0]["line"] == 1


@NEEDS_GIT
def test_deleted_cobol_program_reports_removed_rules(tmp_path: Path) -> None:
    repo = _build_sample_workspace(tmp_path)
    _init_git_repo(repo)
    (repo / "src" / "PROG1.cbl").unlink()

    report = analyze_pr_impact(repo, base="HEAD")
    assert "src/PROG1.cbl" in report["changedFiles"]
    assert len(report["businessRuleDiff"]["removed"]) >= 2
    assert report["businessRuleDiff"]["added"] == []


# ---------------------------------------------------------------------------
# Mocked subprocess --run-mocks
# ---------------------------------------------------------------------------


def test_run_mocks_passing_and_failing_via_mocked_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _build_sample_workspace(tmp_path)
    captured_cmds: list[list[str]] = []

    def fake_run_pass(
        cmd: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        captured_cmds.append(cmd)
        payload = {
            "version": 1,
            "command": "run",
            "ok": True,
            "exitCode": 0,
            "problems": [],
            "reports": [
                {
                    "summary": {
                        "testsRun": 3,
                        "casesFailed": 0,
                        "casesCrashed": 0,
                    }
                }
            ],
        }
        return subprocess.CompletedProcess(
            cmd, 0, stdout=json.dumps(payload), stderr=""
        )

    monkeypatch.setattr(analyzer_mod.subprocess, "run", fake_run_pass)
    monkeypatch.setattr(analyzer_mod, "lucille_command", lambda _repo: ["/fake/lu"])

    report = analyze_pr_impact(repo, files=["src/PROG1.cbl"], run_mocks=True)
    assert captured_cmds == [
        ["/fake/lu", "mock", "run", "--cut", "tests/PROG1.cut", "--format", "json"]
    ]
    run_info = report["mockCoverage"]["run"]
    assert run_info is not None
    assert run_info["executed"] is True
    assert run_info["suitesRun"] == 1
    assert run_info["suitesPassed"] == 1
    assert run_info["suitesFailed"] == 0
    assert run_info["casesPassed"] == 3
    assert run_info["casesFailed"] == 0

    def fake_run_fail(
        cmd: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        payload = {
            "version": 1,
            "command": "run",
            "ok": False,
            "exitCode": 1,
            "problems": [{"message": "EXPECT WS-FEE = 50 failed"}],
            "reports": [
                {
                    "summary": {
                        "testsRun": 2,
                        "casesFailed": 1,
                        "casesCrashed": 0,
                    }
                }
            ],
        }
        return subprocess.CompletedProcess(
            cmd, 1, stdout=json.dumps(payload), stderr=""
        )

    monkeypatch.setattr(analyzer_mod.subprocess, "run", fake_run_fail)
    fail_report = analyze_pr_impact(repo, files=["src/PROG1.cbl"], run_mocks=True)
    assert fail_report["mockCoverage"]["run"]["suitesFailed"] == 1
    assert fail_report["mockCoverage"]["run"]["casesFailed"] == 1
    assert fail_report["riskLevel"] in ("HIGH", "CRITICAL")
    assert any("mock suite" in r for r in fail_report["riskReasons"])


def test_run_mocks_empty_suites_and_error_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _build_sample_workspace(tmp_path)
    empty_run = analyze_pr_impact(repo, files=["src/PROG2.cbl"], run_mocks=True)
    assert empty_run["mockCoverage"]["run"]["executed"] is False
    assert empty_run["mockCoverage"]["run"]["suitesRun"] == 0

    def fake_timeout(*_args: Any, **_kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd="lu", timeout=300)

    monkeypatch.setattr(analyzer_mod.subprocess, "run", fake_timeout)
    monkeypatch.setattr(analyzer_mod, "lucille_command", lambda _repo: ["/fake/lu"])
    timed_out = analyze_pr_impact(repo, files=["src/PROG1.cbl"], run_mocks=True)
    assert timed_out["mockCoverage"]["run"]["suitesFailed"] == 1
    assert timed_out["mockCoverage"]["run"]["suites"][0]["exitCode"] == 2

    # Parse edge cases: non-JSON, non-dict JSON, simple passed/failed JSON, error key
    assert analyzer_mod._parse_mock_run_output(0, "not json", "")[0] is True
    assert analyzer_mod._parse_mock_run_output(1, "not json", "boom")[3] == "boom"
    assert analyzer_mod._parse_mock_run_output(0, "[]", "")[0] is False
    ok, passed, failed, err = analyzer_mod._parse_mock_run_output(
        1, json.dumps({"ok": False, "passed": 1, "failed": 2}), ""
    )
    assert (ok, passed, failed) == (False, 1, 2)
    assert err == "2 test case(s) failed"
    err_doc = analyzer_mod._parse_mock_run_output(
        1, json.dumps({"ok": False, "error": "compiler missing"}), ""
    )
    assert err_doc[3] == "compiler missing"
    err_fallback = analyzer_mod._parse_mock_run_output(
        1, json.dumps({"ok": False}), "stderr detail"
    )
    assert err_fallback[3] == "stderr detail"


# ---------------------------------------------------------------------------
# Security & validation guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_ref",
    [
        "",
        "-n",
        "--output=/tmp/x",
        "a..b",
        "/abs",
        "trailing/",
        "has space",
        "a:b",
        "x" * 201,
    ],
)
def test_validate_git_ref_rejects_unsafe_inputs(bad_ref: str) -> None:
    with pytest.raises(PrImpactError):
        analyzer_mod.validate_git_ref(bad_ref)


def test_path_validation_and_missing_repo(tmp_path: Path) -> None:
    with pytest.raises(PrImpactError, match="not found"):
        analyze_pr_impact(tmp_path / "does-not-exist", files=[])
    with pytest.raises(PrImpactError, match="invalid relative"):
        analyze_pr_impact(tmp_path, files=["../escape.cbl"])
    outside = tmp_path.parent / "outside.cbl"
    with pytest.raises(PrImpactError, match="escapes repository"):
        analyze_pr_impact(tmp_path, files=[str(outside)])


def test_graph_fallback_and_non_mainframe_pr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "README.md").write_text("# Hello\n", encoding="utf-8")
    low = analyze_pr_impact(tmp_path, files=["README.md"])
    assert low["riskLevel"] == "LOW"
    assert low["riskReasons"] == ["No mainframe artifacts affected"]

    # Force graph build failure -> fallback path still categorizes files by suffix
    (tmp_path / "A.cbl").write_text(_PROG2, encoding="utf-8")
    (tmp_path / "M.bms").write_text(_BMS, encoding="utf-8")
    monkeypatch.setattr(
        analyzer_mod.scan_api,
        "scan_repository",
        lambda *_a, **_kw: (_ for _ in ()).throw(OSError("scan disabled")),
    )
    fallback = analyze_pr_impact(tmp_path, files=["A.cbl", "M.bms"])
    assert fallback["blastRadius"]["programs"] == ["A.cbl"]
    assert fallback["blastRadius"]["screens"] == ["M"]


def test_risk_scoring_levels_and_rank() -> None:
    assert RISK_LEVELS == ("LOW", "MEDIUM", "HIGH", "CRITICAL")
    assert analyzer_mod.risk_rank("low") == 0
    assert analyzer_mod.risk_rank("CRITICAL") == 3
    with pytest.raises(ValueError):
        analyzer_mod.risk_rank("UNKNOWN")

    high_blast = {
        "programs": [f"P{i}.cbl" for i in range(6)],
        "copybooks": ["SHARED.cpy"],
        "transactions": ["TRAN T1", "TRAN T2", "TRAN T3"],
        "batchJobs": ["J1.jcl", "J2.jcl", "J3.jcl"],
        "screens": ["S1"],
        "db2Tables": ["TB1", "TB2"],
        "datasets": ["DS1", "DS2"],
    }
    high_rules = {
        "added": [{"text": "a"}],
        "modified": [{"text": "m1"}, {"text": "m2"}, {"text": "m3"}],
        "removed": [{"text": "r1"}, {"text": "r2"}, {"text": "r3"}],
    }
    high_mock = {
        "coveredPrograms": [],
        "uncoveredPrograms": ["P0.cbl", "P1.cbl", "P2.cbl"],
        "affectedSuites": [],
        "coveragePercent": 0.0,
        "run": None,
    }
    level, reasons = analyzer_mod._compute_risk(high_blast, 5, high_rules, high_mock)
    assert level == "CRITICAL"
    assert any("Shared copybook touches 5 programs" in r for r in reasons)
    assert any("3 business rules removed" in r for r in reasons)
    assert any("3 business rules modified" in r for r in reasons)
    assert any("3 affected programs have no mock coverage" in r for r in reasons)

    # Also exercise non-copybook large program blast radius
    level2, reasons2 = analyzer_mod._compute_risk(
        {**high_blast, "copybooks": []},
        0,
        {"added": [], "modified": [], "removed": []},
        {
            "coveredPrograms": high_blast["programs"],
            "uncoveredPrograms": [],
            "affectedSuites": [],
            "coveragePercent": 100.0,
            "run": None,
        },
    )
    assert level2 in ("HIGH", "CRITICAL")
    assert any("6 programs in blast radius" in r for r in reasons2)


# ---------------------------------------------------------------------------
# Formatters & CLI
# ---------------------------------------------------------------------------


def test_formatters_text_markdown_json(tmp_path: Path) -> None:
    report: dict[str, Any] = {
        "schema": "pr-impact/report@1",
        "repo": str(tmp_path),
        "base": "HEAD~1",
        "head": "HEAD",
        "changedFiles": ["src/PROG1.cbl"],
        "blastRadius": {
            "programs": [f"src/P{i}.cbl" for i in range(12)],
            "copybooks": [],
            "transactions": ["TRAN CAUP"],
            "batchJobs": ["jcl/NIGHTLY.jcl"],
            "screens": ["TRAN CAUP"],
            "db2Tables": ["ACCOUNTS"],
            "datasets": ["PROD.CUST.OUT"],
        },
        "businessRuleDiff": {
            "added": [
                {
                    "file": "src/PROG1.cbl",
                    "text": "CUST-ID = 0",
                    "kind": "validation",
                    "paragraph": "MAIN-PARA",
                    "line": 15,
                }
            ],
            "modified": [
                {
                    "file": "src/PROG1.cbl",
                    "text": "WS-FEE = 5 -> WS-FEE = 8",
                    "before": "WS-FEE = 5",
                    "after": "WS-FEE = 8",
                    "kind": "calculation",
                    "paragraph": "MAIN-PARA",
                    "line": 20,
                }
            ],
            "removed": [
                {
                    "file": "src/PROG1.cbl",
                    "text": "CUST-STATUS = 'X'",
                    "kind": "validation",
                    "paragraph": "MAIN-PARA",
                    "line": 12,
                }
            ],
            "filesAnalyzed": ["src/PROG1.cbl"],
        },
        "mockCoverage": {
            "coveredPrograms": ["src/P0.cbl"],
            "uncoveredPrograms": ["src/P1.cbl"],
            "affectedSuites": ["tests/P0.cut"],
            "coveragePercent": 50.0,
            "run": {
                "executed": True,
                "suitesRun": 1,
                "suitesPassed": 0,
                "suitesFailed": 1,
                "casesPassed": 2,
                "casesFailed": 1,
                "suites": [
                    {
                        "suite": "tests/P0.cut",
                        "ok": False,
                        "exitCode": 1,
                        "passed": 2,
                        "failed": 1,
                        "error": "1 test case(s) failed",
                    }
                ],
            },
        },
        "riskLevel": "HIGH",
        "riskReasons": ["1 affected program(s) have no mock coverage"],
    }

    txt = format_text(report)
    assert "PR Impact Analysis — Risk: HIGH" in txt
    assert "+2 more" in txt
    assert "Business-rule diff: +1 added, ~1 modified, -1 removed" in txt
    assert "Mock run: 0/1 suites passed" in txt

    md = format_markdown(report)
    assert "## Lucille PR Impact Report — Risk: `HIGH`" in md
    assert "| Programs | 12 |" in md
    assert "*+4 more*" in md
    assert "### Business-Rule Diff" in md
    assert "- [x] `src/P0.cbl`" in md
    assert "- [ ] `src/P1.cbl`" in md
    assert "`FAIL` `tests/P0.cut`" in md

    parsed = json.loads(format_json(report))
    assert parsed["riskLevel"] == "HIGH"


def test_cli_help_formats_out_and_gates(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _build_sample_workspace(tmp_path)

    # --help returns 0
    assert main(["--help"]) == 0
    assert "pr-impact" in capsys.readouterr().out

    # JSON output to stdout, passing gates
    rc = main([str(repo), "--files", "src/PROG1.cbl", "--format", "json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["changedFiles"] == ["src/PROG1.cbl"]

    # Markdown output to --out file, repeatable & comma-separated --files
    out_md = tmp_path / "reports" / "impact.md"
    rc = main(
        [
            str(repo),
            "--files",
            "cpy/CUSTREC.cpy,src/PROG2.cbl",
            "--files",
            "src/DRIVER.cbl",
            "--format",
            "markdown",
            "--out",
            str(out_md),
        ]
    )
    assert rc == 0
    md_text = out_md.read_text(encoding="utf-8")
    assert "## Lucille PR Impact Report" in md_text
    assert "cpy/CUSTREC.cpy" in md_text

    # --fail-on-risk triggers exit 1
    rc = main(
        [
            str(repo),
            "--files",
            "cpy/CUSTREC.cpy",
            "--format",
            "text",
            "--fail-on-risk",
            "medium",
        ]
    )
    assert rc == 1
    assert "PR Impact Analysis" in capsys.readouterr().out

    # --fail-on-uncovered triggers exit 1 on uncovered program (and when caller
    # DRIVER has no suite), then 0 once all affected programs have .cut suites.
    assert main([str(repo), "--files", "src/PROG2.cbl", "--fail-on-uncovered"]) == 1
    capsys.readouterr()
    assert main([str(repo), "--files", "src/PROG1.cbl", "--fail-on-uncovered"]) == 1
    capsys.readouterr()
    (repo / "tests" / "DRIVER.cut").write_text("TESTSUITE 'driver'\n", encoding="utf-8")
    assert main([str(repo), "--files", "src/PROG1.cbl", "--fail-on-uncovered"]) == 0
    capsys.readouterr()

    # --fail-on-risk below threshold returns 0
    (repo / "NOTES.txt").write_text("hello\n", encoding="utf-8")
    assert main([str(repo), "--files", "NOTES.txt", "--fail-on-risk", "high"]) == 0
    capsys.readouterr()

    # --run-mocks failing suite triggers exit 1
    monkeypatch.setattr(
        analyzer_mod,
        "_run_mock_suites",
        lambda _r, _s: {
            "executed": True,
            "suitesRun": 1,
            "suitesPassed": 0,
            "suitesFailed": 1,
            "casesPassed": 0,
            "casesFailed": 1,
            "suites": [],
        },
    )
    assert main([str(repo), "--files", "src/PROG1.cbl", "--run-mocks"]) == 1
    capsys.readouterr()

    # Usage / input errors return 2 (including unwritable --out path)
    assert main(["--unknown-flag"]) == 2
    assert main([str(tmp_path / "missing-repo"), "--files", "a.cbl"]) == 2
    assert main([str(repo), "--base", "--bad-ref"]) == 2
    assert "error:" in capsys.readouterr().err
    bad_out = tmp_path / "dir_as_file"
    bad_out.mkdir()
    assert main([str(repo), "--files", "NOTES.txt", "--out", str(bad_out)]) == 2
    capsys.readouterr()


def test_git_and_path_error_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Missing git executable
    monkeypatch.setattr(analyzer_mod, "find_executable", lambda *_a, **_kw: None)
    with pytest.raises(PrImpactError, match="not installed"):
        analyzer_mod._run_git(tmp_path, ["status"])

    # Subprocess timeout in _run_git
    monkeypatch.setattr(analyzer_mod, "find_executable", lambda *_a, **_kw: "/fake/git")
    monkeypatch.setattr(
        analyzer_mod.subprocess,
        "run",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            subprocess.TimeoutExpired(cmd="git", timeout=30)
        ),
    )
    with pytest.raises(PrImpactError, match="git command failed"):
        analyzer_mod._run_git(tmp_path, ["status"])

    # _git_changed_files fallback from base...head to base head, and error paths
    calls: list[list[str]] = []

    def fake_git_fallback(
        _repo: Path, args: list[str]
    ) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if len(calls) == 1:
            return subprocess.CompletedProcess(
                args, 128, stdout="", stderr="no merge base"
            )
        return subprocess.CompletedProcess(args, 0, stdout="src/A.cbl\n\n", stderr="")

    monkeypatch.setattr(analyzer_mod, "_run_git", fake_git_fallback)
    assert analyzer_mod._git_changed_files(tmp_path, "main", "HEAD") == ["src/A.cbl"]
    assert len(calls) == 2

    monkeypatch.setattr(
        analyzer_mod,
        "_run_git",
        lambda _r, args: subprocess.CompletedProcess(
            args, 128, stdout="", stderr="bad"
        ),
    )
    with pytest.raises(PrImpactError, match="git diff main...HEAD failed"):
        analyzer_mod._git_changed_files(tmp_path, "main", "HEAD")
    with pytest.raises(PrImpactError, match="git diff HEAD failed"):
        analyzer_mod._git_changed_files(tmp_path, "HEAD", None)

    # _normalize_rel_path with empty string and absolute in-repo path
    inside = tmp_path / "sub" / "A.cbl"
    inside.parent.mkdir()
    inside.write_text("", encoding="utf-8")
    assert analyzer_mod._normalize_rel_path(tmp_path, "   ") is None
    assert analyzer_mod._normalize_rel_path(tmp_path, str(inside)) == "sub/A.cbl"

    # _git_show_file guard & PrImpactError swallow
    assert analyzer_mod._git_show_file(tmp_path, "HEAD", "-flag") is None
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(
        analyzer_mod,
        "_run_git",
        lambda *_a, **_kw: (_ for _ in ()).throw(PrImpactError("no git")),
    )
    assert analyzer_mod._git_show_file(tmp_path, "HEAD", "sub/A.cbl") is None


def test_graph_store_rule_and_formatter_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # _load_temp_scan error propagation branches
    db_file = tmp_path / "dummy.db"
    monkeypatch.setattr(
        analyzer_mod,
        "load_scan",
        lambda _p: (_ for _ in ()).throw(analyzer_mod.ScanDataError("corrupt db")),
    )
    with pytest.raises(analyzer_mod.ScanDataError, match="corrupt db"):
        analyzer_mod._load_temp_scan(db_file)

    import sqlite3

    with sqlite3.connect(db_file) as con:
        con.execute("PRAGMA user_version = 1")
    monkeypatch.setattr(
        analyzer_mod,
        "load_scan",
        lambda _p: (_ for _ in ()).throw(
            analyzer_mod.ScanDataError("has scan schema version 1")
        ),
    )
    with pytest.raises(analyzer_mod.ScanDataError, match="schema version 1"):
        analyzer_mod._load_temp_scan(db_file)

    # _fallback_kind & _record_store & graph helper branches
    assert analyzer_mod._fallback_kind("jobs/RUN.jcl") == "job"
    assert analyzer_mod._fallback_kind("notes.txt") == ""
    db2_t: set[str] = set()
    ds_t: set[str] = set()
    analyzer_mod._record_store("", "table", db2_t, ds_t)
    assert not db2_t and not ds_t

    synthetic_graph: dict[str, Any] = {
        "files": [
            {"p": "src/A.cbl", "kind": "program", "l": "COBOL", "name": "ALTPGM"},
            {"p": "src/EXTLESS", "kind": "program", "l": "COBOL", "name": "EXTLESS"},
            {"p": "jcl/J1.jcl", "kind": "job", "l": "JCL", "name": "J1"},
        ],
        "routes": [{"m": "TRAN", "p": "TRN1", "f": "src/A.cbl"}],
        "flows": [
            {
                "about": "jcl/J1.jcl",
                "steps": [{"ref": "f:src/A.cbl"}],
            }
        ],
        "more_flows": [],
        "screens": [
            {
                "file": "src/OTHER.cbl",
                "behind": [{"ref": "f:src/A.cbl"}],
                "bms_maps": [{"file": "cics/M1.bms"}],
                "url": "TRAN TRN1",
            }
        ],
        "crud": {
            "members": [{"ref": "f:src/A.cbl"}],
            "stores": [{"name": "DS.IN", "kind": "dataset"}],
            "cells": [[0, 0, "R"]],
        },
        "code": {
            "src/A.cbl": {
                "sql": [["ORDERS"]],
                "files": [["CUST.FILE"]],
            }
        },
        "lineage": {
            "stores": {"DS.IN": {"downstream": [{"name": "DS.OUT", "kind": "dataset"}]}}
        },
    }
    progs = {"src/A.cbl"}
    jobs: set[str] = set()
    trans: set[str] = set()
    analyzer_mod._collect_routes_and_flows(synthetic_graph, progs, jobs, trans)
    assert jobs == {"jcl/J1.jcl"}
    assert trans == {"TRAN TRN1"}
    screens = analyzer_mod._collect_screens(
        synthetic_graph, {"cics/M1.bms"}, progs, set()
    )
    assert "TRAN TRN1" in screens and "M1" in screens
    analyzer_mod._collect_stores_from_crud_and_lineage(
        synthetic_graph, progs, db2_t, ds_t
    )
    assert "ORDERS" in db2_t
    assert {"DS.IN", "DS.OUT", "CUST.FILE"}.issubset(ds_t)
    assert analyzer_mod._is_cobol_diff_target("src/EXTLESS", synthetic_graph) == (
        True,
        False,
    )

    # _discover_mock_coverage matching via graph program name != file stem
    (tmp_path / "ALTPGM.cut").write_text("TESTSUITE 'alt'\n", encoding="utf-8")
    cov = analyzer_mod._discover_mock_coverage(tmp_path, synthetic_graph, ["src/A.cbl"])
    assert cov["coveredPrograms"] == ["src/A.cbl"]
    assert cov["affectedSuites"] == ["ALTPGM.cut"]

    # _suite_target_name OSError fallback
    assert analyzer_mod._suite_target_name(tmp_path / "MISSING.cut") == "MISSING"

    # Rule helper edge cases
    assert analyzer_mod._format_rule_text(
        {"kind": "decision", "condition": "X = 1", "branches": ["bad", {"actions": []}]}
    ) == ("X = 1", "")
    assert analyzer_mod._rule_line({"location": {"line": "bad"}}, 0) is None
    assert (
        analyzer_mod._extract_rules_from_source("   ", "a.cbl", [], is_copybook=False)
        == []
    )
    monkeypatch.setattr(
        analyzer_mod.cobol_api,
        "parse_cobol_with_expansion",
        lambda *_a, **_kw: type("R", (), {"ast": None})(),
    )
    assert (
        analyzer_mod._extract_rules_from_source("X", "a.cbl", [], is_copybook=False)
        == []
    )
    monkeypatch.setattr(
        analyzer_mod.cobol_api,
        "parse_cobol_with_expansion",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    assert (
        analyzer_mod._extract_rules_from_source("X", "a.cbl", [], is_copybook=False)
        == []
    )

    r1 = analyzer_mod._ExtractedRule(
        "a.cbl", "validation", "P1", 10, "A > 1", "", frozenset(), frozenset()
    )
    r2 = analyzer_mod._ExtractedRule(
        "a.cbl", "calculation", "P1", 10, "A = 1", "A", frozenset(), frozenset()
    )
    assert analyzer_mod._rule_similarity(r1, r2) == 0.0
    assert analyzer_mod._rule_similarity(r1, r1) == 0.0
    assert analyzer_mod._diff_file_rules([r1], [r1]) == ([], [], [])

    # _parse_mock_run_output with malformed report entry
    ok, passed, failed, err = analyzer_mod._parse_mock_run_output(
        0, json.dumps({"ok": True, "reports": [{"summary": "bad"}]}), ""
    )
    assert (ok, passed, failed, err) == (True, 0, 0, None)

    # Risk scoring MEDIUM & 3..5 programs branch & empty markdown branches
    med_blast = {
        "programs": ["P1.cbl", "P2.cbl", "P3.cbl"],
        "copybooks": [],
        "transactions": [],
        "batchJobs": [],
        "screens": [],
        "db2Tables": ["T1"],
        "datasets": [],
    }
    med_level, med_reasons = analyzer_mod._compute_risk(
        med_blast,
        0,
        {"added": [], "modified": [], "removed": []},
        {
            "coveredPrograms": med_blast["programs"],
            "uncoveredPrograms": [],
            "affectedSuites": [],
            "coveragePercent": 100.0,
            "run": None,
        },
    )
    assert med_level == "MEDIUM"
    assert any("3 programs in blast radius" in r for r in med_reasons)
    assert any("1 data store(s) affected" in r for r in med_reasons)

    empty_report = {
        "schema": "pr-impact/report@1",
        "repo": str(tmp_path),
        "base": "HEAD",
        "head": None,
        "changedFiles": [],
        "blastRadius": {
            "programs": [],
            "copybooks": [],
            "transactions": [],
            "batchJobs": [],
            "screens": [],
            "db2Tables": [],
            "datasets": [],
        },
        "businessRuleDiff": {
            "added": [],
            "removed": [],
            "modified": [],
            "filesAnalyzed": [],
        },
        "mockCoverage": {
            "coveredPrograms": [],
            "uncoveredPrograms": [],
            "affectedSuites": [],
            "coveragePercent": 100.0,
            "run": None,
        },
        "riskLevel": "LOW",
        "riskReasons": ["No mainframe artifacts affected"],
    }
    empty_md = format_markdown(empty_report)
    assert "No business-rule changes detected." in empty_md
    assert "No affected programs require mock coverage." in empty_md
