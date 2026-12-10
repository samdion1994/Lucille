"""Regression tests for the second 2026-12-09 JCL bug hunt (report in the
project files, bug-hunt-1209b/jcl). The fixtures are the hunt's repro folders."""

from __future__ import annotations

import io
import shutil
import sqlite3
from contextlib import redirect_stdout
from pathlib import Path

from lucille.cli import main as lu_main
from lucille.jcl.checks import validate_file
from lucille.jcl.cli import main as jcl_main
from lucille.jcl.lineage import generic_name_pattern, load_job_stream
from lucille.scan.api import scan_repository

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "bug_hunt_1209b"


def _lineage(folder: str):  # noqa: ANN202 - test helper
    return load_job_stream(FIXTURES / folder).lineage()


def _edges(report) -> set[tuple[str, str]]:  # noqa: ANN001 - test helper
    return {(d.producer, d.consumer) for d in report.dependencies}


def test_only_real_cycle_members_are_unorderable() -> None:
    # 1
    report = _lineage("01-blocked-jobs-listed-as-cycle")
    assert report.cycles == ["A.jcl", "B.jcl"]
    assert report.blocked == ["C.jcl"]
    assert "C.jcl" in report.run_order and "D.jcl" in report.run_order


def test_generic_delete_matches_the_datasets() -> None:
    # 2
    report = _lineage("02-generic-delete")
    assert report.run_order == ["MAKE.jcl", "USE.jcl", "CLEAN.jcl"]
    assert "PROD.WORK." not in report.datasets
    pattern = generic_name_pattern("A.*.C")
    assert (
        pattern is not None and pattern.match("A.B.C") and not pattern.match("A.B.X.C")
    )


def test_tso_dss_uncatlg_and_pathdisp_deletes() -> None:
    # 3
    report = _lineage("03-deletes-outside-dd-idcams")
    edges = _edges(report)
    assert ("B.jcl", "AA_TSO_DUMP.jcl") in edges
    # each delete on its own dataset: TSO DELETE (S1) and DSS DUMP DELETE (S2)
    for dataset, step in (("PROD.WORK1", "S1"), ("PROD.WORK2", "S2")):
        uses = report.datasets[dataset].readers
        assert any(
            u.job == "AA_TSO_DUMP.jcl" and u.step == step and u.deletes for u in uses
        )
    assert ("B.jcl", "AB_UNCAT.jcl") in edges
    assert ("F.jcl", "AB_UNCAT.jcl") in edges
    assert report.run_order.index("B.jcl") < report.run_order.index("E.jcl") or (
        "AA_TSO_DUMP.jcl" in report.cycles
    )


def test_intrdr_submitted_job_is_a_job(tmp_path: Path) -> None:
    # 4
    report = _lineage("04-intrdr-submitted-job")
    assert report.run_order == ["SUBMIT.jcl", "SUBMIT.jcl>CHILD", "R.jcl"]
    root = tmp_path / "j"
    shutil.copytree(FIXTURES / "04-intrdr-submitted-job", root)
    db = root / "x.db"
    scan_repository(root, db, jobs=1)
    con = sqlite3.connect(db)
    try:
        jobs = {r[0] for r in con.execute("SELECT job FROM dataset_touches")}
    finally:
        con.close()
    assert "CHILD" in jobs


def test_deck_validate_counts_file_lines_and_sees_the_preamble() -> None:
    # 5
    found = validate_file(FIXTURES / "05-deck-validate/file/DECK2.jcl")
    assert sorted(e.line_number for e in found) == [6, 7]
    assert validate_file(FIXTURES / "05-deck-validate/preamble/DECK.jcl") == []
    out = io.StringIO()
    with redirect_stdout(out):
        status = jcl_main([str(FIXTURES / "05-deck-validate/file"), "--validate"])
    assert "Multiple JOB" not in out.getvalue()
    assert status != 0  # the bad DISP is still found


def test_scan_skips_bypassed_steps_and_single_amp_temps(tmp_path: Path) -> None:
    # 6
    root = tmp_path / "j"
    shutil.copytree(FIXTURES / "06-scan-disabled-step-and-temp", root)
    db = root / "x.db"
    scan_repository(root, db, jobs=1)
    con = sqlite3.connect(db)
    try:
        rows = set(con.execute("SELECT dataset, job, mode FROM dataset_touches"))
    finally:
        con.close()
    assert ("X.NEVER", "J1", "write") not in rows
    assert not any(r[0] == "&WORK" for r in rows)


def test_syslmod_is_a_write() -> None:
    # 7
    report = _lineage("07-syslmod-read")
    assert "PROD.LOADLIB(PGM1)" not in report.external_inputs


def test_proc_folder_as_second_dir(tmp_path: Path) -> None:
    # 8
    (tmp_path / "jcl").mkdir()
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc" / "MYP.prc").write_text(
        "//MYP PROC\n//S1 EXEC PGM=MAKE\n//O DD DSN=PROD.OUT,DISP=(NEW,CATLG)\n"
    )
    (tmp_path / "jcl" / "J.jcl").write_text("//J JOB 1\n//R EXEC MYP\n")
    out = io.StringIO()
    with redirect_stdout(out):
        lu_main(
            ["jcl", "analyze", str(tmp_path / "jcl"), "lineage", str(tmp_path / "proc")]
        )
    assert "not exploded" not in out.getvalue()
    assert "PROD.OUT" in out.getvalue()


def test_analyze_file_programs_word_order() -> None:
    # 9
    out = io.StringIO()
    with redirect_stdout(out):
        status = lu_main(
            [
                "jcl",
                "analyze",
                str(FIXTURES / "01-blocked-jobs-listed-as-cycle/A.jcl"),
                "programs",
            ]
        )
    assert status == 0, out.getvalue()


def test_define_alias_relates_to_its_dataset() -> None:
    # 10
    report = _lineage("10-define-alias")
    assert report.run_order == ["MK.jcl", "AL.jcl", "RD.jcl"]
