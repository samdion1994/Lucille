"""Generated suites that check what the program does, in one step.

`lu mock init` records a CHARACTERIZATION EXPECT for each `*> STUB EXPECT`
the generator writes. On CardDemo's online programs most of those stubs
were map fields the program cleared and never filled, which the recorder
skipped, and the RECEIVE MAP mock filled every field of the input map with
random data, most of it never read. A branch suite whose only failures
were generated reach checks also reported "recording failed", although
the recording had demoted those checks and the rewritten suite passed.
"""

from __future__ import annotations

from pathlib import Path

from lucille.mock.cli.main import main
from lucille.mock.dsl.parser import parse_cut
from lucille.mock.engine.run_suite import _only_demoted_failures
from lucille.mock.report.record_rewrite import reach_check_lines
from lucille.mock.report.results import parse_stdout

SCREEN = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. SCRN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESP           PIC S9(8) COMP.
       01  WS-COPY           PIC X(60).
       01  MAPAI.
           02  FILLER        PIC X(12).
           02  TITLEL        PIC S9(4) COMP.
           02  TITLEF        PIC X.
           02  TITLEI        PIC X(20).
           02  USERIDL       PIC S9(4) COMP.
           02  USERIDF       PIC X.
           02  USERIDI       PIC X(8).
           02  ACTIONL       PIC S9(4) COMP.
           02  ACTIONF       PIC X.
           02  ACTIONI       PIC X(1).
               88  ACTION-ADD    VALUE 'A'.
       01  MAPAO REDEFINES MAPAI.
           02  FILLER        PIC X(12).
           02  FILLER        PIC X(3).
           02  TITLEO        PIC X(20).
           02  FILLER        PIC X(3).
           02  USERIDO       PIC X(8).
           02  FILLER        PIC X(3).
           02  ACTIONO       PIC X(1).
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC CICS RECEIVE MAP('MAPA') MAPSET('MAPS')
                INTO(MAPAI) RESP(WS-RESP) END-EXEC.
           IF USERIDI OF MAPAI = SPACES
               MOVE 'ENTER A USER' TO TITLEO
           END-IF.
           IF ACTION-ADD
               MOVE 'ADD' TO TITLEO
           END-IF.
           EXEC CICS SEND MAP('MAPA') MAPSET('MAPS')
                FROM(MAPAO) END-EXEC.
           EXEC CICS RETURN END-EXEC.
"""


def _receive_mock(tmp_path: Path, source: str, name: str) -> str:
    program = tmp_path / f"{name}.cbl"
    program.write_text(source.replace("PROGRAM-ID. SCRN", f"PROGRAM-ID. {name}"))
    cut = tmp_path / f"{name}.cut"
    assert main(["generate", str(program), "-o", str(cut), "--seed", "7"]) == 0
    text = cut.read_text()
    start = text.index('MOCK CICS "RECEIVE"')
    return text[start : text.index("END-MOCK", start)]


def test_receive_map_fills_only_the_fields_the_program_reads(tmp_path: Path) -> None:
    body = _receive_mock(tmp_path, SCREEN, "SCRN")
    # What CICS gives a field the user did not change, first.
    assert body.splitlines()[1].strip() == "MOVE LOW-VALUES TO MAPAI"
    assert "TO USERIDI" in body  # named, qualified by OF MAPAI
    assert "TO ACTIONI" in body  # read through its level-88 ACTION-ADD
    for unread in ("TITLEI", "TITLEL", "TITLEF", "USERIDL", "USERIDF", "ACTIONL"):
        assert f"TO {unread}" not in body, unread


def test_a_program_that_moves_the_whole_input_map_gets_every_field(
    tmp_path: Path,
) -> None:
    source = SCREEN.replace(
        "           IF ACTION-ADD\n",
        "           MOVE MAPAI TO WS-COPY.\n           IF ACTION-ADD\n",
    )
    body = _receive_mock(tmp_path, source, "WHOLE")
    assert "LOW-VALUES" not in body
    for field in ("TITLEI", "TITLEL", "USERIDI", "ACTIONI"):
        assert f"TO {field}" in body, field


_CUT = """TESTSUITE "S"
TESTCASE "arm"
    PERFORM MAIN-PARA
    EXPECT WS-RESP TO BE 0
    VERIFY BRANCH "MAIN-PARA@31:12/THEN" WAS TAKEN AT LEAST ONCE *> reach check
"""


def _result(reason: str):
    return parse_stdout(
        "__LUCILLE__ TESTSUITE: S\n__LUCILLE__ CASE 001 START: arm\n"
        f"__LUCILLE__ CASE 001 FAIL: {reason}\n__LUCILLE__ CASE 001 END\n"
        "__LUCILLE__ SUMMARY: RUN=1 FAILURES=1\n"
    )


def test_a_recording_run_failing_only_on_demoted_reach_checks_succeeds() -> None:
    suite = parse_cut(_CUT)
    result = _result(
        "VERIFY BRANCH MAIN-PARA@31:12/THEN WAS TAKEN AT LEAST ONCE, got 0"
    )
    demoted = reach_check_lines(_CUT, {5})
    assert demoted == {5}
    assert _only_demoted_failures(result, suite, demoted)


def test_any_other_failure_still_fails_the_recording_run() -> None:
    suite = parse_cut(_CUT)
    result = _result("EXPECT WS-RESP TO BE 0, got 12")
    assert not _only_demoted_failures(result, suite, {5})
    # A plain VERIFY is never demoted, so it is never excused.
    assert reach_check_lines(_CUT.replace(" *> reach check", ""), {5}) == set()


def test_a_run_that_never_printed_its_summary_still_fails() -> None:
    # The binary stopped before AFTER-ALL: all_passed refuses it whatever
    # the cases say, and a demoted reach check must not excuse it.
    suite = parse_cut(_CUT)
    result = parse_stdout(
        "__LUCILLE__ TESTSUITE: S\n__LUCILLE__ CASE 001 START: arm\n"
        "__LUCILLE__ CASE 001 FAIL: "
        "VERIFY BRANCH MAIN-PARA@31:12/THEN WAS TAKEN AT LEAST ONCE, got 0\n"
        "__LUCILLE__ CASE 001 END\n"
    )
    assert result.tests_run == 0
    assert not _only_demoted_failures(result, suite, {5})


def test_a_fail_no_case_owns_still_fails() -> None:
    suite = parse_cut(_CUT)
    result = parse_stdout(
        "__LUCILLE__ TESTSUITE: S\n__LUCILLE__ CASE 001 START: arm\n"
        "__LUCILLE__ CASE 001 FAIL: "
        "VERIFY BRANCH MAIN-PARA@31:12/THEN WAS TAKEN AT LEAST ONCE, got 0\n"
        "__LUCILLE__ CASE 001 END\n"
        "__LUCILLE__ CASE 009 FAIL: EXPECT WS-RESP TO BE 0, got 12\n"
        "__LUCILLE__ SUMMARY: RUN=1 FAILURES=2\n"
    )
    assert result.orphan_failures
    assert not _only_demoted_failures(result, suite, {5})
