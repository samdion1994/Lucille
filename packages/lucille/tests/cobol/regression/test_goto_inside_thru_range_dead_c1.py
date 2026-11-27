"""Regression tests for DEAD-C1: a GO TO onto a middle paragraph of a THRU
range, from inside that range.

``GO TO P3`` inside ``PERFORM P1 THRU P4`` lands in P3 and runs on only to
P4, where the PERFORM returns. dead-code made P3 a fall-through source, so
control seemed to run on past P4 and every paragraph after the range looked
live. Found by parser-eval's dead-code tasks, where the analyzer reported 11
of 29 dead paragraphs in one program. Each source below was checked against
a ``cobc -ftrace`` run (GnuCOBOL 3.1.2).
"""

from lucille.cobol.analysis.dead_code import DeadCodeAnalyzer
from tests.cobol._builders import FAIL_FAST, parse


def _dead(procedure: str) -> list[str]:
    source = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. DC.\n"
        "       PROCEDURE DIVISION.\n"
        + "".join(f"       {line}\n" for line in procedure.strip("\n").split("\n"))
    )
    result = parse(source, recovery=FAIL_FAST, filename="dc.cbl")
    assert result.ast is not None, result.errors
    return [item.name for item in DeadCodeAnalyzer().analyze(result.ast).dead_items]


def test_go_to_inside_a_performed_range_stops_at_the_range_end() -> None:
    # Runs P0 A1 A3 A-EXIT: B1 and B2 follow the range and never run.
    assert _dead("""
P0.
    PERFORM A1 THRU A-EXIT
    GOBACK.
A1.
    GO TO A3.
A2.
    DISPLAY 'A2'.
A3.
    DISPLAY 'A3'.
A-EXIT.
    EXIT.
B1.
    DISPLAY 'B1'.
B2.
    DISPLAY 'B2'.
""") == ["A2", "B1", "B2"]


def test_jump_from_a_paragraph_fallen_into_runs_past_the_range_end() -> None:
    # Runs P0 P1 P2B P3 (the PERFORM), then P0 falls into P1: GO TO P2B
    # with no PERFORM to return to, so P3 falls into P4.
    assert _dead("""
P0.
    PERFORM P1 THRU P3.
P1.
    GO TO P2B.
P2A.
    DISPLAY 'P2A'.
P2B.
    DISPLAY 'P2B'.
P3.
    DISPLAY 'P3'.
P4.
    DISPLAY 'P4'.
""") == ["P2A"]


def test_jump_that_leaves_a_perform_of_its_own_paragraph_runs_on() -> None:
    # PERFORM P1 alone: GO TO P2B leaves that PERFORM, so P2B runs on
    # through P3 and P4 into P9, although P1 THRU P3 is a range elsewhere.
    assert _dead("""
P0.
    PERFORM P1
    STOP RUN.
P1.
    GO TO P2B.
P2A.
    DISPLAY 'P2A'.
P2B.
    DISPLAY 'P2B'.
P3.
    DISPLAY 'P3'.
P4.
    DISPLAY 'P4'.
P9.
    PERFORM P1 THRU P3.
""") == ["P2A"]


def test_jumps_back_and_forth_inside_a_range() -> None:
    # Runs P0 P1 P2A P2C P2A-BACK P3: P2B is skipped, P4 follows the range.
    assert _dead("""
P0.
    PERFORM P1 THRU P3
    STOP RUN.
P1.
    DISPLAY 'P1'.
P2A.
    GO TO P2C.
P2B.
    DISPLAY 'P2B'.
P2C.
    GO TO P2A-BACK.
P2A-BACK.
    DISPLAY 'BACK'.
P3.
    EXIT.
P4.
    DISPLAY 'P4'.
""") == ["P2B", "P4"]
