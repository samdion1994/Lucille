"""Floorplan batch roles and scratch filtering agreement with graph and lineage
(``batch._role``, ``scan_data.is_scratch``, F2/F3)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lucille.scan.api import scan_repository
from lucille.workspace.floorplan.batch import _role, build_batch
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.scan_data import ScanLink, is_scratch, load_scan


def _link(
    type_: str,
    target: str,
    detail: dict[str, Any] | None = None,
) -> ScanLink:
    return ScanLink(1, "", type_, target, "dataset", None, "external", 10, detail or {})


def test_batch_role_and_is_scratch_unit_cases() -> None:
    # written_by on a non-create row (SHR/OLD) -> writes
    assert (
        _role(
            _link(
                "depends_on_dataset",
                "PROD.T7.SORTED",
                {"disp": "OLD", "written_by": "SORT"},
            )
        )
        == "writes"
    )
    assert (
        _role(
            _link(
                "depends_on_dataset",
                "PROD.T7.KSDS",
                {"disp": "SHR", "written_by": "IDCAMS REPRO OUTFILE"},
            )
        )
        == "writes"
    )
    # written_by with (NEW,CATLG) stays creates
    assert (
        _role(
            _link(
                "creates_dataset",
                "POST.SORTED",
                {"disp": "(NEW,CATLG)", "written_by": "SORT"},
            )
        )
        == "creates"
    )
    # scratch marker -> is_scratch True and _role None (even for (NEW,PASS)/(OLD,DELETE))
    pass_row = _link(
        "creates_dataset",
        "PROD.T7.PASSDROP",
        {"disp": "NEW,PASS", "scratch": True},
    )
    assert is_scratch(pass_row) is True
    assert _role(pass_row) is None

    # Fallback without scratch marker still uses DISP rule for old DBs
    assert is_scratch(_link("creates_dataset", "A.B", {"disp": "NEW"})) is True
    assert is_scratch(_link("creates_dataset", "A.B", {"disp": "(NEW,CATLG)"})) is False

    # IEFBR14 (MOD,DELETE) still deletes
    assert (
        _role(_link("creates_dataset", "PROD.T7.OLD", {"disp": "(MOD,DELETE)"}))
        == "deletes"
    )


def _write_task7_fixture(root: Path) -> None:
    (root / "jcl").mkdir()
    (root / "proc").mkdir()
    (root / "proc" / "SORTPRC.prc").write_text(
        "//SORTPRC  PROC\n"
        "//SRT      EXEC PGM=SORT\n"
        "//SORTIN   DD DSN=PROD.T7.SEQ,DISP=SHR\n"
        "//SORTOUT  DD DSN=PROD.T7.PSORT,DISP=OLD\n"
        "//SYSOUT   DD SYSOUT=*\n",
        encoding="utf-8",
    )
    (root / "jcl" / "LOADJOB.jcl").write_text(
        "//LOADJOB  JOB (ACCT),'UTILITY OUTPUTS',CLASS=A\n"
        "//S1       EXEC PGM=IDCAMS\n"
        "//SYSPRINT DD SYSOUT=*\n"
        "//IN       DD DSN=PROD.T7.SEQ,DISP=SHR\n"
        "//OUT      DD DSN=PROD.T7.KSDS,DISP=SHR\n"
        "//SYSIN    DD *\n"
        "  REPRO INFILE(IN) OUTFILE(OUT)\n"
        "/*\n"
        "//S2       EXEC PGM=SORT\n"
        "//SYSOUT   DD SYSOUT=*\n"
        "//SORTIN   DD DSN=PROD.T7.SEQ,DISP=SHR\n"
        "//SORTOUT  DD DSN=PROD.T7.SORTED,DISP=OLD\n"
        "//SYSIN    DD *\n"
        "  SORT FIELDS=COPY\n"
        "/*\n"
        "//S3       EXEC SORTPRC\n",
        encoding="utf-8",
    )
    (root / "jcl" / "READJOB.jcl").write_text(
        "//READJOB  JOB (ACCT),'READS UTILITY OUTPUTS',CLASS=A\n"
        "//S1       EXEC PGM=IEBGENER\n"
        "//SYSPRINT DD SYSOUT=*\n"
        "//SYSUT1   DD DSN=PROD.T7.KSDS,DISP=SHR\n"
        "//         DD DSN=PROD.T7.SORTED,DISP=SHR\n"
        "//         DD DSN=PROD.T7.PSORT,DISP=SHR\n"
        "//SYSUT2   DD SYSOUT=*\n"
        "//SYSIN    DD DUMMY\n",
        encoding="utf-8",
    )
    (root / "jcl" / "PASSJOB.jcl").write_text(
        "//PASSJOB  JOB (ACCT),'NEW PASS',CLASS=A\n"
        "//S1       EXEC PGM=MAKER\n"
        "//KEEP     DD DSN=PROD.T7.PASSKEEP,DISP=(NEW,PASS),UNIT=SYSDA\n"
        "//DROP     DD DSN=PROD.T7.PASSDROP,DISP=(NEW,PASS),UNIT=SYSDA\n"
        "//JOBEND   DD DSN=PROD.T7.PASSEND,DISP=(NEW,PASS),UNIT=SYSDA\n"
        "//S2       EXEC PGM=USER\n"
        "//KEEP     DD DSN=PROD.T7.PASSKEEP,DISP=(OLD,CATLG)\n"
        "//DROP     DD DSN=PROD.T7.PASSDROP,DISP=(OLD,DELETE)\n"
        "//JOBEND   DD DSN=PROD.T7.PASSEND,DISP=(OLD,PASS)\n",
        encoding="utf-8",
    )
    (root / "jcl" / "USEJOB.jcl").write_text(
        "//USEJOB   JOB (ACCT),'READS PASSED',CLASS=A\n"
        "//S1       EXEC PGM=IEBGENER\n"
        "//SYSPRINT DD SYSOUT=*\n"
        "//SYSUT1   DD DSN=PROD.T7.PASSKEEP,DISP=SHR\n"
        "//         DD DSN=PROD.T7.PASSDROP,DISP=SHR\n"
        "//         DD DSN=PROD.T7.PASSEND,DISP=SHR\n"
        "//SYSUT2   DD SYSOUT=*\n"
        "//SYSIN    DD DUMMY\n",
        encoding="utf-8",
    )


def test_task7_fixture_handoffs_and_datasets_match_lineage(tmp_path: Path) -> None:
    _write_task7_fixture(tmp_path)
    db = tmp_path / "scan.db"
    scan_repository(tmp_path, db)
    scan = load_scan(db)
    model = build_batch(scan, tmp_path)
    graph = build_graph(scan, tmp_path)

    # Batch step roles for SORTED (S2) and PSORT (S3.SRT inside SORTPRC) are writes
    load_job = model.jobs["jcl/LOADJOB.jcl"]
    roles = {
        (step.name, u.ddname, u.base): u.role
        for step in load_job.steps
        for u in step.uses
    }
    assert roles[("S1", "OUT", "PROD.T7.KSDS")] == "writes"
    assert roles[("S2", "SORTOUT", "PROD.T7.SORTED")] == "writes"
    assert roles[("S3.SRT", "SORTOUT", "PROD.T7.PSORT")] == "writes"

    # Handoffs match lineage: KSDS, SORTED, PSORT, PASSKEEP only (no PASSDROP/PASSEND)
    handoffs = {(h.writer, h.reader, h.dataset) for h in model.handoffs}
    assert handoffs == {
        ("jcl/LOADJOB.jcl", "jcl/READJOB.jcl", "PROD.T7.KSDS"),
        ("jcl/LOADJOB.jcl", "jcl/READJOB.jcl", "PROD.T7.SORTED"),
        ("jcl/LOADJOB.jcl", "jcl/READJOB.jcl", "PROD.T7.PSORT"),
        ("jcl/PASSJOB.jcl", "jcl/USEJOB.jcl", "PROD.T7.PASSKEEP"),
    }

    # Graph job-to-job handoff data links agree with batch handoffs
    job_links = {
        (lnk["a"][2:], lnk["b"][2:], name)
        for lnk in graph["links"]
        if lnk.get("k") == "data"
        and lnk.get("handoff")
        and lnk["a"].startswith("f:jcl/")
        and lnk["b"].startswith("f:jcl/")
        for name in lnk.get("names", [])
    }
    assert job_links == handoffs

    # graph.datasets: PASSDROP and PASSEND have no lasting writer
    by_name = {d["name"]: d for d in graph["datasets"]}
    assert by_name["PROD.T7.PASSKEEP"]["writers"] == ["jcl/PASSJOB.jcl"]
    assert by_name["PROD.T7.PASSDROP"]["writers"] == []
    assert by_name["PROD.T7.PASSEND"]["writers"] == []
    assert "jcl/PASSJOB.jcl" not in by_name["PROD.T7.PASSDROP"]["readers"]
    assert "jcl/PASSJOB.jcl" not in by_name["PROD.T7.PASSEND"]["readers"]
