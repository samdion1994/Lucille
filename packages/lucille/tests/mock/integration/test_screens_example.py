"""End to end: `lu mock screens` runs examples/mock/screens, two compiled
CICS programs, turn by turn against one session."""

import json
import shutil
from pathlib import Path

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

EXAMPLE = Path(__file__).parents[3] / "examples" / "mock" / "screens"


@requires_docker
def test_the_example_signs_on_and_reaches_the_menu(tmp_path: Path, capsys):
    shutil.copytree(EXAMPLE, tmp_path / "bank")
    scenario = tmp_path / "bank" / "signon.screens"

    assert main(["screens", str(scenario), "--show-screens"]) == 0

    out = capsys.readouterr().out
    assert (
        '  PASS  TURN "Alice signs on and gets the menu" (SGON: BANKSGN BANKMENU)'
        in (out)
    )
    assert "| WELCOME,  Alice Martin" in out
    assert out.endswith("5 turns, 5 passed, 0 failed\n")


@requires_docker
def test_a_wrong_expectation_fails_with_the_screen(tmp_path: Path, capsys):
    shutil.copytree(EXAMPLE, tmp_path / "bank")
    scenario = tmp_path / "bank" / "signon.screens"
    scenario.write_text(
        scenario.read_text().replace('TO BE "Alice Martin"', 'TO BE "Bob Tremblay"')
    )

    assert main(["screens", str(scenario)]) == 1

    out = capsys.readouterr().out
    assert "FAIL  line 34: field UNAME to be 'Bob Tremblay', got 'Alice Martin'" in out
    assert "5 turns, 4 passed, 1 failed" in out
    assert "BANK MENU|" in out

    assert main(["screens", str(scenario), "--json"]) == 1
    document = json.loads(capsys.readouterr().out)
    assert [turn["passed"] for turn in document["turns"]] == [
        True,
        True,
        True,
        False,
        True,
    ]
    assert document["turns"][3]["programs"] == ["BANKSGN", "BANKMENU"]
    assert document["problems"] == []


@requires_docker
def test_a_command_the_session_cannot_answer_fails_the_scenario(tmp_path: Path, capsys):
    shutil.copytree(EXAMPLE, tmp_path / "bank")
    menu = tmp_path / "bank" / "src" / "BANKMENU.cbl"
    menu.write_text(
        menu.read_text().replace(
            "           MOVE LOW-VALUES TO MENUMAPO\n",
            "           EXEC CICS START TRANSID('SGON') END-EXEC\n"
            "           MOVE LOW-VALUES TO MENUMAPO\n",
        )
    )

    assert main(["screens", str(tmp_path / "bank" / "signon.screens")]) == 1

    out = capsys.readouterr().out
    assert "EXEC CICS START is not emulated" in out


@requires_docker
def test_send_map_dataonly_erase_and_maponly_without_erase(
    tmp_path: Path, capsys
) -> None:
    """Wave 2 bug fixes: SEND MAP DATAONLY ERASE omits physical map constants
    and unsent INITIAL values; SEND MAP MAPONLY without ERASE overwrites stale
    application data with physical map INITIAL values."""
    files = {
        "bms/DOSET.bms": """\
DOSET    DFHMSD TYPE=&SYSPARM,MODE=INOUT,LANG=COBOL,TIOAPFX=YES,       X
               STORAGE=AUTO,CTRL=FREEKB
DOMAP    DFHMDI SIZE=(24,80),LINE=1,COLUMN=1
         DFHMDF POS=(1,10),LENGTH=12,ATTRB=PROT,INITIAL='CONST-HEADER'
F1       DFHMDF POS=(3,10),LENGTH=10,ATTRB=(UNPROT,FSET),INITIAL='INIT-F1   '
F2       DFHMDF POS=(5,10),LENGTH=10,ATTRB=PROT
         DFHMSD TYPE=FINAL
         END
""",
        "cpy/DOSET.cpy": """\
       01  DOMAPI.
           02  FILLER PIC X(12).
           02  F1L    COMP PIC S9(4).
           02  F1F    PIC X.
           02  FILLER REDEFINES F1F.
               03 F1A PIC X.
           02  F1I    PIC X(10).
           02  F2L    COMP PIC S9(4).
           02  F2F    PIC X.
           02  FILLER REDEFINES F2F.
               03 F2A PIC X.
           02  F2I    PIC X(10).
       01  DOMAPO REDEFINES DOMAPI.
           02  FILLER PIC X(12).
           02  FILLER PIC X(3).
           02  F1O    PIC X(10).
           02  FILLER PIC X(3).
           02  F2O    PIC X(10).
""",
        "csd/DO.csd": """\
DEFINE TRANSACTION(DO01) GROUP(G1) PROGRAM(DOPGM)
DEFINE PROGRAM(DOPGM) GROUP(G1) LANGUAGE(COBOL)
""",
        "src/DOPGM.cbl": """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DOPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-COMM PIC X(1) VALUE "1".
       COPY DOSET.
       LINKAGE SECTION.
       01  DFHCOMMAREA PIC X(1).
       PROCEDURE DIVISION.
       MAIN-P.
           IF EIBCALEN = 0
               MOVE LOW-VALUES TO DOMAPO
               MOVE "DATA-ONLY " TO F2O
               EXEC CICS SEND MAP('DOMAP') MAPSET('DOSET')
                   FROM(DOMAPO) DATAONLY ERASE
               END-EXEC
               MOVE "1" TO WS-COMM
               EXEC CICS RETURN TRANSID('DO01')
                   COMMAREA(WS-COMM) LENGTH(1)
               END-EXEC
           ELSE IF DFHCOMMAREA = "1"
               MOVE LOW-VALUES TO DOMAPO
               MOVE "CUSTOM-VAL" TO F1O
               EXEC CICS SEND MAP('DOMAP') MAPSET('DOSET')
                   FROM(DOMAPO) ERASE
               END-EXEC
               MOVE "2" TO WS-COMM
               EXEC CICS RETURN TRANSID('DO01')
                   COMMAREA(WS-COMM) LENGTH(1)
               END-EXEC
           ELSE
               EXEC CICS SEND MAP('DOMAP') MAPSET('DOSET')
                   MAPONLY
               END-EXEC
               EXEC CICS RETURN END-EXEC
           END-IF.
""",
        "do.screens": """\
SCREENS "DATAONLY ERASE and MAPONLY without ERASE"
PROGRAMS "src"
COPYBOOKS "cpy"
MAPS "bms"
RESOURCES "csd/DO.csd"
START DO01

TURN "DATAONLY ERASE omits constants and unsent INITIAL"
    EXPECT SCREEN TO CONTAIN "DATA-ONLY"
    EXPECT SCREEN NOT TO CONTAIN "CONST-HEADER"
    EXPECT SCREEN NOT TO CONTAIN "INIT-F1"

TURN "full SEND MAP ERASE shows CUSTOM-VAL"
    PRESS ENTER
    EXPECT SCREEN TO CONTAIN "CUSTOM-VAL"
    EXPECT SCREEN TO CONTAIN "CONST-HEADER"

TURN "MAPONLY without ERASE restores INIT-F1 over stale CUSTOM-VAL"
    PRESS ENTER
    EXPECT SCREEN TO CONTAIN "INIT-F1"
    EXPECT SCREEN NOT TO CONTAIN "CUSTOM-VAL"
""",
    }
    for rel, content in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    rc = main(["screens", str(tmp_path / "do.screens"), "--json"])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert json.loads(out)["passed"] is True


@requires_docker
def test_cross_map_dataonly_erase_resets_typed_mdt_to_mapfail(
    tmp_path: Path, capsys
) -> None:
    """PR #233 review fix: typing on M1 followed by cross-map SEND MAP('M2')
    DATAONLY ERASE clears _typed_mdt so an untouched RECEIVE MAP('M2') returns
    MAPFAIL (RESP=36) instead of NORMAL (0)."""
    files = {
        "bms/CMSET.bms": """\
CMSET    DFHMSD TYPE=&SYSPARM,MODE=INOUT,LANG=COBOL,TIOAPFX=YES,       X
               STORAGE=AUTO,CTRL=FREEKB
M1       DFHMDI SIZE=(24,80),LINE=1,COLUMN=1
X        DFHMDF POS=(2,2),LENGTH=8,ATTRB=UNPROT
M2       DFHMDI SIZE=(24,80),LINE=1,COLUMN=1
X        DFHMDF POS=(2,2),LENGTH=8,ATTRB=UNPROT
MSG      DFHMDF POS=(4,2),LENGTH=10,ATTRB=PROT
         DFHMSD TYPE=FINAL
         END
""",
        "cpy/CMSET.cpy": """\
       01  M1I.
           02  FILLER PIC X(12).
           02  X1L    COMP PIC S9(4).
           02  X1F    PIC X.
           02  FILLER REDEFINES X1F.
               03 X1A PIC X.
           02  XI     PIC X(8).
       01  M1O REDEFINES M1I.
           02  FILLER PIC X(12).
           02  FILLER PIC X(3).
           02  XO     PIC X(8).
       01  M2I.
           02  FILLER PIC X(12).
           02  X2L    COMP PIC S9(4).
           02  X2F    PIC X.
           02  FILLER REDEFINES X2F.
               03 X2A PIC X.
           02  M2XI   PIC X(8).
           02  MSGL   COMP PIC S9(4).
           02  MSGF   PIC X.
           02  FILLER REDEFINES MSGF.
               03 MSGA PIC X.
           02  MSGI   PIC X(10).
       01  M2O REDEFINES M2I.
           02  FILLER PIC X(12).
           02  FILLER PIC X(3).
           02  M2XO   PIC X(8).
           02  FILLER PIC X(3).
           02  MSGO   PIC X(10).
""",
        "csd/CM.csd": """\
DEFINE TRANSACTION(CM01) GROUP(G1) PROGRAM(CMPGM)
DEFINE PROGRAM(CMPGM) GROUP(G1) LANGUAGE(COBOL)
""",
        "src/CMPGM.cbl": """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CMPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-COMM PIC X(1) VALUE "1".
       01  WS-RESP PIC S9(8) COMP VALUE 0.
       COPY CMSET.
       LINKAGE SECTION.
       01  DFHCOMMAREA PIC X(1).
       PROCEDURE DIVISION.
       MAIN-P.
           IF EIBCALEN = 0
               MOVE LOW-VALUES TO M1O
               EXEC CICS SEND MAP('M1') MAPSET('CMSET')
                   FROM(M1O) ERASE
               END-EXEC
               MOVE "1" TO WS-COMM
               EXEC CICS RETURN TRANSID('CM01')
                   COMMAREA(WS-COMM) LENGTH(1)
               END-EXEC
           ELSE IF DFHCOMMAREA = "1"
               EXEC CICS RECEIVE MAP('M1') MAPSET('CMSET')
                   INTO(M1I) RESP(WS-RESP)
               END-EXEC
               MOVE LOW-VALUES TO M2O
               MOVE "SENT-M2   " TO MSGO
               EXEC CICS SEND MAP('M2') MAPSET('CMSET')
                   FROM(M2O) DATAONLY ERASE
               END-EXEC
               MOVE "2" TO WS-COMM
               EXEC CICS RETURN TRANSID('CM01')
                   COMMAREA(WS-COMM) LENGTH(1)
               END-EXEC
           ELSE
               EXEC CICS RECEIVE MAP('M2') MAPSET('CMSET')
                   INTO(M2I) RESP(WS-RESP)
               END-EXEC
               MOVE LOW-VALUES TO M2O
               IF WS-RESP = DFHRESP(MAPFAIL)
                   MOVE "GOTMAPFAIL" TO MSGO
               ELSE
                   MOVE "GOTNORMAL " TO MSGO
               END-IF
               EXEC CICS SEND MAP('M2') MAPSET('CMSET')
                   FROM(M2O) ERASE
               END-EXEC
               EXEC CICS RETURN END-EXEC
           END-IF.
""",
        "cm.screens": """\
SCREENS "Cross-map DATAONLY ERASE clears typed MDT"
PROGRAMS "src"
COPYBOOKS "cpy"
MAPS "bms"
RESOURCES "csd/CM.csd"
START CM01

TURN "initial M1"
    EXPECT SCREEN NOT TO CONTAIN "SENT-M2"

TURN "type X on M1 then SEND M2 DATAONLY ERASE"
    TYPE "TYPED" INTO X
    PRESS ENTER
    EXPECT SCREEN TO CONTAIN "SENT-M2"

TURN "untouched RECEIVE M2 gets MAPFAIL"
    PRESS ENTER
    EXPECT SCREEN TO CONTAIN "GOTMAPFAIL"
    EXPECT SCREEN NOT TO CONTAIN "GOTNORMAL"
""",
    }
    for rel, content in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    rc = main(["screens", str(tmp_path / "cm.screens"), "--json"])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert json.loads(out)["passed"] is True
