"""Issue #527: nested checks on one shared CICS RESP field.

A CICS program usually checks one ``WS-RESP`` after each command, and a
later command often runs inside the earlier check's success arm. The planner
joined the enclosing arm's conjuncts with the inner arm's own by field name,
so ``WS-RESP = NORMAL`` (the READ's answer) and ``WS-RESP NOT = NORMAL`` (the
WRITE's) were solved as one value and the inner error arm was reported
"unsatisfiable". A conjunct tied to one command now sits on that command's
own field, ``CICS@<line>.WS-RESP``, and the generator writes its witness into
that command's RESP column.
"""

from __future__ import annotations

import pytest

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.analysis.constraints import ConstraintExtractor
from lucille.cobol.generators import ProgramFixtureGenerator, ProgramLayoutIndex
from tests.cobol._builders import FAIL_FAST, parse

_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. C4.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-RESP PIC S9(8) COMP.
       01 WS-REC.
          05 WS-KEY PIC X(5).
       01 WS-MSG PIC X(20).
       PROCEDURE DIVISION.
"""

# Line 10 READ, 12 IF, 13 WRITE, 15 IF.
_NESTED = (
    _HEADER
    + """\
           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
           IF WS-RESP = DFHRESP(NORMAL)
              EXEC CICS WRITE FILE('AUDITF') FROM(WS-REC) RIDFLD(WS-KEY)
                   RESP(WS-RESP) END-EXEC
              IF WS-RESP NOT = DFHRESP(NORMAL)
                 MOVE 'WRITEERR' TO WS-MSG
              END-IF
           ELSE
              MOVE 'READERR' TO WS-MSG
           END-IF.
           EXEC CICS RETURN END-EXEC.
"""
)

# The same, with the WRITE's answer read by an EVALUATE (line 15).
_NESTED_EVALUATE = (
    _HEADER
    + """\
           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
           IF WS-RESP = DFHRESP(NORMAL)
              EXEC CICS WRITE FILE('AUDITF') FROM(WS-REC) RIDFLD(WS-KEY)
                   RESP(WS-RESP) END-EXEC
              EVALUATE WS-RESP
                 WHEN DFHRESP(DUPREC) MOVE 'DUP' TO WS-MSG
                 WHEN OTHER MOVE 'OTHER' TO WS-MSG
              END-EVALUATE
           END-IF.
           EXEC CICS RETURN END-EXEC.
"""
)

# The inner check sits in a paragraph PERFORMed after each command: which
# command it reads cannot be told, so it stays on the shared field.
_UNTOLD = (
    _HEADER
    + """\
       MAIN-PARA.
           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
           IF WS-RESP = DFHRESP(NORMAL)
              EXEC CICS WRITE FILE('AUDITF') FROM(WS-REC) RIDFLD(WS-KEY)
                   RESP(WS-RESP) END-EXEC
              PERFORM CHECK-IT
           END-IF.
           EXEC CICS RETURN END-EXEC.
       CHECK-IT.
           IF WS-RESP NOT = DFHRESP(NORMAL)
              MOVE 'ERR' TO WS-MSG
           END-IF.
"""
)


def _bundle(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="c4.cbl")
    assert result.ast is not None and result.errors == [], result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    return ProgramFixtureGenerator().generate_with_scenarios(
        result.ast, index, report, mode="all", seed=1
    )


def _scenarios(source: str):
    return {s.name: s for s in _bundle(source).scenarios}


def _resp(scenario, verb: str) -> list[str]:
    (fixture,) = [
        f
        for f in scenario.fixtures
        if f.ref.category == "CICS" and f.ref.key.startswith(verb)
    ]
    (column,) = [s.column for s in fixture.layout if s.name == "WS-RESP"]
    return [row[column] for row in fixture.sequence]


def _failing(values: list[str]) -> bool:
    return bool(values) and all(int(v) != 0 for v in values)


def test_the_inner_error_arm_is_targeted_and_verified():
    bundle = _bundle(_NESTED)
    missed = [
        arm
        for arm in bundle.scenario_coverage.get("arms", [])
        if arm.get("status") == "missed"
    ]
    assert missed == [], missed
    scenario = {s.name: s for s in bundle.scenarios}["?: IF@15 THEN"]
    assert _resp(scenario, "READ") == ["0"]
    assert _failing(_resp(scenario, "WRITE"))
    assert scenario.verification["status"] == "verified", scenario.verification
    fields = {f["field"] for f in scenario.verification["fields"]}
    assert fields == {"CICS@10.WS-RESP", "CICS@13.WS-RESP"}, fields


@pytest.mark.parametrize(
    ("name", "read_fails", "write_fails"),
    [
        ("?: IF@12 THEN", False, False),
        ("?: IF@12 ELSE", True, False),
        ("?: IF@15 ELSE", False, False),
        ("happy path", False, False),
    ],
)
def test_the_other_arms_fail_only_their_own_command(name, read_fails, write_fails):
    scenario = _scenarios(_NESTED)[name]
    assert _failing(_resp(scenario, "READ")) == read_fails
    assert _failing(_resp(scenario, "WRITE")) == write_fails
    if name != "happy path":
        assert scenario.verification["status"] == "verified", scenario.verification


def test_an_evaluate_on_the_inner_answer_is_targeted():
    scenario = _scenarios(_NESTED_EVALUATE)["?: EVALUATE@15 WHEN DFHRESP ( DUPREC )"]
    assert _resp(scenario, "READ") == ["0"]
    assert _resp(scenario, "WRITE") == ["14"]
    assert scenario.verification["status"] == "verified", scenario.verification


def test_a_conjunct_tied_to_one_command_sits_on_its_own_field():
    result = parse(_NESTED, recovery=FAIL_FAST, filename="c4.cbl")
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    constraints = ConstraintExtractor().extract(result.ast, index, report)
    by_line = {b.line: b for b in constraints.branches}
    for line, command in ((12, 10), (15, 13)):
        for arm in by_line[line].arms.values():
            for constraint in arm:
                spec = constraint.field.spec
                assert spec.qualified_name == f"CICS@{command}.WS-RESP"
                assert constraint.answered_by == command
                # Same picture, column and record as the shared field.
                assert (spec.name, spec.column, spec.picture) == (
                    "WS-RESP",
                    "WS-RESP",
                    "S9(8)",
                )
                assert constraint.field.record.name == "WS-RESP"


def test_an_untold_check_stays_on_the_shared_field():
    bundle = _bundle(_UNTOLD)
    scenario = {s.name: s for s in bundle.scenarios}["CHECK-IT: IF@20 THEN"]
    fields = {f["field"] for f in scenario.verification["fields"]}
    assert "WS-RESP" in fields, fields
    assert scenario.verification["status"] == "unverified", scenario.verification


# Two commands each followed by its own check, the first error arm leaving
# at EXEC CICS RETURN (#525): the two error arms pin different commands'
# fields now, but must still not merge -- the second check never runs once
# the first command fails.
_SEQUENTIAL = (
    _HEADER
    + """\
           EXEC CICS READ FILE('CUSTF') INTO(WS-REC) RIDFLD(WS-KEY)
                RESP(WS-RESP) END-EXEC.
           IF WS-RESP NOT = DFHRESP(NORMAL)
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


def test_arms_on_two_commands_answers_are_not_merged():
    scenarios = _scenarios(_SEQUENTIAL)
    assert not [name for name in scenarios if " + " in name], list(scenarios)
    write_error = scenarios["?: IF@17 THEN"]
    assert _resp(write_error, "READ") == ["0"]
    assert _failing(_resp(write_error, "WRITE"))
    assert write_error.verification["status"] == "verified"


@pytest.mark.parametrize(
    ("name", "extreme"), [("minimum", "-99999999"), ("maximum", "99999999")]
)
def test_boundary_values_still_reach_every_command(name, extreme):
    # The per-command fields are one field to this family: every command
    # answers the picture's extreme, as before the answers were split.
    scenario = _scenarios(_NESTED)[f"boundary values: {name}"]
    assert _resp(scenario, "READ") == [extreme]
    assert _resp(scenario, "WRITE") == [extreme]
