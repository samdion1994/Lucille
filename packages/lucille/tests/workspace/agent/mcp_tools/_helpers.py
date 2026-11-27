"""Helpers shared by the MCP tool tests."""

from __future__ import annotations

from pathlib import Path

from lucille.cobol.api import (
    ProjectConfig,
)
from lucille.workspace.agent import (
    CobolTools,
    Workspace,
)

ENTERPRISE = Path(__file__).resolve().parents[3] / "cobol" / "samples" / "enterprise"


TWO_AMOUNTS = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TWOAMT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  IN-REC.
           05  AMT              PIC 9(5).
       01  OUT-REC.
           05  FILLER           PIC X(3).
           05  AMT              PIC S9(7)V99 COMP-3.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE AMT OF IN-REC TO AMT OF OUT-REC.
           STOP RUN.
"""


def tools_for(root: Path, **config: object) -> CobolTools:
    return CobolTools(Workspace(root, ProjectConfig(**config)))  # type: ignore[arg-type]


def with_copybooks(root: Path) -> CobolTools:
    return tools_for(root, copybook_path=(str(root / "copybooks"),))


def kinds(result: dict) -> list[str]:
    return [c["kind"] for c in result["caveats"]]


# #102: check_changes, unused_code and ask run ``lucille cobol`` in a child
# process. The child must work with the server's effective config: a copybook
# directory the guard refused is not searched, and ``lucille mcp --config`` /
# ``--no-config`` hold, instead of the child reading lucille.toml itself.

PROGRAM = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. P.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       COPY SECRET.\n"
    "       PROCEDURE DIVISION.\n"
    "       MAIN-PARA.\n"
    "           DISPLAY S-FIELD.\n"
    "           STOP RUN.\n"
)


SECRET = '       01  S-FIELD PIC X(10) VALUE "TOPSECRET".\n'


POSTER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. POSTER.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT TRAN-FILE ASSIGN TO TRANFILE.
           SELECT ACCT-FILE ASSIGN TO ACCTFILE
               ORGANIZATION IS INDEXED ACCESS IS RANDOM
               RECORD KEY IS ACCT-ID.
       DATA DIVISION.
       FILE SECTION.
       FD TRAN-FILE.
       01 TRAN-REC PIC X(80).
       FD ACCT-FILE.
       01 ACCT-REC.
          05 ACCT-ID  PIC X(10).
          05 ACCT-BAL PIC 9(9).
       PROCEDURE DIVISION.
           OPEN OUTPUT TRAN-FILE
           OPEN I-O ACCT-FILE
           CLOSE TRAN-FILE ACCT-FILE
           GOBACK.
"""


POSTJOB = """\
//POSTJOB  JOB (ACCT),'POST',CLASS=A
//STEP1    EXEC PGM=POSTER
//TRANFILE DD  DSN=PROD.TRAN.FILE,DISP=SHR
//ACCTFILE DD  DSN=PROD.ACCT.KSDS,DISP=SHR
"""


ONLINE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ONLINE1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 LIT-ACCTFILE PIC X(8) VALUE 'ACCTDAT '.
       01 WS-REC       PIC X(100).
       PROCEDURE DIVISION.
       UPDATE-PARA.
           EXEC CICS READ FILE(LIT-ACCTFILE) INTO(WS-REC)
                RIDFLD(WS-REC) UPDATE END-EXEC
           EXEC CICS REWRITE FILE(LIT-ACCTFILE) FROM(WS-REC) END-EXEC
           EXEC CICS RETURN END-EXEC.
"""


VIEWER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. VIEWER1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-REC       PIC X(100).
       PROCEDURE DIVISION.
       VIEW-PARA.
           EXEC CICS READ FILE('ACCTDAT') INTO(WS-REC)
                RIDFLD(WS-REC) END-EXEC
           EXEC CICS RETURN END-EXEC.
"""


CSD = """\
 DEFINE FILE(ACCTDAT) GROUP(SHOP)
        DSNAME(PROD.ACCT.KSDS) RECORDFORMAT(V)
 DEFINE FILE(CUSTDAT) GROUP(SHOP)
        DSNAME(PROD.CUST.KSDS)
"""


def write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def tools_for_2(root: Path) -> CobolTools:
    return CobolTools(Workspace(root, ProjectConfig()))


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


def cobol(program: str, body: str = "", data: str = "") -> str:
    """A small fixed-format COBOL program."""
    lines = [
        "       IDENTIFICATION DIVISION.",
        f"       PROGRAM-ID. {program}.",
        "       DATA DIVISION.",
        "       WORKING-STORAGE SECTION.",
        "       01  WS-PGM               PIC X(8).",
        "       01  WS-AMT               PIC 9(5).",
        *[f"       {line}" for line in data.splitlines() if line],
        "       PROCEDURE DIVISION.",
        "       MAIN-PARA.",
        *[f"           {line}" for line in body.splitlines() if line],
        "           GOBACK.",
    ]
    return "\n".join(lines) + "\n"


USER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. USER.
       PROCEDURE DIVISION.
       MAIN-PARA.
           COPY CALLIT.
           GOBACK.
"""
