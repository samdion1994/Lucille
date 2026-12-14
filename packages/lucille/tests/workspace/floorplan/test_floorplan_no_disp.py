"""Floorplan handling of scratch/no-DISP DDs (``scan_data.is_scratch``,
``graph.py``, ``datasets.py``, ``batch.py``, ``crud.py``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lucille.scan.api import scan_repository
from lucille.workspace.floorplan.batch import _role, build_batch
from lucille.workspace.floorplan.crud import build_crud
from lucille.workspace.floorplan.graph import build_graph
from lucille.workspace.floorplan.scan_data import (
    ScanData,
    ScanFile,
    ScanLink,
    is_scratch,
    load_scan,
)


def _link(
    src: int,
    type_: str,
    target: str,
    detail: dict[str, Any] | None = None,
    *,
    kind: str = "dataset",
    to: int | None = None,
    line: int | None = 10,
) -> ScanLink:
    return ScanLink(src, "", type_, target, kind, to, "external", line, detail or {})


def test_is_scratch_rules_and_legacy_fallback() -> None:
    # Omitted DISP on new scan -> scratch
    assert is_scratch(
        _link(1, "creates_dataset", "A.B", {"disp": None, "disp_defaulted": True})
    )
    # Coded DISP=NEW (D1) -> scratch
    assert is_scratch(_link(1, "creates_dataset", "A.B", {"disp": "NEW"}))
    # Coded (NEW,DELETE,DELETE) -> scratch
    assert is_scratch(
        _link(1, "creates_dataset", "A.B", {"disp": "(NEW,DELETE,DELETE)"})
    )
    # Cataloged / passed / MOD / SHR -> not scratch
    assert not is_scratch(
        _link(1, "creates_dataset", "A.B", {"disp": "(NEW,CATLG,DELETE)"})
    )
    assert not is_scratch(_link(1, "creates_dataset", "A.B", {"disp": "(NEW,PASS)"}))
    assert not is_scratch(_link(1, "creates_dataset", "A.B", {"disp": "MOD"}))
    assert not is_scratch(_link(1, "depends_on_dataset", "A.B", {"disp": "SHR"}))
    # Legacy DB or unexpanded PROC override (neither disp nor disp_defaulted) -> False
    assert not is_scratch(_link(1, "depends_on_dataset", "A.B", {"disp": None}))
    assert not is_scratch(_link(1, "creates_dataset", "A.B", {}))
    # Derived COBOL_DATASET_* rows follow the same detail rule
    assert is_scratch(_link(1, "COBOL_DATASET_WRITES", "A.B", {"disp_defaulted": True}))
    assert is_scratch(_link(1, "COBOL_DATASET_READS", "A.B", {"disp_defaulted": True}))
    assert is_scratch(_link(1, "COBOL_DATASET_WRITES", "A.B", {"disp": "NEW"}))
    assert not is_scratch(_link(1, "COBOL_DATASET_READS", "A.B", {"disp": "SHR"}))
    # Literal DSN or old DB without disp / disp_defaulted -> not scratch
    assert not is_scratch(_link(1, "COBOL_DATASET_WRITES", "A.B", {}))
    assert not is_scratch(_link(1, "COBOL_DATASET_READS", "A.B", {}))


def _write_no_disp_fixture(root: Path) -> None:
    (root / "jcl").mkdir()
    (root / "proc").mkdir()
    (root / "cobol").mkdir()
    (root / "cobol" / "PAYWR.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PAYWR.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT PAY-IN  ASSIGN TO PAYIN.\n"
        "           SELECT PAY-OUT ASSIGN TO PAYOUT.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD  PAY-IN.\n"
        "       01  IN-REC             PIC X(80).\n"
        "       FD  PAY-OUT.\n"
        "       01  OUT-REC            PIC X(80).\n"
        "       PROCEDURE DIVISION.\n"
        "           OPEN INPUT PAY-IN\n"
        "           OPEN OUTPUT PAY-OUT\n"
        "           READ PAY-IN\n"
        "           WRITE OUT-REC FROM IN-REC\n"
        "           CLOSE PAY-IN PAY-OUT\n"
        "           GOBACK.\n",
        encoding="utf-8",
    )
    (root / "cobol" / "PAYRD.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PAYRD.\n"
        "       ENVIRONMENT DIVISION.\n"
        "       INPUT-OUTPUT SECTION.\n"
        "       FILE-CONTROL.\n"
        "           SELECT PAY-IN  ASSIGN TO PAYIN.\n"
        "       DATA DIVISION.\n"
        "       FILE SECTION.\n"
        "       FD  PAY-IN.\n"
        "       01  IN-REC             PIC X(80).\n"
        "       PROCEDURE DIVISION.\n"
        "           OPEN INPUT PAY-IN\n"
        "           READ PAY-IN\n"
        "           CLOSE PAY-IN\n"
        "           GOBACK.\n",
        encoding="utf-8",
    )
    (root / "proc" / "PAYPROC.prc").write_text(
        "//PAYPROC  PROC\n"
        "//STEP     EXEC PGM=PAYRD\n"
        "//PAYIN    DD DSN=PROD.PAY.MASTER,DISP=SHR\n",
        encoding="utf-8",
    )
    (root / "jcl" / "MKMASTER.jcl").write_text(
        "//MKMASTER JOB (ACCT),'WRITES MASTER',CLASS=A\n"
        "//S1       EXEC PGM=IEBGENER\n"
        "//SYSPRINT DD SYSOUT=*\n"
        "//SYSUT1   DD DSN=PROD.PAY.FEED,DISP=SHR\n"
        "//SYSUT2   DD DSN=PROD.PAY.MASTER,DISP=(NEW,CATLG,DELETE),\n"
        "//            SPACE=(TRK,(1,1))\n"
        "//SYSIN    DD DUMMY\n",
        encoding="utf-8",
    )
    (root / "jcl" / "NODISP.jcl").write_text(
        "//NODISP   JOB (ACCT),'NO DISP CASES',CLASS=A\n"
        "//S1       EXEC PGM=NOSRC\n"
        "//STEPLIB  DD DSN=PROD.PAY.LOADLIB\n"
        "//SYSIN    DD DSN=PROD.PAY.CTL(S1)\n"
        "//BARE     DD DSN=PROD.PAY.BARE\n"
        "//ALLOC    DD DSN=PROD.PAY.ALLOC,SPACE=(TRK,(1,1)),UNIT=SYSDA\n"
        "//GEN      DD DSN=PROD.PAY.HIST(+1)\n"
        "//CODEDNEW DD DSN=PROD.PAY.CODEDNEW,DISP=NEW\n"
        "//KEPT     DD DSN=PROD.PAY.KEPT,DISP=(NEW,CATLG)\n"
        "//TEMP     DD DSN=&&WORK\n"
        "//BACK     DD DSN=*.BARE\n"
        "//DUM      DD DUMMY,DSN=PROD.PAY.DUMMY\n"
        "//NUL      DD DSN=NULLFILE\n"
        "//S2       EXEC PGM=PAYWR\n"
        "//PAYIN    DD DSN=PROD.PAY.MASTER\n"
        "//PAYOUT   DD DSN=PROD.PAY.OUT\n"
        "//S3       EXEC PGM=IEBGENER\n"
        "//SYSPRINT DD SYSOUT=*\n"
        "//SYSUT1   DD DSN=PROD.PAY.MASTER,DISP=SHR\n"
        "//SYSUT2   DD DSN=PROD.PAY.COPY\n"
        "//SYSIN    DD DUMMY\n"
        "//S4       EXEC PAYPROC\n"
        "//STEP.PAYIN DD DSN=PROD.PAY.OVER\n"
        "//S5       EXEC MISSPROC\n"
        "//STEP.PAYIN DD DSN=PROD.PAY.MISSING\n",
        encoding="utf-8",
    )
    (root / "jcl" / "PAYREAD.jcl").write_text(
        "//PAYREAD  JOB (ACCT),'READS EVERYTHING',CLASS=A\n"
        "//S1       EXEC PGM=NOSRC2\n"
        "//IN1      DD DSN=PROD.PAY.BARE,DISP=SHR\n"
        "//IN2      DD DSN=PROD.PAY.ALLOC,DISP=SHR\n"
        "//IN3      DD DSN=PROD.PAY.HIST(0),DISP=SHR\n"
        "//IN4      DD DSN=PROD.PAY.CODEDNEW,DISP=SHR\n"
        "//IN5      DD DSN=PROD.PAY.KEPT,DISP=SHR\n"
        "//IN6      DD DSN=PROD.PAY.OUT,DISP=SHR\n"
        "//IN7      DD DSN=PROD.PAY.COPY,DISP=SHR\n"
        "//IN8      DD DSN=PROD.PAY.OVER,DISP=SHR\n"
        "//IN9      DD DSN=PROD.PAY.MISSING,DISP=SHR\n"
        "//IN10     DD DSN=PROD.PAY.LOADLIB,DISP=SHR\n",
        encoding="utf-8",
    )


def test_floorplan_no_disp_fixture_end_to_end(tmp_path: Path) -> None:
    _write_no_disp_fixture(tmp_path)
    db = tmp_path / "scan.db"
    scan_repository(tmp_path, db)
    scan = load_scan(db)
    model = build_batch(scan, tmp_path)
    graph = build_graph(scan, tmp_path)

    # Handoffs: NODISP -> PAYREAD carries ONLY PROD.PAY.KEPT (not CODEDNEW/BARE/COPY/OUT)
    handoffs = {(h.writer, h.reader, h.dataset) for h in model.handoffs}
    assert handoffs == {
        ("jcl/MKMASTER.jcl", "jcl/NODISP.jcl", "PROD.PAY.MASTER"),
        ("jcl/NODISP.jcl", "jcl/PAYREAD.jcl", "PROD.PAY.KEPT"),
    }

    # Graph data links: no spurious PAYWR handoffs on scratch DDs (OUT or MASTER)
    data_links = {
        (lnk["a"], lnk["b"], name)
        for lnk in graph["links"]
        if lnk.get("k") == "data" and lnk.get("handoff")
        for name in lnk.get("names", [])
    }
    assert ("f:cobol/PAYWR.cbl", "f:jcl/NODISP.jcl", "PROD.PAY.OUT") not in data_links
    assert ("f:cobol/PAYWR.cbl", "f:jcl/PAYREAD.jcl", "PROD.PAY.OUT") not in data_links
    assert (
        "f:jcl/MKMASTER.jcl",
        "f:cobol/PAYWR.cbl",
        "PROD.PAY.MASTER",
    ) not in data_links
    assert ("f:jcl/MKMASTER.jcl", "f:jcl/NODISP.jcl", "PROD.PAY.MASTER") in data_links
    assert ("f:jcl/MKMASTER.jcl", "f:cobol/PAYRD.cbl", "PROD.PAY.MASTER") in data_links
    assert ("f:jcl/NODISP.jcl", "f:jcl/PAYREAD.jcl", "PROD.PAY.KEPT") in data_links

    # graph.datasets: scratch DDs (and programs bound only through them) are neither
    # lasting writers nor readers; DUMMY/CTL gone
    by_name = {d["name"]: d for d in graph["datasets"]}
    assert by_name["PROD.PAY.OUT"]["readers"] == ["jcl/PAYREAD.jcl"]
    assert by_name["PROD.PAY.OUT"]["writers"] == []
    assert "cobol/PAYWR.cbl" not in by_name["PROD.PAY.MASTER"]["readers"]
    assert by_name["PROD.PAY.CODEDNEW"]["writers"] == []
    assert by_name["PROD.PAY.COPY"]["writers"] == []
    assert "jcl/NODISP.jcl" in by_name["PROD.PAY.MISSING"]["readers"]
    assert "PROD.PAY.DUMMY" not in by_name
    assert "PROD.PAY.CTL(S1)" not in by_name

    # CRUD cells: utility no-DISP and DISP=NEW get CD; program's own CRUD letters stay
    crud = graph["crud"]
    cells = {
        (crud["members"][m]["name"], crud["stores"][s]["name"]): letters
        for m, s, letters, _ in crud["cells"]
    }
    assert cells[("NODISP", "PROD.PAY.BARE")] == "CD"
    assert cells[("NODISP", "PROD.PAY.ALLOC")] == "CD"
    assert cells[("NODISP", "PROD.PAY.HIST(+1)")] == "CD"
    assert cells[("NODISP", "PROD.PAY.CODEDNEW")] == "CD"
    assert cells[("NODISP", "PROD.PAY.COPY")] == "CD"
    assert cells[("NODISP", "PROD.PAY.KEPT")] == "C"
    assert ("NODISP", "PROD.PAY.MISSING") in cells
    disp = {
        (crud["members"][m]["name"], crud["stores"][s]["name"]): uses
        for m, s, uses in crud["disp"]
    }
    assert disp[("NODISP", "PROD.PAY.MISSING")][0][:2] == ["S5.STEP", "PAYIN"]
    assert ("NODISP", "PROD.PAY.DUMMY") not in cells
    assert cells[("PAYWR", "PROD.PAY.MASTER")] == "R"
    assert cells[("PAYWR", "PROD.PAY.OUT")] == "C"


def test_legacy_db_without_disp_defaulted_keeps_previous_behavior() -> None:
    files = [ScanFile(1, "jcl/OLD.jcl", "jcl", "job", "OLD", "ok")]
    row = _link(
        1,
        "depends_on_dataset",
        "PROD.LEGACY",
        {"step": "S1", "ddname": "IN", "disp": None},
    )
    exec_row = ScanLink(
        1, "", "executes", "NOSRC", "program", None, "external", 1, {"step": "S1"}
    )
    assert not is_scratch(row)
    assert _role(row) == "reads"
    crud = build_crud(
        {"links": [], "nodes": []}, ScanData("/r", "t", files, [exec_row, row])
    )
    cells = {
        (crud["members"][m]["name"], crud["stores"][s]["name"]): letters
        for m, s, letters, _ in crud["cells"]
    }
    assert cells[("OLD", "PROD.LEGACY")] == "R"
