"""DD overrides on an unexpanded PROC call (``scan/jcl_datasets.py``,
``scan/metrics.py`` step ordering, and ``jcl_api.dataset_dds``)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from lucille.jcl import api as jcl_api
from lucille.scan import jcl as scan_jcl
from lucille.scan import runner
from lucille.scan.api import scan_repository

PAYPROC = (
    "//PAYPROC  PROC\n"
    "//STEP     EXEC PGM=PAYRD\n"
    "//PAYIN    DD DSN=PROD.T6.MASTER,DISP=SHR\n"
)

OVR_JOB = (
    "//OVR      JOB (ACCT),'PROC OVERRIDES',CLASS=A\n"
    "//S1       EXEC MISSPROC\n"
    "//STEP1.IN    DD DSN=PROD.T6.IN\n"
    "//STEP1.OUT   DD DSN=PROD.T6.OUT,DISP=(NEW,CATLG)\n"
    "//STEP1.SHR   DD DSN=PROD.T6.SHR,DISP=SHR\n"
    "//STEP1.LIB   DD DSN=PROD.T6.LIB1,DISP=SHR\n"
    "//            DD DSN=PROD.T6.LIB2,DISP=SHR\n"
    "//STEP2.GDG   DD DSN=PROD.T6.HIST(+1),DISP=(NEW,CATLG)\n"
    "//STEP1.SYSIN DD DSN=PROD.T6.CTL(M1),DISP=SHR\n"
    "//STEP1.DUM   DD DUMMY,DSN=PROD.T6.DUMMY\n"
    "//STEP1.ALIAS DD DDNAME=REALIN\n"
    "//STEP1.BACK  DD DSN=*.STEP1.IN\n"
    "//STEP1.TMP   DD DSN=&&T6TMP,DISP=(NEW,PASS)\n"
    "//UNQ         DD DSN=PROD.T6.UNQ\n"
    "//S2       EXEC PAYPROC\n"
    "//STEP.PAYIN  DD DSN=PROD.T6.EXPOVR\n"
    "//STEP.NEWDD  DD DSN=PROD.T6.ADDED,DISP=SHR\n"
    "//NOSUCH.X    DD DSN=PROD.T6.ORPHAN,DISP=SHR\n"
)


def test_dataset_dds_is_public_and_returns_overrides_in_source_order() -> None:
    job = jcl_api.parse_jcl(OVR_JOB)
    s1 = job.steps[0]
    dds = jcl_api.dataset_dds(s1)
    names_and_dsns = [(dd.name, dd.dataset_name) for dd in dds]
    assert ("STEP1.IN", "PROD.T6.IN") in names_and_dsns
    assert ("", "PROD.T6.LIB2") in names_and_dsns
    assert ("UNQ", "PROD.T6.UNQ") in names_and_dsns
    assert [dd.line_number for dd in dds] == sorted(dd.line_number for dd in dds)


def test_unexpanded_proc_overrides_produce_dataset_rows() -> None:
    ext = scan_jcl.extract_job(OVR_JOB, "jcl/OVR.jcl", "OVR", {"PAYPROC": PAYPROC})
    ds_rows = [
        c
        for c in ext.connections
        if c.type in ("creates_dataset", "depends_on_dataset")
    ]
    by_target = {c.target_name: c for c in ds_rows}

    # No-DISP qualified override -> depends_on_dataset + disp_inherited (not disp_defaulted)
    in_row = by_target["PROD.T6.IN"]
    assert in_row.type == "depends_on_dataset"
    assert in_row.detail["step"] == "S1.STEP1"
    assert in_row.detail["ddname"] == "IN"
    assert in_row.detail["proc"] == "MISSPROC"
    assert in_row.detail["disp"] is None
    assert in_row.detail.get("disp_inherited") is True
    assert "disp_defaulted" not in in_row.detail
    assert in_row.line == 3

    # Coded DISP=(NEW,CATLG) -> creates_dataset, no disp_inherited/disp_defaulted
    out_row = by_target["PROD.T6.OUT"]
    assert out_row.type == "creates_dataset"
    assert out_row.detail["step"] == "S1.STEP1"
    assert out_row.detail["ddname"] == "OUT"
    assert out_row.detail["proc"] == "MISSPROC"
    assert "disp_inherited" not in out_row.detail
    assert "disp_defaulted" not in out_row.detail
    assert out_row.line == 4

    # Coded DISP=SHR -> depends_on_dataset
    shr_row = by_target["PROD.T6.SHR"]
    assert shr_row.type == "depends_on_dataset"
    assert shr_row.detail["step"] == "S1.STEP1"
    assert shr_row.detail["ddname"] == "SHR"
    assert shr_row.line == 5

    # Concatenation member inherits both procstep and bare ddname
    for dsn, expected_line in (("PROD.T6.LIB1", 6), ("PROD.T6.LIB2", 7)):
        lib_row = by_target[dsn]
        assert lib_row.type == "depends_on_dataset"
        assert lib_row.detail["step"] == "S1.STEP1"
        assert lib_row.detail["ddname"] == "LIB"
        assert lib_row.line == expected_line

    # STEP2.GDG -> S1.STEP2 with gdg_base and generation
    gdg_row = by_target["PROD.T6.HIST(+1)"]
    assert gdg_row.type == "creates_dataset"
    assert gdg_row.detail["step"] == "S1.STEP2"
    assert gdg_row.detail["ddname"] == "GDG"
    assert gdg_row.detail["gdg_base"] == "PROD.T6.HIST"
    assert gdg_row.detail["generation"] == "+1"
    assert gdg_row.line == 8

    # STEP1.SYSIN -> depends_on_dataset plus reads_file with bare dd_name and qualified step_name
    ctl_row = by_target["PROD.T6.CTL(M1)"]
    assert ctl_row.type == "depends_on_dataset"
    assert ctl_row.detail["step"] == "S1.STEP1"
    assert ctl_row.detail["ddname"] == "SYSIN"
    reads_file = [
        c
        for c in ext.connections
        if c.type == "reads_file" and c.target_name == "PROD.T6.CTL(M1)"
    ]
    assert len(reads_file) == 1
    assert reads_file[0].detail == {
        "dd_name": "SYSIN",
        "dataset_name": "PROD.T6.CTL(M1)",
        "step_name": "S1.STEP1",
    }

    # DUMMY, DDNAME=, and *. backward references emit no dataset row
    assert "PROD.T6.DUMMY" not in by_target
    assert "REALIN" not in by_target
    assert not any(c.target_name.startswith("*.") for c in ds_rows)

    # Temporary override keeps temporary=True
    tmp_row = by_target["&&T6TMP"]
    assert tmp_row.type == "creates_dataset"
    assert tmp_row.detail["step"] == "S1.STEP1"
    assert tmp_row.detail["ddname"] == "TMP"
    assert tmp_row.detail["temporary"] is True

    # Unqualified DD on unexpanded PROC -> step S1 + disp_inherited
    unq_row = by_target["PROD.T6.UNQ"]
    assert unq_row.type == "depends_on_dataset"
    assert unq_row.detail["step"] == "S1"
    assert unq_row.detail["ddname"] == "UNQ"
    assert unq_row.detail.get("disp_inherited") is True
    assert "disp_defaulted" not in unq_row.detail

    # Expanded PROC S2 overrides and added DD appear once each with no double rows
    expovr = [c for c in ds_rows if c.target_name == "PROD.T6.EXPOVR"]
    added = [c for c in ds_rows if c.target_name == "PROD.T6.ADDED"]
    assert len(expovr) == 1
    assert expovr[0].type == "depends_on_dataset"
    assert expovr[0].detail["step"] == "S2.STEP"
    assert expovr[0].detail["disp"] == "SHR"
    assert "disp_inherited" not in expovr[0].detail
    assert len(added) == 1
    assert added[0].type == "depends_on_dataset"
    assert added[0].detail["step"] == "S2.STEP"
    assert added[0].detail["ddname"] == "NEWDD"


def test_expansion_failure_emits_overrides_for_resolved_proc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scan_jcl, "_explode", lambda job, loader: ([], None, "failed"))
    job = (
        "//FAILJ    JOB 1\n"
        "//S2       EXEC PAYPROC\n"
        "//STEP.PAYIN  DD DSN=PROD.T6.EXPOVR\n"
        "//STEP.NEWDD  DD DSN=PROD.T6.ADDED,DISP=(NEW,CATLG)\n"
    )
    ext = scan_jcl.extract_job(job, "jcl/FAILJ.jcl", "FAILJ", {"PAYPROC": PAYPROC})
    ds_rows = [
        c
        for c in ext.connections
        if c.type in ("creates_dataset", "depends_on_dataset")
    ]
    by_target = {c.target_name: c for c in ds_rows}
    assert len(ds_rows) == 2
    assert by_target["PROD.T6.EXPOVR"].type == "depends_on_dataset"
    assert by_target["PROD.T6.EXPOVR"].detail["step"] == "S2.STEP"
    assert by_target["PROD.T6.EXPOVR"].detail["ddname"] == "PAYIN"
    assert by_target["PROD.T6.EXPOVR"].detail.get("disp_inherited") is True
    assert by_target["PROD.T6.ADDED"].type == "creates_dataset"
    assert by_target["PROD.T6.ADDED"].detail["step"] == "S2.STEP"
    assert by_target["PROD.T6.ADDED"].detail["ddname"] == "NEWDD"


def test_dataset_touches_seq_orders_unexpanded_proc_before_later_steps(
    tmp_path: Path,
) -> None:
    (tmp_path / "jcl").mkdir()
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc" / "PAYPROC.prc").write_text(PAYPROC, encoding="utf-8")
    (tmp_path / "jcl" / "OVR.jcl").write_text(
        "//OVR      JOB (ACCT),'PROC OVERRIDES',CLASS=A\n"
        "//JOBLIB   DD DSN=SYS1.APP.LOADLIB,DISP=SHR\n"
        "//S1       EXEC MISSPROC\n"
        "//STEP1.IN  DD DSN=PROD.T6.IN\n"
        "//STEP2.GDG DD DSN=PROD.T6.HIST(+1),DISP=(NEW,CATLG)\n"
        "//UNQ       DD DSN=PROD.T6.UNQ\n"
        "//S2       EXEC PAYPROC\n"
        "//STEP.PAYIN DD DSN=PROD.T6.EXPOVR\n",
        encoding="utf-8",
    )
    db = tmp_path / "scan.db"
    scan_repository(tmp_path, db)
    with sqlite3.connect(db) as con:
        rows = con.execute(
            "SELECT step, seq, ddname, dataset, mode FROM dataset_touches "
            "WHERE job = 'OVR' ORDER BY seq, id"
        ).fetchall()

    seq_by_step = {step: seq for step, seq, *_ in rows if step}
    # S1.STEP1, S1.STEP2, S1 precede S2.STEP and JOBLIB does not shift step 1
    assert seq_by_step == {
        "S1.STEP1": 1,
        "S1.STEP2": 2,
        "S1": 3,
        "S2.STEP": 4,
    }


def test_extract_version_is_at_least_18() -> None:
    assert runner.EXTRACT_VERSION >= 18
