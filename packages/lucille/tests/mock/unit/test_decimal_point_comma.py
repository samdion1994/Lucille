"""Issue #230: under `SPECIAL-NAMES. DECIMAL-POINT IS COMMA.` a numeric
literal is written `1,25` and `1.25` is the literal 1 followed by a
sentence period. Every numeric literal lucille mock writes -- the reset
paragraph, a scaffold's mock bodies, a recorded EXPECT golden -- must use
the comma, or the program stops compiling under test."""

from __future__ import annotations

from pathlib import Path

from lucille.mock._decimal import decimal_point_is_comma, period_decimals_in_cut
from lucille.mock.dsl.parser import _split_top_level
from lucille.mock.dsl.pictures import render_expect_value
from lucille.mock.engine.checks import _run_static_checks
from lucille.mock.splicer.reset import reset_move_lines
from tests.cobol._builders import FAIL_FAST, parse
from tests.mock.unit._generate import _generate

COMMA_CBL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DPC.
       ENVIRONMENT DIVISION.
       CONFIGURATION SECTION.
       SPECIAL-NAMES.
           DECIMAL-POINT IS COMMA.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RATE              PIC 9V99 VALUE 1,25.
       01  WS-RATE2             PIC 9V99.
       01  WS-AMT               PIC 9(5)V99 VALUE 0.
       01  WS-OUT               PIC 9(5)V99 VALUE 0.
       PROCEDURE DIVISION.
       0000-MAIN.
           CALL "GETRATE" USING WS-RATE2
           COMPUTE WS-OUT = WS-AMT * WS-RATE * WS-RATE2
           GOBACK.
"""
PERIOD_CBL = COMMA_CBL.replace(
    "       CONFIGURATION SECTION.\n"
    "       SPECIAL-NAMES.\n"
    "           DECIMAL-POINT IS COMMA.\n",
    "",
).replace("VALUE 1,25", "VALUE 1.25")


def _ast(source: str):
    result = parse(source, recovery=FAIL_FAST, filename="DPC.cbl")
    assert result.success, result.errors
    return result.ast


def test_the_setting_is_read_from_special_names():
    assert decimal_point_is_comma(_ast(COMMA_CBL))
    assert not decimal_point_is_comma(_ast(PERIOD_CBL))


def test_reset_paragraph_restores_values_with_a_comma():
    assert "MOVE 1,25 TO WS-RATE" in reset_move_lines(_ast(COMMA_CBL))
    assert "MOVE 1.25 TO WS-RATE" in reset_move_lines(_ast(PERIOD_CBL))


def test_scaffolded_mock_body_writes_comma_literals(tmp_path):
    cut = _generate(tmp_path, "DPC", COMMA_CBL, "--seed", "1")
    move = [line.strip() for line in cut.splitlines() if "TO WS-RATE2" in line]
    assert move and "," in move[0] and "." not in move[0], move


def test_recorded_golden_uses_the_comma():
    assert render_expect_value("0058900", "9(5)V99", decimal_comma=True) == ("00589,00")
    assert render_expect_value("00589,00", None, decimal_comma=True) == "00589,00"
    assert render_expect_value("0058900", "9(5)V99") == "00589.00"


def test_a_decimal_comma_is_not_a_row_separator():
    assert [v.strip() for v in _split_top_level("100,5, 125,62", ",")] == [
        "100,5",
        "125,62",
    ]
    assert [v.strip() for v in _split_top_level("A, B", ",")] == ["A", "B"]


# #499: a period-decimal literal in a .cut file under DECIMAL-POINT IS COMMA.

PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DCOMMA.
       ENVIRONMENT DIVISION.
       CONFIGURATION SECTION.
       SPECIAL-NAMES.
           DECIMAL-POINT IS COMMA.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RATE      PIC 9V99 VALUE 1,25.
       01  WS-OUT       PIC S9(7)V99 VALUE ZERO.
       PROCEDURE DIVISION.
       CALC-PARA.
           COMPUTE WS-OUT ROUNDED = WS-OUT * WS-RATE.
"""


def _problems(tmp_path: Path, expect: str) -> list[str]:
    (tmp_path / "DCOMMA.cbl").write_text(PROGRAM)
    (tmp_path / "E.cut").write_text(
        f'TESTSUITE "DCOMMA"\nTESTCASE "e"\n    PERFORM CALC-PARA\n'
        f"    EXPECT WS-OUT TO BE {expect}\n"
    )
    result = _run_static_checks(
        tmp_path / "DCOMMA.cbl", tmp_path / "E.cut", None, None, None, False
    )
    return result.problems


def test_period_decimals_found_outside_quotes_and_comments_issue_499():
    text = (
        'TESTSUITE "S 1.5"\n'
        'TESTCASE "c"\n'
        "    *> 1.5 in a comment\n"
        "    MOVE 2.00 TO WS-RATE\n"
        "    EXPECT WS-OUT TO BE -15.63\n"
        "    EXPECT WS-OUT TO BE 1,50\n"
        "    MOVE .5 TO WS-RATE\n"
        "    MOVE 'A.5' TO WS-X\n"
    )
    assert period_decimals_in_cut(text) == [(4, "2.00"), (5, "-15.63"), (7, ".5")]


def test_lint_refuses_a_period_decimal_in_a_comma_program_issue_499(tmp_path):
    problems = _problems(tmp_path, "-15.63")
    assert any(
        "PERIOD_DECIMAL_IN_COMMA_PROGRAM" in p and "-15,63" in p for p in problems
    )
    assert not any("PERIOD_DECIMAL" in p for p in _problems(tmp_path, "-15,63"))
