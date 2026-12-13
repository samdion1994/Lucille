"""Regression tests for the 2026-12-12 ``lu jcl`` bug hunt (lineage and the
scan's dataset touches; fixtures in ``fixtures/bug_hunt_1212_jcl``)."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from lucille.jcl import api as jcl_api
from lucille.jcl.condition_parser import AbendCodeCondition, parse_condition
from lucille.scan import runner

FIXTURES = Path(__file__).parent / "fixtures" / "bug_hunt_1212_jcl"


def _copy(tmp_path: Path, name: str) -> Path:
    target = tmp_path / name
    shutil.copytree(FIXTURES / name, target)
    return target


def _lineage(folder: Path) -> jcl_api.LineageReport:
    return jcl_api.load_job_stream(folder).lineage()


def _writers(report: jcl_api.LineageReport, dsn: str) -> list[str]:
    return [u.job for u in report.datasets[dsn].writers]


def _deleters(report: jcl_api.LineageReport, dsn: str) -> list[str]:
    return [u.job for u in report.datasets[dsn].readers if u.deletes]


def _touches(root: Path) -> set[tuple[str, str, str, str]]:
    db = root / "scan.db"
    runner.scan_repository(root, db, jobs=1)
    con = sqlite3.connect(db)
    try:
        rows = con.execute("SELECT dataset, job, step, mode FROM dataset_touches")
        return {tuple(r) for r in rows}
    finally:
        con.close()


def test_work_dataset_cataloged_and_deleted_in_one_job_is_no_cycle(
    tmp_path: Path,
) -> None:
    root = _copy(tmp_path, "01-job-local-work-dataset-cycle")
    report = _lineage(root)
    assert report.cycles == []
    assert report.dependencies == []
    assert "PROD.SHARED.WORK" not in report.datasets
    assert not {t for t in _touches(root) if t[0] == "PROD.SHARED.WORK"}


def test_create_in_a_branch_then_delete_after_it_stays_a_write() -> None:
    job = jcl_api.parse_jcl(
        "//A JOB 1\n//S0 EXEC PGM=CHK\n// IF (S0.RC = 0) THEN\n"
        "//S1 EXEC PGM=MK\n//O DD DSN=W.X,DISP=(NEW,CATLG)\n// ENDIF\n"
        "//S2 EXEC PGM=CLN\n//I DD DSN=W.X,DISP=(OLD,DELETE)\n"
    )
    report = jcl_api.build_lineage({"A": job})
    assert _writers(report, "W.X") == ["A"]


def test_control_cards_in_a_member_are_read(tmp_path: Path) -> None:
    root = _copy(tmp_path, "02-control-cards-in-member")
    report = _lineage(root / "jcl")
    assert _writers(report, "PROD.RPTA") == ["A.jcl"]
    assert _writers(report, "PROD.DST") == ["A.jcl"]
    touches = _touches(root)
    assert ("PROD.RPTA", "A", "S1", "write") in touches
    assert ("PROD.DST", "A", "S2", "write") in touches


def test_iehprogm_scratch_and_rename(tmp_path: Path) -> None:
    root = _copy(tmp_path, "03-iehprogm-scratch-rename")
    report = _lineage(root)
    assert _deleters(report, "PROD.OLDX") == ["A.jcl"]
    assert _deleters(report, "PROD.REN1") == ["A.jcl"]
    assert _writers(report, "PROD.REN2") == ["A.jcl"]
    touches = _touches(root)
    assert ("PROD.OLDX", "A", "S3", "delete") in touches
    assert ("PROD.REN2", "A", "S3", "write") in touches


def test_job_submitted_from_a_library_member(tmp_path: Path) -> None:
    root = _copy(tmp_path, "04-intrdr-member-submit")
    stream = jcl_api.load_job_stream(root / "jcl")
    assert stream.submitted_by == {"CHILD.jcl": "SUBMIT.jcl"}
    order = stream.lineage().run_order
    assert order.index("SUBMIT.jcl") < order.index("CHILD.jcl")


def test_ftp_adrdssu_and_db2_unload(tmp_path: Path) -> None:
    root = _copy(tmp_path, "05-ftp-adrdssu-dsnutilb")
    report = _lineage(root)
    assert _writers(report, "PROD.FTPIN") == ["A.jcl"]
    assert "A.jcl" in [u.job for u in report.datasets["PROD.FTPOUT"].readers]
    assert _writers(report, "PROD.REST.FILE1") == ["A.jcl"]
    assert _writers(report, "PROD.CPY.B") == ["A.jcl"]
    assert _deleters(report, "PROD.CPY.A") == ["A.jcl"]
    assert _writers(report, "PROD.UNLOAD") == ["A.jcl"]
    run_order_ok = any(
        d.producer == "C.jcl" and d.consumer == "A.jcl" for d in report.dependencies
    )
    assert run_order_ok


def test_iebcopy_without_sysin_and_idcams_print_outfile(tmp_path: Path) -> None:
    root = _copy(tmp_path, "06-iebcopy-default-idcams-print")
    report = _lineage(root)
    assert _writers(report, "PROD.O4") == ["A.jcl"]
    assert _writers(report, "PROD.O5") == ["A.jcl"]


def test_tso_commands_and_uss_copy(tmp_path: Path) -> None:
    root = _copy(tmp_path, "07-tso-bpxbatch-commands")
    report = _lineage(root)
    for dsn in ("PROD.TSO.NEW", "PROD.TSO.R2", "PROD.TSO.OUT", "PROD.OC.OUT"):
        assert _writers(report, dsn) == ["A.jcl"], dsn
    assert _deleters(report, "PROD.TSO.R1") == ["A.jcl"]
    assert "A.jcl" in [u.job for u in report.datasets["PROD.USS.IN"].readers]
    assert report.run_order.index("C.jcl") < report.run_order.index("A.jcl")


def test_steps_an_if_never_runs_write_nothing(tmp_path: Path) -> None:
    root = _copy(tmp_path, "08-never-true-if-steps")
    report = _lineage(root)
    assert report.datasets["PROD.SKIP1"].writers == []
    assert report.datasets["PROD.SKIP2"].writers == []
    modes = {t[0]: t[3] for t in _touches(root) if t[1] == "A"}
    assert "PROD.SKIP1" not in modes and modes["PROD.A"] == "write"


@pytest.mark.parametrize(
    ("text", "code"), [("S1.ABENDCC = S0C4", "S0C4"), ("ABENDCC EQ U0100", "U0100")]
)
def test_abendcc_parses(text: str, code: str) -> None:
    node = parse_condition(text)
    assert isinstance(node, AbendCodeCondition) and node.code == code


def test_irxjcl_parm_exec_is_launched() -> None:
    job = jcl_api.parse_jcl("//A JOB 1\n//S5 EXEC PGM=IRXJCL,PARM='REXX2 ARG'\n")
    step = next(jcl_api.iter_execution_steps(job.steps))
    found = jcl_api.step_launched_programs(step)
    assert [(p.name, p.kind) for p in found] == [("REXX2", "exec")]


def test_kept_symbol_at_the_end_of_a_name_has_no_period() -> None:
    job = jcl_api.parse_jcl(
        "//A JOB 1\n//S1 EXEC PGM=X\n//O DD DSN=PROD.D&LYYMMDD,DISP=(NEW,CATLG)\n"
        "//P DD DSN=PROD.E&LYYMMDD..X,DISP=(NEW,CATLG)\n"
    )
    exploded = job.explode(audit=False, system_provider=jcl_api.KeepSymbolProvider())
    step = next(jcl_api.iter_execution_steps(exploded.steps))
    names = [dd.dataset_name for dd in step.dd_statements]
    assert names == ["PROD.D&LYYMMDD", "PROD.E&LYYMMDD..X"]


def test_idcams_counts_every_command_and_mutation() -> None:
    job = jcl_api.parse_jcl(
        "//A JOB 1\n//S1 EXEC PGM=IDCAMS\n//IN DD DSN=P.IN,DISP=SHR\n"
        "//OUT DD DSN=P.OUT,DISP=OLD\n//SYSIN DD *\n  DELETE P.X\n"
        "  DEFINE CLUSTER (NAME(P.X) INDEXED KEYS(8 0))\n"
        "  REPRO INFILE(IN) OUTFILE(OUT)\n  ALTER P.A NEWNAME(P.B)\n"
        "  VERIFY DATASET(P.X)\n/*\n"
    )
    result = jcl_api.analyze_job(job)[0]
    assert result.summary == "IDCAMS: 5 dataset mutations, 5 commands"
