"""Issue #525: a RESP field shared by several EXEC CICS commands.

Most CICS programs keep one ``WS-RESP`` for every command. A branch
scenario's witness on it used to be pinned on every CICS fixture that holds
the field, so the scenario built for the second command's error arm failed
the first command too, left at its ``EXEC CICS RETURN`` and never reached the
arm, yet was stamped verified. The witness now goes only to the command whose
answer the decision reads: the last one naming the field before it, in the
same paragraph or at the end of a paragraph PERFORMed just before it. When
that command cannot be told apart, the scenario is unverified and says why.
"""

from __future__ import annotations

import pytest

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.analysis.constraints import ConstraintExtractor
from lucille.cobol.generators import ProgramFixtureGenerator, ProgramLayoutIndex
from tests.cobol._builders import FAIL_FAST, parse

_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. C2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-RESP PIC S9(8) COMP.
       01 WS-REC.
          05 WS-KEY PIC X(5).
       01 WS-MSG PIC X(20).
       PROCEDURE DIVISION.
"""

# The issue's program: line 10 READ, 12 IF, 16 WRITE, 18 IF.
_SAME_PARAGRAPH = (
    _HEADER
    + """\
           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
           IF WS-RESP NOT = DFHRESP(NORMAL)
              MOVE 'READERR' TO WS-MSG
              EXEC CICS RETURN END-EXEC
           END-IF.
           EXEC CICS WRITE FILE('AUDITF') FROM(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
           IF WS-RESP NOT = DFHRESP(NORMAL)
              MOVE 'WRITEERR' TO WS-MSG
           END-IF.
           EXEC CICS RETURN END-EXEC.
"""
)

# Line 13 EVALUATE reads the WRITE (line 22) PERFORMed just before it.
_PERFORMED = (
    _HEADER
    + """\
       MAIN-PARA.
           PERFORM READ-IT.
           PERFORM WRITE-IT.
           EVALUATE WS-RESP
              WHEN DFHRESP(NOTFND) MOVE 'NOTFND' TO WS-MSG
              WHEN OTHER MOVE 'OTHER' TO WS-MSG
           END-EVALUATE.
           EXEC CICS RETURN END-EXEC.
       READ-IT.
           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
       WRITE-IT.
           EXEC CICS WRITE FILE('AUDITF') FROM(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
"""
)

# The IF (line 17) sits in a paragraph of its own: which command answered
# depends on who PERFORMs it.
_AMBIGUOUS = (
    _HEADER
    + """\
       MAIN-PARA.
           PERFORM READ-IT.
           PERFORM CHECK-IT.
           PERFORM WRITE-IT.
           PERFORM CHECK-IT.
           EXEC CICS RETURN END-EXEC.
       CHECK-IT.
           IF WS-RESP NOT = DFHRESP(NORMAL)
              MOVE 'ERR' TO WS-MSG
           END-IF.
       READ-IT.
           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
       WRITE-IT.
           EXEC CICS WRITE FILE('AUDITF') FROM(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
"""
)

# The same shape with one command only: nothing to tell apart.
_SINGLE = (
    _HEADER
    + """\
       MAIN-PARA.
           PERFORM READ-IT.
           PERFORM CHECK-IT.
           EXEC CICS RETURN END-EXEC.
       CHECK-IT.
           IF WS-RESP NOT = DFHRESP(NORMAL)
              MOVE 'ERR' TO WS-MSG
           END-IF.
       READ-IT.
           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
"""
)


def _scenarios(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="c2.cbl")
    assert result.ast is not None and result.errors == [], result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    bundle = ProgramFixtureGenerator().generate_with_scenarios(
        result.ast, index, report, mode="all", seed=1
    )
    return {s.name: s for s in bundle.scenarios}


def _resp(scenario, verb: str) -> list[str]:
    (fixture,) = [
        f
        for f in scenario.fixtures
        if f.ref.category == "CICS" and f.ref.key.startswith(verb)
    ]
    (column,) = [s.column for s in fixture.layout if s.name == "WS-RESP"]
    return [row[column] for row in fixture.sequence]


def _failing(values: list[str]) -> bool:
    return all(int(v) != 0 for v in values)


def test_the_second_commands_error_arm_fails_only_that_command():
    scenario = _scenarios(_SAME_PARAGRAPH)["?: IF@18 THEN"]
    assert _resp(scenario, "READ") == ["0"]
    assert _failing(_resp(scenario, "WRITE"))
    assert scenario.verification["status"] == "verified", scenario.verification


def test_the_first_commands_error_arm_fails_only_that_command():
    scenario = _scenarios(_SAME_PARAGRAPH)["?: IF@12 THEN"]
    assert _failing(_resp(scenario, "READ"))
    assert _resp(scenario, "WRITE") == ["0"]
    assert scenario.verification["status"] == "verified", scenario.verification


def test_success_arms_keep_every_command_at_normal():
    scenarios = _scenarios(_SAME_PARAGRAPH)
    for name in ("?: IF@12 ELSE", "?: IF@18 ELSE", "happy path"):
        assert _resp(scenarios[name], "READ") == ["0"], name
        assert _resp(scenarios[name], "WRITE") == ["0"], name


def test_a_command_performed_just_before_the_decision_answers_it():
    scenarios = _scenarios(_PERFORMED)
    notfnd = scenarios["MAIN-PARA: EVALUATE@13 WHEN DFHRESP ( NOTFND )"]
    other = scenarios["MAIN-PARA: EVALUATE@13 WHEN OTHER"]
    assert _resp(notfnd, "READ") == ["0"]
    assert _resp(notfnd, "WRITE") == ["13"]
    assert _resp(other, "READ") == ["0"]
    for scenario in (notfnd, other):
        assert scenario.verification["status"] == "verified", scenario.verification


def test_an_untold_command_leaves_the_scenario_unverified():
    scenario = _scenarios(_AMBIGUOUS)["CHECK-IT: IF@17 THEN"]
    # Both commands still answer with the witness, as before.
    assert _failing(_resp(scenario, "READ"))
    assert _failing(_resp(scenario, "WRITE"))
    verification = scenario.verification
    assert verification["status"] == "unverified", verification
    assert any(
        "WS-RESP" in gap and "which one IF@17 reads" in gap
        for gap in verification["gaps"]
    ), verification


def test_an_untold_success_arm_stays_verified():
    # Its witness is 0, which every command answers anyway.
    scenario = _scenarios(_AMBIGUOUS)["CHECK-IT: IF@17 ELSE"]
    assert _resp(scenario, "READ") == ["0"]
    assert _resp(scenario, "WRITE") == ["0"]
    verification = scenario.verification
    assert verification["status"] == "verified", verification
    assert not any("WS-RESP" in gap for gap in verification["gaps"]), verification


@pytest.mark.parametrize("arm", ["THEN", "ELSE"])
def test_a_field_only_one_command_sets_needs_no_telling_apart(arm):
    scenario = _scenarios(_SINGLE)[f"CHECK-IT: IF@15 {arm}"]
    assert scenario.verification["status"] == "verified", scenario.verification
    assert _failing(_resp(scenario, "READ")) == (arm == "THEN")


def _cics(file_name: str) -> str:
    return (
        f"           EXEC CICS READ FILE('{file_name}') INTO(WS-REC) RIDFLD(WS-KEY)\n"
        "                RESP(WS-RESP) END-EXEC\n"
    )


def _decision_program(body: str) -> str:
    return (
        _HEADER
        + "       MAIN-PARA.\n"
        + body
        + "           IF WS-RESP NOT = DFHRESP(NORMAL)\n"
        + "              MOVE 'ERR' TO WS-MSG\n"
        + "           END-IF\n"
        + "           EXEC CICS RETURN END-EXEC.\n"
        + "       READ-IT.\n"
        + _cics("R1")
        + "           .\n"
        + "       WRITE-IT.\n"
        + _cics("W1")
        + "           .\n"
        + "       OTHER-IT.\n"
        + "           DISPLAY 'OTHER'.\n"
    )


_PERFORM = "           PERFORM {}\n"


@pytest.mark.parametrize(
    ("body", "answer"),
    [
        pytest.param(_cics("R0") + _cics("W0"), "W0", id="same-paragraph"),
        pytest.param(_PERFORM.format("READ-IT THRU WRITE-IT"), "W1", id="thru-range"),
        pytest.param(
            _PERFORM.format("WRITE-IT") + _PERFORM.format("OTHER-IT"),
            "W1",
            id="untouched-perform-after",
        ),
        pytest.param(
            _PERFORM.format("WRITE-IT") + "           MOVE ZERO TO WS-RESP\n",
            None,
            id="move-in-between",
        ),
        pytest.param(
            _PERFORM.format("WRITE-IT") + "           CALL 'SUB' USING WS-RESP\n",
            None,
            id="call-argument-in-between",
        ),
        pytest.param(
            _PERFORM.format("READ-IT")
            + "           IF WS-MSG = 'A'\n"
            + "  "
            + _PERFORM.format("WRITE-IT")
            + "           END-IF\n",
            None,
            id="perform-in-another-arm",
        ),
        pytest.param(
            _cics("R0")
            + "           IF WS-MSG = 'A'\n"
            + _cics("W0")
            + "           END-IF\n",
            None,
            id="command-in-another-arm",
        ),
        pytest.param(
            _PERFORM.format("READ-IT") + _PERFORM.format("WRITE-IT 2 TIMES"),
            None,
            id="looping-perform",
        ),
        pytest.param(_PERFORM.format("NO-SUCH-PARA"), None, id="unknown-target"),
        pytest.param("", None, id="no-command-before"),
    ],
)
def test_which_command_answers_the_decision(body, answer):
    source = _decision_program(body)
    result = parse(source, recovery=FAIL_FAST, filename="c2.cbl")
    assert result.ast is not None and result.errors == [], result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    constraints = ConstraintExtractor().extract(result.ast, index, report)
    lines = source.splitlines()
    (decision,) = [
        b
        for b in constraints.branches
        if b.line is not None and "DFHRESP(NORMAL)" in lines[b.line - 1]
    ]
    expected = (
        None
        if answer is None
        else next(n for n, text in enumerate(lines, 1) if f"FILE('{answer}')" in text)
    )
    commands = tuple(n for n, text in enumerate(lines, 1) if "EXEC CICS READ" in text)
    assert all(decision.arms.values()), decision.arms
    for arm in decision.arms.values():
        for constraint in arm:
            assert constraint.response_sites == commands
            assert constraint.answered_by == expected


# Probes for commands a run may skip: the decision must not be tied to them.
_FLAGS_HEADER = _HEADER.replace(
    "       01 WS-MSG PIC X(20).\n",
    "       01 WS-MSG PIC X(20).\n"
    "       01 WS-N PIC 9 VALUE 0.\n"
    "       01 WS-I PIC 9.\n"
    "       01 WS-FLAG PIC X VALUE 'Y'.\n",
)


def _probe(main: str, paragraphs: str = "") -> str:
    return (
        _FLAGS_HEADER
        + "       MAIN-PARA.\n"
        + main
        + "           IF WS-RESP NOT = DFHRESP(NORMAL)\n"
        + "              MOVE 'ERR' TO WS-MSG\n"
        + "           END-IF\n"
        + "           EXEC CICS RETURN END-EXEC.\n"
        + paragraphs
    )


_GO_TO_EXIT = _probe(
    _PERFORM.format("A-PARA THRU A-EXIT"),
    "       A-PARA.\n"
    + _cics("R1")
    + "           IF WS-FLAG = 'Y' GO TO A-EXIT END-IF\n"
    + _cics("W1")
    + "           .\n"
    + "       A-EXIT.\n"
    + "           EXIT.\n",
)
_EXIT_PARAGRAPH = _probe(
    _PERFORM.format("A-PARA"),
    "       A-PARA.\n"
    + _cics("R1")
    + "           IF WS-FLAG = 'Y' EXIT PARAGRAPH END-IF\n"
    + _cics("W1")
    + "           .\n",
)
_ZERO_TRIP_LOOP = _probe(
    _cics("R0")
    + "           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > WS-N\n"
    + _cics("W0")
    + "           END-PERFORM\n"
)


def _answers(source: str) -> set[int | None]:
    """The `answered_by` of every conjunct of the IF testing DFHRESP(NORMAL),
    as line numbers turned into the FILE() name of the command on that line."""
    result = parse(source, recovery=FAIL_FAST, filename="c2.cbl")
    assert result.ast is not None and result.errors == [], result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    constraints = ConstraintExtractor().extract(result.ast, index, report)
    lines = source.splitlines()
    (decision,) = [
        b
        for b in constraints.branches
        if b.line is not None and "DFHRESP(NORMAL)" in lines[b.line - 1]
    ]
    assert all(decision.arms.values()), decision.arms
    return {c.answered_by for arm in decision.arms.values() for c in arm}


def _line_of(source: str, file_name: str) -> int:
    return next(
        n
        for n, text in enumerate(source.splitlines(), 1)
        if f"FILE('{file_name}')" in text
    )


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(_GO_TO_EXIT, id="go-to-exit-in-thru-range"),
        pytest.param(_EXIT_PARAGRAPH, id="exit-paragraph"),
        pytest.param(_ZERO_TRIP_LOOP, id="command-in-inline-perform"),
        pytest.param(
            _probe(
                _cics("R0")
                + "           PERFORM UNTIL WS-FLAG = 'Y'\n"
                + "  "
                + _PERFORM.format("W-PARA")
                + "           END-PERFORM\n",
                "       W-PARA.\n" + _cics("W1") + "           .\n",
            ),
            id="perform-in-inline-perform",
        ),
        pytest.param(
            _probe(
                _PERFORM.format("A-PARA"),
                "       A-PARA.\n"
                + _cics("R1")
                + "           IF WS-FLAG = 'Y' GO TO A-EXIT END-IF\n"
                + _PERFORM.format("W-PARA")
                + "           .\n"
                + "       A-EXIT.\n"
                + "           EXIT.\n"
                + "       W-PARA.\n"
                + _cics("W1")
                + "           .\n",
            ),
            id="perform-after-go-to-in-performed-body",
        ),
        pytest.param(
            _probe(
                _cics("R0")
                + "           IF WS-FLAG = 'Y' NEXT SENTENCE END-IF\n"
                + _cics("W0")
                + "           .\n"
            ),
            id="next-sentence",
        ),
    ],
)
def test_a_command_the_run_may_skip_answers_nothing(source):
    assert _answers(source) == {None}


@pytest.mark.parametrize(
    ("source", "answer"),
    [
        pytest.param(
            _probe(
                _cics("R0")
                + "           IF WS-RESP = DFHRESP(NOTFND) GO TO OTHER-IT END-IF\n"
                + _cics("W0"),
                "       OTHER-IT.\n           EXEC CICS RETURN END-EXEC.\n",
            ),
            "W0",
            id="guard-leaving-the-decision-paragraph",
        ),
        pytest.param(
            _probe(
                _PERFORM.format("A-PARA THRU A-EXIT"),
                "       A-PARA.\n"
                + _cics("R1")
                + _cics("W1")
                + "           IF WS-FLAG = 'Y' GO TO A-EXIT END-IF\n"
                + "           DISPLAY 'MORE'\n"
                + "           .\n"
                + "       A-EXIT.\n"
                + "           EXIT.\n",
            ),
            "W1",
            id="go-to-after-the-command-in-performed-body",
        ),
        pytest.param(
            _probe(
                "           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > WS-N\n"
                + _cics("R0")
                + "           END-PERFORM\n"
                + _cics("W0")
            ),
            "W0",
            id="command-after-inline-perform",
        ),
    ],
)
def test_a_skip_that_cannot_reach_the_command_keeps_the_answer(source, answer):
    assert _answers(source) == {_line_of(source, answer)}


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(_GO_TO_EXIT, id="go-to-exit-in-thru-range"),
        pytest.param(_EXIT_PARAGRAPH, id="exit-paragraph"),
        pytest.param(_ZERO_TRIP_LOOP, id="command-in-inline-perform"),
    ],
)
def test_the_error_arm_past_a_skippable_command_is_unverified(source):
    lines = source.splitlines()
    decision = next(n for n, text in enumerate(lines, 1) if "DFHRESP(NORMAL)" in text)
    (scenario,) = [
        s for name, s in _scenarios(source).items() if f"IF@{decision} THEN" in name
    ]
    # Every command answers with the witness again, as on main.
    commands = [f for f in scenario.fixtures if f.ref.category == "CICS"]
    assert len(commands) == 2, commands
    for fixture in commands:
        (column,) = [s.column for s in fixture.layout if s.name == "WS-RESP"]
        assert _failing([row[column] for row in fixture.sequence]), fixture.ref
    verification = scenario.verification
    assert verification["status"] == "unverified", verification
    assert any("WS-RESP" in gap for gap in verification["gaps"]), verification
