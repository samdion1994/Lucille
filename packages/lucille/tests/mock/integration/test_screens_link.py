"""End to end: EXEC CICS LINK and backout in a scenario. The linked program
is compiled and run as a level of the caller's task: it gets the COMMAREA,
its changes come back, and its abend ends the whole task. A SYNCPOINT
ROLLBACK or an abend puts back a file the CSD makes recoverable."""

from pathlib import Path

import pytest

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

CALLER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESP                 PIC S9(8) COMP.
       01  WS-AREA.
           05  WS-ACTION           PIC X(4).
           05  WS-TEXT             PIC X(10).
       01  WS-REC.
           05  WS-KEY              PIC X(4).
           05  WS-DATA             PIC X(6).
       01  WS-OUT.
           05  OUT-TEXT            PIC X(10).
           05  FILLER              PIC X VALUE SPACE.
           05  OUT-READ            PIC X(6).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE '0002NEWREC' TO WS-REC
           EXEC CICS WRITE FILE('ACCTS') FROM(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC
           MOVE 'ROLL' TO WS-ACTION
           IF EIBTRNID = 'LNK2'
               MOVE 'FAIL' TO WS-ACTION
           END-IF
           MOVE 'HELLO' TO WS-TEXT
           EXEC CICS LINK PROGRAM('SUBPGM') COMMAREA(WS-AREA)
                LENGTH(LENGTH OF WS-AREA) END-EXEC
           MOVE WS-TEXT TO OUT-TEXT
           EXEC CICS READ FILE('ACCTS') INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC
           IF WS-RESP = DFHRESP(NOTFND)
               MOVE 'NOTFND' TO OUT-READ
           ELSE
               MOVE WS-DATA TO OUT-READ
           END-IF
           EXEC CICS SEND TEXT FROM(WS-OUT) ERASE END-EXEC
           EXEC CICS RETURN END-EXEC.
"""

SUBPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       LINKAGE SECTION.
       01  DFHCOMMAREA.
           05  CA-ACTION           PIC X(4).
           05  CA-TEXT             PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF EIBCALEN = 14
               MOVE 'CHANGED' TO CA-TEXT
           END-IF
           IF CA-ACTION = 'FAIL'
               EXEC CICS ABEND ABCODE('SUBX') END-EXEC
           END-IF
           EXEC CICS SYNCPOINT ROLLBACK END-EXEC
           EXEC CICS RETURN END-EXEC.
"""

CSD = """\
DEFINE TRANSACTION(LNK1) GROUP(APP) PROGRAM(CALLER)
DEFINE TRANSACTION(LNK2) GROUP(APP) PROGRAM(CALLER)
DEFINE FILE(ACCTS) GROUP(APP) DSNAME(APP.ACCTS) RECOVERY(BACKOUTONLY)
"""

SCENARIO = """\
SCREENS "link"
PROGRAMS "src"
RESOURCES "app.csd"
FILE ACCTS FROM "accts.dat" RECORD 10 KEY 1 4 FIXED
START {transid}

TURN "the linked program answers"
{expect}
"""

ROLLED_BACK = """\
    EXPECT SCREEN TO CONTAIN "CHANGED    NOTFND"
    EXPECT PROGRAMS CALLER SUBPGM
    EXPECT NO NEXT TRANSACTION
"""


@pytest.fixture(autouse=True)
def _default_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COB_CURRENT_DATE", raising=False)
    monkeypatch.setenv("LUCILLE_MOCK_CURRENT_DATE", "2026/01/15 10:30:00.00")


def _write(tmp_path: Path, transid: str, expect: str) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "CALLER.cbl").write_text(CALLER)
    (tmp_path / "src" / "SUBPGM.cbl").write_text(SUBPGM)
    (tmp_path / "app.csd").write_text(CSD)
    (tmp_path / "accts.dat").write_bytes(b"0001OLDREC")
    scenario = tmp_path / "link.screens"
    scenario.write_text(SCENARIO.format(transid=transid, expect=expect))
    return scenario


@requires_docker
def test_a_linked_program_changes_the_commarea_and_rolls_back(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["screens", str(_write(tmp_path, "LNK1", ROLLED_BACK))])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "1 turn, 1 passed, 0 failed" in out


@requires_docker
def test_a_linked_abend_ends_the_task(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    expect = "    EXPECT ABEND SUBX\n    EXPECT PROGRAMS CALLER SUBPGM\n"
    code = main(["screens", str(_write(tmp_path, "LNK2", expect))])
    out = capsys.readouterr().out
    assert code == 0, out
    # The caller never reached its SEND TEXT.
    assert "NOTFND" not in out and "CHANGED" not in out
