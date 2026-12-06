"""End to end: a CICS program that CALLs a subprogram runs in a scenario.
The subprogram's own source, found under PROGRAMS, is compiled and linked
in, and the Language Environment service it calls (CEEDAYS) is Lucille's
emulation of it: a valid date gets its Lilian day number, an invalid one
the condition token z/OS returns."""

from pathlib import Path

import pytest

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

ONLINE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ONLINE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DATE                 PIC X(8).
       01  WS-RESULT.
           05  RES-LILIAN          PIC 9(9).
           05  RES-MSG             PIC 9(4).
       01  WS-OUT.
           05  OUT-GOOD            PIC X(14).
           05  FILLER              PIC X VALUE SPACE.
           05  OUT-BAD             PIC X(14).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE '20240229' TO WS-DATE
           CALL 'DATECHK' USING WS-DATE WS-RESULT
           MOVE WS-RESULT TO OUT-GOOD
           MOVE '20230229' TO WS-DATE
           CALL 'DATECHK' USING WS-DATE WS-RESULT
           MOVE WS-RESULT TO OUT-BAD
           EXEC CICS SEND TEXT FROM(WS-OUT) ERASE END-EXEC
           EXEC CICS RETURN END-EXEC.
"""

DATECHK = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DATECHK.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-IN.
           05  WS-IN-LEN           PIC S9(4) BINARY VALUE 8.
           05  WS-IN-TEXT          PIC X(8).
       01  WS-PIC.
           05  WS-PIC-LEN          PIC S9(4) BINARY VALUE 8.
           05  WS-PIC-TEXT         PIC X(8) VALUE 'YYYYMMDD'.
       01  WS-LILIAN               PIC S9(9) BINARY.
       01  WS-FC.
           05  FC-SEV              PIC S9(4) BINARY.
           05  FC-MSG              PIC S9(4) BINARY.
           05  FILLER              PIC X(8).
       LINKAGE SECTION.
       01  LS-DATE                 PIC X(8).
       01  LS-RESULT.
           05  LS-LILIAN           PIC 9(9).
           05  LS-MSG              PIC 9(4).
       PROCEDURE DIVISION USING LS-DATE LS-RESULT.
           MOVE LS-DATE TO WS-IN-TEXT
           CALL 'CEEDAYS' USING WS-IN WS-PIC WS-LILIAN WS-FC
           MOVE WS-LILIAN TO LS-LILIAN
           MOVE FC-MSG TO LS-MSG
           GOBACK.
"""

SCENARIO = """\
SCREENS "calls"
PROGRAMS "src"
TRANSACTION ONLN RUNS ONLINE
START ONLN

TURN "the subprogram and CEEDAYS answer"
    EXPECT SCREEN TO CONTAIN "0001612100000  0000000002508"
    EXPECT NO NEXT TRANSACTION
"""


@pytest.fixture(autouse=True)
def _default_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COB_CURRENT_DATE", raising=False)
    monkeypatch.setenv("LUCILLE_MOCK_CURRENT_DATE", "2026/01/15 10:30:00.00")


def _write(tmp_path: Path, *, with_subprogram: bool = True) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "ONLINE.cbl").write_text(ONLINE)
    if with_subprogram:
        (tmp_path / "src" / "DATECHK.cbl").write_text(DATECHK)
    scenario = tmp_path / "calls.screens"
    scenario.write_text(SCENARIO)
    return scenario


@requires_docker
def test_a_called_subprogram_and_ceedays_run(tmp_path: Path, capsys):
    assert main(["screens", str(_write(tmp_path))]) == 0
    assert "1 turn, 1 passed, 0 failed" in capsys.readouterr().out


@requires_docker
def test_a_call_with_no_source_still_cannot_run(tmp_path: Path, capsys):
    assert main(["screens", str(_write(tmp_path, with_subprogram=False))]) == 1
    out = capsys.readouterr().out
    assert "ONLINE cannot run in a scenario yet" in out
    assert 'MOCK CALL "DATECHK"' in out


MONTHNAME = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ONLINE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-IN.
           05  WS-IN-LEN           PIC S9(4) BINARY VALUE 11.
           05  WS-IN-TEXT          PIC X(11) VALUE '2024-JAN-01'.
       01  WS-PIC.
           05  WS-PIC-LEN          PIC S9(4) BINARY VALUE 11.
           05  WS-PIC-TEXT         PIC X(11) VALUE 'YYYY-MMM-DD'.
       01  WS-LILIAN               PIC S9(9) BINARY.
       01  WS-FC.
           05  FC-SEV              PIC S9(4) BINARY.
           05  FC-MSG              PIC S9(4) BINARY.
           05  FILLER              PIC X(8).
       01  WS-OUT.
           05  FILLER              PIC X(4) VALUE 'MSG='.
           05  OUT-MSG             PIC 9(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'CEEDAYS' USING WS-IN WS-PIC WS-LILIAN WS-FC
           MOVE FC-MSG TO OUT-MSG
           EXEC CICS SEND TEXT FROM(WS-OUT) ERASE END-EXEC
           EXEC CICS RETURN END-EXEC.
"""


@requires_docker
def test_a_picture_ceedays_does_not_take_is_2518_not_2520(tmp_path: Path, capsys):
    # A month name (MMM) is refused for the picture, before its letters
    # are read as digits.
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "ONLINE.cbl").write_text(MONTHNAME)
    scenario = tmp_path / "calls.screens"
    scenario.write_text(
        SCENARIO.replace('"0001612100000  0000000002508"', '"MSG=2518"')
    )
    assert main(["screens", str(scenario)]) == 0, capsys.readouterr().out
