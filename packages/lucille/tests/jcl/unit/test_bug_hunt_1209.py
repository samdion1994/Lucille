"""Regression tests for the 2026-12-09 JCL bug hunt (report in the project
files, bug-hunt-1209/jcl). The fixtures are the hunt's repro folders."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.jcl.checks import lint_main
from lucille.jcl.cli import main as jcl_main
from lucille.jcl.deps import deps
from lucille.jcl.lineage import load_job_stream
from lucille.jcl.parser import validate_jcl

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "bug_hunt_1209"


def _lineage(folder: str):  # noqa: ANN202 - test helper
    return load_job_stream(FIXTURES / folder).lineage()


@pytest.mark.parametrize("kind", ["if", "cond-only"])
def test_failure_only_cleanup_delete_is_no_deleter(kind: str) -> None:
    report = _lineage(f"01-conditional-cleanup-delete/{kind}")
    assert report.cycles == []
    assert report.run_order == ["EXTRACT.jcl", "REPORT.jcl"]


def test_define_then_load_orders_the_definer_first() -> None:
    report = _lineage("02-define-before-load")
    assert report.run_order == ["B_DEFINE.jcl", "A_LOAD.jcl"]
    (edge,) = report.dependencies
    assert (edge.producer, edge.consumer) == ("B_DEFINE.jcl", "A_LOAD.jcl")
    assert set(edge.datasets) == {"PROD.ACCT.KSDS", "PROD.DAILY.GDG"}


def test_multi_job_deck_keeps_every_job_in_lineage() -> None:
    stream = load_job_stream(FIXTURES / "03-multi-job-deck")
    assert not stream.errors
    report = stream.lineage()
    assert ("A.jcl#JOBA2", "B.jcl") in {
        (d.producer, d.consumer) for d in report.dependencies
    }
    assert "PROD.DATA.THREE" not in report.external_inputs


def test_multi_job_deck_lint_deps_and_analyze(
    capsys: pytest.CaptureFixture[str],
) -> None:
    deck = FIXTURES / "03-multi-job-deck" / "A.jcl"
    lint_main([str(deck)])
    out = capsys.readouterr().out
    assert "Multiple JOB" not in out
    assert "A.jcl:7:" in out  # JOBA2's findings at their lines in the file
    assert [e["job"] for e in deps([deck])] == ["JOBA", "JOBA2"]
    assert jcl_main([str(deck), "datasets", "--json"]) == 0
    jobs = json.loads(capsys.readouterr().out)
    assert [(j["job"], j["line"]) for j in jobs] == [("JOBA", 1), ("JOBA2", 7)]


def test_undefined_and_system_symbols_stay_as_written() -> None:
    stream = load_job_stream(FIXTURES / "04-undefined-symbols")
    report = stream.lineage()
    names = set(report.datasets)
    assert "PROD.&SYSUID..RPT" in names
    assert not any("TESTUSER" in n for n in names)
    assert ".X.OUT" not in names
    # &HLQA and &HLQB are two names: no made-up J1 -> J2 edge on them
    labels = {k for d in report.dependencies for k in d.datasets}
    assert not any("X.OUT" in k for k in labels)
    assert "&HLQA" in stream.warnings["J1.jcl"]


def test_validate_reports_an_undefined_symbol_blanking_a_qualifier() -> None:
    errors = validate_jcl(
        FIXTURES / "04-undefined-symbols" / "J1.jcl", level="structure"
    )
    messages = [e.message for e in errors]
    assert any("&HLQA" in m and ".X.OUT" in m for m in messages)
    assert not any("&SYSUID" in m for m in messages)


def test_always_bypassed_step_makes_no_dataset_use() -> None:
    report = _lineage("05-disabled-step/lineage")
    assert report.dependencies == []
    assert report.datasets["X.NEVER"].writers == []
    errors = validate_jcl(
        FIXTURES / "05-disabled-step" / "validate" / "J.jcl", level="structure"
    )
    assert not any("already cataloged" in e.message for e in errors)


def test_icetool_using_outfil_outputs_are_writes() -> None:
    report = _lineage("06-icetool-using-outfil")
    for name in ("T.SPLIT.ONE", "T.SPLIT.TWO"):
        assert [u.dd for u in report.datasets[name].writers] in (["SPLIT1"], ["SPLIT2"])
        assert name not in report.external_inputs
    assert {"T.SPLIT.ONE", "T.SPLIT.TWO"} <= set(report.dependencies[0].datasets)


def test_like_model_is_a_read_of_the_model() -> None:
    report = _lineage("07-like-model")
    assert ("J2.jcl", "J1.jcl") in {
        (d.producer, d.consumer) for d in report.dependencies
    }


def test_validate_gdg_zero_new_time_and_region() -> None:
    errors = validate_jcl(FIXTURES / "08-validation-gaps" / "J.jcl", level="structure")
    text = "\n".join(e.message for e in errors)
    assert "PROD.GDG(0) on DD E is coded DISP=NEW" in text
    assert "TIME=1441" in text
    assert "REGION=9999M" in text


def test_include_member_opening_with_exec_is_no_proc_member() -> None:
    stream = load_job_stream(FIXTURES / "09-include-member-listed-as-proc")
    assert "INCSTEP.jcl" in stream.includes
    assert "INCSTEP.jcl" not in stream.procedures


def test_uss_path_files_are_in_lineage() -> None:
    report = _lineage("10-uss-path")
    (edge,) = report.dependencies
    assert (edge.producer, edge.consumer, edge.datasets) == (
        "J1.jcl",
        "J2.jcl",
        ("/u/prod/extract.txt",),
    )
