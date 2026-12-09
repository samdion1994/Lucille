"""Regression tests for `lu mock app` findings of the 2026-12-09 bug hunts:
the app/ folder (mcp-ask-agent #1, install-release-cli #1) and `app diff`
with no step run or a bad --order (install-release-cli #2)."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.mock.jobstream import app_diff
from lucille.mock.jobstream.app import _app_folders

JCL = "//NIGHT    JOB (ACCT),'N'\n//STEP1    EXEC PGM=STAGE1\n"
RUNP2 = """\
//RUNP2    JOB (ACCT),'T',CLASS=A
//STEP01   EXEC PGM=P2
//OUTDD    DD DSN=MY.P2OUT,DISP=(NEW,CATLG,DELETE)
"""


def test_the_app_folder_is_left_out_only_when_it_holds_nothing_else(
    tmp_path: Path,
) -> None:
    root = tmp_path.resolve()
    app = root / "app"
    (app / "inputs").mkdir(parents=True)
    (app / "expected").mkdir()
    (app / "app.toml").write_text("")
    (app / "probes").mkdir()
    (app / "probes" / "P1.INDD").write_text("REC")
    found = _app_folders(root, app / "inputs", app / "expected")
    assert app in found
    (app / "jcl").mkdir()
    (app / "jcl" / "JOB1.jcl").write_text(JCL)
    found = _app_folders(root, app / "inputs", app / "expected")
    assert app not in found
    # the probes `write_probes` puts beside the inputs are never app code
    assert {p.resolve() for p in found} == {
        app / "inputs",
        app / "expected",
        app / "probes",
    }


def test_app_diff_with_no_step_run_is_a_problem(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Down:
        @staticmethod
        def toolchain_failure() -> str:
            return "no GnuCOBOL found"

    import lucille.mock.runtime.toolchain as toolchain

    monkeypatch.setattr(toolchain, "active", lambda: Down)
    report = {"jobs": [{"name": "J", "steps": [{"name": "S", "status": "gap"}]}]}
    assert app_diff._step_statuses(report) == ["gap"]
    problem = app_diff._nothing_ran()
    assert "nothing was compared" in problem and "no GnuCOBOL found" in problem
    ran = {"jobs": [{"name": "J", "steps": [{"name": "S", "status": "ran"}]}]}
    assert app_diff._step_statuses(ran) == ["ran"]


def test_an_unknown_order_job_is_a_usage_error(tmp_path: Path) -> None:
    (tmp_path / "jcl").mkdir()
    (tmp_path / "jcl" / "RUNP2.jcl").write_text(RUNP2)
    with pytest.raises(app_diff.OrderError, match="NOPE"):
        app_diff._reached_job_files(tmp_path, tmp_path / "inputs", [], ["NOPE"])


def test_an_unknown_order_job_is_a_usage_error_with_all_jobs(tmp_path: Path) -> None:
    top = tmp_path / "work"
    (top / "jcl").mkdir(parents=True)
    (top / "jcl" / "RUNP2.jcl").write_text(RUNP2)
    result = app_diff.AppDiff(root=top, base="HEAD")
    run = app_diff._Run(result, top, tmp_path / "scratch", None, None)
    with pytest.raises(app_diff.OrderError, match="NOPE"):
        app_diff._map_new_tree(run, None, ["NOPE"], True)


def test_nothing_ran_names_the_real_reason() -> None:
    bypassed = app_diff._nothing_ran(["bypassed", "bypassed"])
    assert "bypassed" in bypassed and "toolchain" not in bypassed
    gaps = app_diff._nothing_ran(
        ["failed"], ["in both runs: STEP1: PROC MISSING not found"]
    )
    assert "PROC MISSING not found" in gaps and "--json" in gaps


def test_nothing_ran_keeps_the_gaps_beside_the_toolchain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_diff, "_toolchain_reason", lambda: "no GnuCOBOL found")
    problem = app_diff._nothing_ran(["gap"], ["in both runs: PROC MISSING not found"])
    assert "no GnuCOBOL found" in problem and "PROC MISSING not found" in problem
