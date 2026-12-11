"""PROC members are templates, not dataset writers/readers on their own
(``scan_data.run_procs``, ``graph.dataset_links``, ``datasets._collect`` /
``_gdg_uses``; F8)."""

from __future__ import annotations

from pathlib import Path

from lucille.scan.api import scan_repository
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.scan_data import (
    ScanData,
    ScanFile,
    ScanLink,
    load_scan,
    run_procs,
)


def _file(fid: int, path: str, kind: str) -> ScanFile:
    return ScanFile(fid, path, "jcl", kind, Path(path).stem, "ok")


def _inc(src: int, dst: int, name: str, kind: str = "proc") -> ScanLink:
    return ScanLink(src, "", "includes", name, kind, dst, "resolved", 1, {})


def test_run_procs_direct_nested_cycle_and_orphans() -> None:
    files = [
        _file(1, "jcl/JOB1.jcl", "job"),
        _file(2, "proc/DIRECT.prc", "proc"),
        _file(3, "proc/OUTER.prc", "proc"),
        _file(4, "proc/INNER.prc", "proc"),
        _file(5, "proc/ORPHAN1.prc", "proc"),
        _file(6, "proc/ORPHAN2.prc", "proc"),
        _file(7, "jcl/INC.jcl", "member"),
        _file(8, "proc/CYC1.prc", "proc"),
        _file(9, "proc/CYC2.prc", "proc"),
    ]
    links = [
        _inc(1, 2, "DIRECT"),
        _inc(1, 3, "OUTER"),
        _inc(3, 4, "INNER"),
        _inc(5, 6, "ORPHAN2"),  # called only by an orphan PROC
        _inc(1, 7, "INC", kind="include"),  # non-proc include member
        _inc(1, 8, "CYC1"),
        _inc(8, 9, "CYC2"),
        _inc(9, 8, "CYC1"),
    ]
    assert run_procs(ScanData("/r", "t", files, links)) == {2, 3, 4, 8, 9}


def _write_task8_fixture(root: Path) -> None:
    (root / "jcl").mkdir()
    (root / "proc").mkdir()

    # Run PROCs: direct SORT, GDG writer, nested OUTER -> INNER, reader PAYPROC
    (root / "proc" / "SORTPRC.prc").write_text(
        "//SORTPRC  PROC\n"
        "//SRT      EXEC PGM=SORT\n"
        "//SORTIN   DD DSN=PROD.T7.SEQ,DISP=SHR\n"
        "//SORTOUT  DD DSN=PROD.T7.PSORT,DISP=OLD\n"
        "//SYSOUT   DD SYSOUT=*\n",
        encoding="utf-8",
    )
    (root / "proc" / "GDGPRC.prc").write_text(
        "//GDGPRC   PROC\n"
        "//WR       EXEC PGM=IEBGENER\n"
        "//SYSPRINT DD SYSOUT=*\n"
        "//SYSUT1   DD DSN=PROD.T7.SEQ,DISP=SHR\n"
        "//SYSUT2   DD DSN=PROD.T8.HIST(+1),DISP=(NEW,CATLG,DELETE)\n"
        "//SYSIN    DD DUMMY\n",
        encoding="utf-8",
    )
    (root / "proc" / "INNER.prc").write_text(
        "//INNER    PROC\n"
        "//MK       EXEC PGM=IEBGENER\n"
        "//SYSPRINT DD SYSOUT=*\n"
        "//SYSUT1   DD DSN=PROD.T7.SEQ,DISP=SHR\n"
        "//SYSUT2   DD DSN=PROD.T8.NEST,DISP=(NEW,CATLG,DELETE)\n"
        "//SYSIN    DD DUMMY\n",
        encoding="utf-8",
    )
    (root / "proc" / "OUTER.prc").write_text(
        "//OUTER    PROC\n//CALLIN   EXEC INNER\n",
        encoding="utf-8",
    )
    (root / "proc" / "PAYPROC.prc").write_text(
        "//PAYPROC  PROC\n"
        "//STEP     EXEC PGM=NOSRC\n"
        "//PAYIN    DD DSN=PROD.T8.MASTER,DISP=SHR\n",
        encoding="utf-8",
    )
    # Orphan PROC: no job runs it
    (root / "proc" / "ORPHPRC.prc").write_text(
        "//ORPHPRC  PROC\n"
        "//MK       EXEC PGM=IEBGENER\n"
        "//SYSPRINT DD SYSOUT=*\n"
        "//SYSUT1   DD DSN=PROD.T7.SEQ,DISP=SHR\n"
        "//SYSUT2   DD DSN=PROD.T8.ORPH,DISP=(NEW,CATLG,DELETE)\n"
        "//SYSIN    DD DUMMY\n",
        encoding="utf-8",
    )

    # Jobs
    (root / "jcl" / "LOADJOB.jcl").write_text(
        "//LOADJOB  JOB 1\n//S3       EXEC SORTPRC\n",
        encoding="utf-8",
    )
    (root / "jcl" / "READJOB.jcl").write_text(
        "//READJOB  JOB 1\n"
        "//S1       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=PROD.T7.PSORT,DISP=SHR\n"
        "//SYSUT2   DD SYSOUT=*\n"
        "//SYSIN    DD DUMMY\n",
        encoding="utf-8",
    )
    (root / "jcl" / "GDGJOB.jcl").write_text(
        "//GDGJOB   JOB 1\n//S1       EXEC GDGPRC\n//S2       EXEC OUTER\n",
        encoding="utf-8",
    )
    (root / "jcl" / "READ8.jcl").write_text(
        "//READ8    JOB 1\n"
        "//S1       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=PROD.T8.HIST(0),DISP=SHR\n"
        "//         DD DSN=PROD.T8.NEST,DISP=SHR\n"
        "//         DD DSN=PROD.T8.ORPH,DISP=SHR\n"
        "//SYSUT2   DD SYSOUT=*\n"
        "//SYSIN    DD DUMMY\n",
        encoding="utf-8",
    )
    (root / "jcl" / "MKMASTER.jcl").write_text(
        "//MKMASTER JOB 1\n"
        "//S1       EXEC PGM=IEBGENER\n"
        "//SYSUT1   DD DSN=PROD.T7.SEQ,DISP=SHR\n"
        "//SYSUT2   DD DSN=PROD.T8.MASTER,DISP=(NEW,CATLG,DELETE)\n"
        "//SYSIN    DD DUMMY\n",
        encoding="utf-8",
    )
    (root / "jcl" / "PAYJOB.jcl").write_text(
        "//PAYJOB   JOB 1\n//S1       EXEC PAYPROC\n",
        encoding="utf-8",
    )


def test_proc_writer_and_reader_make_no_handoff_and_orphan_stays_template(
    tmp_path: Path,
) -> None:
    _write_task8_fixture(tmp_path)
    db = tmp_path / "scan.db"
    scan_repository(tmp_path, db)
    graph = build_graph(load_scan(db), tmp_path)

    handoff_links = [
        (lnk["a"], lnk["b"], name)
        for lnk in graph["links"]
        if lnk.get("k") == "data" and lnk.get("handoff")
        for name in lnk.get("names", [])
    ]
    # No handoff has a PROC at either end (writer, reader, or orphan)
    assert not any(
        a.startswith("f:proc/") or b.startswith("f:proc/") for a, b, _ in handoff_links
    )
    # Job-to-job handoffs carry every real one
    assert set(handoff_links) == {
        ("f:jcl/LOADJOB.jcl", "f:jcl/READJOB.jcl", "PROD.T7.PSORT"),
        ("f:jcl/GDGJOB.jcl", "f:jcl/READ8.jcl", "PROD.T8.HIST"),
        ("f:jcl/GDGJOB.jcl", "f:jcl/READ8.jcl", "PROD.T8.NEST"),
        ("f:jcl/MKMASTER.jcl", "f:jcl/PAYJOB.jcl", "PROD.T8.MASTER"),
    }

    # graph.datasets: run PROCs excluded (incl. GDG uses); calling jobs & orphan PROC kept
    by_name = {d["name"]: d for d in graph["datasets"]}
    assert by_name["PROD.T7.PSORT"]["writers"] == ["jcl/LOADJOB.jcl"]
    assert by_name["PROD.T8.HIST"]["writers"] == ["jcl/GDGJOB.jcl"]
    assert by_name["PROD.T8.NEST"]["writers"] == ["jcl/GDGJOB.jcl"]
    assert "proc/PAYPROC.prc" not in by_name["PROD.T8.MASTER"]["readers"]
    assert "jcl/PAYJOB.jcl" in by_name["PROD.T8.MASTER"]["readers"]
    # Orphan PROC stays in graph.datasets as template evidence
    assert by_name["PROD.T8.ORPH"]["writers"] == ["proc/ORPHPRC.prc"]
    assert "proc/ORPHPRC.prc" in by_name["PROD.T7.SEQ"]["readers"]
    assert not any(
        p in by_name["PROD.T7.SEQ"]["readers"]
        for p in ("proc/SORTPRC.prc", "proc/GDGPRC.prc", "proc/INNER.prc")
    )
    # GDG uses exclude run PROC GDGPRC, keep calling job GDGJOB
    hist_members = {u["member"] for u in by_name["PROD.T8.HIST"]["uses"]}
    assert "proc/GDGPRC.prc" not in hist_members
    assert "jcl/GDGJOB.jcl" in hist_members

    # Plain PROC -> dataset card links stay intact
    plain_proc_links = {
        (lnk["a"], lnk["b"])
        for lnk in graph["links"]
        if lnk.get("k") == "data"
        and not lnk.get("handoff")
        and lnk["a"].startswith("f:proc/")
    }
    assert ("f:proc/SORTPRC.prc", "n:ext.datasets.PROD.T7.PSORT") in plain_proc_links
    assert ("f:proc/GDGPRC.prc", "n:ext.datasets.PROD.T8.HIST") in plain_proc_links
    assert ("f:proc/ORPHPRC.prc", "n:ext.datasets.PROD.T8.ORPH") in plain_proc_links

    # D3: CRUD matrix still keeps PROC rows unchanged
    crud_members = {m["name"] for m in graph["crud"]["members"]}
    assert {"SORTPRC", "ORPHPRC"} <= crud_members


def test_run_procs_ignores_include_member_and_failed_expansion() -> None:
    files = [
        _file(1, "jcl/OKJOB.jcl", "job"),
        _file(2, "proc/RAN.prc", "proc"),
        _file(3, "proc/COPIED.prc", "proc"),
        ScanFile(4, "jcl/BADJOB.jcl", "jcl", "job", "BADJOB", "partial",
                 "PROC expansion failed: RecursionError: loop"),
        _file(5, "proc/LOST.prc", "proc"),
        _file(6, "proc/SHARED.prc", "proc"),
    ]  # fmt: skip
    include_member = ScanLink(
        1, "", "includes", "COPIED", "proc", 3, "resolved", None,
        {"include_member": True},
    )  # fmt: skip
    links = [
        _inc(1, 2, "RAN"),
        include_member,  # INCLUDE MEMBER=COPIED: copies cards, runs nothing
        _inc(4, 5, "LOST"),  # a job whose PROC expansion failed
        _inc(4, 6, "SHARED"),
        _inc(1, 6, "SHARED"),  # but another job's expansion did run SHARED
    ]
    assert run_procs(ScanData("/r", "t", files, links)) == {2, 6}


def test_a_proc_of_a_job_whose_expansion_failed_keeps_its_uses(
    tmp_path: Path,
) -> None:
    (tmp_path / "jcl").mkdir()
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc" / "GOODPRC.prc").write_text(
        "//GOODPRC  PROC\n"
        "//GS       EXEC PGM=SORT\n"
        "//SORTIN   DD DSN=PROD.T9.ONLYGOOD,DISP=SHR\n"
        "//SORTOUT  DD DSN=PROD.T9.GOODOUT,DISP=OLD\n",
        encoding="utf-8",
    )
    (tmp_path / "proc" / "BADPRC.prc").write_text(
        "//BADPRC   PROC\n//B1       EXEC BADPRC\n", encoding="utf-8"
    )
    (tmp_path / "jcl" / "FAILJOB.jcl").write_text(
        "//FAILJOB  JOB 1\n//S1       EXEC GOODPRC\n//S2       EXEC BADPRC\n",
        encoding="utf-8",
    )
    db = tmp_path / "scan.db"
    scan_repository(tmp_path, db)
    scan = load_scan(db)
    job = next(f for f in scan.files if f.path == "jcl/FAILJOB.jcl")
    assert job.error.startswith("PROC expansion failed")  # the scan's own text
    assert run_procs(scan) == set()
    by_name = {d["name"]: d for d in build_graph(scan, tmp_path)["datasets"]}
    # no job row replaces GOODPRC's, so its own stay listed
    assert "proc/GOODPRC.prc" in by_name["PROD.T9.ONLYGOOD"]["readers"]
    assert "proc/GOODPRC.prc" in by_name["PROD.T9.GOODOUT"]["writers"]
