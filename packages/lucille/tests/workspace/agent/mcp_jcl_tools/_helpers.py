"""Helpers shared by the JCL MCP tool tests."""

from __future__ import annotations

from pathlib import Path

from lucille.cobol.api import ProjectConfig
from lucille.workspace.agent import CobolTools, Workspace

SAMPLES = Path(__file__).resolve().parents[3] / "cobol" / "samples"


#: payproc.jcl's in-stream PROC, as a cataloged member of its own.
PAYPROC = """\
//PAYPROC  PROC HLQ=TEST.PAY,MEMBER=DEFAULT,SOUT=*
//EXTRACT  EXEC PGM=PAYEXTR,PARM='&MEMBER'
//PAYMAST  DD DSN=&HLQ..MASTER,DISP=SHR
//PAYEXT   DD DSN=&&PAYWORK,DISP=(NEW,PASS),
//            UNIT=SYSDA,SPACE=(CYL,(5,5)),
//            DCB=(RECFM=FB,LRECL=120,BLKSIZE=12000)
//SYSPRINT DD SYSOUT=&SOUT
//REPORT   EXEC PGM=PAYRPT
//PAYEXT   DD DSN=&&PAYWORK,DISP=(OLD,DELETE)
//PAYRPT   DD SYSOUT=&SOUT
//SYSPRINT DD SYSOUT=&SOUT
//         PEND
"""


#: Invokes PAYPROC from the library, overriding one DD in each step.
CATALOGED = """\
//PAYROLL2 JOB (99999),'PAYROLL',CLASS=B
//*
//RUNPAY   EXEC PAYPROC,HLQ=PROD.PAY,MEMBER=WEEKLY
//EXTRACT.PAYMAST DD DSN=PROD.PAY.MASTER.WEEKLY,DISP=SHR
//REPORT.PAYRPT DD DSN=PROD.PAY.REPORT(+1),DISP=(NEW,CATLG,DELETE),
//            DCB=(RECFM=FBA,LRECL=133)
//
"""


#: Runs MISC (SELECTs INFILE, OUTFILE and SD SORTWK01) without OUTFILE, and
#: READER through the TSO launcher.
MISCJOB = """\
//MISCJOB  JOB (ACCT),'MISC',CLASS=A
//STEP1    EXEC PGM=MISC
//INFILE   DD  DSN=PROD.TRAN.DAILY(0),DISP=SHR
//         DD  DSN=PROD.TRAN.EXTRA,DISP=SHR
//STEP2    EXEC PGM=IKJEFT01
//SYSTSPRT DD  SYSOUT=*
//SYSTSIN  DD  *
  DSN SYSTEM(DB2P)
  RUN PROGRAM(READER) PLAN(READPLAN)
  END
/*
"""


def tools_for(root: Path) -> CobolTools:
    return CobolTools(Workspace(root, ProjectConfig()))


def card(root: Path, location: dict) -> str:
    """The JCL card a location cites."""
    lines = (root / location["file"]).read_text().splitlines()
    return lines[location["line"] - 1]


def kinds(result: dict) -> list[str]:
    return [c["kind"] for c in result["caveats"]]


def write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def program(name: str, copy: str = "") -> str:
    lines = [
        "       IDENTIFICATION DIVISION.",
        f"       PROGRAM-ID. {name}.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        *([f"       COPY {copy}."] if copy else []),
        "       PROCEDURE DIVISION.",
        "           GOBACK.",
    ]
    return "\n".join(lines) + "\n"


REPORT = """\
//REPORT   JOB (A),'X'
//COPY     EXEC PGM=IEBGENER
//SYSUT1   DD  DSN=PROD.MASTER,DISP=SHR
//SYSUT2   DD  SYSOUT=*
"""


def cobol(program: str, body: str = "", data: str = "", env: str = "") -> str:
    """A small fixed-format COBOL program."""
    lines = [
        "       IDENTIFICATION DIVISION.",
        f"       PROGRAM-ID. {program}.",
        *(["       ENVIRONMENT DIVISION."] if env else []),
        *[f"       {line}" for line in env.splitlines() if line],
        "       DATA DIVISION.",
        *[f"       {line}" for line in data.splitlines() if line],
        "       WORKING-STORAGE SECTION.",
        "       01  WS-AMT               PIC 9(5).",
        "       PROCEDURE DIVISION.",
        "       MAIN-PARA.",
        *[f"           {line}" for line in body.splitlines() if line],
        "           GOBACK.",
    ]
    return "\n".join(lines) + "\n"


WRITER_ENV = """\
INPUT-OUTPUT SECTION.
FILE-CONTROL.
    SELECT OUT-FILE ASSIGN TO OUTDD.
"""


WRITER_DATA = """\
FILE SECTION.
FD  OUT-FILE.
01  OUT-REC                PIC X(80).
"""


#: Four statements, repeated in every program: a clone group.
CLONE = """\
MOVE 1 TO WS-AMT
ADD 2 TO WS-AMT
MULTIPLY 3 BY WS-AMT
DISPLAY WS-AMT
"""


def tools_for_3(root: Path) -> CobolTools:
    config = ProjectConfig(copybook_path=(str(root / "cpy"),))
    return CobolTools(Workspace(root, config))


TRANREC = """\
       01  TRAN-RECORD.
           05  TRAN-ID            PIC X(8).
           05  TRAN-AMT           PIC 9(5).
           05  TRAN-CARD          PIC X(8).
           05  FILLER             PIC X(4).
"""


#: Reads the transaction file INTO the copybook's record.
TRANRPT = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TRANRPT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT TRAN-FILE ASSIGN TO TRANIN.
       DATA DIVISION.
       FILE SECTION.
       FD  TRAN-FILE.
       01  FD-TRAN-REC            PIC X(25).
       WORKING-STORAGE SECTION.
       COPY TRANREC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT TRAN-FILE
           READ TRAN-FILE INTO TRAN-RECORD
           CLOSE TRAN-FILE
           GOBACK.
"""


#: Reads the sorted, reloaded file through its own FD.
CARDRPT = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CARDRPT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CARD-FILE ASSIGN TO CARDIN.
       DATA DIVISION.
       FILE SECTION.
       FD  CARD-FILE.
       01  FD-CARD-REC.
           05  FD-CARD-KEY        PIC X(8).
           05  FD-CARD-REST       PIC X(17).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT CARD-FILE
           READ CARD-FILE
           CLOSE CARD-FILE
           GOBACK.
"""


DAILY = """\
//DAILY    JOB (ACCT),'BANK',CLASS=A
//REPORT   EXEC PGM=TRANRPT
//TRANIN   DD DSN=BANK.TRAN.MASTER,DISP=SHR
"""


# #749: a commented-out ``//* JCLLIB`` card was used as a real one.
#
# ``_jcllib_names``' pattern ``^//\S*`` also matched the ``//*`` of a comment
# card, so the procedure library a job had commented out was searched first
# and ``jobs_running`` reported a program the job does not run. A JCLLIB card
# inside in-stream data (a job submitted through INTRDR) was counted as the
# outer job's own too.


def _proc(program: str, dataset: str) -> str:
    return (
        "//RUNIT PROC\n"
        f"//S1 EXEC PGM={program}\n"
        f"//IN DD DSN={dataset},DISP=SHR\n"
        "// PEND\n"
    )
