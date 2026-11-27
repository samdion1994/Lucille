"""Fixtures shared by the floorplan tests: a small checkout and its scan."""

from __future__ import annotations

from pathlib import Path

import pytest

from lucille.scan.api import scan_repository


def _program(name: str, body: str = "", copy: str = "") -> str:
    lines = [
        "       IDENTIFICATION DIVISION.",
        f"       PROGRAM-ID. {name}.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01  WS-X PIC X.",
    ]
    if copy:
        lines.append(f"       COPY {copy}.")
    lines += [
        "       PROCEDURE DIVISION.",
        body or "           CONTINUE.",
        "           GOBACK.",
    ]
    return "\n".join(lines) + "\n"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Two programs (one calls the other and copies a copybook), two jobs
    joined by a dataset, a CICS transaction."""
    root = tmp_path / "shop"
    (root / "cbl").mkdir(parents=True)
    (root / "cpy").mkdir()
    (root / "jcl").mkdir()
    (root / "csd").mkdir()
    (root / "cbl" / "ORDMAIN.cbl").write_text(
        _program(
            "ORDMAIN", "           CALL 'ORDCALC'\n           CALL 'NOWHERE'", "ORDREC"
        )
    )
    (root / "cbl" / "ORDCALC.cbl").write_text(_program("ORDCALC"))
    (root / "cpy" / "ORDREC.cpy").write_text(
        "       01  ORD-REC.\n           05  ORD-ID PIC 9(5).\n"
    )
    (root / "jcl" / "ORDJOB.jcl").write_text(
        "//ORDJOB   JOB (ACCT),'ORDERS',CLASS=A\n"
        "//STEP010  EXEC PGM=ORDMAIN\n"
        "//OUT      DD  DSN=PROD.ORDERS(+1),DISP=(NEW,CATLG)\n"
        "//STEP020  EXEC PGM=SORT\n"
    )
    (root / "jcl" / "RPTJOB.jcl").write_text(
        "//RPTJOB   JOB (ACCT),'REPORT',CLASS=A\n"
        "//STEP010  EXEC PGM=IEFBR14\n"
        "//IN       DD  DSN=PROD.ORDERS(0),DISP=SHR\n"
    )
    (root / "csd" / "SHOP.csd").write_text(
        "DEFINE TRANSACTION(ORD1) GROUP(SHOP) PROGRAM(ORDMAIN)\n"
    )
    return root


@pytest.fixture
def db(repo: Path, tmp_path: Path) -> Path:
    path = tmp_path / "scan.db"
    scan_repository(repo, path, jobs=1)
    return path
