"""End to end: EXEC CICS LINK COMMAREA(area) LENGTH(n) with n shorter than
the area: the callee gets n bytes, and the bytes of the caller's area past n
stay as they were (CodeRabbit on PR 154: the splicer's copy-back padded
them with spaces)."""

from pathlib import Path

import pytest

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker

CALLER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLER.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-AREA                 PIC X(10).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE 'ABCDEFGHIJ' TO WS-AREA
           EXEC CICS LINK PROGRAM('SUBPGM') COMMAREA(WS-AREA)
                LENGTH(3) END-EXEC
           EXEC CICS SEND TEXT FROM(WS-AREA) ERASE END-EXEC
           EXEC CICS RETURN END-EXEC.
"""

SUBPGM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBPGM.
       DATA DIVISION.
       LINKAGE SECTION.
       01  DFHCOMMAREA             PIC X(3).
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF EIBCALEN = 3
               MOVE 'XYZ' TO DFHCOMMAREA
           END-IF
           EXEC CICS RETURN END-EXEC.
"""

SCENARIO = """\
SCREENS "link"
PROGRAMS "src"
RESOURCES "app.csd"
START LNK1

TURN "the callee changes its three bytes only"
    EXPECT SCREEN TO CONTAIN "XYZDEFGHIJ"
    EXPECT PROGRAMS CALLER SUBPGM
"""


@pytest.fixture(autouse=True)
def _default_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COB_CURRENT_DATE", raising=False)
    monkeypatch.setenv("LUCILLE_MOCK_CURRENT_DATE", "2026/01/15 10:30:00.00")


@requires_docker
def test_link_length_keeps_the_rest_of_the_callers_area(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "CALLER.cbl").write_text(CALLER)
    (tmp_path / "src" / "SUBPGM.cbl").write_text(SUBPGM)
    (tmp_path / "app.csd").write_text(
        "DEFINE TRANSACTION(LNK1) GROUP(APP) PROGRAM(CALLER)\n"
    )
    scenario = tmp_path / "link.screens"
    scenario.write_text(SCENARIO)
    code = main(["screens", str(scenario)])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "1 turn, 1 passed, 0 failed" in out


REF_CALLER = CALLER.replace("COMMAREA(WS-AREA)", "COMMAREA(WS-AREA(2:8))")
REF_SCENARIO = SCENARIO.replace("XYZDEFGHIJ", "AXYZEFGHIJ")


@requires_docker
def test_link_length_into_a_reference_modified_area_keeps_its_rest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # CodeRabbit on PR 154: COMMAREA(WS-AREA(2:8)) LENGTH(3) padded the
    # five bytes past the callee's three with spaces
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "CALLER.cbl").write_text(REF_CALLER)
    (tmp_path / "src" / "SUBPGM.cbl").write_text(SUBPGM)
    (tmp_path / "app.csd").write_text(
        "DEFINE TRANSACTION(LNK1) GROUP(APP) PROGRAM(CALLER)\n"
    )
    scenario = tmp_path / "link.screens"
    scenario.write_text(REF_SCENARIO)
    code = main(["screens", str(scenario)])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "1 turn, 1 passed, 0 failed" in out


BIG_CALLER = (
    CALLER.replace("PIC X(10)", "PIC X(40000)")
    .replace("COMMAREA(WS-AREA)", "COMMAREA(WS-AREA(1:40000))")
    .replace("SEND TEXT FROM(WS-AREA)", "SEND TEXT FROM(WS-AREA(39991:10))")
    .replace("MOVE 'ABCDEFGHIJ' TO WS-AREA", "MOVE ALL 'Q' TO WS-AREA")
)
BIG_SCENARIO = SCENARIO.replace("XYZDEFGHIJ", "QQQQQQQQQQ")


@requires_docker
def test_link_length_into_a_large_reference_modified_area_keeps_its_tail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # CodeRabbit on PR 154: an item over 32,767 bytes lost its tail
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "CALLER.cbl").write_text(BIG_CALLER)
    (tmp_path / "src" / "SUBPGM.cbl").write_text(SUBPGM)
    (tmp_path / "app.csd").write_text(
        "DEFINE TRANSACTION(LNK1) GROUP(APP) PROGRAM(CALLER)\n"
    )
    scenario = tmp_path / "link.screens"
    scenario.write_text(BIG_SCENARIO)
    code = main(["screens", str(scenario)])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "1 turn, 1 passed, 0 failed" in out
