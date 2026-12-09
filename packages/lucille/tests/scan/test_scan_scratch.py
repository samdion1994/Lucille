"""Scan-time job-internal scratch marking (``scratch_dds`` -> ``detail.scratch``)
and propagation onto derived ``COBOL_DATASET_*`` rows."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from lucille.scan import jcl as scan_jcl
from lucille.scan import runner
from lucille.scan.api import scan_repository

PASSJOB = (
    "//PASSJOB  JOB (ACCT),'NEW PASS',CLASS=A\n"
    "//S1       EXEC PGM=MAKER\n"
    "//KEEP     DD DSN=PROD.T7.PASSKEEP,DISP=(NEW,PASS),UNIT=SYSDA\n"
    "//DROP     DD DSN=PROD.T7.PASSDROP,DISP=(NEW,PASS),UNIT=SYSDA\n"
    "//JOBEND   DD DSN=PROD.T7.PASSEND,DISP=(NEW,PASS),UNIT=SYSDA\n"
    "//S2       EXEC PGM=USER\n"
    "//KEEP     DD DSN=PROD.T7.PASSKEEP,DISP=(OLD,CATLG)\n"
    "//DROP     DD DSN=PROD.T7.PASSDROP,DISP=(OLD,DELETE)\n"
    "//JOBEND   DD DSN=PROD.T7.PASSEND,DISP=(OLD,PASS)\n"
)


def _ds_rows(ext: scan_jcl.JclExtract) -> dict[tuple[str, str, str], dict[str, object]]:
    return {
        (
            str(c.detail.get("step") or ""),
            str(c.detail.get("ddname") or ""),
            c.target_name,
        ): c.detail
        for c in ext.connections
        if c.type in ("creates_dataset", "depends_on_dataset")
    }


def test_new_pass_kept_vs_deleted_vs_job_end() -> None:
    ext = scan_jcl.extract_job(PASSJOB, "jcl/PASSJOB.jcl", "PASSJOB", {})
    rows = _ds_rows(ext)

    # (NEW,PASS) followed by (OLD,CATLG): neither row is scratch
    assert "scratch" not in rows[("S1", "KEEP", "PROD.T7.PASSKEEP")]
    assert "scratch" not in rows[("S2", "KEEP", "PROD.T7.PASSKEEP")]

    # (NEW,PASS) followed by (OLD,DELETE): both rows are scratch
    assert rows[("S1", "DROP", "PROD.T7.PASSDROP")].get("scratch") is True
    assert rows[("S2", "DROP", "PROD.T7.PASSDROP")].get("scratch") is True

    # (NEW,PASS) followed by (OLD,PASS): both rows are scratch
    assert rows[("S1", "JOBEND", "PROD.T7.PASSEND")].get("scratch") is True
    assert rows[("S2", "JOBEND", "PROD.T7.PASSEND")].get("scratch") is True


def test_if_branch_scratch_follows_lineage_path_rule() -> None:
    # From #442: THEN scratch does not mask ELSE reader; a THEN branch keeping
    # an outer (NEW,PASS) on a compatible path keeps it from being scratch.
    job = (
        "//CONDJOB  JOB 1\n"
        "//S0       EXEC PGM=CHK\n"
        "//OUTER    DD DSN=APP.KEPT,DISP=(NEW,PASS)\n"
        "// IF (S0.RC = 0) THEN\n"
        "//S1       EXEC PGM=MK\n"
        "//O        DD DSN=APP.DATA,DISP=(NEW,PASS)\n"
        "//K        DD DSN=APP.KEPT,DISP=(OLD,CATLG)\n"
        "// ELSE\n"
        "//S2       EXEC PGM=RD\n"
        "//I        DD DSN=APP.DATA,DISP=SHR\n"
        "// ENDIF\n"
    )
    ext = scan_jcl.extract_job(job, "jcl/CONDJOB.jcl", "CONDJOB", {})
    rows = _ds_rows(ext)

    assert rows[("S1", "O", "APP.DATA")].get("scratch") is True
    assert "scratch" not in rows[("S2", "I", "APP.DATA")]
    assert "scratch" not in rows[("S0", "OUTER", "APP.KEPT")]
    assert "scratch" not in rows[("S1", "K", "APP.KEPT")]


def test_expanded_proc_step_dd_is_marked_scratch() -> None:
    proc = (
        "//WORKPRC  PROC\n"
        "//P1       EXEC PGM=MK\n"
        "//W1       DD DSN=PROD.T7.PWORK,DISP=(NEW,PASS)\n"
        "//P2       EXEC PGM=CLN\n"
        "//W2       DD DSN=PROD.T7.PWORK,DISP=(OLD,DELETE)\n"
    )
    job = "//CALLJOB  JOB 1\n//S1       EXEC WORKPRC\n"
    ext = scan_jcl.extract_job(job, "jcl/CALLJOB.jcl", "CALLJOB", {"WORKPRC": proc})
    rows = _ds_rows(ext)

    assert rows[("S1.P1", "W1", "PROD.T7.PWORK")].get("scratch") is True
    assert rows[("S1.P2", "W2", "PROD.T7.PWORK")].get("scratch") is True


def test_unexpanded_override_gets_matching_key_and_no_disp_never_marked() -> None:
    job = (
        "//OVRSCR   JOB 1\n"
        "//S1       EXEC MISSPROC\n"
        "//STEP1.PASS DD DSN=PROD.T7.OVRP,DISP=(NEW,PASS)\n"
        "//STEP1.IN   DD DSN=PROD.T7.OVRIN\n"
    )
    ext = scan_jcl.extract_job(job, "jcl/OVRSCR.jcl", "OVRSCR", {})
    rows = _ds_rows(ext)

    assert rows[("S1.STEP1", "PASS", "PROD.T7.OVRP")].get("scratch") is True
    assert "scratch" not in rows[("S1.STEP1", "IN", "PROD.T7.OVRIN")]
    assert rows[("S1.STEP1", "IN", "PROD.T7.OVRIN")].get("disp_inherited") is True


def test_derived_cobol_row_copies_scratch(tmp_path: Path) -> None:
    (tmp_path / "cobol").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "cobol" / "MAKER.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. MAKER.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT F-KEEP ASSIGN TO KEEP.\n"
        "           SELECT F-DROP ASSIGN TO DROP.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD  F-KEEP.\n"
        "       01  R1 PIC X(80).\n"
        "       FD  F-DROP.\n"
        "       01  R2 PIC X(80).\n"
        "       PROCEDURE DIVISION.\n"
        "           OPEN OUTPUT F-KEEP F-DROP\n"
        "           WRITE R1\n"
        "           WRITE R2\n"
        "           CLOSE F-KEEP F-DROP\n"
        "           GOBACK.\n",
        encoding="utf-8",
    )
    (tmp_path / "jcl" / "PASSJOB.jcl").write_text(PASSJOB, encoding="utf-8")
    db = tmp_path / "scan.db"
    scan_repository(tmp_path, db)
    with sqlite3.connect(db) as con:
        rows = con.execute(
            "SELECT target_name, detail_json FROM connections "
            "WHERE type = 'COBOL_DATASET_WRITES'"
        ).fetchall()
    by_target = {target: json.loads(detail or "{}") for target, detail in rows}

    assert "scratch" not in by_target["PROD.T7.PASSKEEP"]
    assert by_target["PROD.T7.PASSDROP"].get("scratch") is True


def test_extract_version_is_19() -> None:
    assert runner.EXTRACT_VERSION >= 19
