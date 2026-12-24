"""Issue #230, executed: a `DECIMAL-POINT IS COMMA` program compiles and
passes under `generate --with-data`, `run --record-expectations` and the
`run` after it. Every one of those steps used to write `1.25`-style
literals the program's own compiler setting reads as `1` and a period."""

from __future__ import annotations

from pathlib import Path

from lucille.mock.cli.main import main
from tests.mock.integration._docker import requires_docker


@requires_docker
def test_comma_decimal_program_generates_records_and_reruns(
    tmp_path: Path, capsys
) -> None:
    from tests.mock.unit.test_decimal_point_comma import COMMA_CBL

    source = tmp_path / "DPC.cbl"
    source.write_text(COMMA_CBL)
    cut = tmp_path / "DPC.cut"
    assert main(["generate", str(source), "--with-data", "-o", str(cut)]) == 0
    text = cut.read_text().replace(
        "    PERFORM 0000-MAIN\n",
        "    MOVE 100 TO WS-AMT\n    PERFORM 0000-MAIN\n    *> STUB EXPECT WS-OUT\n",
    )
    cut.write_text(text)
    assert main(["run", str(source), "--record-expectations"]) == 0
    recorded = cut.read_text()
    assert "EXPECT WS-OUT TO BE " in recorded
    golden = recorded.split("EXPECT WS-OUT TO BE ", 1)[1].split()[0]
    assert "," in golden and "." not in golden, golden
    capsys.readouterr()
    assert main(["run", str(source)]) == 0
    assert "1 run, 0 failed" in capsys.readouterr().out


@requires_docker
def test_folded_linkage_reset_localized_under_decimal_point_is_comma(
    tmp_path: Path, capsys
) -> None:
    """Wave 2 bug fix: folded LINKAGE VALUE resets compile and restore localized
    comma decimals between test cases under DECIMAL-POINT IS COMMA."""
    source = tmp_path / "LKCOMMA.cbl"
    source.write_text(
        """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LKCOMMA.
       ENVIRONMENT DIVISION.
       CONFIGURATION SECTION.
       SPECIAL-NAMES.
           DECIMAL-POINT IS COMMA.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-OUT  PIC 9(3)V99 VALUE 0.
       LINKAGE SECTION.
       01  LK-RATE PIC 9(3)V99 VALUE 1,25.
       PROCEDURE DIVISION USING LK-RATE.
       MAIN-PARA.
           COMPUTE WS-OUT = LK-RATE * 2
           GOBACK.
""",
        encoding="utf-8",
    )
    cut = tmp_path / "LKCOMMA.cut"
    cut.write_text(
        """\
TESTSUITE "LKCOMMA"
TESTCASE "override folded LINKAGE item"
    MOVE 2,50 TO LK-RATE
    PERFORM MAIN-PARA
    EXPECT WS-OUT TO BE 5,00

TESTCASE "between-case reset restores localized VALUE 1,25"
    PERFORM MAIN-PARA
    EXPECT WS-OUT TO BE 2,50
""",
        encoding="utf-8",
    )
    assert main(["run", str(source), "--cut", str(cut)]) == 0
    assert "2 run, 0 failed" in capsys.readouterr().out
