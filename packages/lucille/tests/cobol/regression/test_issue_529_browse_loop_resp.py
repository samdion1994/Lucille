"""Issue #529: a CICS command in the same inline PERFORM body as its check.

#525 ties a check on a shared RESP field to the command whose answer it
reads, and refused any command nested in a body that is not a branch arm
(an inline PERFORM may run zero times). The usual browse loop puts the
READNEXT and its check in the same loop body, the READNEXT first: it runs
before the check on every pass, so it answers the check, and the error arm
fails only the READNEXT. A command in a body the check is not in still
answers nothing.
"""

from __future__ import annotations

import pytest

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.analysis.constraints import ConstraintExtractor
from lucille.cobol.generators import ProgramFixtureGenerator, ProgramLayoutIndex
from tests.cobol._builders import FAIL_FAST, parse

_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BRWS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-RESP PIC S9(8) COMP.
       01 WS-REC.
          05 WS-KEY PIC X(5).
       01 WS-MSG PIC X(20).
       01 WS-EOF PIC X VALUE 'N'.
       PROCEDURE DIVISION.
"""

_STARTBR = """\
           EXEC CICS STARTBR FILE('CUSTF') RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
"""

_READNEXT = """\
              EXEC CICS READNEXT FILE('CUSTF') INTO(WS-REC)
                   RIDFLD(WS-KEY) RESP(WS-RESP) END-EXEC
"""

# Line 11 STARTBR, 14 READNEXT, 16 IF.
_BROWSE = (
    _HEADER
    + _STARTBR
    + "           PERFORM UNTIL WS-EOF = 'Y'\n"
    + _READNEXT
    + """\
              IF WS-RESP NOT = DFHRESP(NORMAL)
                 MOVE 'Y' TO WS-EOF
              END-IF
           END-PERFORM.
           EXEC CICS RETURN END-EXEC.
"""
)

# The same loop with an EVALUATE (line 16) reading the READNEXT's answer.
_BROWSE_EVALUATE = (
    _HEADER
    + _STARTBR
    + "           PERFORM UNTIL WS-EOF = 'Y'\n"
    + _READNEXT
    + """\
              EVALUATE WS-RESP
                 WHEN DFHRESP(NORMAL) MOVE 'OK' TO WS-MSG
                 WHEN DFHRESP(ENDFILE) MOVE 'Y' TO WS-EOF
                 WHEN OTHER MOVE 'Y' TO WS-EOF
              END-EVALUATE
           END-PERFORM.
           EXEC CICS RETURN END-EXEC.
"""
)

# The check after the loop (line 18): the loop body may run zero times.
_AFTER_LOOP = (
    _HEADER
    + _STARTBR
    + "           PERFORM UNTIL WS-EOF = 'Y'\n"
    + _READNEXT
    + """\
              MOVE 'Y' TO WS-EOF
           END-PERFORM.
           IF WS-RESP NOT = DFHRESP(NORMAL)
              MOVE 'ERR' TO WS-MSG
           END-IF.
           EXEC CICS RETURN END-EXEC.
"""
)

# The READNEXT in an inline PERFORM nested inside the check's loop body
# (check on line 18): that inner body may run zero times.
_NESTED_BODY = (
    _HEADER
    + _STARTBR
    + "           PERFORM UNTIL WS-EOF = 'Y'\n"
    + "              PERFORM UNTIL WS-MSG = 'X'\n"
    + _READNEXT
    + """\
              END-PERFORM
              IF WS-RESP NOT = DFHRESP(NORMAL)
                 MOVE 'Y' TO WS-EOF
              END-IF
           END-PERFORM.
           EXEC CICS RETURN END-EXEC.
"""
)

# The READNEXT in a separate loop before the check's own loop (check on
# line 18).
_SIBLING_BODY = (
    _HEADER
    + _STARTBR
    + "           PERFORM UNTIL WS-MSG = 'X'\n"
    + _READNEXT
    + """\
           END-PERFORM.
           PERFORM UNTIL WS-EOF = 'Y'
              IF WS-RESP NOT = DFHRESP(NORMAL)
                 MOVE 'Y' TO WS-EOF
              END-IF
           END-PERFORM.
           EXEC CICS RETURN END-EXEC.
"""
)


def _analyse(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="brws.cbl")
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


def _answered_by(source: str, line: int) -> set[int | None]:
    ast, index, report = _analyse(source)
    constraints = ConstraintExtractor().extract(ast, index, report)
    (branch,) = [b for b in constraints.branches if b.line == line]
    return {c.answered_by for arm in branch.arms.values() for c in arm}


def _resp(scenario, verb: str) -> list[str]:
    (fixture,) = [
        f
        for f in scenario.fixtures
        if f.ref.category == "CICS" and f.ref.key.startswith(verb)
    ]
    (column,) = [s.column for s in fixture.layout if s.name == "WS-RESP"]
    return [row[column] for row in fixture.sequence]


def test_the_browse_loop_error_arm_fails_only_the_readnext():
    assert _answered_by(_BROWSE, 16) == {14}
    scenario = _scenarios(_BROWSE)["?: IF@16 THEN"]
    assert _resp(scenario, "STARTBR") == ["0"]
    (value,) = _resp(scenario, "READNEXT")
    assert int(value) != 0
    assert scenario.verification["status"] == "verified", scenario.verification


def test_the_browse_loop_success_arm_stays_verified():
    scenario = _scenarios(_BROWSE)["?: IF@16 ELSE"]
    assert _resp(scenario, "STARTBR") == ["0"]
    assert _resp(scenario, "READNEXT") == ["0"]
    assert scenario.verification["status"] == "verified", scenario.verification


def test_an_evaluate_in_the_loop_reads_the_readnext():
    scenario = _scenarios(_BROWSE_EVALUATE)["?: EVALUATE@16 WHEN DFHRESP ( ENDFILE )"]
    assert _resp(scenario, "STARTBR") == ["0"]
    assert _resp(scenario, "READNEXT") == ["20"]
    assert scenario.verification["status"] == "verified", scenario.verification


@pytest.mark.parametrize(
    ("source", "line"),
    [(_AFTER_LOOP, 18), (_NESTED_BODY, 18), (_SIBLING_BODY, 18)],
    ids=["check-after-loop", "nested-inner-loop", "sibling-loop"],
)
def test_a_command_in_a_body_the_check_is_not_in_answers_nothing(source, line):
    assert _answered_by(source, line) == {None}


# A retry loop (#533 review): the loop tests WS-RESP before each pass, so
# it runs only when the first READ fails. Tying the check (line 16) to the
# READ in the loop would pin the first READ NORMAL and skip the loop.
_RETRY = (
    _HEADER
    + """\
           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
           PERFORM UNTIL WS-RESP = DFHRESP(NORMAL) OR WS-EOF = 'Y'
              EXEC CICS READ FILE('BACKF') INTO(WS-REC) RIDFLD(WS-KEY)
                   RESP(WS-RESP) END-EXEC
              IF WS-RESP NOT = DFHRESP(NORMAL)
                 MOVE 'Y' TO WS-EOF
              END-IF
           END-PERFORM.
           EXEC CICS RETURN END-EXEC.
"""
)

# The same loop WITH TEST AFTER runs its body at least once.
_RETRY_TEST_AFTER = _RETRY.replace(
    "PERFORM UNTIL WS-RESP", "PERFORM WITH TEST AFTER UNTIL WS-RESP"
)

# A check above the READNEXT in a loop on WS-RESP (check on line 14): tied
# to the STARTBR, a failing STARTBR would skip the loop.
_CHECK_FIRST = (
    _HEADER
    + _STARTBR
    + """\
           PERFORM UNTIL WS-RESP NOT = DFHRESP(NORMAL)
              IF WS-RESP NOT = DFHRESP(NORMAL)
                 MOVE 'ERR' TO WS-MSG
              END-IF
"""
    + _READNEXT
    + """\
           END-PERFORM.
           EXEC CICS RETURN END-EXEC.
"""
)

# A VARYING loop whose UNTIL reads WS-RESP (check on line 18).
_VARYING = (
    _HEADER.replace("       01 WS-EOF", "       01 WS-I PIC 9(2).\n       01 WS-EOF")
    + _STARTBR
    + "           PERFORM VARYING WS-I FROM 1 BY 1\n"
    + "                   UNTIL WS-RESP NOT = DFHRESP(NORMAL)\n"
    + _READNEXT
    + """\
              IF WS-RESP NOT = DFHRESP(NORMAL)
                 MOVE 'ERR' TO WS-MSG
              END-IF
           END-PERFORM.
           EXEC CICS RETURN END-EXEC.
"""
)


@pytest.mark.parametrize(
    ("source", "line"),
    [(_RETRY, 16), (_CHECK_FIRST, 14), (_VARYING, 18)],
    ids=["retry-loop", "check-above-command", "varying"],
)
def test_a_loop_testing_the_field_first_answers_nothing(source, line):
    assert _answered_by(source, line) == {None}


def test_the_retry_loop_error_arm_fails_every_read():
    scenario = _scenarios(_RETRY)["?: IF@16 THEN"]
    values = [
        value
        for fixture in scenario.fixtures
        if fixture.ref.category == "CICS" and fixture.ref.key.startswith("READ ")
        for value in _resp_of(fixture)
    ]
    assert len(values) == 2 and all(int(v) != 0 for v in values), values
    assert scenario.verification["status"] == "unverified", scenario.verification


def test_a_loop_tested_after_each_pass_still_answers():
    assert _answered_by(_RETRY_TEST_AFTER, 16) == {14}


def _resp_of(fixture) -> list[str]:
    (column,) = [s.column for s in fixture.layout if s.name == "WS-RESP"]
    return [row[column] for row in fixture.sequence]


# A copy of WS-RESP drives the loop (#533 review): the loop on WS-RC runs
# only when R0 fails, just as a loop on WS-RESP would. READ R1 is on line
# 19, the check on line 22.
_HEADER_RC = _HEADER.replace(
    "       01 WS-EOF",
    "       01 WS-RC-GRP.\n"
    "          05 WS-RC PIC S9(8) COMP.\n"
    "             88 WS-RC-OK VALUE 0.\n"
    "       01 WS-A PIC S9(8) COMP.\n"
    "       01 WS-EOF",
)


def _copy_loop(copy: str, condition: str) -> str:
    return (
        _HEADER_RC
        + f"""\
           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
           {copy}.
           PERFORM UNTIL {condition}
              EXEC CICS READ FILE('BACKF') INTO(WS-REC) RIDFLD(WS-KEY)
                   RESP(WS-RESP) END-EXEC
              {copy}
              IF WS-RESP NOT = DFHRESP(NORMAL)
                 MOVE 'Y' TO WS-EOF
              END-IF
           END-PERFORM.
           EXEC CICS RETURN END-EXEC.
"""
    )


@pytest.mark.parametrize(
    ("copy", "condition"),
    [
        ("MOVE WS-RESP TO WS-RC", "WS-RC = 0"),
        ("COMPUTE WS-RC = WS-RESP", "WS-RC = 0"),
        ("MOVE WS-RESP TO WS-A MOVE WS-A TO WS-RC", "WS-RC = 0"),
        ("MOVE WS-RESP TO WS-RC-GRP", "WS-RC = 0"),
        ("MOVE WS-RESP TO WS-RC", "WS-RC-OK"),
    ],
    ids=["move", "compute", "two-moves", "group", "level-88"],
)
def test_a_loop_on_a_copy_of_the_field_answers_nothing(copy, condition):
    assert _answered_by(_copy_loop(copy, condition), 22) == {None}


def test_a_loop_on_a_field_set_from_a_literal_still_answers():
    assert _answered_by(_copy_loop("MOVE 0 TO WS-RC", "WS-RC = 1"), 22) == {19}


def test_a_loop_on_a_field_the_first_command_reads_into_answers_nothing():
    # Only fixed values may be written before the loop: what READ R0 puts
    # in WS-KEY is data that may differ with its answer.
    source = _copy_loop("MOVE 0 TO WS-RC", "WS-KEY = 'ZZZZZ'")
    assert _answered_by(source, 22) == {None}


# A flag set in an arm that tests the answer before the loop (#533 review):
# the loop runs only when R0 failed, so tying the check to R1 would pin R0
# NORMAL and skip the loop.
def _flag_loop(before: str, after: str = "") -> str:
    return (
        _HEADER_RC
        + "       MAIN-PARA.\n"
        + "           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)\n"
        + "                RESP(WS-RESP) END-EXEC.\n"
        + before
        + """\
           PERFORM UNTIL WS-EOF = 'Y'
              EXEC CICS READ FILE('BACKF') INTO(WS-REC) RIDFLD(WS-KEY)
                   RESP(WS-RESP) END-EXEC
              IF WS-RESP NOT = DFHRESP(NORMAL)
                 MOVE 'ERR' TO WS-MSG
              END-IF
              MOVE 'Y' TO WS-EOF
           END-PERFORM.
           EXEC CICS RETURN END-EXEC.
"""
        + after
    )


def _check_line(source: str) -> int:
    lines = source.splitlines()
    return 1 + lines.index("              IF WS-RESP NOT = DFHRESP(NORMAL)")


def _r1_line(source: str) -> int:
    return 1 + next(
        n for n, line in enumerate(source.splitlines()) if "FILE('BACKF')" in line
    )


_IF_FLAG = _flag_loop(
    "           IF WS-RESP = DFHRESP(NORMAL)\n"
    "              MOVE 'Y' TO WS-EOF\n"
    "           END-IF.\n"
)
_EVALUATE_FLAG = _flag_loop(
    "           EVALUATE WS-RESP\n"
    "              WHEN DFHRESP(NORMAL) MOVE 'Y' TO WS-EOF\n"
    "              WHEN OTHER MOVE 'N' TO WS-EOF\n"
    "           END-EVALUATE.\n"
)
_PERFORMED_FLAG = _flag_loop(
    "           IF WS-RESP = DFHRESP(NORMAL)\n"
    "              PERFORM SET-FLAG\n"
    "           END-IF.\n",
    "       SET-FLAG.\n           MOVE 'Y' TO WS-EOF.\n",
)
_GO_TO_FLAG = _flag_loop(
    "           IF WS-RESP = DFHRESP(NORMAL)\n"
    "              GO TO SET-FLAG\n"
    "           END-IF.\n",
    "       SET-FLAG.\n           MOVE 'Y' TO WS-EOF\n           GO TO MAIN-PARA.\n",
)
_LEVEL_88_FLAG = _flag_loop(
    "           IF WS-RESP = DFHRESP(NORMAL)\n"
    "              SET WS-RC-OK TO TRUE\n"
    "           END-IF.\n"
).replace("PERFORM UNTIL WS-EOF = 'Y'", "PERFORM UNTIL WS-RC-OK")
_EIBRESP_FLAG = _flag_loop("           MOVE EIBRESP TO WS-RC.\n").replace(
    "PERFORM UNTIL WS-EOF = 'Y'", "PERFORM UNTIL WS-RC = 0"
)
# The flag copied, unconditionally, from a field set in the arm.
_SAVED_ARM = (
    "           IF WS-RESP = DFHRESP(NORMAL)\n"
    "              MOVE 'Y' TO WS-MSG\n"
    "           END-IF.\n"
)
_COPIED_FLAG = _flag_loop(_SAVED_ARM + "           MOVE WS-MSG TO WS-EOF.\n")
_REF_MOD_FLAG = _flag_loop(_SAVED_ARM + "           MOVE WS-MSG(1:1) TO WS-EOF.\n")
_TWO_HOP_FLAG = _flag_loop(
    _SAVED_ARM
    + "           MOVE WS-MSG TO WS-KEY.\n           MOVE WS-KEY TO WS-EOF.\n"
)


@pytest.mark.parametrize(
    "source",
    [
        _IF_FLAG,
        _EVALUATE_FLAG,
        _PERFORMED_FLAG,
        _GO_TO_FLAG,
        _LEVEL_88_FLAG,
        _EIBRESP_FLAG,
        _COPIED_FLAG,
        _REF_MOD_FLAG,
        _TWO_HOP_FLAG,
    ],
    ids=[
        "if-arm",
        "evaluate-arm",
        "performed-paragraph",
        "go-to",
        "set-88",
        "eibresp",
        "copied",
        "copied-ref-mod",
        "copied-two-hops",
    ],
)
def test_a_loop_on_a_flag_set_from_the_answer_answers_nothing(source):
    assert _answered_by(source, _check_line(source)) == {None}


@pytest.mark.parametrize(
    "before",
    [
        "",
        "           MOVE 'N' TO WS-EOF.\n",
        "           MOVE 'N' TO WS-EOF\n           SET WS-RC-OK TO TRUE.\n",
        "           INITIALIZE WS-EOF.\n",
        "           INITIALIZE WS-EOF REPLACING ALPHANUMERIC BY 'N'.\n",
    ],
    ids=[
        "value-clause",
        "reset-before-loop",
        "reset-and-set",
        "initialize",
        "initialize-replacing-literal",
    ],
)
def test_a_flag_set_only_unconditionally_or_in_the_loop_still_answers(before):
    source = _flag_loop(before)
    assert _answered_by(source, _check_line(source)) == {_r1_line(source)}


def test_the_flag_loop_error_arm_fails_every_read_as_on_main():
    line = _check_line(_IF_FLAG)
    scenario = _scenarios(_IF_FLAG)[f"MAIN-PARA: IF@{line} THEN"]
    values = [
        value
        for fixture in scenario.fixtures
        if fixture.ref.category == "CICS" and fixture.ref.key.startswith("READ ")
        for value in _resp_of(fixture)
    ]
    assert len(values) == 2 and all(int(v) != 0 for v in values), values
    assert scenario.verification["status"] == "unverified", scenario.verification
