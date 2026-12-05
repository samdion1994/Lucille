"""End to end: `lu testdata --encoding ascii` writes a checkout's files, and
a `.screens` scenario with a TESTDATA line runs a compiled CICS program on
them -- the file the batch job loads is the one the online program browses,
found through the CSD's DSNAME, with its packed and binary fields read as
GnuCOBOL holds them."""

from pathlib import Path

from lucille.cli import main
from lucille.scan.api import scan_repository
from tests.mock.integration._docker import requires_docker

ACCTREC = """\
       01  ACCOUNT-RECORD.
           05  ACCT-ID             PIC 9(6).
           05  ACCT-STATUS         PIC X.
           05  ACCT-BALANCE        PIC S9(7)V99 COMP-3.
           05  ACCT-COUNT          PIC 9(4) COMP.
           05  ACCT-LIMIT          PIC S9(5).
           05  FILLER              PIC X(21).
"""

POSTPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. POSTPGM.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT ACCT-FILE ASSIGN TO ACCTFILE
                  ORGANIZATION IS INDEXED
                  ACCESS MODE IS SEQUENTIAL
                  RECORD KEY IS FD-ACCT-ID.
       DATA DIVISION.
       FILE SECTION.
       FD  ACCT-FILE.
       01  FD-ACCT-REC.
           05  FD-ACCT-ID          PIC 9(6).
           05  FD-ACCT-DATA        PIC X(34).
       WORKING-STORAGE SECTION.
       COPY ACCTREC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT ACCT-FILE
           READ ACCT-FILE INTO ACCOUNT-RECORD
           CLOSE ACCT-FILE
           STOP RUN.
"""

LOADJOB = """\
//LOADJOB  JOB (ACCT),'LOAD',CLASS=A
//STEP1    EXEC PGM=IDCAMS
//SYSPRINT DD SYSOUT=*
//ACCTDATA DD DISP=SHR,DSN=APP.ACCT.PS
//ACCTVSAM DD DISP=OLD,DSN=APP.ACCT.KSDS
//SYSIN    DD *
   REPRO INFILE(ACCTDATA) OUTFILE(ACCTVSAM)
/*
"""

POSTJOB = """\
//POSTJOB  JOB (ACCT),'POST',CLASS=A
//STEP1    EXEC PGM=POSTPGM
//ACCTFILE DD DISP=SHR,DSN=APP.ACCT.KSDS
//SYSOUT   DD SYSOUT=*
"""

ACCTINQ = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ACCTINQ.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESP                 PIC S9(8) COMP.
       01  WS-KEY                  PIC X(6) VALUE LOW-VALUES.
       COPY ACCTREC.
       01  WS-OUT.
           05  FILLER              PIC X(3) VALUE 'ID='.
           05  OUT-ID              PIC 9(6).
           05  FILLER              PIC X(5) VALUE ' BAL='.
           05  OUT-BALANCE         PIC -9(7).99.
           05  FILLER              PIC X(5) VALUE ' CNT='.
           05  OUT-COUNT           PIC 9(4).
           05  FILLER              PIC X(5) VALUE ' LIM='.
           05  OUT-LIMIT           PIC -9(5).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC CICS STARTBR
               FILE('ACCTS')
               RIDFLD(WS-KEY)
               GTEQ
               RESP(WS-RESP)
           END-EXEC
           EXEC CICS READNEXT
               FILE('ACCTS')
               INTO(ACCOUNT-RECORD)
               RIDFLD(WS-KEY)
               RESP(WS-RESP)
           END-EXEC
           IF WS-RESP = DFHRESP(NORMAL)
               MOVE ACCT-ID TO OUT-ID
               MOVE ACCT-BALANCE TO OUT-BALANCE
               MOVE ACCT-COUNT TO OUT-COUNT
               MOVE ACCT-LIMIT TO OUT-LIMIT
           END-IF
           EXEC CICS ENDBR FILE('ACCTS') END-EXEC
           EXEC CICS SEND TEXT FROM(WS-OUT) ERASE END-EXEC
           EXEC CICS RETURN END-EXEC.
"""

CSD = """\
DEFINE TRANSACTION(AINQ) GROUP(APP) PROGRAM(ACCTINQ)
DEFINE FILE(ACCTS) GROUP(APP)
       DSNAME(APP.ACCT.KSDS)
"""


def _repo(root: Path) -> Path:
    for name, text in {
        "cbl/POSTPGM.cbl": POSTPGM,
        "cbl/ACCTINQ.cbl": ACCTINQ,
        "cpy/ACCTREC.cpy": ACCTREC,
        "jcl/LOADJOB.jcl": LOADJOB,
        "jcl/POSTJOB.jcl": POSTJOB,
        "csd/APP.csd": CSD,
        "lucille.toml": '[cobol]\nversion = 1\n\n[cobol.project]\ncopybook_path = ["cpy"]\n',
    }.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    scan_repository(root, root / "scan.db", store_results=True)
    return root


def _first_account(folder: Path) -> list[str]:
    lines = (folder / "readable" / "APP.ACCT.PS.csv").read_text("utf-8").splitlines()
    return lines[1].split(",")


@requires_docker
def test_the_online_program_reads_the_file_testdata_wrote(tmp_path: Path, capsys):
    root = _repo(tmp_path / "repo")
    data = root / "testdata"
    assert (
        main(
            [
                "testdata",
                "--db",
                str(root / "scan.db"),
                "--out",
                str(data),
                "--rows",
                "20",
                "--encoding",
                "ascii",
            ]
        )
        == 0
    )
    capsys.readouterr()
    account, _status, balance, count, limit = _first_account(data)[:5]
    amount = float(balance)
    shown = f"{'-' if amount < 0 else ' '}{abs(amount):010.2f}"
    held = int(limit)
    limit_shown = f"{'-' if held < 0 else ' '}{abs(held):05d}"
    scenario = root / "inquiry.screens"
    scenario.write_text(
        'SCREENS "inquiry"\n'
        'PROGRAMS "cbl"\n'
        'COPYBOOKS "cpy"\n'
        'RESOURCES "csd/APP.csd"\n'
        'TESTDATA "testdata"\n'
        "START AINQ\n\n"
        'TURN "the first account is shown"\n'
        f'    EXPECT SCREEN TO CONTAIN "ID={int(account):06d}"\n'
        f'    EXPECT SCREEN TO CONTAIN "BAL={shown}"\n'
        f'    EXPECT SCREEN TO CONTAIN "CNT={int(count):04d}"\n'
        f'    EXPECT SCREEN TO CONTAIN "LIM={limit_shown}"\n',
        encoding="utf-8",
    )
    code = main(["mock", "screens", str(scenario)])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "data  ACCTS: 20 records of APP.ACCT.KSDS from APP.ACCT.PS" in out
    assert "1 turn, 1 passed, 0 failed" in out
