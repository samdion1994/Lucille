"""Batch or online, for IMS programs: the region type each IMS entry point
reports (``detail["ims_region"]``), from JCL, the IMS system definition and
the code, strongest first (``lucille.scan.entry_points.ims_regions``)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from lucille.scan import api, runner
from lucille.scan.entry_points import BATCH_JOB, IMS_TRANSACTION, PROGRAM_ENTRY
from lucille.scan.map_cli import format_tree

from .test_scan_entry_points import IMS_DATA, IMS_LINKAGE, _cobol

MESSAGES = (
    "           CALL 'CBLTDLI' USING GU-FUNC IOPCB MSG-AREA.\n"
    "           CALL 'CBLTDLI' USING ISRT-FUNC IOPCB MSG-AREA."
)
DATABASE = "           CALL 'CBLTDLI' USING GN-FUNC IOPCB MSG-AREA SSA."
SYSGEN = """\
*  IMS STAGE 1: THE APPLICATIONS
         APPLCTN PSB=ACCTINQ,PGMTYPE=TP
         TRANSACT CODE=(ACCTINQ,ACCTIN2),MSGTYPE=(SNGLSEG,RESPONSE)
         APPLCTN PSB=FASTPGM,FPATH=YES
         TRANSACT CODE=FASTTRN
         APPLCTN PSB=MSGBMP,PGMTYPE=BATCH
         TRANSACT CODE=QUEUED
         APPLCTN PSB=NIGHTBMP,PGMTYPE=(BATCH,1)
         APPLCTN PSB=OUTSIDE,PGMTYPE=TP
         TRANSACT CODE=OUTTRN
"""
FILES = {
    "ims/IMSGEN": SYSGEN,
    "src/ACCTINQ.cbl": _cobol("ACCTINQ", MESSAGES, IMS_DATA, IMS_LINKAGE),
    "src/FASTPGM.cbl": _cobol("FASTPGM", MESSAGES, IMS_DATA, IMS_LINKAGE),
    # A transaction-oriented BMP: it reads messages, like an MPP.
    "src/MSGBMP.cbl": _cobol("MSGBMP", MESSAGES, IMS_DATA, IMS_LINKAGE),
    # A BMP that reads messages, defined nowhere but run by a job.
    "src/JOBBMP.cbl": _cobol("JOBBMP", MESSAGES, IMS_DATA, IMS_LINKAGE),
    # Message calls but no JCL and no system definition: the code alone.
    "src/LONEMPP.cbl": _cobol("LONEMPP", MESSAGES, IMS_DATA, IMS_LINKAGE),
    "src/NIGHTBMP.cbl": _cobol("NIGHTBMP", DATABASE, IMS_DATA, IMS_LINKAGE),
    "src/DLIPGM.cbl": _cobol("DLIPGM", DATABASE, IMS_DATA, IMS_LINKAGE),
    "src/DLIENT.cbl": _cobol(
        "DLIENT",
        "       MAIN-PARA.\n           ENTRY 'DLITCBL' USING IOPCB DBPCB.\n" + DATABASE,
        IMS_DATA,
        IMS_LINKAGE,
    ),
    "jcl/NIGHTLY.jcl": (
        "//NIGHTLY  JOB (ACCT),'IMS',CLASS=A\n"
        "//LOAD     EXEC PGM=DFSRRC00,PARM='DLI,DLIPGM,DLIPSB'\n"
        "//REORG    EXEC PGM=DFSRRC00,PARM=(DBB,DLIENT,DLIPSB)\n"
        "//POST     EXEC PGM=DFSRRC00,PARM='BMP,JOBBMP,BMPPSB'\n"
        "//BMP2     EXEC PGM=DFSRRC00,PARM='BMP,NIGHTBMP'\n"
    ),
}


@pytest.fixture(scope="module")
def db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("ims")
    for rel, text in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    db_path = root / "scan.db"
    runner.scan_repository(root, db_path, jobs=1)
    return db_path


def _graph(db: Path) -> api.ScanGraph:
    with closing(sqlite3.connect(db)) as con:
        return api.load_graph(con)


def _entries(db: Path) -> dict[tuple[str, str], api.EntryPoint]:
    return {(e.kind, e.name): e for e in api.find_entry_points(_graph(db))}


def _regions(db: Path) -> dict[str, api.ImsRegion]:
    graph = _graph(db)
    return {graph.files[i].name: r for i, r in api.ims_regions(graph).items()}


def test_an_extensionless_system_definition_is_scanned(db: Path) -> None:
    with closing(sqlite3.connect(db)) as con:
        [(language, kind)] = con.execute(
            "SELECT language, kind FROM files WHERE path = 'ims/IMSGEN'"
        ).fetchall()
    assert (language, kind) == ("defs", "imsgen")


def test_every_ims_program_gets_its_region(db: Path) -> None:
    regions = {name: (r.region, r.basis) for name, r in _regions(db).items()}
    assert regions == {
        "ACCTINQ": ("MPP", "sysgen"),
        "FASTPGM": ("IFP", "sysgen"),
        "MSGBMP": ("BMP", "sysgen"),  # its messages do not make it an MPP
        "NIGHTBMP": ("BMP", "jcl"),
        "JOBBMP": ("BMP", "jcl"),
        "LONEMPP": ("MPP", "code"),
        "DLIPGM": ("DLI", "jcl"),
        "DLIENT": ("DBB", "jcl"),  # the JCL is stronger than its ENTRY
    }
    regions_ = _regions(db)
    assert regions_["DLIENT"].evidence == [
        "job NIGHTLY: DFSRRC00 PARM=DBB",
        "ENTRY 'DLITCBL'",
    ]
    assert regions_["MSGBMP"].evidence == [
        "ims/IMSGEN: TRANSACT CODE=QUEUED (PGMTYPE=BATCH)",
        "reads and answers messages on its I/O PCB",
    ]
    assert not regions_["MSGBMP"].online
    assert regions_["FASTPGM"].online


def test_system_definition_transactions_are_entry_points(db: Path) -> None:
    entries = _entries(db)
    inq = entries[(IMS_TRANSACTION, "ACCTIN2")]
    assert inq.programs == ["ACCTINQ"]
    assert inq.path == "ims/IMSGEN"
    assert inq.detail["ims_region"] == "MPP"
    assert inq.detail["defined_region"] == "MPP"
    assert entries[(IMS_TRANSACTION, "FASTTRN")].detail["ims_region"] == "IFP"
    assert entries[(IMS_TRANSACTION, "QUEUED")].detail["ims_region"] == "BMP"
    # The program is not in the repository: the definition alone says.
    outside = entries[(IMS_TRANSACTION, "OUTTRN")]
    assert outside.programs == ["OUTSIDE"]
    assert outside.detail["ims_region_basis"] == "sysgen"
    # A program a defined transaction runs is no entry point of its own.
    assert (IMS_TRANSACTION, "ACCTINQ") in entries  # the code, not the program
    assert (IMS_TRANSACTION, "MSGBMP") not in entries
    assert (IMS_TRANSACTION, "FASTPGM") not in entries


def test_a_program_known_only_from_code_says_so(db: Path) -> None:
    entry = _entries(db)[(IMS_TRANSACTION, "LONEMPP")]
    assert entry.detail["ims_region"] == "MPP"
    assert entry.detail["ims_region_basis"] == "code"


def test_a_job_lists_its_ims_steps(db: Path) -> None:
    job = _entries(db)[(BATCH_JOB, "NIGHTLY")]
    assert [(s["program"], s["region"]) for s in job.detail["ims_steps"]] == [
        ("DLIPGM", "DLI"),
        ("DLIENT", "DBB"),
        ("JOBBMP", "BMP"),
        ("NIGHTBMP", "BMP"),
    ]
    # Run by a job, so neither a message program nor a DLITCBL entry.
    entries = _entries(db)
    assert (IMS_TRANSACTION, "JOBBMP") not in entries
    assert (PROGRAM_ENTRY, "DLIENT") not in entries


def test_a_defined_transaction_has_a_call_tree(db: Path) -> None:
    graph = _graph(db)
    entry = _entries(db)[(IMS_TRANSACTION, "ACCTINQ")]
    tree = api.build_tree(graph, entry)
    assert tree.root.kind == "transaction"
    assert tree.summary()["programs"] == ["ACCTINQ"]
    assert format_tree(tree).splitlines()[0] == "ims_transaction ACCTINQ  (ims/IMSGEN)"


def test_lu_entry_points_prints_the_region(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert api.entry_points_main(["--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert "[IMS MPP, online: sysgen]" in out
    assert "[IMS BMP, batch: sysgen]" in out
    assert "[IMS batch: DLI DLIPGM, DBB DLIENT, BMP JOBBMP, BMP NIGHTBMP]" in out
