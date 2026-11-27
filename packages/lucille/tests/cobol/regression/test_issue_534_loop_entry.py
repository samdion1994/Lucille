"""Issue #534: an arm inside a loop that tests before each pass.

A scenario reads ``verified`` when its data meets every condition on the
path to its arm. A ``PERFORM ... UNTIL`` / ``VARYING`` / ``TIMES`` loop that
tests before each pass may run zero times, so whether its body runs is part
of that path: inline (the arm in the loop's body) or out of line (the arm's
paragraph PERFORMed by the loop). The first test is either decided by
values the program starts with (the loop runs, or it never does), modeled
as a path condition on boundary-fed fields (the negated condition), or left
as a path gap.
"""

from __future__ import annotations

import pytest

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.analysis.constraints import LOOP_ENTRY_ARM, ConstraintExtractor
from lucille.cobol.generators import ProgramFixtureGenerator, ProgramLayoutIndex
from tests.cobol._builders import FAIL_FAST, parse

_CICS_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ZLOOP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-RESP PIC S9(8) COMP.
       01 WS-RESP2 PIC S9(8) COMP.
       01 WS-REC.
          05 WS-KEY PIC X(5).
       01 WS-MSG PIC X(20).
       01 WS-I PIC 9(2).
       01 WS-MAX PIC 9(2) VALUE 0.
       01 WS-EOF PIC X VALUE 'N'.
       PROCEDURE DIVISION.
"""

_CHECK = """\
              IF WS-RESP NOT = DFHRESP(NORMAL)
                 MOVE 'ERR' TO WS-MSG
              END-IF
"""

# The issue's repro: WS-MAX is 0, so the loop body never runs.
_NEVER = (
    _CICS_HEADER
    + """\
           EXEC CICS STARTBR FILE('CUSTF') RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > WS-MAX
              EXEC CICS READNEXT FILE('CUSTF') INTO(WS-REC)
                   RIDFLD(WS-KEY) RESP(WS-RESP) END-EXEC
"""
    + _CHECK
    + """\
           END-PERFORM.
           EXEC CICS RETURN END-EXEC.
"""
)

_ENTERED = _NEVER.replace("WS-MAX PIC 9(2) VALUE 0.", "WS-MAX PIC 9(2) VALUE 5.")
_TEST_AFTER = _NEVER.replace("PERFORM VARYING", "PERFORM WITH TEST AFTER VARYING")
_TIMES_ZERO = _NEVER.replace(
    "PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > WS-MAX", "PERFORM 0 TIMES"
)
_TIMES_THREE = _NEVER.replace(
    "PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > WS-MAX", "PERFORM 3 TIMES"
)
_MAX_RESET = _NEVER.replace(
    "           PERFORM VARYING",
    "           MOVE 3 TO WS-MAX.\n           PERFORM VARYING",
)

# The flag the loop tests is set from the first READ's answer before the
# loop, so the loop runs only when that READ fails; nothing pins it.
_FLAG_FROM_ANSWER = (
    _CICS_HEADER
    + """\
       MAIN-PARA.
           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
           IF WS-RESP = DFHRESP(NORMAL)
              MOVE 'Y' TO WS-EOF
           END-IF.
           PERFORM UNTIL WS-EOF = 'Y'
              EXEC CICS READ FILE('BACKF') INTO(WS-REC) RIDFLD(WS-KEY)
                   RESP(WS-RESP) END-EXEC
"""
    + _CHECK
    + """\
              MOVE 'Y' TO WS-EOF
           END-PERFORM.
           EXEC CICS RETURN END-EXEC.
"""
)

# The first comment on the issue: the loop is out of line.
_OUT_OF_LINE = (
    _CICS_HEADER
    + """\
       MAIN-PARA.
           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
           PERFORM RETRY-PARA UNTIL WS-RESP = DFHRESP(NORMAL).
           EXEC CICS RETURN END-EXEC.
       RETRY-PARA.
           EXEC CICS READ FILE('BACKF') INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
           IF WS-RESP NOT = DFHRESP(NORMAL)
              MOVE 'ERR' TO WS-MSG
           END-IF.
"""
)

# The second comment: the loop runs on a second response field.
_SECOND_FIELD = (
    _CICS_HEADER
    + """\
       MAIN-PARA.
           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP2) END-EXEC.
           PERFORM UNTIL WS-RESP2 = DFHRESP(NORMAL)
              EXEC CICS READ FILE('BACKF') INTO(WS-REC) RIDFLD(WS-KEY)
                   RESP(WS-RESP) END-EXEC
"""
    + _CHECK
    + """\
              MOVE DFHRESP(NORMAL) TO WS-RESP2
           END-PERFORM.
           EXEC CICS RETURN END-EXEC.
"""
)

# An out-of-line loop on a flag that starts 'N' and only its body sets.
_OUT_OF_LINE_FLAG = (
    _CICS_HEADER
    + """\
       MAIN-PARA.
           PERFORM WORK-PARA UNTIL WS-EOF = 'Y'.
           EXEC CICS RETURN END-EXEC.
       WORK-PARA.
           EXEC CICS READ FILE('BACKF') INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
           IF WS-RESP NOT = DFHRESP(NORMAL)
              MOVE 'ERR' TO WS-MSG
           END-IF.
           MOVE 'Y' TO WS-EOF.
"""
)

# A browse loop on the answer and on a counter that starts at 0: the
# counter's part of the first test is decided, the answer's is pinned.
_BROWSE_COUNT = (
    _CICS_HEADER
    + """\
       MAIN-PARA.
           EXEC CICS STARTBR FILE('CUSTF') RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
           PERFORM UNTIL WS-RESP NOT = DFHRESP(NORMAL)
                   OR WS-MAX >= 10
              EXEC CICS READNEXT FILE('BACKF') INTO(WS-REC)
                   RIDFLD(WS-KEY) RESP(WS-RESP2) END-EXEC
              IF WS-RESP2 NOT = DFHRESP(NORMAL)
                 MOVE 'ERR' TO WS-MSG
              END-IF
              ADD 1 TO WS-MAX
           END-PERFORM.
           EXEC CICS RETURN END-EXEC.
"""
)

# No priming read: only the loop's own READNEXT sets WS-RESP, after the
# first test, so its answer does not decide whether the loop runs.
_BROWSE_NO_PRIME = (
    _CICS_HEADER
    + """\
       MAIN-PARA.
           PERFORM UNTIL WS-RESP = DFHRESP(ENDFILE)
              EXEC CICS READNEXT FILE('CUSTF') INTO(WS-REC)
                   RIDFLD(WS-KEY) RESP(WS-RESP) END-EXEC
              IF WS-RESP = DFHRESP(ENDFILE)
                 MOVE 'END' TO WS-MSG
              ELSE
                 MOVE 'REC' TO WS-MSG
              END-IF
           END-PERFORM.
           EXEC CICS RETURN END-EXEC.
"""
)

_BROWSE_NOT_NORMAL = _BROWSE_NO_PRIME.replace(
    "WS-RESP = DFHRESP(ENDFILE)", "WS-RESP NOT = DFHRESP(NORMAL)"
)

_BROWSE_ENDBR = _BROWSE_NO_PRIME.replace(
    "           EXEC CICS RETURN END-EXEC.\n",
    "           EXEC CICS ENDBR FILE('CUSTF') RESP(WS-RESP) END-EXEC.\n"
    "           EXEC CICS RETURN END-EXEC.\n",
)
_BROWSE_ENDBR_NOT_NORMAL = _BROWSE_ENDBR.replace(
    "WS-RESP = DFHRESP(ENDFILE)", "WS-RESP NOT = DFHRESP(NORMAL)"
)
_BROWSE_ENDBR_PARA = _BROWSE_NO_PRIME.replace(
    "           EXEC CICS RETURN END-EXEC.\n",
    "           PERFORM END-PARA.\n"
    "           EXEC CICS RETURN END-EXEC.\n"
    "       END-PARA.\n"
    "           EXEC CICS ENDBR FILE('CUSTF') RESP(WS-RESP) END-EXEC.\n",
)
# STARTBR answers before the loop: its answer decides whether it runs.
_BROWSE_STARTBR = _BROWSE_ENDBR.replace(
    "       MAIN-PARA.\n",
    "       MAIN-PARA.\n"
    "           EXEC CICS STARTBR FILE('CUSTF') RIDFLD(WS-KEY)\n"
    "                RESP(WS-RESP) END-EXEC.\n",
)

_BATCH_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ZBATCH.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO 'IN.DAT'
               ORGANIZATION IS LINE SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD IN-FILE.
       01 IN-REC.
          05 IN-CODE PIC X(2).
       WORKING-STORAGE SECTION.
       01 WS-EOF PIC X VALUE 'N'.
          88 END-OF-FILE VALUE 'Y'.
       01 WS-DONE PIC X VALUE 'N'.
       01 WS-MSG PIC X(20).
       PROCEDURE DIVISION.
"""

_PROC_PARA = """\
       PROC-PARA.
           IF IN-CODE = 'AA'
              MOVE 'A' TO WS-MSG
           ELSE
              MOVE 'B' TO WS-MSG
           END-IF.
           READ IN-FILE
              AT END MOVE 'Y' TO WS-EOF
           END-READ.
"""

# The usual batch read loop: a priming READ whose AT END sets the flag.
_BATCH = (
    _BATCH_HEADER
    + """\
       MAIN-PARA.
           OPEN INPUT IN-FILE.
           READ IN-FILE
              AT END MOVE 'Y' TO WS-EOF
           END-READ.
           PERFORM PROC-PARA UNTIL WS-EOF = 'Y'.
           CLOSE IN-FILE.
           STOP RUN.
"""
    + _PROC_PARA
)

_BATCH_88 = _BATCH.replace(
    "AT END MOVE 'Y' TO WS-EOF", "AT END SET END-OF-FILE TO TRUE"
)
_BATCH_88 = _BATCH_88.replace("UNTIL WS-EOF = 'Y'", "UNTIL END-OF-FILE")

# The loop's flag is set from the record before the loop.
_BATCH_DONE = (
    _BATCH_HEADER
    + """\
       MAIN-PARA.
           OPEN INPUT IN-FILE.
           READ IN-FILE
              AT END MOVE 'Y' TO WS-EOF
           END-READ.
           IF IN-CODE = 'ZZ'
              MOVE 'Y' TO WS-DONE
           END-IF.
           PERFORM PROC-PARA UNTIL WS-DONE = 'Y' OR WS-EOF = 'Y'.
           CLOSE IN-FILE.
           STOP RUN.
"""
    + _PROC_PARA
)


# The loop's flag is set only by a READ INTO in its body.
_FLAG_HEADER = _BATCH_HEADER.replace(
    "       PROCEDURE DIVISION.\n",
    "       01 WS-FLAGREC.\n          05 WS-FLAGR PIC X.\n"
    "          05 WS-FCODE PIC X(2).\n       PROCEDURE DIVISION.\n",
)

_READ_INTO_PARA = """\
       PROC-PARA.
           READ IN-FILE INTO WS-FLAGREC
           END-READ.
           IF WS-FCODE = 'AA'
              MOVE 'A' TO WS-MSG
           ELSE
              MOVE 'B' TO WS-MSG
           END-IF.
"""

_READ_INTO_OUT_OF_LINE = (
    _FLAG_HEADER
    + """\
       MAIN-PARA.
           OPEN INPUT IN-FILE.
           PERFORM PROC-PARA UNTIL WS-FLAGR NOT = 'Q'.
           CLOSE IN-FILE.
           STOP RUN.
"""
    + _READ_INTO_PARA
)

_READ_INTO_INLINE = (
    _FLAG_HEADER
    + """\
       MAIN-PARA.
           OPEN INPUT IN-FILE.
           PERFORM UNTIL WS-FLAGR NOT = 'Q'
              READ IN-FILE INTO WS-FLAGREC
              END-READ
              IF WS-FCODE = 'AA'
                 MOVE 'A' TO WS-MSG
              ELSE
                 MOVE 'B' TO WS-MSG
              END-IF
           END-PERFORM.
           CLOSE IN-FILE.
           STOP RUN.
"""
)

# The record area is blanked before the loop: the flag is spaces at its
# first test, whatever the body's READ INTO brings later.
_SPACES_NEVER = _READ_INTO_INLINE.replace(
    "           PERFORM UNTIL",
    "           MOVE SPACES TO WS-FLAGREC.\n           PERFORM UNTIL",
)
_SPACES_ENTER = _SPACES_NEVER.replace(
    "UNTIL WS-FLAGR NOT = 'Q'", "UNTIL WS-FLAGR = 'Q'"
)
_INITIALIZE_NEVER = _READ_INTO_INLINE.replace(
    "           PERFORM UNTIL",
    "           INITIALIZE WS-FLAGREC.\n           PERFORM UNTIL",
)
_SPACES_OUT_OF_LINE = _READ_INTO_OUT_OF_LINE.replace(
    "           PERFORM PROC-PARA",
    "           MOVE SPACES TO WS-FLAGREC.\n           PERFORM PROC-PARA",
)
# A write after the loop does not run before its first test.
_MOVE_AFTER = _READ_INTO_INLINE.replace(
    "           CLOSE IN-FILE.",
    "           MOVE 'Q' TO WS-FLAGR.\n           CLOSE IN-FILE.",
)


# A flag a literal sets before the loop, in storage another program may
# reach: through a pointer to it, its address passed, or GLOBAL.
_FLAG_X = _READ_INTO_INLINE.replace(
    "       01 WS-FLAGREC.\n",
    "       01 WS-PTR USAGE POINTER.\n       01 WS-FLAGREC.\n",
)
_ADDRESS_SET = _FLAG_X.replace(
    "           PERFORM UNTIL",
    "           MOVE 'X' TO WS-FLAGR.\n"
    "           SET WS-PTR TO ADDRESS OF WS-FLAGREC.\n"
    "           CALL 'SUB' USING WS-PTR.\n"
    "           PERFORM UNTIL",
)
_ADDRESS_CALL = _FLAG_X.replace(
    "           PERFORM UNTIL",
    "           MOVE 'X' TO WS-FLAGR.\n"
    "           CALL 'SUB' USING BY VALUE ADDRESS OF WS-FLAGREC.\n"
    "           PERFORM UNTIL",
)
_GLOBAL_FLAG = _FLAG_X.replace(
    "       01 WS-FLAGREC.\n", "       01 WS-FLAGREC GLOBAL.\n"
).replace(
    "           PERFORM UNTIL",
    "           MOVE 'X' TO WS-FLAGR.\n           PERFORM UNTIL",
)
# The same flag in plain working storage folds: the loop never runs.
_FLAG_X_NEVER = _FLAG_X.replace(
    "           PERFORM UNTIL",
    "           MOVE 'X' TO WS-FLAGR.\n           PERFORM UNTIL",
)
# A pointer to one item of the flag's record reaches the flag too.
_KEYED = _FLAG_X.replace(
    "       01 WS-FLAGREC.\n",
    "       01 WS-FLAGREC.\n          05 WS-FKEY PIC X(2).\n",
).replace(
    "       PROCEDURE DIVISION.\n",
    "       LINKAGE SECTION.\n       01 LK-REC.\n          05 LK-KEY PIC X(2).\n"
    "          05 LK-FLAG PIC X.\n       PROCEDURE DIVISION.\n",
)
_SIBLING_SET_ADDRESS = _KEYED.replace(
    "           PERFORM UNTIL",
    "           MOVE 'X' TO WS-FLAGR.\n"
    "           SET ADDRESS OF LK-REC TO ADDRESS OF WS-FKEY.\n"
    "           MOVE 'Q' TO LK-FLAG.\n"
    "           PERFORM UNTIL",
)
_SIBLING_POINTER = _KEYED.replace(
    "           PERFORM UNTIL",
    "           MOVE 'X' TO WS-FLAGR.\n"
    "           SET WS-PTR TO ADDRESS OF WS-FKEY.\n"
    "           CALL 'SUB' USING WS-PTR.\n"
    "           PERFORM UNTIL",
)
_REDEFINER_POINTER = _FLAG_X.replace(
    "       PROCEDURE DIVISION.\n",
    "       01 WS-ALT REDEFINES WS-FLAGREC.\n          05 WS-AKEY PIC X(3).\n"
    "       PROCEDURE DIVISION.\n",
).replace(
    "           PERFORM UNTIL",
    "           MOVE 'X' TO WS-FLAGR.\n"
    "           SET WS-PTR TO ADDRESS OF WS-AKEY.\n"
    "           CALL 'SUB' USING WS-PTR.\n"
    "           PERFORM UNTIL",
)
# A pointer to another record leaves the flag's record alone.
_OTHER_RECORD_POINTER = _FLAG_X_NEVER.replace(
    "           PERFORM UNTIL",
    "           SET WS-PTR TO ADDRESS OF WS-MSG.\n"
    "           CALL 'SUB' USING WS-PTR.\n"
    "           PERFORM UNTIL",
)
# Storage something changes without naming it: no write the
# cross-reference lists is all that sets it, so nothing is folded.
_FD_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ZFD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO 'IN.DAT'
               ORGANIZATION IS LINE SEQUENTIAL.
           SELECT SORT-FILE ASSIGN TO 'SORTWK'.
       DATA DIVISION.
       FILE SECTION.
       FD IN-FILE.
       01 IN-REC.
          05 IN-FLAG PIC X.
          05 IN-CODE PIC X(2).
       01 IN-ALT.
          05 ALT-FLAG PIC X.
          05 FILLER PIC X(2).
       SD SORT-FILE.
       01 SORT-REC.
          05 SR-FLAG PIC X.
          05 SR-CODE PIC X(2).
       WORKING-STORAGE SECTION.
       01 WS-MSG PIC X(20).
       01 WS-PTR USAGE POINTER.
       01 WS-SHARED EXTERNAL.
          05 SH-FLAG PIC X.
       LINKAGE SECTION.
       01 LK-AREA.
          05 LK-FLAG PIC X.
"""

_FD_CHECK = """\
              IF IN-CODE = 'AA'
                 MOVE 'A' TO WS-MSG
              ELSE
                 MOVE 'B' TO WS-MSG
              END-IF
"""


def _fd_loop(before: str, flag: str, *, setup: str = "", tail: str = "") -> str:
    return (
        _FD_HEADER
        + "       PROCEDURE DIVISION.\n"
        + "       MAIN-PARA.\n"
        + "           OPEN INPUT IN-FILE.\n"
        + before
        + f"           PERFORM UNTIL {flag} NOT = 'Q'\n"
        + setup
        + "              READ IN-FILE\n"
        + "              END-READ\n"
        + _FD_CHECK
        + "           END-PERFORM.\n"
        + "           CLOSE IN-FILE.\n"
        + "           STOP RUN.\n"
        + tail
    )


_PRIMING = "           READ IN-FILE\n           END-READ.\n"
_FD_SPACES = _fd_loop("           MOVE SPACES TO IN-REC.\n" + _PRIMING, "IN-FLAG")
_FD_INITIALIZE = _fd_loop("           INITIALIZE IN-REC.\n" + _PRIMING, "IN-FLAG")
_FD_LITERAL = _fd_loop("           MOVE 'X' TO IN-FLAG.\n" + _PRIMING, "IN-FLAG")
_FD_PERFORMED_READ = _fd_loop(
    "           MOVE SPACES TO IN-REC.\n           PERFORM READ-PARA.\n",
    "IN-FLAG",
    tail="       READ-PARA.\n" + _PRIMING,
)
_FD_SECOND_RECORD = _fd_loop(
    "           MOVE 'X' TO ALT-FLAG.\n" + _PRIMING, "ALT-FLAG"
)
_EXTERNAL_CALL = _fd_loop(
    "           MOVE 'X' TO SH-FLAG.\n           CALL 'SUB'.\n",
    "SH-FLAG",
    setup="              CALL 'SUB'\n",
)
# The caller's storage: a program SUB was given its address may change it.
_LINKAGE_CALL = _fd_loop(
    "           MOVE 'X' TO LK-FLAG.\n           CALL 'SUB'.\n",
    "LK-FLAG",
    setup="              CALL 'SUB'\n",
).replace("       PROCEDURE DIVISION.\n", "       PROCEDURE DIVISION USING LK-AREA.\n")
# An SD record a RETURN fills, in a sort's output procedure.
_SD_RETURN = (
    _FD_HEADER
    + """\
       PROCEDURE DIVISION.
       MAIN-PARA.
           SORT SORT-FILE ON ASCENDING KEY SR-CODE
               USING IN-FILE OUTPUT PROCEDURE OUT-PARA.
           STOP RUN.
       OUT-PARA.
           MOVE 'X' TO SR-FLAG.
           RETURN SORT-FILE
              AT END MOVE 'Q' TO WS-MSG
           END-RETURN.
           PERFORM UNTIL SR-FLAG NOT = 'Q'
              IF SR-CODE = 'AA'
                 MOVE 'A' TO WS-MSG
              ELSE
                 MOVE 'B' TO WS-MSG
              END-IF
              RETURN SORT-FILE
                 AT END MOVE 'Q' TO WS-MSG
              END-RETURN
           END-PERFORM.
"""
)


def _analyse(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="zloop.cbl")
    assert result.ast is not None and result.errors == [], result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    return result.ast, index, report


def _scenarios(source: str):
    ast, index, report = _analyse(source)
    bundle = ProgramFixtureGenerator().generate_with_scenarios(
        ast, index, report, mode="all", seed=1
    )
    return {s.name: s for s in bundle.scenarios}


def _line(source: str, text: str) -> int:
    return 1 + next(n for n, line in enumerate(source.splitlines()) if text in line)


def _arm(source: str, arm: str, *, text: str = "IF WS-RESP NOT"):
    line = _line(source, text)
    (scenario,) = [
        s for name, s in _scenarios(source).items() if name.endswith(f"IF@{line} {arm}")
    ]
    return scenario


def _resp(scenario, file_name: str, field: str = "WS-RESP") -> list[int]:
    (fixture,) = [
        f
        for f in scenario.fixtures
        if f.ref.category == "CICS" and file_name in f.ref.key
    ]
    (column,) = [s.column for s in fixture.layout if s.name == field]
    return [int(row[column]) for row in fixture.sequence]


def _status(scenario) -> str:
    return scenario.verification["status"]


def _gaps(scenario) -> str:
    return " ".join(scenario.verification.get("gaps") or [])


@pytest.mark.parametrize("arm", ["THEN", "ELSE"])
def test_an_arm_in_a_loop_that_never_runs_is_not_verified(arm):
    scenario = _arm(_NEVER, arm)
    assert _status(scenario) != "verified", scenario.verification
    assert "never runs" in _gaps(scenario), scenario.verification


@pytest.mark.parametrize(
    "source",
    [_ENTERED, _TEST_AFTER, _TIMES_THREE, _MAX_RESET],
    ids=["bound-above-start", "test-after", "times-literal", "bound-reset"],
)
def test_an_arm_in_a_loop_entered_with_the_starting_values_stays_verified(source):
    scenario = _arm(source, "ELSE")
    assert _status(scenario) == "verified", scenario.verification


def test_an_arm_in_a_loop_run_zero_times_is_not_verified():
    scenario = _arm(_TIMES_ZERO, "ELSE")
    assert _status(scenario) != "verified", scenario.verification
    assert "never runs" in _gaps(scenario), scenario.verification


def test_a_loop_on_a_flag_set_from_an_answer_is_left_unconstrained():
    # Which value the flag holds at the loop's first test follows an IF on
    # an earlier answer, which the loop's entry does not model.
    assert _entries(_FLAG_FROM_ANSWER) == []
    scenario = _arm(_FLAG_FROM_ANSWER, "ELSE", text="IF WS-RESP NOT")
    assert _status(scenario) == "verified", scenario.verification


@pytest.mark.parametrize("arm", ["THEN", "ELSE"])
def test_an_out_of_line_loop_on_the_answer_is_entered_by_the_data(arm):
    scenario = _arm(_OUT_OF_LINE, arm)
    assert all(v != 0 for v in _resp(scenario, "CUSTF")), scenario.fixtures
    backf = _resp(scenario, "BACKF")
    assert (backf[0] != 0) == (arm == "THEN"), backf
    if arm == "ELSE":
        assert _status(scenario) == "verified", scenario.verification


@pytest.mark.parametrize("arm", ["THEN", "ELSE"])
def test_a_loop_on_a_second_response_field_is_entered_by_the_data(arm):
    scenario = _arm(_SECOND_FIELD, arm)
    assert all(v != 0 for v in _resp(scenario, "CUSTF", "WS-RESP2"))
    backf = _resp(scenario, "BACKF")
    assert (backf[0] != 0) == (arm == "THEN"), backf
    assert _status(scenario) == "verified", scenario.verification


def test_the_loop_entry_ties_to_the_command_before_the_loop():
    ast, index, report = _analyse(_SECOND_FIELD)
    constraints = ConstraintExtractor().extract(ast, index, report)
    (entry,) = constraints.loop_entries
    assert entry.line == _line(_SECOND_FIELD, "PERFORM UNTIL")
    (conjuncts,) = entry.arms.values()
    assert {c.answered_by for c in conjuncts} == {_line(_SECOND_FIELD, "'CUSTF'")}


@pytest.mark.parametrize("arm", ["THEN", "ELSE"])
def test_a_loop_on_the_answer_and_a_fixed_counter_is_entered_by_the_data(arm):
    scenario = _arm(_BROWSE_COUNT, arm, text="IF WS-RESP2 NOT")
    assert _status(scenario) == "verified", scenario.verification
    assert all(v == 0 for v in _resp(scenario, "STARTBR")), scenario.fixtures


def test_the_fixed_counter_drops_out_of_the_loop_entry():
    ast, index, report = _analyse(_BROWSE_COUNT)
    constraints = ConstraintExtractor().extract(ast, index, report)
    (entry,) = constraints.loop_entries
    assert entry.unsupported == []
    (conjuncts,) = entry.arms.values()
    assert {c.field.spec.name for c in conjuncts} == {"WS-RESP"}


@pytest.mark.parametrize("arm", ["THEN", "ELSE"])
def test_an_out_of_line_loop_on_a_flag_only_its_body_sets_stays_verified(arm):
    scenario = _arm(_OUT_OF_LINE_FLAG, arm)
    assert _status(scenario) == "verified", scenario.verification


@pytest.mark.parametrize("source", [_BATCH, _BATCH_88], ids=["move", "set-88"])
@pytest.mark.parametrize("arm", ["THEN", "ELSE"])
def test_a_batch_read_loop_stays_verified(source, arm):
    scenario = _arm(source, arm, text="IF IN-CODE = 'AA'")
    assert _status(scenario) == "verified", scenario.verification


def test_a_batch_loop_on_a_flag_set_from_the_record_is_left_unconstrained():
    assert _entries(_BATCH_DONE) == []
    scenario = _arm(_BATCH_DONE, "ELSE", text="IF IN-CODE = 'AA'")
    assert "PERFORM@" not in _gaps(scenario), scenario.verification


def _entries(source: str):
    ast, index, report = _analyse(source)
    return ConstraintExtractor().extract(ast, index, report).loop_entries


@pytest.mark.parametrize(
    ("source", "failing"),
    [(_BROWSE_NO_PRIME, 20), (_BROWSE_NOT_NORMAL, None)],
    ids=["until-endfile", "until-not-normal"],
)
@pytest.mark.parametrize("arm", ["THEN", "ELSE"])
def test_a_browse_loop_without_a_priming_read_keeps_both_arms(source, failing, arm):
    assert _entries(source) == []
    scenario = _arm(source, arm, text="IF WS-RESP")
    assert _status(scenario) == "verified", scenario.verification
    (answer,) = _resp(scenario, "READNEXT")
    if arm == "ELSE":
        assert answer == 0
    elif failing is not None:
        assert answer == failing
    else:
        assert answer != 0


@pytest.mark.parametrize(
    "source", [_READ_INTO_INLINE, _READ_INTO_OUT_OF_LINE], ids=["inline", "out-of-line"]
)
@pytest.mark.parametrize("arm", ["THEN", "ELSE"])
def test_a_flag_only_the_body_reads_into_leaves_the_loop_unconstrained(source, arm):
    assert _entries(source) == []
    scenario = _arm(source, arm, text="IF WS-FCODE")
    assert "PERFORM@" not in _gaps(scenario), scenario.verification
    assert _status(scenario) == "verified", scenario.verification


@pytest.mark.parametrize(
    "source",
    [_BROWSE_ENDBR, _BROWSE_ENDBR_NOT_NORMAL, _BROWSE_ENDBR_PARA],
    ids=["endbr-after", "endbr-after-not-normal", "endbr-performed-later"],
)
def test_an_endbr_after_the_loop_does_not_pin_its_entry(source):
    assert _entries(source) == []
    other = _arm(source, "ELSE", text="IF WS-RESP")
    assert _status(other) == "verified", other.verification
    assert _resp(other, "READNEXT") == [0]
    failing = _arm(source, "THEN", text="IF WS-RESP")
    assert "PERFORM@" not in _gaps(failing), failing.verification
    assert _resp(failing, "READNEXT") != [0], failing.fixtures


def test_a_startbr_before_the_browse_loop_answers_its_entry():
    (entry,) = _entries(_BROWSE_STARTBR)
    startbr = _line(_BROWSE_STARTBR, "STARTBR")
    assert {c.answered_by for c in entry.arms[LOOP_ENTRY_ARM]} == {startbr}
    scenario = _arm(_BROWSE_STARTBR, "THEN", text="IF WS-RESP")
    assert _resp(scenario, "READNEXT") == [20], scenario.fixtures
    assert _resp(scenario, "STARTBR") != [20], scenario.fixtures


@pytest.mark.parametrize(
    "source",
    [_SPACES_NEVER, _INITIALIZE_NEVER, _SPACES_OUT_OF_LINE],
    ids=["move-spaces", "initialize", "move-spaces-out-of-line"],
)
@pytest.mark.parametrize("arm", ["THEN", "ELSE"])
def test_a_flag_blanked_with_its_group_folds_to_never_runs(source, arm):
    scenario = _arm(source, arm, text="IF WS-FCODE")
    assert _status(scenario) != "verified", scenario.verification
    assert "never runs" in _gaps(scenario), scenario.verification


@pytest.mark.parametrize(
    "source", [_SPACES_ENTER, _MOVE_AFTER], ids=["spaces-enter", "move-after"]
)
@pytest.mark.parametrize("arm", ["THEN", "ELSE"])
def test_a_blank_that_enters_or_a_write_after_the_loop_adds_nothing(source, arm):
    assert _entries(source) == []
    scenario = _arm(source, arm, text="IF WS-FCODE")
    assert _status(scenario) == "verified", scenario.verification


@pytest.mark.parametrize(
    "source",
    [
        _FD_SPACES,
        _FD_INITIALIZE,
        _FD_LITERAL,
        _FD_PERFORMED_READ,
        _FD_SECOND_RECORD,
        _SD_RETURN,
        _EXTERNAL_CALL,
        _LINKAGE_CALL,
    ],
    ids=[
        "fd-move-spaces",
        "fd-initialize",
        "fd-move-literal",
        "fd-read-performed",
        "fd-second-record",
        "sd-return",
        "external-call",
        "linkage-call",
    ],
)
def test_storage_changed_without_being_named_is_never_folded(source):
    assert _entries(source) == []
    for name, scenario in _scenarios(source).items():
        if "IF@" in name:
            assert "PERFORM@" not in _gaps(scenario), scenario.verification
            assert _status(scenario) == "verified", scenario.verification


@pytest.mark.parametrize(
    "source",
    [
        _ADDRESS_SET,
        _ADDRESS_CALL,
        _GLOBAL_FLAG,
        _SIBLING_SET_ADDRESS,
        _SIBLING_POINTER,
        _REDEFINER_POINTER,
    ],
    ids=[
        "set-address-of",
        "call-address-of",
        "global",
        "sibling-set-address-of",
        "sibling-pointer-call",
        "redefiner-pointer-call",
    ],
)
def test_storage_another_program_may_reach_is_never_folded(source):
    assert _entries(source) == []
    scenario = _arm(source, "ELSE", text="IF WS-FCODE")
    assert _status(scenario) == "verified", scenario.verification


@pytest.mark.parametrize(
    "source",
    [_FLAG_X_NEVER, _OTHER_RECORD_POINTER],
    ids=["plain", "pointer-to-another-record"],
)
def test_the_same_flag_in_plain_working_storage_folds(source):
    scenario = _arm(source, "ELSE", text="IF WS-FCODE")
    assert "never runs" in _gaps(scenario), scenario.verification
