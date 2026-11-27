"""`_loop_entry`: the first test of a loop that tests before each pass."""

from __future__ import annotations

from decimal import Decimal

import pytest

from lucille.cobol.analysis._loop_entry import (
    first_test,
    initial_value,
    loop_tests,
    residual_test,
    times_operand,
    written_value,
)
from lucille.cobol.layout.program import ProgramLayoutIndex
from lucille.cobol.models.statements.base import (
    ConditionalExpression,
    walk_statements,
)
from lucille.cobol.models.statements.control import PerformStatement
from lucille.cobol.models.walk import all_paragraphs
from tests.cobol._builders import FAIL_FAST, parse

_HEADER = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LOOPTEST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-I PIC 9(2).
       01 WS-J PIC 9(2).
       01 WS-MAX PIC 9(2) VALUE 3.
       01 WS-ZMAX PIC 9(2) VALUE ZERO.
       01 WS-RESP PIC S9(8) COMP.
       01 WS-FLAG PIC X VALUE 'N'.
          88 FLAG-ON VALUE 'Y'.
          88 FLAG-RANGE VALUE 'A' THRU 'C'.
       01 WS-CODE PIC X(3) VALUE ZERO.
       01 WS-TEXT PIC X(3).
       01 WS-GROUP.
          05 WS-PART PIC X.
          05 WS-PNUM PIC 9(2).
       01 WS-PTR USAGE POINTER.
       PROCEDURE DIVISION.
       MAIN-PARA.
"""


def _program(body: str):
    result = parse(_HEADER + body, recovery=FAIL_FAST, filename="t.cbl")
    assert result.ast is not None and result.errors == [], result.errors
    index = ProgramLayoutIndex.build(result.ast)
    statements = [
        statement
        for paragraph in all_paragraphs(result.ast.procedure_division)
        for statement in walk_statements(paragraph.statements)
    ]
    return index, statements


def _loop(body: str):
    index, statements = _program(body)
    (loop,) = [
        s
        for s in statements
        if isinstance(s, PerformStatement) and s.perform_type != "SIMPLE"
    ]
    return index, loop


_UNTIL = """\
           PERFORM UNTIL WS-RESP NOT = 0 OR WS-I >= 10
              ADD 1 TO WS-I
           END-PERFORM.
"""
_VARYING = """\
           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > WS-MAX
              AFTER WS-J FROM 1 BY 1 UNTIL WS-J > 2
              CONTINUE
           END-PERFORM.
"""


def test_loop_tests_of_an_until_and_a_varying():
    _, loop = _loop(_UNTIL)
    ((variable, start, tree),) = loop_tests(loop)
    assert (variable, start) == (None, None) and tree is not None
    _, loop = _loop(_VARYING)
    tests = loop_tests(loop)
    assert [(v, s) for v, s, _ in tests] == [("WS-I", "1"), ("WS-J", "1")]


def test_loop_tests_of_times_is_empty():
    _, loop = _loop(
        "           PERFORM 3 TIMES\n              CONTINUE\n           END-PERFORM.\n"
    )
    assert loop_tests(loop) == []
    assert times_operand(loop) == "3"


@pytest.mark.parametrize(
    ("bound", "expected"), [(Decimal(3), True), (Decimal(0), False)]
)
def test_first_test_from_the_varying_start(bound, expected):
    index, loop = _loop(_VARYING)
    assert first_test(loop, index, {"WS-MAX": [bound]}) is expected


def test_first_test_undecided_when_the_values_disagree():
    index, loop = _loop(_VARYING)
    assert first_test(loop, index, {"WS-MAX": [Decimal(0), Decimal(3)]}) is None


def test_first_test_gives_up_on_an_empty_pool_or_too_many_combinations():
    index, loop = _loop(_UNTIL)
    assert first_test(loop, index, {"WS-I": []}) is None
    many = {"WS-I": [Decimal(n) for n in range(9)]}
    many["WS-RESP"] = [Decimal(n) for n in range(9)]
    assert first_test(loop, index, many) is None
    assert residual_test(loop, index, many) is None


def test_first_test_of_times():
    index, loop = _loop(
        "           PERFORM WS-MAX TIMES\n              CONTINUE\n"
        "           END-PERFORM.\n"
    )
    assert first_test(loop, index, {"WS-MAX": [Decimal(2)]}) is True
    assert first_test(loop, index, {"WS-MAX": [Decimal(0)]}) is False
    assert first_test(loop, index, {}) is None


def test_residual_drops_the_part_the_fixed_values_decide():
    index, loop = _loop(_UNTIL)
    left = residual_test(loop, index, {"WS-I": [Decimal(0)]})
    assert isinstance(left, ConditionalExpression)
    assert left.left_operand == "WS-RESP"
    assert residual_test(loop, index, {"WS-I": [Decimal(10)]}) is True
    assert residual_test(loop, index, {}) is loop_tests(loop)[0][2]


def test_residual_of_an_and_and_a_not():
    index, loop = _loop(
        "           PERFORM UNTIL WS-RESP = 0 AND NOT (WS-I > 5 OR WS-J > 5)\n"
        "              CONTINUE\n           END-PERFORM.\n"
    )
    tree = loop_tests(loop)[0][2]
    assert residual_test(loop, index, {"WS-I": [Decimal(9)]}) is False
    kept = residual_test(loop, index, {"WS-I": [Decimal(1)]})
    assert kept is not tree and kept.operator.upper() == "AND"
    assert residual_test(loop, index, {"WS-I": [Decimal(1)], "WS-J": [Decimal(1)]})


def test_residual_of_a_varying_with_after_is_none():
    index, loop = _loop(_VARYING)
    assert residual_test(loop, index, {}) is None


def test_initial_value():
    index, _ = _program("           GOBACK.\n")
    assert initial_value("WS-MAX", index) == Decimal(3)
    assert initial_value("WS-ZMAX", index) == Decimal(0)
    assert initial_value("WS-FLAG", index) == "N"
    assert initial_value("WS-CODE", index) == "000"
    assert initial_value("WS-I", index) is None
    assert initial_value("WS-PTR", index) is None
    assert initial_value("NO-SUCH", index) is None


def test_written_value():
    index, statements = _program(
        "           MOVE 5 TO WS-I.\n"
        "           SET FLAG-ON TO TRUE.\n"
        "           SET FLAG-RANGE TO TRUE.\n"
        "           INITIALIZE WS-I.\n"
        "           INITIALIZE WS-TEXT.\n"
        "           INITIALIZE WS-TEXT REPLACING ALPHANUMERIC BY 'A'.\n"
        "           ADD 1 TO WS-I.\n"
    )
    move, set_on, set_range, init_num, init_text, init_rep, add = statements
    assert written_value(move, "WS-I", index) == Decimal(5)
    assert written_value(set_on, "WS-FLAG", index) == "Y"
    assert written_value(set_range, "WS-FLAG", index) is None
    assert written_value(init_num, "WS-I", index) == Decimal(0)
    assert written_value(init_text, "WS-TEXT", index) == ""
    assert written_value(init_rep, "WS-TEXT", index) is None
    assert written_value(add, "WS-I", index) is None


def test_written_value_of_a_group_write():
    index, statements = _program(
        "           MOVE SPACES TO WS-GROUP.\n"
        "           INITIALIZE WS-GROUP.\n"
        "           MOVE ZERO TO WS-GROUP.\n"
        "           MOVE SPACES TO WS-TEXT.\n"
    )
    spaces, initialize, zero, other = statements
    part = index.resolve("WS-PART").spec.qualified_name
    count = index.resolve("WS-PNUM").spec.qualified_name
    assert written_value(spaces, part, index) == ""
    assert written_value(spaces, count, index) is None
    assert written_value(initialize, part, index) == ""
    assert written_value(initialize, count, index) == Decimal(0)
    assert written_value(zero, part, index) is None
    assert written_value(other, part, index) is None
