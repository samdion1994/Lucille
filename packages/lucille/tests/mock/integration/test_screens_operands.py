"""End to end: operands a compiled program hands `lu mock screens` reach
the session as CICS would see them -- a numeric key keeps its leading
zeros, a data name that starts with a digit is a data name, and a
FORMATTIME separator held in a data item is used, on the day the
compiled programs run on."""

from pathlib import Path

import pytest

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

KEYED = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. KEYED.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESP                 PIC S9(8) COMP.
       01  WS-KEY                  PIC 9(4) VALUE 7.
       01  1-RECORD.
           05  1-KEY               PIC 9(4).
           05  1-NAME              PIC X(10).
       01  WS-SEP                  PIC X VALUE '-'.
       01  WS-ABS                  PIC S9(15) COMP-3.
       01  WS-OUT.
           05  OUT-NAME            PIC X(10).
           05  FILLER              PIC X VALUE SPACE.
           05  OUT-DATE            PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC CICS READ
               FILE('ITEMS')
               INTO(1-RECORD)
               RIDFLD(WS-KEY)
               RESP(WS-RESP)
           END-EXEC
           IF WS-RESP = DFHRESP(NORMAL)
               MOVE 1-NAME TO OUT-NAME
           ELSE
               MOVE 'NOT FOUND' TO OUT-NAME
           END-IF
           EXEC CICS ASKTIME ABSTIME(WS-ABS) END-EXEC
           EXEC CICS FORMATTIME
               ABSTIME(WS-ABS)
               YYYYMMDD(OUT-DATE)
               DATESEP(WS-SEP)
           END-EXEC
           EXEC CICS SEND TEXT FROM(WS-OUT) ERASE END-EXEC
           EXEC CICS RETURN END-EXEC.
"""

SCENARIO = """\
SCREENS "keys"
PROGRAMS "src"
TRANSACTION KEYD RUNS KEYED
FILE ITEMS FROM "items.dat" RECORD 14 KEY 1 4 FIXED
START KEYD

TURN "the item is found by its zero-padded key"
    EXPECT SCREEN TO CONTAIN "WIDGET"
    EXPECT SCREEN TO CONTAIN "2026-01-15"
    EXPECT NO NEXT TRANSACTION
"""


@pytest.fixture(autouse=True)
def _default_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    # The scenario expects the default day, whatever the caller's shell sets.
    monkeypatch.delenv("COB_CURRENT_DATE", raising=False)
    monkeypatch.setenv("LUCILLE_MOCK_CURRENT_DATE", "2026/01/15 10:30:00.00")


def _write(tmp_path: Path, program: str) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "KEYED.cbl").write_text(program)
    (tmp_path / "items.dat").write_bytes(b"0007WIDGET    0012GADGET    ")
    scenario = tmp_path / "keyed.screens"
    scenario.write_text(SCENARIO)
    return scenario


@requires_docker
def test_keys_data_names_and_separators_reach_the_session(tmp_path: Path, capsys):
    assert main(["screens", str(_write(tmp_path, KEYED))]) == 0
    assert "1 turn, 1 passed, 0 failed" in capsys.readouterr().out


@requires_docker
def test_an_abend_under_a_handler_fails_the_scenario(tmp_path: Path, capsys):
    program = KEYED.replace(
        "           EXEC CICS RETURN END-EXEC.",
        "           EXEC CICS HANDLE ABEND LABEL(MAIN-PARA) END-EXEC\n"
        "           EXEC CICS ABEND ABCODE('BOOM') END-EXEC.",
    )
    scenario = _write(tmp_path, program)
    scenario.write_text(SCENARIO.replace("NO NEXT TRANSACTION", "ABEND BOOM"))

    assert main(["screens", str(scenario)]) == 1

    out = capsys.readouterr().out
    assert "ok    line 10: abend BOOM" in out
    assert "ABEND with a HANDLE ABEND in effect" in out


@requires_docker
def test_a_short_length_of_a_large_buffer_is_all_that_travels(tmp_path: Path, capsys):
    program = KEYED.replace(
        "       01  WS-SEP ",
        "       01  WS-BIG                  PIC X(40000) VALUE 'ABC'.\n"
        "       01  WS-SEP ",
    ).replace(
        "           EXEC CICS RETURN END-EXEC.",
        "           EXEC CICS WRITEQ TS QUEUE('NOTES') FROM(WS-BIG)\n"
        "               LENGTH(10) END-EXEC\n"
        "           EXEC CICS RETURN END-EXEC.",
    )

    assert main(["screens", str(_write(tmp_path, program))]) == 0

    assert "1 turn, 1 passed, 0 failed" in capsys.readouterr().out


@requires_docker
def test_a_whole_buffer_past_the_limit_still_fails(tmp_path: Path, capsys):
    program = KEYED.replace(
        "       01  WS-SEP ",
        "       01  WS-BIG                  PIC X(40000) VALUE 'ABC'.\n"
        "       01  WS-SEP ",
    ).replace(
        "           EXEC CICS RETURN END-EXEC.",
        "           EXEC CICS WRITEQ TS QUEUE('NOTES') FROM(WS-BIG)\n"
        "               NOHANDLE END-EXEC\n"
        "           EXEC CICS RETURN END-EXEC.",
    )

    assert main(["screens", str(_write(tmp_path, program))]) == 1

    assert "longer than 32,767 bytes" in capsys.readouterr().out
