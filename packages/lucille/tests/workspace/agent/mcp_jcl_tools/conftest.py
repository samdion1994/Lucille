"""Fixtures shared by the JCL MCP tool tests."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from lucille.workspace.agent import CobolTools, Workspace
from tests.workspace.agent.mcp_jcl_tools._helpers import (
    CATALOGED,
    CLONE,
    MISCJOB,
    PAYPROC,
    SAMPLES,
    WRITER_DATA,
    WRITER_ENV,
    _proc,
    cobol,
    write,
)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """The lineage programs and the sample JCL, with a procedure library."""
    target = tmp_path / "src"
    shutil.copytree(SAMPLES / "lineage", target)
    for jcl in (SAMPLES / "jcl").glob("*.jcl"):
        shutil.copy(jcl, target / jcl.name)
    (target / "procs").mkdir()
    (target / "procs" / "PAYPROC.prc").write_text(PAYPROC)
    (target / "jobs").mkdir()
    (target / "jobs" / "PAYROLL2.jcl").write_text(CATALOGED)
    (target / "jobs" / "MISCJOB.jcl").write_text(MISCJOB)
    return target


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    # bank: ADDPOL CALLs ADDDB (which writes a file and a table, then
    # CALLs AUDIT); ADDPOL CALLs AUDIT too.
    write(
        root,
        "bank/cbl/ADDPOL.cbl",
        cobol("ADDPOL", "CALL 'ADDDB' USING WS-AMT\nCALL 'AUDIT' USING WS-AMT"),
    )
    write(
        root,
        "bank/cbl/ADDDB.cbl",
        cobol(
            "ADDDB",
            "OPEN OUTPUT OUT-FILE\n"
            "WRITE OUT-REC\n"
            "CLOSE OUT-FILE\n"
            "EXEC SQL INSERT INTO POLICY (ID) VALUES (1) END-EXEC\n"
            "CALL 'AUDIT' USING WS-AMT",
            WRITER_DATA,
            WRITER_ENV,
        ),
    )
    write(root, "bank/cbl/AUDIT.cbl", cobol("AUDIT", "CALL 'VENDLOG'"))
    # cards: another application, with its own missing callee.
    write(root, "cards/cbl/CARDUPD.cbl", cobol("CARDUPD", "CALL 'CARDEXT'"))
    for name in ("CLONEA", "CLONEB", "CLONEC", "CLONED"):
        write(root, f"cards/cbl/{name}.cbl", cobol(name, CLONE))
    return root


@pytest.fixture
def jobs(shop: Path) -> Path:
    write(
        shop,
        "bank/jcl/REPORT.jcl",
        "//REPORT   JOB (ACCT),'BANK',CLASS=A\n"
        "//UNLOAD   EXEC PGM=IDCAMS\n"
        "//FILEIN   DD DSN=BANK.MASTER.KSDS,DISP=SHR\n"
        "//FILEOUT  DD DSN=BANK.MASTER.BKUP(+1),DISP=(NEW,CATLG,DELETE)\n"
        "//SYSIN    DD DSN=BANK.CNTL(REPRO1),DISP=SHR\n"
        "//SORTIT   EXEC PGM=SORT\n"
        "//SORTIN   DD DSN=BANK.MASTER.BKUP(+1),DISP=SHR\n"
        "//SORTOUT  DD DSN=BANK.DAILY,DISP=(NEW,CATLG,DELETE)\n"
        "//SYSOUT   DD SYSOUT=*\n"
        "//SYSIN    DD *\n"
        " SORT FIELDS=(1,8,CH,A)\n"
        " INCLUDE COND=(9,2,CH,EQ,C'AA')\n"
        "/*\n"
        "//PRINT    EXEC PGM=ADDDB,COND=(0,NE)\n"
        "//STEPLIB  DD DSN=BANK.LOADLIB,DISP=SHR\n"
        "//OUTDD    DD DSN=BANK.DAILY,DISP=SHR\n",
    )
    write(
        shop,
        "bank/ctl/REPRO1.ctl",
        "/* unload the master */\n    REPRO INFILE(FILEIN) OUTFILE(FILEOUT)\n",
    )
    write(shop, "cards/ctl/REPRO1.ctl", "    REPRO INFILE(OTHER) OUTFILE(OTHER)\n")
    return shop


@pytest.fixture
def tools(tmp_path: Path) -> CobolTools:
    for library, program, dataset in [
        ("MY.PROCLIB", "PRODPGM", "PROD.IN"),
        ("TEST.PROCS", "TESTPGM", "TEST.IN"),
    ]:
        (tmp_path / library).mkdir()
        (tmp_path / library / "RUNIT").write_text(_proc(program, dataset))
    (tmp_path / "jcl").mkdir()
    (tmp_path / "jcl" / "JOBA.jcl").write_text(
        "//JOBA    JOB (ACCT),'A',CLASS=A\n"
        "//*       JCLLIB ORDER=(TEST.PROCS)\n"
        "//PROCS   JCLLIB ORDER=(MY.PROCLIB)\n"
        "//STEP1   EXEC RUNIT\n"
    )
    return CobolTools(Workspace(str(tmp_path)))
