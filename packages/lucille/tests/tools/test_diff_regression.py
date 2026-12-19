"""Tests for tools/diff_regression.py: normalization, deterministic snapshots,
structural diffs, CLI/bisect exit codes, and real examples/ integration."""

from __future__ import annotations

import dataclasses
import enum
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
EXAMPLES_DIR = PACKAGE_ROOT / "examples"
sys.path.insert(0, str(PACKAGE_ROOT / "tools"))

import diff_regression  # noqa: E402

SAMPLE_COBOL = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. PAYCALC.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01 WS-UNUSED PIC X(10).\n"
    "       PROCEDURE DIVISION.\n"
    "       MAIN-PARA.\n"
    "           CALL 'TAXSUB'.\n"
    "           STOP RUN.\n"
)

SAMPLE_COBOL_MODIFIED = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. PAYCALC.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       01 WS-UNUSED PIC X(10).\n"
    "       01 WS-EXTRA  PIC 9(4).\n"
    "       PROCEDURE DIVISION.\n"
    "       MAIN-PARA.\n"
    "           IF WS-EXTRA > 0\n"
    "               CALL 'TAXSUB'\n"
    "           END-IF.\n"
    "           STOP RUN.\n"
)

SAMPLE_COPYBOOK = "       01 CP-REC.\n          05 CP-ID PIC 9(5).\n"

SAMPLE_JCL = (
    "//PAYJOB  JOB (ACCT),'PAYROLL',CLASS=A\n"
    "//STEP1   EXEC PGM=PAYCALC\n"
    "//INFILE  DD DSN=PROD.PAY.INPUT,DISP=SHR\n"
)

SAMPLE_PL1 = (
    "BILLING: PROC OPTIONS(MAIN);\n   CALL SUBRATE;\n   FETCH RPTGEN;\nEND BILLING;\n"
)

SAMPLE_ASM = "MAINASM  CSECT\n         CALL SUBASM\n         BR 14\n         END\n"

SAMPLE_DDL = (
    "CREATE TABLE ACCOUNTS (\n"
    "    ACCT_ID INTEGER NOT NULL,\n"
    "    BALANCE DECIMAL(12, 2)\n"
    ");\n"
)


def _populate_multilang_corpus(root: Path) -> None:
    (root / "cobol").mkdir(parents=True, exist_ok=True)
    (root / "jcl").mkdir(parents=True, exist_ok=True)
    (root / "pl1").mkdir(parents=True, exist_ok=True)
    (root / "asm").mkdir(parents=True, exist_ok=True)
    (root / "defs").mkdir(parents=True, exist_ok=True)
    (root / "cobol" / "PAYCALC.cbl").write_text(SAMPLE_COBOL, encoding="utf-8")
    (root / "cobol" / "PAYREC.cpy").write_text(SAMPLE_COPYBOOK, encoding="utf-8")
    (root / "jcl" / "PAYJOB.jcl").write_text(SAMPLE_JCL, encoding="utf-8")
    (root / "pl1" / "BILLING.pl1").write_text(SAMPLE_PL1, encoding="utf-8")
    (root / "asm" / "MAINASM.asm").write_text(SAMPLE_ASM, encoding="utf-8")
    (root / "defs" / "ACCOUNTS.ddl").write_text(SAMPLE_DDL, encoding="utf-8")


# ---------------------------------------------------------------------------
# Normalization tests
# ---------------------------------------------------------------------------


def test_normalize_path_relativizes_root_and_scrubs_temp_dirs(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    scratch = tmp_path / "scratch-xyz"
    scratch.mkdir()

    assert (
        diff_regression.normalize_path(str(root / "cobol" / "A.cbl"), root=root)
        == "cobol/A.cbl"
    )
    assert diff_regression.normalize_path(str(root), root=root) == "."
    assert (
        diff_regression.normalize_path(
            str(scratch / "scan.db"), root=root, temp_dirs=[scratch]
        )
        == "<TEMP>/scan.db"
    )
    assert diff_regression.normalize_path(".\\sub\\file.jcl") == "sub/file.jcl"
    assert diff_regression.normalize_path("/tmp/tmpabc123/foo.cbl") == "<TEMP>/foo.cbl"


def test_normalize_text_scrubs_paths_timestamps_and_uuids(tmp_path: Path) -> None:
    root = tmp_path / "myrepo"
    root.mkdir()
    raw = (
        f"Error at {root / 'a' / 'B.cbl'} on 2026-12-19T18:16:30+00:00 "
        "run 123e4567-e89b-12d3-a456-426614174000 in /tmp/tmp999/out.json"
    )
    normalized = diff_regression.normalize_text(raw, root=root)
    assert str(root) not in normalized
    assert "a/B.cbl" in normalized
    assert "<TIMESTAMP>" in normalized
    assert "<UUID>" in normalized
    assert "<TEMP>/out.json" in normalized


def test_normalize_value_drops_volatile_keys_and_stabilizes_types(
    tmp_path: Path,
) -> None:
    class _Color(enum.Enum):
        RED = "red"

    @dataclasses.dataclass
    class _Payload:
        path: Path
        color: _Color
        ratio: float
        started_at: str
        elapsed_ms: float
        tags: set[str]

    root = tmp_path / "corpus"
    root.mkdir()
    payload = _Payload(
        path=root / "x.cbl",
        color=_Color.RED,
        ratio=1.123456789,
        started_at="2026-12-19T10:00:00Z",
        elapsed_ms=42.5,
        tags={"b", "a"},
    )
    norm = diff_regression.normalize_value(
        {
            "z": payload,
            "a": float("nan"),
            "timestamp": "2026-12-19T00:00:00Z",
            "mtime": 1700000000.0,
        },
        root=root,
    )
    assert list(norm.keys()) == ["a", "z"]
    assert norm["a"] == "nan"
    assert norm["z"] == {
        "color": "red",
        "path": "x.cbl",
        "ratio": 1.123457,
        "tags": ["a", "b"],
    }


# ---------------------------------------------------------------------------
# Snapshot generation & determinism tests
# ---------------------------------------------------------------------------


def test_build_snapshot_covers_all_languages_and_is_location_independent(
    tmp_path: Path,
) -> None:
    corpus_a = tmp_path / "dir_alpha" / "corpus"
    corpus_b = tmp_path / "dir_beta_longer" / "corpus"
    _populate_multilang_corpus(corpus_a)
    shutil.copytree(corpus_a, corpus_b)

    snap_a = diff_regression.build_snapshot(corpus_a, include_scan=True)
    snap_b = diff_regression.build_snapshot(corpus_b, include_scan=True)

    assert diff_regression.dumps_deterministic(
        snap_a
    ) == diff_regression.dumps_deterministic(snap_b)
    assert diff_regression.compare_snapshots(snap_a, snap_b).is_identical

    files = snap_a["files"]
    assert set(files) == {
        "asm/MAINASM.asm",
        "cobol/PAYCALC.cbl",
        "cobol/PAYREC.cpy",
        "defs/ACCOUNTS.ddl",
        "jcl/PAYJOB.jcl",
        "pl1/BILLING.pl1",
    }
    assert files["cobol/PAYCALC.cbl"]["success"] is True
    assert files["cobol/PAYCALC.cbl"]["symbols"]["program_name"] == "PAYCALC"
    assert files["cobol/PAYREC.cpy"]["skipped"] is True
    assert files["jcl/PAYJOB.jcl"]["symbols"]["job_name"] == "PAYJOB"
    assert files["pl1/BILLING.pl1"]["symbols"]["program_name"] == "BILLING"
    assert "SUBRATE" in files["pl1/BILLING.pl1"]["symbols"]["call_targets"]
    assert files["asm/MAINASM.asm"]["symbols"]["csects"] == ["MAINASM"]
    assert files["defs/ACCOUNTS.ddl"]["metrics"]["def_kind"] == "DDL"
    assert "scan" in snap_a
    assert "cobol/PAYCALC.cbl" in snap_a["scan"]["files"]


def test_build_snapshot_language_filter_and_max_files(tmp_path: Path) -> None:
    _populate_multilang_corpus(tmp_path)
    snap = diff_regression.build_snapshot(
        tmp_path, languages=["cobol", "jcl"], max_files=2
    )
    assert snap["languages"] == ["cobol", "jcl"]
    assert len(snap["files"]) == 2
    assert all(f["language"] in {"cobol", "jcl"} for f in snap["files"].values())


def test_build_snapshot_rejects_unknown_language_and_missing_dir(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="Unsupported language"):
        diff_regression.build_snapshot(tmp_path, languages=["fortran"])
    with pytest.raises(FileNotFoundError):
        diff_regression.build_snapshot(tmp_path / "does_not_exist")


def test_build_snapshot_records_parse_errors_without_crashing(tmp_path: Path) -> None:
    (tmp_path / "BAD.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       BAD GARBAGE ???\n",
        encoding="utf-8",
    )
    (tmp_path / "BAD.jcl").write_text(
        "//BADJOB JOB\n//STEP1 EXEC\n",
        encoding="utf-8",
    )
    snap = diff_regression.build_snapshot(tmp_path)
    assert snap["files"]["BAD.cbl"]["parse_errors"]
    assert snap["files"]["BAD.jcl"]["parse_errors"]
    assert snap["files"]["BAD.jcl"]["success"] is False


# ---------------------------------------------------------------------------
# Structural diff & regression detection tests
# ---------------------------------------------------------------------------


def test_compare_snapshots_detects_added_removed_and_modified_outputs() -> None:
    baseline: dict[str, Any] = {
        "schema_version": 1,
        "languages": ["cobol"],
        "files": {
            "a.cbl": {
                "language": "cobol",
                "kind": "program",
                "success": True,
                "parse_errors": [],
                "findings": [
                    {"rule": "unused-variables", "line": 5, "symbol": "WS-A"},
                    {"rule": "dead-code", "line": 12, "symbol": "DEAD-P"},
                ],
                "metrics": {"max_complexity": 2, "procedure_count": 1},
                "symbols": {"program_name": "PROGA"},
            },
            "removed.cbl": {
                "language": "cobol",
                "kind": "program",
                "success": True,
                "parse_errors": [],
                "findings": [],
                "metrics": {},
                "symbols": {},
            },
        },
        "scan": {"connections": [{"source_name": "PROGA", "target_name": "SUB1"}]},
    }
    candidate: dict[str, Any] = {
        "schema_version": 1,
        "languages": ["cobol"],
        "files": {
            "a.cbl": {
                "language": "cobol",
                "kind": "program",
                "success": False,
                "parse_errors": [{"line": 9, "message": "Unexpected token"}],
                "findings": [
                    {"rule": "dead-code", "line": 12, "symbol": "DEAD-P"},
                    {"rule": "obsolete-verb", "line": 20, "symbol": None},
                ],
                "metrics": {"max_complexity": 5, "procedure_count": 1},
                "symbols": {"program_name": "PROGA_RENAMED"},
            },
            "added.cbl": {
                "language": "cobol",
                "kind": "program",
                "success": True,
                "parse_errors": [],
                "findings": [],
                "metrics": {},
                "symbols": {},
            },
        },
        "scan": {"connections": [{"source_name": "PROGA", "target_name": "SUB2"}]},
    }

    report = diff_regression.compare_snapshots(baseline, candidate)
    assert not report.is_identical
    assert report.added_files == ["added.cbl"]
    assert report.removed_files == ["removed.cbl"]
    assert "a.cbl" in report.changed_files
    a_diff = report.changed_files["a.cbl"]
    assert a_diff["success"] == {"before": True, "after": False}
    assert len(a_diff["parse_errors"]["added"]) == 1
    assert a_diff["findings"]["added"] == [
        {"line": 20, "rule": "obsolete-verb", "symbol": None}
    ]
    assert a_diff["findings"]["removed"] == [
        {"line": 5, "rule": "unused-variables", "symbol": "WS-A"}
    ]
    assert a_diff["metrics"] == {"max_complexity": {"before": 2, "after": 5}}
    assert a_diff["symbols"] == {
        "program_name": {"before": "PROGA", "after": "PROGA_RENAMED"}
    }
    assert report.scan_diff
    assert report.summary["added_files"] == 1
    assert report.summary["removed_files"] == 1
    assert report.summary["changed_files"] == 1
    assert report.summary["added_findings"] == 1
    assert report.summary["removed_findings"] == 1
    assert report.summary["added_parse_errors"] == 1
    assert report.summary["metric_changes"] == 1
    assert report.summary["symbol_changes"] == 1

    text = report.format_text()
    assert "Regression diff detected:" in text
    assert "+ added.cbl" in text
    assert "- removed.cbl" in text
    assert "Changed file: a.cbl" in text
    assert "obsolete-verb" in text


def test_compare_snapshots_ignores_finding_ordering() -> None:
    f1 = {"rule": "r1", "line": 1}
    f2 = {"rule": "r2", "line": 2}
    base = {"files": {"a.cbl": {"findings": [f1, f2], "parse_errors": []}}}
    cand = {"files": {"a.cbl": {"findings": [f2, f1], "parse_errors": []}}}
    report = diff_regression.compare_snapshots(base, cand)
    assert report.is_identical
    assert "identical" in report.format_text()


def test_compare_snapshots_rejects_malformed_snapshot() -> None:
    with pytest.raises(ValueError, match="files"):
        diff_regression.compare_snapshots({"files": []}, {"files": {}})


def test_build_snapshot_scan_only_mode(tmp_path: Path) -> None:
    _populate_multilang_corpus(tmp_path)
    snap = diff_regression.build_snapshot(tmp_path, scan_only=True)
    assert snap["files"] == {}
    assert "scan" in snap
    assert "cobol/PAYCALC.cbl" in snap["scan"]["files"]
    assert snap["scan"]["connections"]


# ---------------------------------------------------------------------------
# CLI & git bisect exit code tests
# ---------------------------------------------------------------------------


def test_cli_snapshot_and_compare_live_and_candidate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    cbl = corpus / "PAYCALC.cbl"
    cbl.write_text(SAMPLE_COBOL, encoding="utf-8")
    baseline_path = tmp_path / "baseline.json"
    candidate_path = tmp_path / "candidate.json"

    rc = diff_regression.main(
        ["snapshot", str(corpus), "-o", str(baseline_path), "--languages", "cobol"]
    )
    assert rc == diff_regression.EXIT_OK
    assert baseline_path.is_file()
    capsys.readouterr()

    # Live compare against unchanged corpus -> 0
    rc = diff_regression.main(["compare", str(baseline_path), "--corpus", str(corpus)])
    assert rc == diff_regression.EXIT_OK
    assert "identical" in capsys.readouterr().out

    # Modify COBOL file to introduce complexity & finding regression
    cbl.write_text(SAMPLE_COBOL_MODIFIED, encoding="utf-8")

    # Live compare -> 1 with JSON output
    rc = diff_regression.main(
        ["compare", str(baseline_path), "--corpus", str(corpus), "--json"]
    )
    assert rc == diff_regression.EXIT_DIFF
    payload = json.loads(capsys.readouterr().out)
    assert payload["identical"] is False
    assert "PAYCALC.cbl" in payload["changed_files"]

    # Snapshot-to-snapshot compare -> 1
    assert (
        diff_regression.main(
            [
                "snapshot",
                str(corpus),
                "-o",
                str(candidate_path),
                "--languages",
                "cobol",
            ]
        )
        == diff_regression.EXIT_OK
    )
    capsys.readouterr()
    rc = diff_regression.main(
        ["compare", str(baseline_path), "--candidate", str(candidate_path)]
    )
    assert rc == diff_regression.EXIT_DIFF
    assert "PAYCALC.cbl" in capsys.readouterr().out


def test_cli_snapshot_to_stdout_and_error_exit_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "JOB.jcl").write_text(SAMPLE_JCL, encoding="utf-8")

    rc = diff_regression.main(["snapshot", str(corpus), "--languages", "jcl"])
    assert rc == diff_regression.EXIT_OK
    snap = json.loads(capsys.readouterr().out)
    assert "JOB.jcl" in snap["files"]

    rc_err = diff_regression.main(["snapshot", str(tmp_path / "missing")])
    assert rc_err == diff_regression.EXIT_ERROR
    assert "error:" in capsys.readouterr().err


def test_cli_bisect_check_exit_codes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    cbl = corpus / "PAYCALC.cbl"
    cbl.write_text(SAMPLE_COBOL, encoding="utf-8")
    baseline = tmp_path / "base.json"
    assert (
        diff_regression.main(
            ["snapshot", str(corpus), "-o", str(baseline), "--languages", "cobol"]
        )
        == 0
    )
    capsys.readouterr()

    # Good commit -> 0
    assert (
        diff_regression.main(["bisect-check", str(baseline), str(corpus)])
        == diff_regression.EXIT_OK
    )
    capsys.readouterr()

    # Bad commit -> 1
    cbl.write_text(SAMPLE_COBOL_MODIFIED, encoding="utf-8")
    assert (
        diff_regression.main(["bisect-check", str(baseline), str(corpus)])
        == diff_regression.EXIT_DIFF
    )
    capsys.readouterr()

    # Missing corpus -> 125 (skip)
    assert (
        diff_regression.main(["bisect-check", str(baseline), str(tmp_path / "nope")])
        == diff_regression.EXIT_BISECT_SKIP
    )
    assert "untestable commit" in capsys.readouterr().err

    # Corrupt baseline JSON -> 125 (skip)
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    assert (
        diff_regression.main(["bisect-check", str(bad_json), str(corpus)])
        == diff_regression.EXIT_BISECT_SKIP
    )
    capsys.readouterr()

    # Broken import during commit -> 125 (skip)
    def _broken_build(*_args: object, **_kwargs: object) -> dict[str, Any]:
        raise ImportError("simulated broken commit")

    monkeypatch.setattr(diff_regression, "build_snapshot", _broken_build)
    assert (
        diff_regression.main(["bisect-check", str(baseline), str(corpus)])
        == diff_regression.EXIT_BISECT_SKIP
    )
    assert "ImportError" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Integration test on real packages/lucille/examples/
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_examples_corpus_snapshot_determinism() -> None:
    """Running diff_regression twice over real examples/ yields zero diff."""
    jcl_dir = EXAMPLES_DIR / "jcl"
    pl1_dir = EXAMPLES_DIR / "pl1"
    cobol_dir = EXAMPLES_DIR / "cobol" / "cobol"

    snap_jcl_1 = diff_regression.build_snapshot(jcl_dir, include_scan=True)
    snap_jcl_2 = diff_regression.build_snapshot(jcl_dir, include_scan=True)
    assert len(snap_jcl_1["files"]) >= 4
    assert diff_regression.compare_snapshots(snap_jcl_1, snap_jcl_2).is_identical
    assert diff_regression.dumps_deterministic(
        snap_jcl_1
    ) == diff_regression.dumps_deterministic(snap_jcl_2)

    snap_pl1_1 = diff_regression.build_snapshot(pl1_dir, languages=["pl1"])
    snap_pl1_2 = diff_regression.build_snapshot(pl1_dir, languages=["pl1"])
    assert len(snap_pl1_1["files"]) >= 4
    assert diff_regression.compare_snapshots(snap_pl1_1, snap_pl1_2).is_identical

    snap_cbl_1 = diff_regression.build_snapshot(
        cobol_dir, languages=["cobol"], max_files=5
    )
    snap_cbl_2 = diff_regression.build_snapshot(
        cobol_dir, languages=["cobol"], max_files=5
    )
    assert len(snap_cbl_1["files"]) == 5
    assert diff_regression.compare_snapshots(snap_cbl_1, snap_cbl_2).is_identical
