"""No-DISP DD handling in JCL scanning (``scan/jcl_datasets.py``) and
``DDStatement.is_dummy`` (``jcl/model.py``)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from lucille.jcl import api as jcl_api
from lucille.jcl.api import DDStatement, Step
from lucille.scan import jcl_datasets, runner
from lucille.scan.api import scan_repository


def test_dd_statement_is_dummy() -> None:
    job = jcl_api.parse_jcl(
        "//J JOB 1\n"
        "//S1 EXEC PGM=IEFBR14\n"
        "//D1 DD DUMMY\n"
        "//D2 DD DUMMY,DSN=PROD.PAY.DUMMY\n"
        "//D3 DD DSN=PROD.PAY.REAL,DISP=SHR\n"
        "//D4 DD SYSOUT=*\n"
    )
    dds = {dd.name: dd for dd in job.steps[0].dd_statements}
    assert dds["D1"].is_dummy is True
    assert dds["D2"].is_dummy is True
    assert dds["D3"].is_dummy is False
    assert dds["D4"].is_dummy is False


def test_no_disp_dd_cases_via_dataset_connections() -> None:
    job = jcl_api.parse_jcl(
        "//NODISP   JOB (ACCT),'NO DISP CASES',CLASS=A\n"
        "//S1       EXEC PGM=NOSRC\n"
        "//STEPLIB  DD DSN=PROD.PAY.LOADLIB\n"
        "//SYSIN    DD DSN=PROD.PAY.CTL(S1)\n"
        "//BARE     DD DSN=PROD.PAY.BARE\n"
        "//ALLOC    DD DSN=PROD.PAY.ALLOC,SPACE=(TRK,(1,1)),UNIT=SYSDA\n"
        "//GEN      DD DSN=PROD.PAY.HIST(+1)\n"
        "//CODEDNEW DD DSN=PROD.PAY.CODEDNEW,DISP=NEW\n"
        "//KEPT     DD DSN=PROD.PAY.KEPT,DISP=(NEW,CATLG)\n"
        "//OMITSTAT DD DSN=PROD.PAY.OMIT,DISP=(,CATLG)\n"
        "//SHRDD    DD DSN=PROD.PAY.SHR,DISP=SHR\n"
        "//SYMDD    DD DSN=PROD.PAY.SYM,DISP=&D\n"
        "//TEMP     DD DSN=&&WORK\n"
        "//BACK     DD DSN=*.BARE\n"
        "//DUM      DD DUMMY,DSN=PROD.PAY.DUMMY\n"
        "//NUL      DD DSN=NULLFILE\n"
        "//OUT      DD SYSOUT=*\n"
        "//S2       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=PROD.PAY.MASTER,DISP=SHR\n"
        "//SYSUT2   DD DSN=PROD.PAY.COPY\n"
        "//SYSIN    DD *\n"
        "  GENERATE\n"
        "/*\n"
    )
    s1_rows = jcl_datasets.dataset_connections(
        job.steps[0], "NODISP", "job", None, {"step": "S1"}
    )
    by_dd = {
        (r.detail.get("ddname") or r.detail.get("dd_name"), r.type): r for r in s1_rows
    }

    # Permanent DSNs with omitted DISP -> creates_dataset + disp_defaulted: True
    for ddname, dsn in [
        ("STEPLIB", "PROD.PAY.LOADLIB"),
        ("SYSIN", "PROD.PAY.CTL(S1)"),
        ("BARE", "PROD.PAY.BARE"),
        ("ALLOC", "PROD.PAY.ALLOC"),
        ("GEN", "PROD.PAY.HIST(+1)"),
    ]:
        row = by_dd[(ddname, "creates_dataset")]
        assert row.target_name == dsn
        assert row.detail["disp"] is None
        assert row.detail.get("disp_defaulted") is True

    assert by_dd[("GEN", "creates_dataset")].detail["gdg_base"] == "PROD.PAY.HIST"
    assert by_dd[("GEN", "creates_dataset")].detail["generation"] == "+1"
    # SYSIN keeps its control-card reads_file row alongside the DD row
    assert ("SYSIN", "reads_file") in by_dd

    # &&TEMP with omitted DISP -> creates_dataset + temporary + disp_defaulted
    temp = by_dd[("TEMP", "creates_dataset")]
    assert temp.target_name == "&&WORK"
    assert temp.detail["temporary"] is True
    assert temp.detail.get("disp_defaulted") is True

    # Coded DISPs -> no disp_defaulted
    for ddname in ("CODEDNEW", "KEPT", "OMITSTAT"):
        row = by_dd[(ddname, "creates_dataset")]
        assert "disp_defaulted" not in row.detail

    for ddname in ("SHRDD", "SYMDD"):
        row = by_dd[(ddname, "depends_on_dataset")]
        assert "disp_defaulted" not in row.detail

    # Non-dataset DDs -> no rows at all (including DD DUMMY,DSN=X)
    all_dds = {r.detail.get("ddname") for r in s1_rows}
    assert not (all_dds & {"BACK", "DUM", "NUL", "OUT"})

    # Utility output DD with omitted DISP -> creates_dataset + written_by + disp_defaulted
    s2_rows = jcl_datasets.dataset_connections(
        job.steps[1], "NODISP", "job", None, {"step": "S2"}
    )
    s2_by_dd = {(r.detail.get("ddname"), r.type): r for r in s2_rows}
    sysut2 = s2_by_dd[("SYSUT2", "creates_dataset")]
    assert sysut2.target_name == "PROD.PAY.COPY"
    assert sysut2.detail["disp"] is None
    assert sysut2.detail["written_by"] == "IEBGENER"
    assert sysut2.detail.get("disp_defaulted") is True
    assert ("SYSIN", "creates_dataset") not in s2_by_dd
    assert ("SYSIN", "depends_on_dataset") not in s2_by_dd


def test_unexpanded_proc_override_does_not_default_to_create() -> None:
    step = Step(
        name="S5",
        procedure="MISSPROC",
        dd_statements=[
            DDStatement(name="PAYIN", dataset_name="PROD.PAY.MISSING"),
            DDStatement(
                name="PAYOUT",
                dataset_name="PROD.PAY.EXPLICIT",
                disposition=["NEW", "CATLG"],
            ),
        ],
    )
    rows = jcl_datasets.dataset_connections(step, "NODISP", "job", None, {"step": "S5"})
    by_dd = {r.detail["ddname"]: r for r in rows}

    # Inherited DISP is unknown -> keep depends_on_dataset + disp_inherited, no disp_defaulted
    assert by_dd["PAYIN"].type == "depends_on_dataset"
    assert by_dd["PAYIN"].detail["disp"] is None
    assert by_dd["PAYIN"].detail.get("disp_inherited") is True
    assert "disp_defaulted" not in by_dd["PAYIN"].detail

    # Explicit DISP on an unexpanded PROC override still follows coded DISP
    assert by_dd["PAYOUT"].type == "creates_dataset"
    assert "disp_defaulted" not in by_dd["PAYOUT"].detail
    assert "disp_inherited" not in by_dd["PAYOUT"].detail


def test_expanded_proc_inherits_disp_and_standalone_proc_defaults(
    tmp_path: Path,
) -> None:
    (tmp_path / "jcl").mkdir()
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc" / "PAYPROC.prc").write_text(
        "//PAYPROC  PROC\n"
        "//STEP     EXEC PGM=NOSRC\n"
        "//PAYIN    DD DSN=PROD.PAY.MASTER,DISP=SHR\n"
        "//WORK     DD DSN=PROD.PAY.PROCWORK\n",
        encoding="utf-8",
    )
    (tmp_path / "jcl" / "CALLER.jcl").write_text(
        "//CALLER   JOB 1\n"
        "//S4       EXEC PAYPROC\n"
        "//STEP.PAYIN DD DSN=PROD.PAY.OVER\n",
        encoding="utf-8",
    )
    db = tmp_path / "scan.db"
    scan_repository(tmp_path, db)
    with closing(sqlite3.connect(db)) as con:
        rows = con.execute(
            "SELECT source_name, type, target_name, detail_json "
            "FROM connections WHERE type IN ('creates_dataset', 'depends_on_dataset')"
        ).fetchall()

    parsed = [
        (src, kind, target, json.loads(detail or "{}"))
        for src, kind, target, detail in rows
    ]
    # Expanded PROC override keeps PROC's DISP=SHR -> depends_on_dataset, no disp_defaulted
    over = [r for r in parsed if r[0] == "CALLER" and r[2] == "PROD.PAY.OVER"]
    assert len(over) == 1
    assert over[0][1] == "depends_on_dataset"
    assert over[0][3]["disp"] == "SHR"
    assert "disp_defaulted" not in over[0][3]

    # Standalone PROC member's omitted-DISP DD uses the uniform NEW default
    proc_work = [r for r in parsed if r[0] == "PAYPROC" and r[2] == "PROD.PAY.PROCWORK"]
    assert len(proc_work) == 1
    assert proc_work[0][1] == "creates_dataset"
    assert proc_work[0][3].get("disp_defaulted") is True


def test_derived_cobol_dataset_rows_copy_disp_and_disp_defaulted(
    tmp_path: Path,
) -> None:
    (tmp_path / "cobol").mkdir()
    (tmp_path / "jcl").mkdir()
    (tmp_path / "cobol" / "PROG.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PROG.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT F-IN  ASSIGN TO FIN.\n"
        "           SELECT F-OUT ASSIGN TO FOUT.\n"
        "           SELECT F-LIT ASSIGN TO 'PROD.LIT.FILE'.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD  F-IN.\n"
        "       01  R1 PIC X(80).\n"
        "       FD  F-OUT.\n"
        "       01  R2 PIC X(80).\n"
        "       FD  F-LIT.\n"
        "       01  R3 PIC X(80).\n"
        "       PROCEDURE DIVISION.\n"
        "           OPEN INPUT F-IN F-LIT OUTPUT F-OUT\n"
        "           READ F-IN\n"
        "           READ F-LIT\n"
        "           WRITE R2 FROM R1\n"
        "           CLOSE F-IN F-LIT F-OUT\n"
        "           GOBACK.\n",
        encoding="utf-8",
    )
    (tmp_path / "jcl" / "RUN.jcl").write_text(
        "//RUN JOB 1\n"
        "//S1  EXEC PGM=PROG\n"
        "//FIN  DD DSN=PROD.IN.FILE,DISP=SHR\n"
        "//FOUT DD DSN=PROD.OUT.FILE\n",
        encoding="utf-8",
    )
    db = tmp_path / "scan.db"
    scan_repository(tmp_path, db)
    with closing(sqlite3.connect(db)) as con:
        rows = con.execute(
            "SELECT type, target_name, detail_json FROM connections "
            "WHERE type IN ('COBOL_DATASET_READS', 'COBOL_DATASET_WRITES')"
        ).fetchall()
    by_target = {
        target: (kind, json.loads(detail or "{}")) for kind, target, detail in rows
    }

    # Bound to DISP=SHR DD -> carries disp="SHR", no disp_defaulted
    assert by_target["PROD.IN.FILE"][0] == "COBOL_DATASET_READS"
    assert by_target["PROD.IN.FILE"][1]["disp"] == "SHR"
    assert "disp_defaulted" not in by_target["PROD.IN.FILE"][1]

    # Bound to no-DISP DD -> carries disp_defaulted=True and no disp key
    assert by_target["PROD.OUT.FILE"][0] == "COBOL_DATASET_WRITES"
    assert by_target["PROD.OUT.FILE"][1].get("disp_defaulted") is True
    assert "disp" not in by_target["PROD.OUT.FILE"][1]

    # Literal DSN -> carries neither disp nor disp_defaulted
    assert by_target["PROD.LIT.FILE"][0] == "COBOL_DATASET_READS"
    assert "disp" not in by_target["PROD.LIT.FILE"][1]
    assert "disp_defaulted" not in by_target["PROD.LIT.FILE"][1]


def test_extract_version_is_bumped() -> None:
    assert runner.EXTRACT_VERSION >= 17
